from collections import Counter
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete
from sqlmodel import Session, select

from ..config import settings
from ..db.jobs import (
    RUNNING,
    Glossary,
    GlossaryHit,
    Job,
    JobStatus,
    Speaker,
    TranscriptRevision,
    TranscriptSegment,
    Translation,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..db.tenant import LEGACY_TEAM_ID
from ..models import Meeting
from ..pipeline.segmenter import wrap_subtitle_lines
from ..pipeline.translator import compute_source_fingerprint
from .job_state import JobConflict, JobError

SNAPSHOT_FORMAT_VERSION = 2


def _lookup_job(session: Session, job_id: UUID) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
    return job


def _require_editable(job: Job) -> None:
    if job.status in (JobStatus.QUEUED, JobStatus.REVIEWING) or job.status in RUNNING:
        raise JobConflict("Wait for the job to finish before editing segments.")


def _ordered_segments(session: Session, job_id: UUID) -> list[TranscriptSegment]:
    return list(
        session.exec(
            select(TranscriptSegment)
            .where(TranscriptSegment.job_id == job_id)
            .order_by(TranscriptSegment.position)
        )
    )


def _speaker_map(session: Session, job_id: UUID) -> dict[int, str]:
    return {
        speaker.id: speaker.label
        for speaker in session.exec(select(Speaker).where(Speaker.job_id == job_id))
        if speaker.id is not None
    }


def _format_meeting_transcript(
    rows: list[TranscriptSegment], labels: dict[int, str]
) -> str:
    if not labels:
        return " ".join(row.text for row in rows)
    blocks: list[str] = []
    current_label: str | None = None
    for row in rows:
        label = (
            labels.get(row.speaker_id, "Unknown speaker")
            if row.speaker_id is not None
            else "Unknown speaker"
        )
        if label == current_label:
            blocks[-1] += " " + row.text
        else:
            blocks.append(f"{label}: {row.text}")
            current_label = label
    return "\n".join(blocks)


def sync_meeting_transcript(session: Session, job: Job) -> None:
    if not job.meeting_id:
        return
    meeting = session.get(Meeting, job.meeting_id)
    if not meeting:
        return
    rows = _ordered_segments(session, job.id)
    labels = _speaker_map(session, job.id)
    has_assigned_speaker = any(
        row.speaker_id is not None and row.speaker_id in labels for row in rows
    )
    meeting.transcript_text = _format_meeting_transcript(
        rows, labels if has_assigned_speaker else {}
    )
    meeting.word_count = len(meeting.transcript_text.split())
    meeting.speaker_count = (
        len({row.speaker_id for row in rows if row.speaker_id in labels}) or None
    )
    meeting.last_activity = datetime.now(UTC).replace(tzinfo=None)
    session.add(meeting)


def _compute_lines_and_overflow(
    text: str, start_ms: int, end_ms: int
) -> tuple[list[str], bool]:
    lines, line_overflow = wrap_subtitle_lines(
        text,
        cjk_line_chars=settings.subtitle_cjk_line_chars,
        latin_line_chars=settings.subtitle_latin_line_chars,
        max_lines=settings.subtitle_max_lines,
    )
    duration = end_ms - start_ms
    dur_overflow = (
        duration < settings.subtitle_min_duration_ms
        or duration > settings.subtitle_max_duration_ms
    )
    return lines, line_overflow or dur_overflow


def _wrap_translation_lines(text: str) -> list[str]:
    if not text.strip():
        return []
    lines, _ = wrap_subtitle_lines(
        text.strip(),
        cjk_line_chars=settings.subtitle_cjk_line_chars,
        latin_line_chars=settings.subtitle_latin_line_chars,
        max_lines=settings.subtitle_max_lines,
    )
    return lines


def _ensure_stable_ids(session: Session, rows: list[TranscriptSegment]) -> None:
    changed = False
    for row in rows:
        if not row.stable_id:
            row.stable_id = uuid4().hex
            session.add(row)
            changed = True
    if changed:
        session.flush()


def build_snapshot(session: Session, job_id: UUID) -> dict:
    labels = _speaker_map(session, job_id)
    rows = _ordered_segments(session, job_id)
    _ensure_stable_ids(session, rows)

    tr_rows = list(
        session.exec(
            select(Translation)
            .where(Translation.job_id == job_id)
            .order_by(Translation.segment_id, Translation.target_lang)
        )
    )
    hit_rows = list(
        session.exec(
            select(GlossaryHit)
            .where(GlossaryHit.job_id == job_id)
            .order_by(GlossaryHit.id)
        )
    )

    trs_by_seg: dict[int, list[Translation]] = {}
    for tr in tr_rows:
        trs_by_seg.setdefault(tr.segment_id, []).append(tr)

    hits_by_key: dict[tuple[int, str], list[GlossaryHit]] = {}
    for hit in hit_rows:
        hits_by_key.setdefault((hit.segment_id, hit.target_lang), []).append(hit)

    return {
        "format_version": SNAPSHOT_FORMAT_VERSION,
        "speakers": sorted(set(labels.values())),
        "segments": [
            {
                "stable_id": row.stable_id,
                "position": row.position,
                "start_ms": row.start_ms,
                "end_ms": row.end_ms,
                "text": row.text,
                "source_version": row.source_version,
                "source_fingerprint": compute_source_fingerprint(row.text),
                "lines": row.lines,
                "words": row.words,
                "speaker_label": labels.get(row.speaker_id)
                if row.speaker_id is not None
                else None,
                "timing_overflow": row.timing_overflow,
                "translations": {
                    tr.target_lang: {
                        "translated_text": tr.translated_text,
                        "lines": tr.lines,
                        "model": tr.model,
                        "glossary_id": str(tr.glossary_id) if tr.glossary_id else None,
                        "glossary_version": tr.glossary_version,
                        "cache_key": tr.cache_key,
                        "source_fingerprint": tr.source_fingerprint,
                        "version": tr.version,
                        "status": tr.status,
                        "error_message": tr.error_message,
                        "expected_term_count": tr.expected_term_count,
                        "hit_term_count": tr.hit_term_count,
                        "violation_count": tr.violation_count,
                        "hits": [
                            {
                                "glossary_id": str(h.glossary_id),
                                "term_id": h.term_id,
                                "source_term": h.source_term,
                                "expected_target": h.expected_target,
                                "matched": bool(h.matched),
                            }
                            for h in hits_by_key.get((row.id, tr.target_lang), [])
                        ],
                    }
                    for tr in trs_by_seg.get(row.id, [])
                    if row.id is not None
                },
            }
            for row in rows
        ],
    }


def latest_revision(session: Session, job_id: UUID) -> TranscriptRevision | None:
    return session.exec(
        select(TranscriptRevision)
        .where(TranscriptRevision.job_id == job_id)
        .order_by(TranscriptRevision.version.desc())
        .limit(1)
    ).first()


def record_revision(
    session: Session,
    job: Job,
    *,
    source: str,
    note: str | None = None,
    parent_version: int | None = None,
    use_latest_as_parent: bool = True,
) -> TranscriptRevision:
    latest = latest_revision(session, job.id)
    next_version = (latest.version + 1) if latest else 1
    if parent_version is None and use_latest_as_parent and latest is not None:
        parent_version = latest.version
    rev = TranscriptRevision(
        job_id=job.id,
        version=next_version,
        parent_version=parent_version,
        source=source,
        note=note,
        snapshot=build_snapshot(session, job.id),
    )
    session.add(rev)
    session.flush()
    return rev


def _restore_snapshot_translation(
    session: Session,
    job: Job,
    seg_row: TranscriptSegment,
    target_lang: str,
    snap_tr: dict,
    existing_tr: Translation | None,
    *,
    status_override: str | None = None,
    fingerprint_override: str | None = "__KEEP__",
    valid_glossary_ids: set[UUID],
    now: int,
) -> None:
    raw_gid = snap_tr.get("glossary_id")
    glossary_uuid: UUID | None = None
    if raw_gid:
        try:
            cand = UUID(str(raw_gid))
            if cand in valid_glossary_ids:
                glossary_uuid = cand
        except ValueError:
            glossary_uuid = None

    translated_text = str(snap_tr.get("translated_text") or "")
    lines = list(snap_tr.get("lines") or []) or _wrap_translation_lines(translated_text)
    resolved_status = status_override or str(snap_tr.get("status") or "DONE")
    resolved_fp = (
        snap_tr.get("source_fingerprint")
        if fingerprint_override == "__KEEP__"
        else fingerprint_override
    )

    if existing_tr is not None:
        existing_tr.translated_text = translated_text
        existing_tr.lines = lines
        existing_tr.model = str(snap_tr.get("model") or existing_tr.model or "restored")
        existing_tr.glossary_id = glossary_uuid
        existing_tr.glossary_version = int(snap_tr.get("glossary_version") or 0)
        existing_tr.cache_key = str(snap_tr.get("cache_key") or existing_tr.cache_key or "restored")
        existing_tr.source_fingerprint = resolved_fp
        existing_tr.version = max(existing_tr.version + 1, int(snap_tr.get("version") or 1))
        existing_tr.expected_term_count = int(snap_tr.get("expected_term_count") or 0)
        existing_tr.hit_term_count = int(snap_tr.get("hit_term_count") or 0)
        existing_tr.violation_count = int(snap_tr.get("violation_count") or 0)
        existing_tr.status = resolved_status
        existing_tr.error_message = snap_tr.get("error_message")
        existing_tr.updated_at = now
        session.add(existing_tr)
        tr_row = existing_tr
    else:
        tr_row = Translation(
            job_id=job.id,
            segment_id=seg_row.id,
            target_lang=target_lang,
            translated_text=translated_text,
            lines=lines,
            model=str(snap_tr.get("model") or "restored"),
            glossary_id=glossary_uuid,
            glossary_version=int(snap_tr.get("glossary_version") or 0),
            cache_key=str(snap_tr.get("cache_key") or "restored"),
            source_fingerprint=resolved_fp,
            version=max(1, int(snap_tr.get("version") or 1)),
            expected_term_count=int(snap_tr.get("expected_term_count") or 0),
            hit_term_count=int(snap_tr.get("hit_term_count") or 0),
            violation_count=int(snap_tr.get("violation_count") or 0),
            status=resolved_status,
            error_message=snap_tr.get("error_message"),
            created_at=now,
            updated_at=now,
        )
        session.add(tr_row)
    session.flush()

    session.exec(
        delete(GlossaryHit).where(
            GlossaryHit.segment_id == seg_row.id,
            GlossaryHit.target_lang == target_lang,
        )
    )
    snap_hits = snap_tr.get("hits") or []
    if glossary_uuid is not None and snap_hits:
        for h in snap_hits:
            session.add(
                GlossaryHit(
                    job_id=job.id,
                    segment_id=seg_row.id,
                    translation_id=tr_row.id,
                    glossary_id=glossary_uuid,
                    term_id=h.get("term_id"),
                    target_lang=target_lang,
                    source_term=str(h.get("source_term") or ""),
                    expected_target=str(h.get("expected_target") or ""),
                    matched=bool(h.get("matched", False)),
                    created_at=now,
                )
            )


def apply_snapshot(session: Session, job: Job, snapshot: dict) -> None:
    now = now_ms()
    seg_specs: list[dict] = list(snapshot.get("segments") or [])

    # 1. Reconcile speakers without cascading deletion of existing segments.
    desired_speaker_names: list[str] = list(snapshot.get("speakers") or [])
    for seg in seg_specs:
        lbl = seg.get("speaker_label")
        if lbl and lbl not in desired_speaker_names:
            desired_speaker_names.append(lbl)

    existing_speakers = list(
        session.exec(select(Speaker).where(Speaker.job_id == job.id))
    )
    speakers_by_label: dict[str, Speaker] = {sp.label: sp for sp in existing_speakers}
    current_labels: dict[int, str] = {
        sp.id: sp.label for sp in existing_speakers if sp.id is not None
    }
    for label in desired_speaker_names:
        if label not in speakers_by_label:
            sp = Speaker(job_id=job.id, label=label)
            session.add(sp)
            speakers_by_label[label] = sp
    session.flush()

    # 2. Match current segments against target snapshot segments.
    current_rows = _ordered_segments(session, job.id)
    _ensure_stable_ids(session, current_rows)

    is_modern_snapshot = (
        int(snapshot.get("format_version") or 0) >= 2
        or any(bool(seg.get("stable_id")) for seg in seg_specs)
    )

    # Plan per target index: (matched_db_row | None, match_confidence: "reliable" | "unverified")
    match_plan: list[tuple[TranscriptSegment | None, str]] = [
        (None, "reliable") for _ in seg_specs
    ]
    claimed_row_ids: set[int] = set()

    if is_modern_snapshot:
        curr_by_stable: dict[str, TranscriptSegment] = {
            row.stable_id: row for row in current_rows if row.stable_id
        }
        for idx, seg in enumerate(seg_specs):
            sid = str(seg.get("stable_id") or "").strip()
            cand = curr_by_stable.get(sid) if sid else None
            if cand is not None and cand.id is not None and cand.id not in claimed_row_ids:
                match_plan[idx] = (cand, "reliable")
                claimed_row_ids.add(cand.id)
    else:
        # Legacy snapshot without stable_id:
        # Pass 1: unique exact match on (start_ms, end_ms, text, speaker_label).
        def _curr_key(row: TranscriptSegment) -> tuple[int, int, str, str | None]:
            lbl = current_labels.get(row.speaker_id) if row.speaker_id is not None else None
            return (row.start_ms, row.end_ms, row.text, lbl)

        def _tgt_key(seg: dict) -> tuple[int, int, str, str | None]:
            return (
                int(seg["start_ms"]),
                int(seg["end_ms"]),
                str(seg["text"]),
                seg.get("speaker_label") or None,
            )

        curr_keys = {row.id: _curr_key(row) for row in current_rows if row.id is not None}
        curr_counts = Counter(curr_keys.values())
        tgt_keys = [_tgt_key(seg) for seg in seg_specs]
        tgt_counts = Counter(tgt_keys)

        curr_by_unique_key: dict[tuple[int, int, str, str | None], TranscriptSegment] = {
            curr_keys[row.id]: row
            for row in current_rows
            if row.id is not None and curr_counts[curr_keys[row.id]] == 1
        }
        for idx, tkey in enumerate(tgt_keys):
            if tgt_counts[tkey] == 1 and tkey in curr_by_unique_key:
                cand = curr_by_unique_key[tkey]
                if cand.id is not None and cand.id not in claimed_row_ids:
                    match_plan[idx] = (cand, "reliable")
                    claimed_row_ids.add(cand.id)

        # Pass 2: remaining segments cannot be uniquely matched. If an unclaimed current
        # segment has identical source text, reuse it as UNVERIFIED so existing translations
        # enter the verification workflow instead of silently exporting or disappearing.
        unclaimed_by_text: dict[str, list[TranscriptSegment]] = {}
        for row in current_rows:
            if row.id is not None and row.id not in claimed_row_ids:
                unclaimed_by_text.setdefault(row.text, []).append(row)
        for idx, seg in enumerate(seg_specs):
            if match_plan[idx][0] is not None:
                continue
            pool = unclaimed_by_text.get(str(seg["text"]))
            if pool:
                cand = pool.pop(0)
                if cand.id is not None:
                    match_plan[idx] = (cand, "unverified")
                    claimed_row_ids.add(cand.id)

    # 3. Delete unclaimed DB segments first.
    for row in current_rows:
        if row.id is not None and row.id not in claimed_row_ids:
            session.delete(row)
    session.flush()

    # 4. Shift positions of claimed rows that moved to negative temporary slots
    # so UNIQUE(job_id, position) never collides during in-place updates.
    for idx, (matched_row, _) in enumerate(match_plan):
        if matched_row is not None and matched_row.position != idx:
            matched_row.position = -(idx + 1)
            session.add(matched_row)
    session.flush()

    # 5. Update matched segments (preserving unchanged DB rows) and insert new ones.
    resolved_segments: list[tuple[TranscriptSegment, dict, bool, str]] = []
    for pos, seg in enumerate(seg_specs):
        matched_row, confidence = match_plan[pos]
        label = seg.get("speaker_label")
        sp_id = speakers_by_label[label].id if label and label in speakers_by_label else None
        target_start = int(seg["start_ms"])
        target_end = int(seg["end_ms"])
        target_text = str(seg["text"])
        target_words = list(seg.get("words") or [])
        lines = seg.get("lines")
        if not lines:
            lines, computed_ov = _compute_lines_and_overflow(
                target_text, target_start, target_end
            )
            target_ov = bool(seg.get("timing_overflow", computed_ov))
        else:
            lines = list(lines)
            target_ov = bool(seg.get("timing_overflow", False))

        if matched_row is not None:
            content_unchanged = (
                matched_row.text == target_text
                and matched_row.start_ms == target_start
                and matched_row.end_ms == target_end
                and matched_row.speaker_id == sp_id
            )
            row_completely_unchanged = (
                content_unchanged
                and matched_row.position == pos
                and matched_row.lines == lines
                and matched_row.words == target_words
                and matched_row.timing_overflow == target_ov
            )
            if not row_completely_unchanged:
                if matched_row.text != target_text:
                    snap_sv = int(seg.get("source_version") or 1)
                    matched_row.source_version = max(matched_row.source_version + 1, snap_sv)
                matched_row.position = pos
                matched_row.start_ms = target_start
                matched_row.end_ms = target_end
                matched_row.text = target_text
                matched_row.lines = lines
                matched_row.words = target_words
                matched_row.timing_overflow = target_ov
                matched_row.speaker_id = sp_id
                session.add(matched_row)
            resolved_segments.append((matched_row, seg, content_unchanged, confidence))
        else:
            new_row = TranscriptSegment(
                job_id=job.id,
                stable_id=str(seg.get("stable_id") or "").strip() or uuid4().hex,
                source_version=max(1, int(seg.get("source_version") or 1)),
                position=pos,
                start_ms=target_start,
                end_ms=target_end,
                text=target_text,
                lines=lines,
                words=target_words,
                timing_overflow=target_ov,
                speaker_id=sp_id,
            )
            session.add(new_row)
            resolved_segments.append((new_row, seg, False, confidence))
    session.flush()

    # 6. Reconcile translations and glossary hits per segment.
    valid_glossary_ids = {
        gid
        for gid in session.exec(
            select(Glossary.id).where(Glossary.team_id == job.team_id)
        )
    }
    current_trs = list(
        session.exec(select(Translation).where(Translation.job_id == job.id))
    )
    db_trs_by_seg: dict[int, dict[str, Translation]] = {}
    for tr in current_trs:
        db_trs_by_seg.setdefault(tr.segment_id, {})[tr.target_lang] = tr

    for seg_row, seg_spec, content_unchanged, confidence in resolved_segments:
        if seg_row.id is None:
            continue
        seg_db_trs = db_trs_by_seg.get(seg_row.id, {})
        snap_trs: dict = seg_spec.get("translations") or {}
        target_fp = compute_source_fingerprint(seg_row.text)

        if confidence == "unverified":
            for tr in seg_db_trs.values():
                tr.status = "UNVERIFIED"
                tr.source_fingerprint = None
                tr.version += 1
                tr.updated_at = now
                session.add(tr)
            continue

        all_langs = set(seg_db_trs.keys()) | set(snap_trs.keys())
        for lang in all_langs:
            db_tr = seg_db_trs.get(lang)
            snap_tr = snap_trs.get(lang)

            if content_unchanged:
                if (
                    db_tr is not None
                    and db_tr.source_fingerprint == target_fp
                    and db_tr.translated_text.strip()
                ):
                    if db_tr.status == "STALE":
                        db_tr.status = "DONE"
                        db_tr.version += 1
                        db_tr.updated_at = now
                        session.add(db_tr)
                    continue
                if (
                    snap_tr is not None
                    and snap_tr.get("source_fingerprint") == target_fp
                    and str(snap_tr.get("translated_text") or "").strip()
                ):
                    _restore_snapshot_translation(
                        session,
                        job,
                        seg_row,
                        lang,
                        snap_tr,
                        db_tr,
                        valid_glossary_ids=valid_glossary_ids,
                        now=now,
                    )
                continue

            # Changed segment (text/timing/speaker changed or segment re-inserted):
            if (
                snap_tr is not None
                and snap_tr.get("source_fingerprint") == target_fp
                and str(snap_tr.get("translated_text") or "").strip()
            ):
                _restore_snapshot_translation(
                    session,
                    job,
                    seg_row,
                    lang,
                    snap_tr,
                    db_tr,
                    valid_glossary_ids=valid_glossary_ids,
                    now=now,
                )
            elif (
                db_tr is not None
                and db_tr.source_fingerprint == target_fp
                and db_tr.translated_text.strip()
            ):
                db_tr.lines = _wrap_translation_lines(db_tr.translated_text)
                if db_tr.status == "STALE":
                    db_tr.status = "DONE"
                db_tr.version += 1
                db_tr.updated_at = now
                session.add(db_tr)
            elif db_tr is not None:
                db_tr.status = "STALE"
                db_tr.version += 1
                db_tr.updated_at = now
                session.add(db_tr)
            elif snap_tr is not None and str(snap_tr.get("translated_text") or "").strip():
                snap_status = str(snap_tr.get("status") or "STALE")
                if snap_status == "DONE":
                    snap_status = (
                        "UNVERIFIED"
                        if snap_tr.get("source_fingerprint") is None
                        else "STALE"
                    )
                _restore_snapshot_translation(
                    session,
                    job,
                    seg_row,
                    lang,
                    snap_tr,
                    None,
                    status_override=snap_status,
                    valid_glossary_ids=valid_glossary_ids,
                    now=now,
                )

    session.flush()

    # 7. Clean up unused speakers that are neither in snapshot["speakers"] nor referenced.
    used_speaker_ids = {
        seg_row.speaker_id
        for seg_row, _, _, _ in resolved_segments
        if seg_row.speaker_id is not None
    }
    desired_speaker_set = set(desired_speaker_names)
    for sp in existing_speakers:
        if sp.label not in desired_speaker_set and sp.id not in used_speaker_ids:
            session.delete(sp)

    job.segment_count = len(seg_specs)
    job.updated_at = now
    session.add(job)
    session.flush()
    sync_meeting_transcript(session, job)


def _serialize_segment(
    seg: TranscriptSegment, labels: dict[int, str]
) -> dict:
    return {
        **seg.model_dump(exclude={"job_id"}),
        "speaker_label": labels.get(seg.speaker_id)
        if seg.speaker_id is not None
        else None,
    }


def _get_or_create_speaker(
    session: Session, job_id: UUID, label: str
) -> Speaker:
    clean = label.strip()
    existing = session.exec(
        select(Speaker).where(Speaker.job_id == job_id, Speaker.label == clean)
    ).first()
    if existing:
        return existing
    created = Speaker(job_id=job_id, label=clean)
    session.add(created)
    session.flush()
    return created


def _invalidate_segment_translations(
    session: Session, segment_id: int, new_source_text: str, now: int
) -> None:
    new_fp = compute_source_fingerprint(new_source_text)
    trs = list(
        session.exec(
            select(Translation).where(Translation.segment_id == segment_id)
        )
    )
    for tr in trs:
        if (
            tr.source_fingerprint == new_fp
            and tr.status == "STALE"
            and tr.translated_text.strip()
        ):
            tr.status = "DONE"
        elif tr.source_fingerprint != new_fp:
            tr.status = "STALE"
        tr.version += 1
        tr.updated_at = now
        session.add(tr)


def _recheck_segment_translation_lines(
    session: Session, segment_id: int, now: int
) -> None:
    trs = list(
        session.exec(
            select(Translation).where(Translation.segment_id == segment_id)
        )
    )
    for tr in trs:
        if tr.translated_text.strip():
            new_lines = _wrap_translation_lines(tr.translated_text)
            if new_lines != tr.lines:
                tr.lines = new_lines
                tr.updated_at = now
                session.add(tr)


def update_segment(
    segment_id: int,
    *,
    text: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    speaker_label: str | None = None,
    clear_speaker: bool = False,
    team_id: UUID = LEGACY_TEAM_ID,
) -> dict:
    with write_session(get_engine()) as session:
        seg = session.exec(
            select(TranscriptSegment)
            .join(Job, Job.id == TranscriptSegment.job_id)
            .where(TranscriptSegment.id == segment_id, Job.team_id == team_id)
        ).first()
        if seg is None:
            raise JobError("ERR_SEGMENT_NOT_FOUND", "Transcript segment not found.")
        job = _lookup_job(session, seg.job_id)
        _require_editable(job)

        new_text = text.strip() if text is not None else seg.text
        if not new_text:
            raise JobError("ERR_SEGMENT_INVALID", "Segment text cannot be empty.")
        new_start = seg.start_ms if start_ms is None else start_ms
        new_end = seg.end_ms if end_ms is None else end_ms
        if new_start < 0 or new_end <= new_start:
            raise JobError(
                "ERR_SEGMENT_TIME", "Segment timestamps must satisfy 0 <= start_ms < end_ms."
            )

        rows = _ordered_segments(session, job.id)
        _ensure_stable_ids(session, rows)
        idx = next(i for i, row in enumerate(rows) if row.id == seg.id)
        if idx > 0 and new_start < rows[idx - 1].end_ms:
            raise JobError(
                "ERR_SEGMENT_OVERLAP",
                f"start_ms ({new_start}) overlaps previous segment end ({rows[idx - 1].end_ms}).",
            )
        if idx + 1 < len(rows) and new_end > rows[idx + 1].start_ms:
            raise JobError(
                "ERR_SEGMENT_OVERLAP",
                f"end_ms ({new_end}) overlaps next segment start ({rows[idx + 1].start_ms}).",
            )

        if clear_speaker:
            seg.speaker_id = None
        elif speaker_label is not None:
            clean_label = speaker_label.strip()
            if not clean_label:
                seg.speaker_id = None
            else:
                seg.speaker_id = _get_or_create_speaker(
                    session, job.id, clean_label
                ).id

        text_changed = compute_source_fingerprint(new_text) != compute_source_fingerprint(
            seg.text
        )
        time_changed = new_start != seg.start_ms or new_end != seg.end_ms

        if time_changed:
            updated_words = []
            for w in seg.words:
                ws = max(new_start, min(new_end - 1, int(w["start_ms"])))
                we = max(ws + 1, min(new_end, int(w["end_ms"])))
                updated_words.append({**w, "start_ms": ws, "end_ms": we})
            seg.words = updated_words

        now = now_ms()
        if text_changed:
            seg.source_version += 1
        seg.text = new_text
        seg.start_ms = new_start
        seg.end_ms = new_end
        lines, overflow = _compute_lines_and_overflow(new_text, new_start, new_end)
        seg.lines = lines
        seg.timing_overflow = overflow
        job.updated_at = now
        session.add(seg)
        session.add(job)
        session.flush()

        if text_changed and seg.id is not None:
            _invalidate_segment_translations(session, seg.id, new_text, now)
            session.flush()
        elif time_changed and seg.id is not None:
            _recheck_segment_translation_lines(session, seg.id, now)
            session.flush()

        rev = record_revision(session, job, source="manual_edit")
        sync_meeting_transcript(session, job)
        labels = _speaker_map(session, job.id)
        return {
            "item": _serialize_segment(seg, labels),
            "current_version": rev.version,
            "can_undo": rev.parent_version is not None,
        }


def _split_text_at(
    text: str, char_offset: int | None, fraction: float
) -> tuple[str, str]:
    clean = text.strip()
    if char_offset is not None and 0 < char_offset < len(clean):
        left = clean[:char_offset].strip()
        right = clean[char_offset:].strip()
        if left and right:
            return left, right

    if len(clean) < 2:
        raise JobError("ERR_SEGMENT_SPLIT", "Segment text is too short to split.")
    target = max(1, min(len(clean) - 1, round(len(clean) * fraction)))
    # Avoid breaking inside an ASCII word when possible.
    best = target
    for delta in range(len(clean)):
        for cand in (target + delta, target - delta):
            if 1 <= cand < len(clean):
                if clean[cand].isspace() or clean[cand - 1].isspace():
                    best = cand
                    break
                if not (
                    clean[cand - 1].isascii()
                    and clean[cand - 1].isalnum()
                    and clean[cand].isascii()
                    and clean[cand].isalnum()
                ):
                    best = cand
                    break
        else:
            continue
        break
    left = clean[:best].strip()
    right = clean[best:].strip()
    if not left or not right:
        raise JobError("ERR_SEGMENT_SPLIT", "Could not split segment into two non-empty parts.")
    return left, right


def split_segment(
    segment_id: int,
    *,
    split_ms: int | None = None,
    char_offset: int | None = None,
    team_id: UUID = LEGACY_TEAM_ID,
) -> dict:
    with write_session(get_engine()) as session:
        seg = session.exec(
            select(TranscriptSegment)
            .join(Job, Job.id == TranscriptSegment.job_id)
            .where(TranscriptSegment.id == segment_id, Job.team_id == team_id)
        ).first()
        if seg is None:
            raise JobError("ERR_SEGMENT_NOT_FOUND", "Transcript segment not found.")
        job = _lookup_job(session, seg.job_id)
        _require_editable(job)
        if seg.end_ms - seg.start_ms < 2:
            raise JobError("ERR_SEGMENT_SPLIT", "Segment duration is too short to split.")

        clean = seg.text.strip()
        if char_offset is not None and not (0 < char_offset < len(clean)):
            raise JobError(
                "ERR_SEGMENT_SPLIT", "char_offset must fall strictly inside the segment text."
            )

        if split_ms is not None and not (seg.start_ms < split_ms < seg.end_ms):
            raise JobError(
                "ERR_SEGMENT_SPLIT", "split_ms must fall strictly between start_ms and end_ms."
            )

        if split_ms is None:
            if char_offset is not None and seg.words:
                non_ws_target = len(clean[:char_offset].replace(" ", ""))
                seen = 0
                split_ms = seg.start_ms + round(
                    (seg.end_ms - seg.start_ms) * (char_offset / len(clean))
                )
                for w in seg.words:
                    seen += len(str(w.get("text", "")).strip())
                    if seen >= non_ws_target:
                        cand = int(w["end_ms"])
                        if seg.start_ms < cand < seg.end_ms:
                            split_ms = cand
                        break
            else:
                frac = (char_offset / len(clean)) if char_offset is not None else 0.5
                split_ms = seg.start_ms + max(
                    1,
                    min(
                        seg.end_ms - seg.start_ms - 1,
                        round((seg.end_ms - seg.start_ms) * frac),
                    ),
                )

        fraction = (split_ms - seg.start_ms) / (seg.end_ms - seg.start_ms)
        left_words: list[dict] = []
        right_words: list[dict] = []
        if seg.words and char_offset is None:
            for w in seg.words:
                mid = (int(w["start_ms"]) + int(w["end_ms"])) / 2.0
                if mid < split_ms:
                    left_words.append(
                        {**w, "end_ms": min(split_ms, int(w["end_ms"]))}
                    )
                else:
                    right_words.append(
                        {**w, "start_ms": max(split_ms, int(w["start_ms"]))}
                    )
            if left_words and right_words:
                left_text = "".join(w["text"] for w in left_words).strip()
                right_text = "".join(w["text"] for w in right_words).strip()
            else:
                left_text, right_text = _split_text_at(clean, None, fraction)
                left_words = [w for w in seg.words if int(w["end_ms"]) <= split_ms]
                right_words = [w for w in seg.words if int(w["start_ms"]) >= split_ms]
        else:
            left_text, right_text = _split_text_at(clean, char_offset, fraction)
            left_words = [
                {**w, "end_ms": min(split_ms, int(w["end_ms"]))}
                for w in seg.words
                if (int(w["start_ms"]) + int(w["end_ms"])) / 2.0 < split_ms
            ]
            right_words = [
                {**w, "start_ms": max(split_ms, int(w["start_ms"]))}
                for w in seg.words
                if (int(w["start_ms"]) + int(w["end_ms"])) / 2.0 >= split_ms
            ]

        # Shift subsequent positions in descending order to avoid unique constraint collision.
        trailing = list(
            session.exec(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.job_id == job.id,
                    TranscriptSegment.position > seg.position,
                )
                .order_by(TranscriptSegment.position.desc())
            )
        )
        for row in trailing:
            row.position += 1
            session.add(row)
        session.flush()

        left_lines, left_ov = _compute_lines_and_overflow(
            left_text, seg.start_ms, split_ms
        )
        right_lines, right_ov = _compute_lines_and_overflow(
            right_text, split_ms, seg.end_ms
        )
        now = now_ms()
        orig_end = seg.end_ms
        if not seg.stable_id:
            seg.stable_id = uuid4().hex
        seg.source_version += 1
        seg.text = left_text
        seg.end_ms = split_ms
        seg.words = left_words
        seg.lines = left_lines
        seg.timing_overflow = left_ov
        session.add(seg)

        new_seg = TranscriptSegment(
            job_id=job.id,
            stable_id=uuid4().hex,
            source_version=1,
            position=seg.position + 1,
            start_ms=split_ms,
            end_ms=orig_end,
            text=right_text,
            lines=right_lines,
            words=right_words,
            timing_overflow=right_ov,
            speaker_id=seg.speaker_id,
        )
        session.add(new_seg)
        job.segment_count += 1
        job.updated_at = now
        session.add(job)
        session.flush()

        if seg.id is not None:
            _invalidate_segment_translations(session, seg.id, left_text, now)
            session.flush()

        rev = record_revision(session, job, source="split")
        sync_meeting_transcript(session, job)
        labels = _speaker_map(session, job.id)
        return {
            "items": [_serialize_segment(seg, labels), _serialize_segment(new_seg, labels)],
            "retranslate_segment_ids": [
                sid for sid in (seg.id, new_seg.id) if sid is not None
            ],
            "segment_count": job.segment_count,
            "current_version": rev.version,
            "can_undo": rev.parent_version is not None,
        }


def _join_segment_texts(texts: list[str]) -> str:
    joined = ""
    for part in texts:
        chunk = part.strip()
        if not chunk:
            continue
        if not joined:
            joined = chunk
        elif (
            joined[-1].isascii()
            and joined[-1].isalnum()
            and chunk[0].isascii()
            and chunk[0].isalnum()
        ):
            joined += " " + chunk
        else:
            joined += chunk
    return joined


def merge_segments(job_id: UUID, segment_ids: list[int]) -> dict:
    if len(segment_ids) < 2:
        raise JobError("ERR_SEGMENT_MERGE", "Select at least two consecutive segments to merge.")
    unique_ids = list(dict.fromkeys(segment_ids))
    if len(unique_ids) < 2:
        raise JobError("ERR_SEGMENT_MERGE", "Select at least two distinct segments to merge.")

    with write_session(get_engine()) as session:
        job = _lookup_job(session, job_id)
        _require_editable(job)
        targets = list(
            session.exec(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.job_id == job_id,
                    TranscriptSegment.id.in_(unique_ids),
                )
                .order_by(TranscriptSegment.position)
            )
        )
        if len(targets) != len(unique_ids):
            raise JobError("ERR_SEGMENT_NOT_FOUND", "One or more segments were not found.")
        positions = [row.position for row in targets]
        if positions != list(range(positions[0], positions[0] + len(positions))):
            raise JobError("ERR_SEGMENT_MERGE", "Merged segments must be consecutive.")

        first = targets[0]
        last = targets[-1]
        merged_text = _join_segment_texts([row.text for row in targets])
        merged_words = [w for row in targets for w in row.words]
        merged_lines, merged_ov = _compute_lines_and_overflow(
            merged_text, first.start_ms, last.end_ms
        )

        now = now_ms()
        if not first.stable_id:
            first.stable_id = uuid4().hex
        first.source_version += 1
        first.text = merged_text
        first.end_ms = last.end_ms
        first.words = merged_words
        first.lines = merged_lines
        first.timing_overflow = merged_ov
        session.add(first)

        for extra in targets[1:]:
            session.delete(extra)
        session.flush()

        if first.id is not None:
            _invalidate_segment_translations(session, first.id, merged_text, now)
            session.flush()

        # Renumber trailing segments in ascending order.
        delta = len(targets) - 1
        trailing = list(
            session.exec(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.job_id == job_id,
                    TranscriptSegment.position > last.position,
                )
                .order_by(TranscriptSegment.position)
            )
        )
        for row in trailing:
            row.position -= delta
            session.add(row)

        job.segment_count -= delta
        job.updated_at = now
        session.add(job)
        session.flush()

        rev = record_revision(session, job, source="merge")
        sync_meeting_transcript(session, job)
        labels = _speaker_map(session, job.id)
        return {
            "item": _serialize_segment(first, labels),
            "retranslate_segment_ids": [first.id] if first.id is not None else [],
            "segment_count": job.segment_count,
            "current_version": rev.version,
            "can_undo": rev.parent_version is not None,
        }


def rename_speaker(job_id: UUID, speaker_id: int, label: str) -> dict:
    clean = label.strip()
    if not clean:
        raise JobError("ERR_SPEAKER_INVALID", "Speaker label cannot be empty.")

    with write_session(get_engine()) as session:
        job = _lookup_job(session, job_id)
        _require_editable(job)
        speaker = session.get(Speaker, speaker_id)
        if speaker is None or speaker.job_id != job_id:
            raise JobError("ERR_SPEAKER_NOT_FOUND", "Speaker not found.")

        duplicate = session.exec(
            select(Speaker).where(
                Speaker.job_id == job_id,
                Speaker.label == clean,
                Speaker.id != speaker_id,
            )
        ).first()
        if duplicate is not None:
            segs = session.exec(
                select(TranscriptSegment).where(
                    TranscriptSegment.job_id == job_id,
                    TranscriptSegment.speaker_id == speaker_id,
                )
            ).all()
            for seg in segs:
                seg.speaker_id = duplicate.id
                session.add(seg)
            session.delete(speaker)
            final_speaker = duplicate
        else:
            speaker.label = clean
            session.add(speaker)
            final_speaker = speaker
        session.flush()

        rev = record_revision(
            session, job, source="speaker_rename", note=f"Speaker -> {clean}"
        )
        sync_meeting_transcript(session, job)
        speakers = [
            {"id": s.id, "label": s.label}
            for s in session.exec(
                select(Speaker).where(Speaker.job_id == job_id).order_by(Speaker.id)
            )
        ]
        return {
            "speaker": {"id": final_speaker.id, "label": final_speaker.label},
            "speakers": speakers,
            "current_version": rev.version,
            "can_undo": rev.parent_version is not None,
        }


def list_revisions(job_id: UUID) -> list[dict]:
    with Session(get_engine()) as session:
        _lookup_job(session, job_id)
        revs = session.exec(
            select(TranscriptRevision)
            .where(TranscriptRevision.job_id == job_id)
            .order_by(TranscriptRevision.version.desc())
        ).all()
        return [
            {
                "version": rev.version,
                "parent_version": rev.parent_version,
                "source": rev.source,
                "note": rev.note,
                "format_version": int(rev.snapshot.get("format_version") or 1),
                "segment_count": len(rev.snapshot.get("segments") or []),
                "created_at": rev.created_at,
            }
            for rev in revs
        ]


def save_revision(
    job_id: UUID, *, note: str | None = None, source: str = "saved_version"
) -> dict:
    with write_session(get_engine()) as session:
        job = _lookup_job(session, job_id)
        _require_editable(job)
        rev = record_revision(session, job, source=source, note=note)
        return {
            "version": rev.version,
            "parent_version": rev.parent_version,
            "source": rev.source,
            "note": rev.note,
            "format_version": int(rev.snapshot.get("format_version") or 1),
            "segment_count": len(rev.snapshot.get("segments") or []),
            "created_at": rev.created_at,
        }


def restore_revision(job_id: UUID, version: int) -> dict:
    with write_session(get_engine()) as session:
        job = _lookup_job(session, job_id)
        _require_editable(job)
        target = session.exec(
            select(TranscriptRevision).where(
                TranscriptRevision.job_id == job_id,
                TranscriptRevision.version == version,
            )
        ).first()
        if target is None:
            raise JobError("ERR_REVISION_NOT_FOUND", f"Revision v{version} not found.")
        apply_snapshot(session, job, target.snapshot)
        rev = record_revision(
            session,
            job,
            source="restore",
            note=f"Restored v{version}",
        )
        return {
            "version": rev.version,
            "restored_from": version,
            "segment_count": job.segment_count,
            "can_undo": rev.parent_version is not None,
        }


def undo_segments(job_id: UUID) -> dict:
    with write_session(get_engine()) as session:
        job = _lookup_job(session, job_id)
        _require_editable(job)
        latest = latest_revision(session, job_id)
        if latest is None or latest.parent_version is None:
            raise JobConflict("Nothing to undo.")
        target = session.exec(
            select(TranscriptRevision).where(
                TranscriptRevision.job_id == job_id,
                TranscriptRevision.version == latest.parent_version,
            )
        ).first()
        if target is None:
            raise JobConflict("Previous revision is unavailable.")
        apply_snapshot(session, job, target.snapshot)
        rev = record_revision(
            session,
            job,
            source="undo",
            note=f"Undo to v{target.version}",
            parent_version=target.parent_version,
            use_latest_as_parent=False,
        )
        return {
            "version": rev.version,
            "restored_from": target.version,
            "segment_count": job.segment_count,
            "can_undo": rev.parent_version is not None,
        }
