import logging
import re
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from sqlmodel import Session, select

from ..config import settings
from ..db.jobs import (
    ExportRecord,
    Job,
    MediaAsset,
    Speaker,
    SubtitleFile,
    TranscriptRevision,
    TranscriptSegment,
    Translation,
    now_ms,
)
from ..db.session import get_engine, read_snapshot, write_session
from ..db.tenant import LEGACY_TEAM_ID
from ..models import Meeting
from . import subtitle_quality
from .job_state import JobError
from .subtitles import (
    format_ass,
    format_json,
    format_markdown,
    format_srt,
    format_timeline,
    format_txt,
    format_vtt,
)
from .translations import effective_translation_status

LOGGER = logging.getLogger(__name__)

EXPORT_MIME_TYPES = {
    "srt": "application/x-subrip; charset=utf-8",
    "vtt": "text/vtt; charset=utf-8",
    "ass": "text/x-ssa; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "json": "application/json; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
}

SUBTITLE_FORMATS = {"srt", "vtt", "ass"}


def _exports_dir(job_id: UUID) -> Path:
    return settings.data_dir.resolve() / "exports" / str(job_id)


def _safe_stem(name: str) -> str:
    stem = Path(name).stem
    clean = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", stem).strip("._")
    return clean[:80] or "transcript"


def _translation_set_digest(
    segments: list[TranscriptSegment],
    translations_map: dict[int, Translation] | None,
) -> str | None:
    if translations_map is None:
        return None
    parts: list[str] = []
    for seg in segments:
        if seg.id is None:
            continue
        tr = translations_map.get(seg.id)
        if tr is None:
            parts.append(f"{seg.stable_id or seg.id}:MISSING")
        else:
            parts.append(
                f"{seg.stable_id or seg.id}:{tr.version}:{tr.source_fingerprint or 'none'}:{tr.status}"
            )
    return sha256("\n".join(parts).encode("utf-8")).hexdigest()


def serialize_export(
    record: ExportRecord,
    *,
    current_revision: int | None = None,
    current_translation_digests: dict[str, str] | None = None,
) -> dict:
    opts = record.options or {}
    rec_rev = opts.get("revision_version")
    rec_lang = opts.get("lang")
    rec_tr_digest = opts.get("translation_digest")
    is_historical = False
    if current_revision is not None and rec_rev is not None and int(rec_rev) != current_revision:
        is_historical = True
    if (
        not is_historical
        and rec_lang
        and rec_tr_digest
        and current_translation_digests is not None
        and current_translation_digests.get(str(rec_lang)) != rec_tr_digest
    ):
        is_historical = True

    return {
        "id": str(record.id),
        "job_id": str(record.job_id),
        "format": record.format,
        "filename": record.filename,
        "mime_type": record.mime_type,
        "size_bytes": record.size_bytes,
        "sha256": record.sha256,
        "options": opts,
        "revision_version": rec_rev,
        "is_historical": is_historical,
        "expires_at": record.expires_at,
        "created_at": record.created_at,
        "download_url": f"/api/v1/exports/{record.id}/download",
    }


def _validate_formal_export_translations(
    segments: list[TranscriptSegment],
    translations_map: dict[int, Translation],
    resolved_lang: str,
) -> None:
    missing: list[str] = []
    stale: list[str] = []
    unverified: list[str] = []
    failed: list[str] = []
    for seg in segments:
        label = f"#{seg.position + 1}"
        tr = translations_map.get(seg.id) if seg.id is not None else None
        st = effective_translation_status(tr, seg.text)
        if st == "DONE":
            continue
        if st == "STALE":
            stale.append(label)
        elif st == "UNVERIFIED":
            unverified.append(label)
        elif st == "FAILED":
            failed.append(label)
        else:
            missing.append(label)

    if not (missing or stale or unverified or failed):
        return

    parts: list[str] = []
    if missing:
        parts.append(f"缺失 ({len(missing)}): {', '.join(missing[:8])}")
    if stale:
        parts.append(f"已过期 ({len(stale)}): {', '.join(stale[:8])}")
    if unverified:
        parts.append(f"待核验 ({len(unverified)}): {', '.join(unverified[:8])}")
    if failed:
        parts.append(f"失败 ({len(failed)}): {', '.join(failed[:8])}")
    raise JobError(
        "ERR_TRANSLATION_INCOMPLETE",
        f"Translations for '{resolved_lang}' are incomplete or outdated — "
        + "; ".join(parts)
        + ". Complete retranslation or verification before formal export.",
    )


def _render_export(
    session: Session,
    job: Job,
    fmt: str,
    *,
    include_speakers: bool,
    font_size: int | None,
    lang: str | None,
    bilingual: bool,
    allow_incomplete: bool = False,
    expected_subtitle_version: str | None = None,
) -> tuple[str, int, str | None, str | None]:
    segments = list(
        session.exec(
            select(TranscriptSegment)
            .where(TranscriptSegment.job_id == job.id)
            .order_by(TranscriptSegment.position)
        )
    )
    if not segments:
        raise JobError("ERR_EXPORT_EMPTY", "No transcript segments are available to export.")

    resolved_lang = lang.strip().lower() if lang and lang.strip() else None
    if bilingual and resolved_lang is None and job.target_langs:
        resolved_lang = job.target_langs[0]
    if bilingual and resolved_lang is None and not allow_incomplete:
        raise JobError(
            "ERR_TRANSLATION_NOT_FOUND",
            "Target language is required for bilingual export.",
        )

    translations_map: dict[int, Translation] | None = None
    tr_digest: str | None = None
    if resolved_lang is not None:
        tr_rows = list(
            session.exec(
                select(Translation).where(
                    Translation.job_id == job.id,
                    Translation.target_lang == resolved_lang,
                )
            )
        )
        if not tr_rows and not allow_incomplete:
            raise JobError(
                "ERR_TRANSLATION_NOT_FOUND",
                f"No translations found for target language '{resolved_lang}'.",
            )
        translations_map = {t.segment_id: t for t in tr_rows}
        if not allow_incomplete:
            _validate_formal_export_translations(
                segments, translations_map, resolved_lang
            )
        tr_digest = _translation_set_digest(segments, translations_map)

    speakers = {
        sp.id: sp.label
        for sp in session.exec(select(Speaker).where(Speaker.job_id == job.id))
        if sp.id is not None
    }
    meeting = session.get(Meeting, job.meeting_id) if job.meeting_id else None
    title = job.title or (meeting.title if meeting else None) or "MediaScribe"
    summary = job.summary_markdown or (meeting.summary_markdown if meeting else None)

    if (
        fmt in SUBTITLE_FORMATS
        and bilingual
        and resolved_lang
        and subtitle_quality.enabled_for(job, session.get(MediaAsset, job.asset_id))
    ):
        timeline = subtitle_quality.build_timeline(
            session, job, resolved_lang, include_speakers=include_speakers
        )
        if expected_subtitle_version and timeline["version"] != expected_subtitle_version:
            raise JobError("ERR_VERSION_CONFLICT", "The subtitle version changed. Refresh before exporting.")
        if not allow_incomplete:
            subtitle_quality.require_ready(timeline)
        return (
            format_timeline(job.id, timeline["cues"], fmt, font_size=font_size or 54),
            len(timeline["cues"]), resolved_lang, tr_digest,
        )
    if fmt == "srt":
        return (
            format_srt(
                segments,
                speakers,
                include_speakers=include_speakers,
                translations=translations_map,
                bilingual=bilingual,
                preview=allow_incomplete,
            ),
            len(segments),
            resolved_lang,
            tr_digest,
        )
    if fmt == "vtt":
        return (
            format_vtt(
                segments,
                speakers,
                include_speakers=include_speakers,
                translations=translations_map,
                bilingual=bilingual,
                preview=allow_incomplete,
            ),
            len(segments),
            resolved_lang,
            tr_digest,
        )
    if fmt == "ass":
        return (
            format_ass(
                segments,
                speakers,
                title=title,
                include_speakers=include_speakers,
                font_size=font_size or 54,
                translations=translations_map,
                bilingual=bilingual,
                preview=allow_incomplete,
            ),
            len(segments),
            resolved_lang,
            tr_digest,
        )
    if fmt == "txt":
        return (
            format_txt(
                segments,
                speakers,
                include_speakers=True,
                translations=translations_map,
                bilingual=bilingual,
                preview=allow_incomplete,
            ),
            len(segments),
            resolved_lang,
            tr_digest,
        )
    if fmt == "json":
        return (
            format_json(
                job,
                segments,
                speakers,
                translations=translations_map,
                target_lang=resolved_lang,
            ),
            len(segments),
            resolved_lang,
            tr_digest,
        )
    if fmt == "md":
        return (
            format_markdown(
                job,
                segments,
                speakers,
                title=title,
                summary_markdown=summary,
                translations=translations_map,
                bilingual=bilingual,
                preview=allow_incomplete,
            ),
            len(segments),
            resolved_lang,
            tr_digest,
        )
    raise JobError("ERR_EXPORT_FORMAT", f"Unsupported export format: {fmt}")


def _export_content(
    session: Session,
    job: Job,
    normalized: str,
    include_speakers: bool,
    font_size: int | None,
    lang: str | None,
    bilingual: bool,
    *,
    allow_incomplete: bool = False,
    expected_subtitle_version: str | None = None,
):
    asset = session.get(MediaAsset, job.asset_id)
    stem = _safe_stem(job.title or (asset.filename if asset else str(job.id)))
    content, cue_count, resolved_lang, tr_digest = _render_export(
        session,
        job,
        normalized,
        include_speakers=include_speakers,
        font_size=font_size,
        lang=lang,
        bilingual=bilingual,
        allow_incomplete=allow_incomplete,
        expected_subtitle_version=expected_subtitle_version,
    )
    lang_suffix = f".{resolved_lang}" if resolved_lang else ""
    bi_suffix = ".bilingual" if bilingual and resolved_lang else ""
    filename = f"{stem}{lang_suffix}{bi_suffix}.{normalized}"
    return content, filename, cue_count, resolved_lang, tr_digest


def render_download(
    job_id: UUID,
    fmt: str,
    *,
    include_speakers: bool,
    font_size: int | None,
    lang: str | None,
    bilingual: bool,
    inline: bool = False,
    expected_subtitle_version: str | None = None,
) -> tuple[bytes, str, str]:
    normalized = fmt.lower().strip()
    if normalized not in EXPORT_MIME_TYPES:
        raise JobError("ERR_EXPORT_FORMAT", f"Unsupported export format: {fmt}")
    with read_snapshot(get_engine()) as session:
        job = session.get(Job, job_id)
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        content, filename, _, _, _ = _export_content(
            session,
            job,
            normalized,
            include_speakers,
            font_size,
            lang,
            bilingual,
            allow_incomplete=inline,
            expected_subtitle_version=expected_subtitle_version,
        )
        return content.encode("utf-8"), filename, EXPORT_MIME_TYPES[normalized]


def create_export(
    job_id: UUID,
    fmt: str,
    *,
    include_speakers: bool = False,
    font_size: int | None = None,
    lang: str | None = None,
    bilingual: bool = False,
    expected_subtitle_version: str | None = None,
) -> tuple[dict, Path]:
    normalized = fmt.lower().strip()
    if normalized not in EXPORT_MIME_TYPES:
        raise JobError("ERR_EXPORT_FORMAT", f"Unsupported export format: {fmt}")

    with read_snapshot(get_engine()) as session:
        job = session.get(Job, job_id)
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        content, filename, cue_count, resolved_lang, tr_digest = _export_content(
            session,
            job,
            normalized,
            include_speakers,
            font_size,
            lang,
            bilingual,
            allow_incomplete=False,
            expected_subtitle_version=expected_subtitle_version,
        )
        latest_rev = session.exec(
            select(TranscriptRevision)
            .where(TranscriptRevision.job_id == job_id)
            .order_by(TranscriptRevision.version.desc())
            .limit(1)
        ).first()
        rev_version = latest_rev.version if latest_rev else 0
        pinned_version = (
            expected_subtitle_version
            if expected_subtitle_version and resolved_lang and normalized in SUBTITLE_FORMATS and bilingual
            and subtitle_quality.enabled_for(job, session.get(MediaAsset, job.asset_id))
            else None
        )

    data = content.encode("utf-8")
    digest = sha256(data).hexdigest()
    export_id = uuid4()
    out_dir = _exports_dir(job_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    file_path = out_dir / f"{export_id}.{normalized}"
    file_path.write_bytes(data)

    created = now_ms()
    expires = created + settings.export_ttl_seconds * 1000
    options: dict[str, object] = {
        "include_speakers": include_speakers,
        "bilingual": bilingual,
        "revision_version": rev_version,
    }
    if resolved_lang:
        options["lang"] = resolved_lang
    if tr_digest:
        options["translation_digest"] = tr_digest
    if pinned_version:
        options["subtitle_version"] = pinned_version
    if font_size is not None and normalized == "ass":
        options["font_size"] = font_size

    record = ExportRecord(
        id=export_id,
        job_id=job_id,
        format=normalized,
        filename=filename,
        storage_path=str(file_path),
        mime_type=EXPORT_MIME_TYPES[normalized],
        size_bytes=len(data),
        sha256=digest,
        options=options,
        expires_at=expires,
        created_at=created,
    )
    try:
        with write_session(get_engine()) as session:
            session.add(record)
            if normalized in SUBTITLE_FORMATS:
                sub_lang = resolved_lang or (job.language or "source")
                existing_sub = session.exec(
                    select(SubtitleFile).where(
                        SubtitleFile.job_id == job_id,
                        SubtitleFile.format == normalized,
                        SubtitleFile.language == sub_lang,
                        SubtitleFile.bilingual == bilingual,
                    )
                ).first()
                if existing_sub:
                    existing_sub.revision_version = rev_version
                    existing_sub.storage_path = str(file_path)
                    existing_sub.cue_count = cue_count
                    existing_sub.updated_at = created
                    session.add(existing_sub)
                else:
                    session.add(
                        SubtitleFile(
                            job_id=job_id,
                            format=normalized,
                            language=sub_lang,
                            bilingual=bilingual,
                            revision_version=rev_version,
                            storage_path=str(file_path),
                            cue_count=cue_count,
                            created_at=created,
                            updated_at=created,
                        )
                    )
    except BaseException:
        file_path.unlink(missing_ok=True)
        raise

    return serialize_export(record, current_revision=rev_version), file_path


def list_exports(job_id: UUID) -> list[dict]:
    now = now_ms()
    with read_snapshot(get_engine()) as session:
        job = session.get(Job, job_id)
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        latest_rev = session.exec(
            select(TranscriptRevision)
            .where(TranscriptRevision.job_id == job_id)
            .order_by(TranscriptRevision.version.desc())
            .limit(1)
        ).first()
        cur_rev = latest_rev.version if latest_rev else 0

        segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        tr_rows = list(
            session.exec(select(Translation).where(Translation.job_id == job_id))
        )
        trs_by_lang: dict[str, dict[int, Translation]] = {}
        for tr in tr_rows:
            trs_by_lang.setdefault(tr.target_lang, {})[tr.segment_id] = tr
        cur_digests = {
            lang: _translation_set_digest(segments, tmap) or ""
            for lang, tmap in trs_by_lang.items()
        }

        records = session.exec(
            select(ExportRecord)
            .where(ExportRecord.job_id == job_id, ExportRecord.expires_at > now)
            .order_by(ExportRecord.created_at.desc())
        ).all()
        timelines = {}
        items = []
        for r in records:
            item = serialize_export(
                r,
                current_revision=cur_rev,
                current_translation_digests=cur_digests,
            )
            options = r.options or {}
            if options.get("subtitle_version"):
                key = (options["lang"], options.get("include_speakers", False))
                if key not in timelines:
                    timelines[key] = subtitle_quality.build_timeline(session, job, key[0], include_speakers=key[1])["version"]
                item["is_historical"] = options["subtitle_version"] != timelines[key]
            items.append(item)
        return items


def get_export_file(
    export_id: UUID, *, team_id: UUID = LEGACY_TEAM_ID
) -> tuple[ExportRecord, Path]:
    with Session(get_engine()) as session:
        record = session.exec(
            select(ExportRecord)
            .join(Job, Job.id == ExportRecord.job_id)
            .where(ExportRecord.id == export_id, Job.team_id == team_id)
        ).first()
        if record is None or record.expires_at <= now_ms():
            raise JobError("ERR_EXPORT_NOT_FOUND", "Export file not found or expired.")
        path = Path(record.storage_path)
        if not path.is_file():
            raise JobError("ERR_EXPORT_NOT_FOUND", "Export file is no longer on disk.")
        return record, path


def sweep_expired_exports() -> int:
    now = now_ms()
    removed = 0
    try:
        with write_session(get_engine()) as session:
            expired = session.exec(
                select(ExportRecord).where(ExportRecord.expires_at <= now)
            ).all()
            for record in expired:
                Path(record.storage_path).unlink(missing_ok=True)
                session.delete(record)
                removed += 1
        if removed:
            LOGGER.info("Export sweep: removed %d expired export(s).", removed)
    except Exception:
        LOGGER.exception("Export expiry sweep failed.")
    return removed
