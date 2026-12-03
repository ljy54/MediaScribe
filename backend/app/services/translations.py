from __future__ import annotations

import json
from hashlib import sha256
from uuid import UUID

from sqlalchemy import delete
from sqlmodel import Session, select

from ..config import settings
from ..db.jobs import (
    RUNNING,
    Glossary,
    GlossaryHit,
    GlossaryTerm,
    Job,
    JobEvent,
    JobStatus,
    JobType,
    Lease,
    TerminologyDraft,
    TranscriptSegment,
    Translation,
    TranslationCache,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..db.tenant import LEGACY_TEAM_ID
from ..models import Meeting
from ..observability import trace_id
from ..pipeline.segmenter import wrap_subtitle_lines
from ..pipeline.translator import (
    TRANSLATION_PROMPT_VERSION,
    SegmentTranslationResult,
    build_translation_cache_key,
    compute_glossary_snapshot_digest,
    compute_source_fingerprint,
    summarize_translation_results,
    translate_segment_with_context,
)
from ..providers.llm import LLMProvider, get_llm_provider
from . import jobs as job_service
from . import segments as segment_service
from .glossaries import match_glossary_terms, normalize_term, verify_glossary_hits
from .job_state import JobConflict, JobError
from .queue import queue
from .usage import usage_scope


def effective_translation_status(
    row: Translation | None, source_text: str | None = None
) -> str:
    if row is None:
        return "MISSING"
    if row.status in ("FAILED", "STALE", "UNVERIFIED"):
        return row.status
    if not row.translated_text or not row.translated_text.strip():
        return "MISSING"
    if source_text is not None:
        if row.source_fingerprint is None:
            return "UNVERIFIED"
        if row.source_fingerprint != compute_source_fingerprint(source_text):
            return "STALE"
    return "DONE"


def _compute_translation_qa(
    translated_text: str, seg: TranscriptSegment | None
) -> tuple[bool, list[str]]:
    issues: list[str] = []
    clean = (translated_text or "").strip()
    if clean:
        _, line_overflow = wrap_subtitle_lines(
            clean,
            cjk_line_chars=settings.subtitle_cjk_line_chars,
            latin_line_chars=settings.subtitle_latin_line_chars,
            max_lines=settings.subtitle_max_lines,
        )
        if line_overflow:
            issues.append("LINE_OVERFLOW")
    if seg is not None:
        duration = seg.end_ms - seg.start_ms
        if (
            duration < settings.subtitle_min_duration_ms
            or duration > settings.subtitle_max_duration_ms
        ):
            issues.append("DURATION_OVERFLOW")
    return bool(issues), issues


def serialize_translation(
    row: Translation, *, segment: TranscriptSegment | None = None
) -> dict:
    eff_status = (
        effective_translation_status(row, segment.text)
        if segment is not None
        else row.status
    )
    qa_overflow, qa_issues = _compute_translation_qa(row.translated_text, segment)
    return {
        "id": row.id,
        "job_id": str(row.job_id),
        "segment_id": row.segment_id,
        "target_lang": row.target_lang,
        "translated_text": row.translated_text,
        "lines": row.lines,
        "model": row.model,
        "glossary_id": str(row.glossary_id) if row.glossary_id else None,
        "glossary_version": row.glossary_version,
        "source_fingerprint": row.source_fingerprint,
        "version": row.version,
        "expected_term_count": row.expected_term_count,
        "hit_term_count": row.hit_term_count,
        "violation_count": row.violation_count,
        "status": eff_status,
        "raw_status": row.status,
        "qa_overflow": qa_overflow,
        "qa_issues": qa_issues,
        "error_message": row.error_message,
        "updated_at": row.updated_at,
    }


def _load_task_snapshot_terms(
    session: Session,
    job_id: UUID,
    clean_lang: str,
    *,
    excluded_norms: set[str],
    fallback_glossary_id: UUID | None = None,
) -> tuple[list[GlossaryTerm], int]:
    draft = session.exec(
        select(TerminologyDraft).where(TerminologyDraft.job_id == job_id)
    ).first()
    if draft is None or not draft.frozen_snapshot:
        return [], 0
    snap_ver = int(draft.snapshot_version or 0)
    lang_items = (draft.frozen_snapshot.get("terms_by_lang") or {}).get(clean_lang) or []
    placeholder_gid = fallback_glossary_id or UUID(int=0)
    task_models: list[GlossaryTerm] = []
    for item in lang_items:
        if item.get("origin") != "task":
            continue
        norm_src = str(item.get("normalized_source") or "")
        if not norm_src or norm_src in excluded_norms:
            continue
        task_models.append(
            GlossaryTerm(
                id=None,
                glossary_id=placeholder_gid,
                source_term=str(item["source_term"]),
                normalized_source=norm_src,
                target_term=str(item["target_term"]),
                priority=min(99, max(1, int(item.get("priority") or 90))),
                case_sensitive=bool(item.get("case_sensitive", False)),
                notes=item.get("notes"),
            )
        )
    return task_models, snap_ver


def _resolve_job_glossary(
    session: Session,
    job: Job,
    clean_lang: str,
    explicit_glossary_id: UUID | None,
    *,
    use_frozen: bool = True,
) -> tuple[UUID | None, Glossary | None, list[GlossaryTerm]]:
    from .terminology import snapshot_terms_to_models

    draft = session.exec(
        select(TerminologyDraft).where(TerminologyDraft.job_id == job.id)
    ).first()
    frozen = (draft.frozen_snapshot or {}) if draft and draft.snapshot_version and use_frozen else {}
    frozen_id = frozen.get("glossary_id")
    if frozen.get("confirm_digest") and clean_lang in (frozen.get("terms_by_lang") or {}) and (
        explicit_glossary_id is None or str(explicit_glossary_id) == frozen_id
    ):
        glossary = session.get(Glossary, UUID(frozen_id)) if frozen_id else None
        if glossary and (glossary.team_id != job.team_id or glossary.target_lang.lower() != clean_lang):
            glossary = None
        terms = snapshot_terms_to_models(frozen, clean_lang)
        frozen_term_ids = [term.id for term in terms if term.id is not None]
        retained_ids = set()
        if glossary and frozen_term_ids:
            retained_ids = set(session.exec(select(GlossaryTerm.id).where(
                GlossaryTerm.glossary_id == glossary.id, GlossaryTerm.id.in_(frozen_term_ids)
            )))
        for term in terms:
            if term.id not in retained_ids:
                term.id = None
        return (
            glossary.id if glossary else None,
            glossary.model_copy(update={"version": frozen.get("glossary_version", 0)}) if glossary else None,
            terms,
        )

    cand_id = explicit_glossary_id if explicit_glossary_id is not None else job.glossary_id
    resolved_id: UUID | None = None
    glossary: Glossary | None = None
    terms: list[GlossaryTerm] = []

    if cand_id is not None:
        cand_glossary = session.get(Glossary, cand_id)
        if cand_glossary is None or cand_glossary.team_id != job.team_id:
            if explicit_glossary_id is not None:
                raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        elif cand_glossary.target_lang.strip().lower() != clean_lang:
            if explicit_glossary_id is not None:
                raise JobError(
                    "ERR_GLOSSARY_LANG_MISMATCH",
                    f"Glossary target_lang '{cand_glossary.target_lang}' does not match '{clean_lang}'.",
                )
        else:
            resolved_id = cand_id
            glossary = cand_glossary
            terms = list(
                session.exec(
                    select(GlossaryTerm)
                    .where(GlossaryTerm.glossary_id == cand_id)
                    .order_by(GlossaryTerm.priority.desc(), GlossaryTerm.id)
                )
            )

    team_norms = {t.normalized_source for t in terms}
    task_terms, _ = _load_task_snapshot_terms(
        session,
        job.id,
        clean_lang,
        excluded_norms=team_norms,
        fallback_glossary_id=resolved_id,
    )
    return resolved_id, glossary, [*terms, *task_terms]


def _resolve_summary_context(
    session: Session, job: Job, segments: list[TranscriptSegment]
) -> str:
    draft = session.exec(
        select(TerminologyDraft).where(TerminologyDraft.job_id == job.id)
    ).first()
    if draft is not None:
        topic = (draft.frozen_snapshot or {}).get("topic_summary") if draft.snapshot_version else draft.topic_summary
        if topic and topic.strip():
            return topic.strip()
    summary_context = job.summary_markdown
    if not summary_context and job.meeting_id:
        meeting = session.get(Meeting, job.meeting_id)
        if meeting:
            summary_context = meeting.summary_markdown
    if not summary_context:
        summary_context = " ".join(s.text for s in segments[:8])
    return summary_context


def _operation_context_digest(session: Session, job: Job, segments: list[TranscriptSegment],
                              lang: str, glossary_id: UUID | None) -> str:
    gid, glossary, terms = _resolve_job_glossary(session, job, lang, glossary_id)
    payload = [
        _resolve_summary_context(session, job, segments),
        [row.text for row in segments],
        compute_glossary_snapshot_digest(str(gid) if gid else None, glossary.version if glossary else 0, terms),
    ]
    return sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def _persist_segment_translation(
    session: Session,
    *,
    job_id: UUID,
    res: SegmentTranslationResult,
    clean_lang: str,
    resolved_glossary_id: UUID | None,
    g_ver: int,
    existing: Translation | None,
    written_cache_keys: set[str],
    now: int,
) -> Translation:
    if existing is not None:
        existing.translated_text = res.translated_text
        existing.lines = res.lines
        existing.model = res.model
        existing.glossary_id = resolved_glossary_id
        existing.glossary_version = g_ver
        existing.cache_key = res.cache_key
        existing.source_fingerprint = res.source_fingerprint
        existing.version += 1
        existing.expected_term_count = len(res.matched_terms)
        existing.hit_term_count = res.hit_count
        existing.violation_count = res.violation_count
        existing.status = res.status
        existing.error_message = res.error_message
        existing.updated_at = now
        session.add(existing)
        tr_row = existing
    else:
        tr_row = Translation(
            job_id=job_id,
            segment_id=res.segment_id,
            target_lang=clean_lang,
            translated_text=res.translated_text,
            lines=res.lines,
            model=res.model,
            glossary_id=resolved_glossary_id,
            glossary_version=g_ver,
            cache_key=res.cache_key,
            source_fingerprint=res.source_fingerprint,
            version=1,
            expected_term_count=len(res.matched_terms),
            hit_term_count=res.hit_count,
            violation_count=res.violation_count,
            status=res.status,
            error_message=res.error_message,
            created_at=now,
            updated_at=now,
        )
        session.add(tr_row)
    session.flush()

    session.exec(
        delete(GlossaryHit).where(
            GlossaryHit.segment_id == res.segment_id,
            GlossaryHit.target_lang == clean_lang,
        )
    )
    if resolved_glossary_id is not None and res.hit_details:
        for detail in res.hit_details:
            if detail.get("term_id") is None:
                continue
            session.add(
                GlossaryHit(
                    job_id=job_id,
                    segment_id=res.segment_id,
                    translation_id=tr_row.id,
                    glossary_id=resolved_glossary_id,
                    term_id=detail["term_id"],
                    target_lang=clean_lang,
                    source_term=detail["source_term"],
                    expected_target=detail["expected_target"],
                    matched=bool(detail["matched"]),
                    created_at=now,
                )
            )

    if (
        res.status == "DONE"
        and not res.cache_hit
        and res.cache_key not in written_cache_keys
    ):
        cached = session.get(TranslationCache, res.cache_key)
        if cached is None:
            session.add(
                TranslationCache(
                    cache_key=res.cache_key,
                    translated_text=res.translated_text,
                    lines=res.lines,
                    model=res.model,
                    created_at=now,
                )
            )
        written_cache_keys.add(res.cache_key)

    return tr_row


def translate_job(
    job_id: UUID,
    *,
    target_lang: str,
    glossary_id: UUID | None = None,
    force: bool = False,
    segment_ids: list[int] | None = None,
    llm_provider: LLMProvider | None = None,
    model_name: str | None = None,
    allow_running: bool = False,
    lease: Lease | None = None,
) -> dict:
    clean_lang = target_lang.strip().lower()
    if not clean_lang:
        raise JobError("ERR_TRANSLATE_LANG", "target_lang is required.")

    with Session(get_engine()) as session:
        if lease is not None:
            job = job_service.leased_job(session, lease)
        else:
            job = session.get(Job, job_id)
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        if not allow_running and (
            job.status in (JobStatus.QUEUED, JobStatus.REVIEWING) or job.status in RUNNING
        ):
            raise JobConflict("Wait for the job to finish before translating.")
        all_segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        if not all_segments:
            raise JobError("ERR_TRANSLATE_EMPTY", "No transcript segments available to translate.")

        seg_index_by_id = {
            seg.id: idx for idx, seg in enumerate(all_segments) if seg.id is not None
        }
        if segment_ids is not None:
            unique_ids = list(dict.fromkeys(segment_ids))
            if any(sid not in seg_index_by_id for sid in unique_ids):
                raise JobError("ERR_SEGMENT_NOT_FOUND", "One or more segments were not found.")
            target_indices = sorted(seg_index_by_id[sid] for sid in unique_ids)
        else:
            target_indices = list(range(len(all_segments)))

        resolved_glossary_id, glossary, glossary_terms = _resolve_job_glossary(
            session, job, clean_lang, glossary_id, use_frozen=allow_running or glossary_id is None
        )
        summary_context = _resolve_summary_context(session, job, all_segments)

        active_model = model_name or settings.llm_model
        g_id_str = str(resolved_glossary_id) if resolved_glossary_id else None
        g_ver = glossary.version if glossary else 0
        namespace = str(job.team_id)
        glossary_digest = compute_glossary_snapshot_digest(
            g_id_str, g_ver, glossary_terms
        )

        # Snapshot source state before LLM calls so concurrent edits are detected on commit.
        expected_snapshots: dict[int, tuple[str, int]] = {
            all_segments[idx].id: (
                compute_source_fingerprint(all_segments[idx].text),
                all_segments[idx].source_version,
            )
            for idx in target_indices
            if all_segments[idx].id is not None
        }

        key_by_idx: dict[int, str] = {}
        for idx in target_indices:
            seg = all_segments[idx]
            prev_text = all_segments[idx - 1].text if idx > 0 else None
            next_text = all_segments[idx + 1].text if idx + 1 < len(all_segments) else None
            key_by_idx[idx] = build_translation_cache_key(
                seg.text,
                clean_lang,
                active_model,
                g_id_str,
                g_ver,
                cache_namespace=namespace,
                glossary_digest=glossary_digest,
                prev_text=prev_text,
                next_text=next_text,
                summary_context=summary_context,
                prompt_version=TRANSLATION_PROMPT_VERSION,
            )

        cache_entries: dict[str, tuple[str, list[str]]] = {}
        if not force and key_by_idx:
            rows = session.exec(
                select(TranslationCache).where(
                    TranslationCache.cache_key.in_(list(set(key_by_idx.values())))
                )
            ).all()
            cache_entries = {
                r.cache_key: (r.translated_text, r.lines) for r in rows
            }

    provider = llm_provider or get_llm_provider()
    results: list[SegmentTranslationResult] = []
    with usage_scope(job.team_id, "TRANSLATING", job_id=job.id, meeting_id=job.meeting_id):
        for idx in target_indices:
            if lease is not None:
                with Session(get_engine()) as check_session:
                    job_service.leased_job(check_session, lease)
            seg = all_segments[idx]
            prev_text = all_segments[idx - 1].text if idx > 0 else None
            next_text = all_segments[idx + 1].text if idx + 1 < len(all_segments) else None
            key = key_by_idx[idx]
            res = translate_segment_with_context(
                segment_id=seg.id,
                source_text=seg.text,
                prev_text=prev_text,
                next_text=next_text,
                summary_context=summary_context,
                target_lang=clean_lang,
                glossary_terms=glossary_terms,
                glossary_id=g_id_str,
                glossary_version=g_ver,
                llm_provider=provider,
                model_name=active_model,
                cached_entry=cache_entries.get(key),
                cache_namespace=namespace,
                glossary_digest=glossary_digest,
                prompt_version=TRANSLATION_PROMPT_VERSION,
            )
            results.append(res)

    now = now_ms()
    serialized_items: list[dict] = []
    written_cache_keys: set[str] = set()
    with write_session(get_engine()) as session:
        if lease is not None:
            job = job_service.leased_job(session, lease)
        else:
            job = session.get(Job, job_id)
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        if clean_lang not in (job.target_langs or []):
            job.target_langs = [*(job.target_langs or []), clean_lang]
            job.updated_at = now
            session.add(job)

        for res in results:
            current_seg = session.get(TranscriptSegment, res.segment_id)
            expected = expected_snapshots.get(res.segment_id)
            if (
                current_seg is None
                or current_seg.job_id != job_id
                or expected is None
                or compute_source_fingerprint(current_seg.text) != expected[0]
                or current_seg.source_version != expected[1]
            ):
                continue
            existing = session.exec(
                select(Translation).where(
                    Translation.segment_id == res.segment_id,
                    Translation.target_lang == clean_lang,
                )
            ).first()
            tr_row = _persist_segment_translation(
                session,
                job_id=job_id,
                res=res,
                clean_lang=clean_lang,
                resolved_glossary_id=resolved_glossary_id,
                g_ver=g_ver,
                existing=existing,
                written_cache_keys=written_cache_keys,
                now=now,
            )
            serialized_items.append(serialize_translation(tr_row, segment=current_seg))

    summary = summarize_translation_results(results)
    return {
        "job_id": str(job_id),
        "target_lang": clean_lang,
        "glossary_id": g_id_str,
        "glossary_version": g_ver,
        **summary,
        "items": serialized_items,
    }


def submit_translation_operation(
    job_id: UUID,
    *,
    target_lang: str,
    segment_ids: list[int] | None = None,
    glossary_id: UUID | None = None,
    expected_version: int | None = None,
    expected_segment_versions: list[dict] | None = None,
    force: bool = False,
    only_outdated: bool = False,
    team_id: UUID = LEGACY_TEAM_ID,
) -> tuple[dict, bool]:
    with write_session(get_engine()) as session:
        result, queued_id = stage_translation_operation(
            session, job_id, target_lang=target_lang, segment_ids=segment_ids,
            glossary_id=glossary_id, expected_version=expected_version,
            expected_segment_versions=expected_segment_versions, force=force,
            only_outdated=only_outdated, team_id=team_id,
        )
    if queued_id is not None:
        queue.publish(queued_id)
    return result, queued_id is not None


def stage_translation_operation(
    session: Session,
    job_id: UUID,
    *,
    target_lang: str,
    segment_ids: list[int] | None = None,
    glossary_id: UUID | None = None,
    expected_version: int | None = None,
    expected_segment_versions: list[dict] | None = None,
    force: bool = False,
    only_outdated: bool = False,
    team_id: UUID = LEGACY_TEAM_ID,
) -> tuple[dict, UUID | None]:
    clean_lang = target_lang.strip().lower()
    if not clean_lang:
        raise JobError("ERR_TRANSLATE_LANG", "target_lang is required.")

    source_job = session.exec(
        select(Job).where(Job.id == job_id, Job.team_id == team_id)
    ).first()
    if source_job is None:
        raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
    if source_job.parent_job_id is not None:
        raise JobConflict("Translation operations must target a source media job.")
    if source_job.status in (JobStatus.QUEUED, JobStatus.REVIEWING) or source_job.status in RUNNING:
        raise JobConflict("Wait for the job to finish before translating.")

    all_segments = list(
        session.exec(
            select(TranscriptSegment)
            .where(TranscriptSegment.job_id == job_id)
            .order_by(TranscriptSegment.position)
        )
    )
    if not all_segments:
        raise JobError(
            "ERR_TRANSLATE_EMPTY", "No transcript segments available to translate."
        )
    segment_service._ensure_stable_ids(session, all_segments)

    latest_rev = segment_service.latest_revision(session, job_id)
    current_rev = latest_rev.version if latest_rev else 0
    if expected_version is not None and expected_version != current_rev:
        raise JobError(
            "ERR_VERSION_CONFLICT",
            f"Transcript version changed (expected v{expected_version}, current v{current_rev}). Refresh and try again.",
        )

    existing_trs = list(
        session.exec(
            select(Translation).where(
                Translation.job_id == job_id,
                Translation.target_lang == clean_lang,
            )
        )
    )
    tr_by_seg = {tr.segment_id: tr for tr in existing_trs}
    seg_by_id = {seg.id: seg for seg in all_segments if seg.id is not None}

    if expected_segment_versions:
        for item in expected_segment_versions:
            sid = int(item["segment_id"])
            seg = seg_by_id.get(sid)
            if seg is None:
                raise JobError(
                    "ERR_VERSION_CONFLICT",
                    f"Segment {sid} no longer exists. Refresh and try again.",
                )
            exp_sv = item.get("source_version")
            if exp_sv is not None and seg.source_version != int(exp_sv):
                raise JobError(
                    "ERR_VERSION_CONFLICT",
                    f"Segment #{seg.position + 1} source version changed. Refresh and try again.",
                )
            exp_tv = item.get("translation_version")
            cur_tv = tr_by_seg[sid].version if sid in tr_by_seg else 0
            if exp_tv is not None and cur_tv != int(exp_tv):
                raise JobError(
                    "ERR_VERSION_CONFLICT",
                    f"Segment #{seg.position + 1} translation version changed. Refresh and try again.",
                )

    if segment_ids:
        unique_ids = list(dict.fromkeys(segment_ids))
        if any(sid not in seg_by_id for sid in unique_ids):
            raise JobError(
                "ERR_SEGMENT_NOT_FOUND", "One or more segments were not found."
            )
        selected_segments = sorted(
            (seg_by_id[sid] for sid in unique_ids),
            key=lambda s: s.position,
        )
    elif only_outdated:
        selected_segments = [
            seg
            for seg in all_segments
            if seg.id is not None
            and effective_translation_status(tr_by_seg.get(seg.id), seg.text) != "DONE"
        ]
        if not selected_segments:
            if force:
                selected_segments = list(all_segments)
            else:
                raise JobError(
                    "ERR_TRANSLATE_UP_TO_DATE",
                    f"All segments already have valid '{clean_lang}' translations.",
                )
    else:
        selected_segments = list(all_segments)

    resolved_glossary_id, glossary, _ = _resolve_job_glossary(
        session, source_job, clean_lang, glossary_id
    )
    g_ver = glossary.version if glossary else 0
    term_draft = session.exec(
        select(TerminologyDraft).where(TerminologyDraft.job_id == source_job.id)
    ).first()
    term_snap_ver = int(term_draft.snapshot_version) if term_draft else 0

    input_snapshot = {
        "source_job_id": str(source_job.id),
        "target_lang": clean_lang,
        "glossary_id": str(resolved_glossary_id) if resolved_glossary_id else None,
        "explicit_glossary_id": str(glossary_id) if glossary_id else None,
        "context_digest": _operation_context_digest(session, source_job, all_segments, clean_lang, glossary_id),
        "glossary_version": g_ver,
        "terminology_snapshot_version": term_snap_ver,
        "force": bool(force),
        "only_outdated": bool(only_outdated),
        "revision_version": current_rev,
        "segments": [
            {
                "segment_id": seg.id,
                "stable_id": seg.stable_id,
                "position": seg.position,
                "source_version": seg.source_version,
                "source_fingerprint": compute_source_fingerprint(seg.text),
                "translation_version": tr_by_seg[seg.id].version
                if seg.id in tr_by_seg
                else 0,
            }
            for seg in selected_segments
            if seg.id is not None
        ],
    }

    key_payload = {
        "job_id": str(source_job.id),
        "target_lang": clean_lang,
        "revision_version": current_rev,
        "segments": [
            (
                s["segment_id"],
                s["source_version"],
                s["source_fingerprint"],
                s["translation_version"],
            )
            for s in input_snapshot["segments"]
        ],
        "glossary_id": input_snapshot["glossary_id"],
        "glossary_version": g_ver,
        "context_digest": input_snapshot["context_digest"],
        "force": bool(force),
    }
    if term_snap_ver > 0:
        key_payload["terminology_snapshot_version"] = term_snap_ver
    key = sha256(
        json.dumps(key_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()

    existing_job = session.exec(
        select(Job).where(Job.idempotency_key == key)
    ).first()
    if existing_job is not None:
        if existing_job.status in (JobStatus.QUEUED, *RUNNING):
            return job_service.job_snapshot(existing_job), None
        if (
            existing_job.status in (JobStatus.FAILED, JobStatus.CANCELED)
            and existing_job.error_code != "ERR_TRANSLATION_CONFLICT"
        ):
            existing_job.status = JobStatus.QUEUED
            existing_job.stage = JobStatus.TRANSLATING
            existing_job.progress = 0
            existing_job.attempts = 0
            existing_job.error_code = None
            existing_job.error_message = None
            existing_job.input_snapshot = input_snapshot
            existing_job.updated_at = now_ms()
            existing_job.revision += 1
            session.add(existing_job)
            session.add(
                JobEvent(
                    job_id=existing_job.id,
                    revision=existing_job.revision,
                    payload=job_service.job_snapshot(existing_job),
                )
            )
            result = job_service.job_snapshot(existing_job)
            requeued_id = existing_job.id
            should_publish = True
        elif existing_job.status == JobStatus.DONE and not force:
            return job_service.job_snapshot(existing_job), None
        else:
            key = sha256(f"{key}:{now_ms()}".encode()).hexdigest()
            existing_job = None
            should_publish = True
            requeued_id = None
    else:
        should_publish = True
        requeued_id = None

    if existing_job is None:
        derived = Job(
            team_id=source_job.team_id,
            parent_job_id=source_job.id,
            input_snapshot=input_snapshot,
            asset_id=source_job.asset_id,
            meeting_id=None,
            type=JobType.TRANSLATE,
            language=source_job.language,
            target_langs=[clean_lang],
            glossary_id=resolved_glossary_id,
            idempotency_key=key,
            trace_id=trace_id(),
            status=JobStatus.QUEUED,
            stage=JobStatus.TRANSLATING,
            progress=0,
            segment_count=len(input_snapshot["segments"]),
            title=f"Translate ({clean_lang}) · {len(input_snapshot['segments'])} segments",
        )
        session.add(derived)
        session.flush()
        derived.revision = 1
        session.add(derived)
        result = job_service.job_snapshot(derived)
        session.add(
            JobEvent(
                job_id=derived.id,
                revision=derived.revision,
                payload=result,
            )
        )
        requeued_id = derived.id

    return result, requeued_id if should_publish else None


def execute_translation_operation(
    lease: Lease,
    initial: Job,
    *,
    llm_provider: LLMProvider | None = None,
    model_name: str | None = None,
) -> None:
    spec = initial.input_snapshot or {}
    raw_source_id = spec.get("source_job_id") or (
        str(initial.parent_job_id) if initial.parent_job_id else None
    )
    if not raw_source_id:
        raise JobError(
            "ERR_TRANSLATE_SPEC", "Derived translation job is missing source_job_id."
        )
    source_job_id = UUID(str(raw_source_id))
    clean_lang = str(
        spec.get("target_lang")
        or (initial.target_langs[0] if initial.target_langs else "")
    ).strip().lower()
    if not clean_lang:
        raise JobError("ERR_TRANSLATE_LANG", "target_lang is required.")
    force = bool(spec.get("force", False))
    snap_segments: list[dict] = list(spec.get("segments") or [])
    raw_gid = spec.get("explicit_glossary_id", spec.get("glossary_id"))
    explicit_gid = UUID(str(raw_gid)) if raw_gid else None

    def check_context(session: Session, source: Job, segments: list[TranscriptSegment]) -> None:
        expected = spec.get("context_digest")
        if expected:
            changed = _operation_context_digest(session, source, segments, clean_lang, explicit_gid) != expected
        else:
            # Operations queued before the context digest was added still carry glossary and draft versions.
            _, glossary, _ = _resolve_job_glossary(session, source, clean_lang, explicit_gid)
            draft = session.exec(select(TerminologyDraft).where(TerminologyDraft.job_id == source.id)).first()
            changed = (
                (glossary.version if glossary else 0) != spec.get("glossary_version", 0)
                or (draft.snapshot_version if draft else 0) != spec.get("terminology_snapshot_version", 0)
            )
        if changed:
            raise JobError("ERR_TRANSLATION_CONFLICT", "The translation context changed. Submit a new operation.")

    with Session(get_engine()) as session:
        job_service.leased_job(session, lease)
        source_job = session.get(Job, source_job_id)
        if source_job is None or source_job.team_id != initial.team_id:
            raise JobError("ERR_JOB_NOT_FOUND", "Source job not found in workspace.")

        all_segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == source_job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        if not all_segments:
            raise JobError(
                "ERR_TRANSLATE_EMPTY", "Source job has no transcript segments."
            )

        check_context(session, source_job, all_segments)
        resolved_glossary_id, glossary, glossary_terms = _resolve_job_glossary(
            session, source_job, clean_lang, explicit_gid
        )
        summary_context = _resolve_summary_context(session, source_job, all_segments)
        current_trs = {
            tr.segment_id: tr
            for tr in session.exec(
                select(Translation).where(
                    Translation.job_id == source_job_id,
                    Translation.target_lang == clean_lang,
                )
            )
        }

        active_model = model_name or settings.llm_model
        g_id_str = str(resolved_glossary_id) if resolved_glossary_id else None
        g_ver = glossary.version if glossary else 0
        namespace = str(source_job.team_id)
        glossary_digest = compute_glossary_snapshot_digest(
            g_id_str, g_ver, glossary_terms
        )

        seg_idx_by_id = {
            seg.id: idx for idx, seg in enumerate(all_segments) if seg.id is not None
        }
        pre_conflict_ids: list[int] = []
        runnable_specs: list[tuple[int, dict]] = []
        key_by_seg_id: dict[int, str] = {}

        for snap in snap_segments:
            sid = int(snap["segment_id"])
            idx = seg_idx_by_id.get(sid)
            if idx is None:
                pre_conflict_ids.append(sid)
                continue
            seg = all_segments[idx]
            cur_tr_ver = current_trs[sid].version if sid in current_trs else 0
            if (
                seg.stable_id != snap.get("stable_id")
                or seg.source_version != int(snap["source_version"])
                or compute_source_fingerprint(seg.text) != snap["source_fingerprint"]
                or cur_tr_ver != int(snap["translation_version"])
            ):
                pre_conflict_ids.append(sid)
                continue
            prev_text = all_segments[idx - 1].text if idx > 0 else None
            next_text = all_segments[idx + 1].text if idx + 1 < len(all_segments) else None
            key_by_seg_id[sid] = build_translation_cache_key(
                seg.text,
                clean_lang,
                active_model,
                g_id_str,
                g_ver,
                cache_namespace=namespace,
                glossary_digest=glossary_digest,
                prev_text=prev_text,
                next_text=next_text,
                summary_context=summary_context,
                prompt_version=TRANSLATION_PROMPT_VERSION,
            )
            runnable_specs.append((idx, snap))

        cache_entries: dict[str, tuple[str, list[str]]] = {}
        if not force and key_by_seg_id:
            rows = session.exec(
                select(TranslationCache).where(
                    TranslationCache.cache_key.in_(list(set(key_by_seg_id.values())))
                )
            ).all()
            cache_entries = {
                r.cache_key: (r.translated_text, r.lines) for r in rows
            }

    provider = llm_provider or get_llm_provider()
    results_with_snap: list[tuple[SegmentTranslationResult, dict]] = []
    total_target = max(1, len(snap_segments))
    with usage_scope(
        source_job.team_id,
        "TRANSLATING",
        job_id=initial.id,
        meeting_id=source_job.meeting_id,
    ):
        for step_num, (idx, snap) in enumerate(runnable_specs, start=1):
            with Session(get_engine()) as check_session:
                job_service.leased_job(check_session, lease)
            seg = all_segments[idx]
            prev_text = all_segments[idx - 1].text if idx > 0 else None
            next_text = all_segments[idx + 1].text if idx + 1 < len(all_segments) else None
            key = key_by_seg_id[seg.id]
            res = translate_segment_with_context(
                segment_id=seg.id,
                source_text=seg.text,
                prev_text=prev_text,
                next_text=next_text,
                summary_context=summary_context,
                target_lang=clean_lang,
                glossary_terms=glossary_terms,
                glossary_id=g_id_str,
                glossary_version=g_ver,
                llm_provider=provider,
                model_name=active_model,
                cached_entry=cache_entries.get(key),
                cache_namespace=namespace,
                glossary_digest=glossary_digest,
                prompt_version=TRANSLATION_PROMPT_VERSION,
            )
            results_with_snap.append((res, snap))
            with write_session(get_engine()) as prog_session:
                d_job = job_service.leased_job(prog_session, lease)
                d_job.progress = min(95, 5 + step_num * 90 // total_target)
                job_service._emit(prog_session, d_job)

    now = now_ms()
    conflict_ids = list(pre_conflict_ids)
    applied_results: list[SegmentTranslationResult] = []
    written_cache_keys: set[str] = set()

    with write_session(get_engine()) as session:
        d_job = job_service.leased_job(session, lease)
        src_job = session.get(Job, source_job_id)
        if src_job is None or src_job.team_id != d_job.team_id:
            raise JobError("ERR_JOB_NOT_FOUND", "Source job is no longer available.")
        fresh_segments = list(session.exec(
            select(TranscriptSegment).where(TranscriptSegment.job_id == source_job_id)
            .order_by(TranscriptSegment.position)
        ))
        check_context(session, src_job, fresh_segments)

        for res, snap in results_with_snap:
            sid = int(snap["segment_id"])
            cur_seg = session.get(TranscriptSegment, sid)
            existing_tr = session.exec(
                select(Translation).where(
                    Translation.segment_id == sid,
                    Translation.target_lang == clean_lang,
                )
            ).first()
            cur_tr_ver = existing_tr.version if existing_tr is not None else 0
            if (
                cur_seg is None
                or cur_seg.job_id != source_job_id
                or cur_seg.stable_id != snap.get("stable_id")
                or cur_seg.source_version != int(snap["source_version"])
                or compute_source_fingerprint(cur_seg.text) != snap["source_fingerprint"]
                or cur_tr_ver != int(snap["translation_version"])
            ):
                conflict_ids.append(sid)
                continue

            _persist_segment_translation(
                session,
                job_id=source_job_id,
                res=res,
                clean_lang=clean_lang,
                resolved_glossary_id=resolved_glossary_id,
                g_ver=g_ver,
                existing=existing_tr,
                written_cache_keys=written_cache_keys,
                now=now,
            )
            applied_results.append(res)

        if applied_results and clean_lang not in (src_job.target_langs or []):
            src_job.target_langs = [*(src_job.target_langs or []), clean_lang]
            src_job.updated_at = now
            session.add(src_job)
        elif applied_results:
            src_job.updated_at = now
            session.add(src_job)

        if conflict_ids and not applied_results:
            raise JobError(
                "ERR_TRANSLATION_CONFLICT",
                "Source text or translation changed concurrently; stale results were discarded. Please refresh.",
                retryable=False,
            )

        summary = summarize_translation_results(applied_results)
        metrics = {
            "source_job_id": str(source_job_id),
            "target_lang": clean_lang,
            "requested_segments": len(snap_segments),
            "applied_segments": len(applied_results),
            "conflict_segments": len(conflict_ids),
            "conflict_segment_ids": conflict_ids,
            **summary,
        }
        if conflict_ids:
            d_job.error_code = "ERR_TRANSLATION_CONFLICT"
            d_job.error_message = (
                f"{len(conflict_ids)} segment(s) changed during translation; "
                "stale results were discarded. Please refresh."
            )
        job_service.finish_stage(session, d_job, JobStatus.DONE, metrics=metrics)


def list_job_translations(job_id: UUID, target_lang: str | None = None) -> dict:
    with Session(get_engine()) as session:
        job = session.get(Job, job_id)
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        seg_by_id = {seg.id: seg for seg in segments if seg.id is not None}

        query = select(Translation).where(Translation.job_id == job_id)
        if target_lang:
            query = query.where(Translation.target_lang == target_lang.strip().lower())
        rows = list(
            session.exec(query.order_by(Translation.segment_id, Translation.target_lang))
        )

        all_langs_rows = (
            rows
            if not target_lang
            else list(
                session.exec(select(Translation.target_lang).where(Translation.job_id == job_id))
            )
        )
        discovered_langs = (
            {r.target_lang for r in rows}
            if not target_lang
            else set(all_langs_rows)
        )
        langs = sorted(discovered_langs | set(job.target_langs or []))

        serialized = [
            serialize_translation(r, segment=seg_by_id.get(r.segment_id))
            for r in rows
        ]
        total = len(serialized)
        failed = sum(1 for item in serialized if item["status"] == "FAILED")
        stale = sum(1 for item in serialized if item["status"] == "STALE")
        unverified = sum(1 for item in serialized if item["status"] == "UNVERIFIED")
        expected = sum(r.expected_term_count for r in rows)
        hit = sum(r.hit_term_count for r in rows)
        violations = sum(r.violation_count for r in rows)

        # Build per-language completeness / readiness status across all segments.
        check_langs = [target_lang.strip().lower()] if target_lang else langs
        by_lang_seg: dict[tuple[str, int], Translation] = {
            (r.target_lang, r.segment_id): r for r in rows
        }
        language_status: dict[str, dict] = {}
        for lang in check_langs:
            missing_ids: list[int] = []
            stale_ids: list[int] = []
            unverified_ids: list[int] = []
            failed_ids: list[int] = []
            valid_count = 0
            for seg in segments:
                if seg.id is None:
                    continue
                st = effective_translation_status(
                    by_lang_seg.get((lang, seg.id)), seg.text
                )
                if st == "DONE":
                    valid_count += 1
                elif st == "STALE":
                    stale_ids.append(seg.id)
                elif st == "UNVERIFIED":
                    unverified_ids.append(seg.id)
                elif st == "FAILED":
                    failed_ids.append(seg.id)
                else:
                    missing_ids.append(seg.id)
            outdated_set = set(missing_ids) | set(stale_ids) | set(unverified_ids) | set(failed_ids)
            language_status[lang] = {
                "target_lang": lang,
                "segment_total": len(segments),
                "valid": valid_count,
                "missing": len(missing_ids),
                "stale": len(stale_ids),
                "unverified": len(unverified_ids),
                "failed": len(failed_ids),
                "missing_segment_ids": missing_ids,
                "stale_segment_ids": stale_ids,
                "unverified_segment_ids": unverified_ids,
                "failed_segment_ids": failed_ids,
                "outdated_segment_ids": [
                    seg.id for seg in segments if seg.id in outdated_set
                ],
                "export_ready": len(segments) > 0 and valid_count == len(segments),
            }

        return {
            "job_id": str(job_id),
            "target_langs": langs,
            "summary": {
                "total": total,
                "failed": failed,
                "stale": stale,
                "unverified": unverified,
                "failure_rate": round(failed / total, 4) if total else 0.0,
                "expected_terms": expected,
                "hit_terms": hit,
                "violations": violations,
                "consistency_rate": round(hit / expected, 4) if expected else 1.0,
            },
            "language_status": language_status,
            "items": serialized,
        }


def update_translation_text(
    translation_id: int,
    *,
    translated_text: str,
    expected_version: int | None = None,
    team_id: UUID = LEGACY_TEAM_ID,
) -> dict:
    clean = translated_text.strip()
    if not clean:
        raise JobError("ERR_TRANSLATE_INVALID", "Translated text cannot be empty.")

    with write_session(get_engine()) as session:
        row = session.exec(
            select(Translation)
            .join(Job, Job.id == Translation.job_id)
            .where(Translation.id == translation_id, Job.team_id == team_id)
        ).first()
        if row is None:
            raise JobError("ERR_TRANSLATION_NOT_FOUND", "Translation not found.")
        if expected_version is not None and row.version != expected_version:
            raise JobError(
                "ERR_VERSION_CONFLICT",
                "Translation was modified concurrently. Please refresh.",
            )

        job = session.get(Job, row.job_id)
        seg = session.get(TranscriptSegment, row.segment_id)
        if job is None or seg is None:
            raise JobError("ERR_TRANSLATION_NOT_FOUND", "Translation segment not found.")

        lines, _ = wrap_subtitle_lines(
            clean,
            cjk_line_chars=settings.subtitle_cjk_line_chars,
            latin_line_chars=settings.subtitle_latin_line_chars,
            max_lines=settings.subtitle_max_lines,
        )
        now = now_ms()
        current_fp = compute_source_fingerprint(seg.text)

        # Recompute glossary hits against the corresponding glossary version.
        resolved_gid = row.glossary_id or job.glossary_id
        glossary = session.get(Glossary, resolved_gid) if resolved_gid else None
        if glossary is not None and (
            glossary.team_id != job.team_id
            or glossary.target_lang.strip().lower() != row.target_lang.strip().lower()
        ):
            glossary = None
            if row.glossary_id is None:
                resolved_gid = None

        use_frozen_version = (
            row.glossary_id is not None
            and row.glossary_version > 0
            and row.source_fingerprint == current_fp
            and (glossary is None or glossary.version != row.glossary_version)
        )

        clean_row_lang = row.target_lang.strip().lower()
        if use_frozen_version:
            existing_hits = list(
                session.exec(
                    select(GlossaryHit)
                    .where(
                        GlossaryHit.segment_id == row.segment_id,
                        GlossaryHit.target_lang == row.target_lang,
                    )
                    .order_by(GlossaryHit.id)
                )
            )
            term_case_map: dict[int, bool] = {}
            term_ids = [h.term_id for h in existing_hits if h.term_id is not None]
            if term_ids:
                for gt in session.exec(
                    select(GlossaryTerm).where(GlossaryTerm.id.in_(term_ids))
                ):
                    if gt.id is not None:
                        term_case_map[gt.id] = gt.case_sensitive

            synthetic_terms = [
                GlossaryTerm(
                    id=h.term_id,
                    glossary_id=h.glossary_id,
                    source_term=h.source_term,
                    normalized_source=normalize_term(h.source_term),
                    target_term=h.expected_target,
                    case_sensitive=term_case_map.get(h.term_id, False)
                    if h.term_id is not None
                    else False,
                )
                for h in existing_hits
            ]
            task_terms, _ = _load_task_snapshot_terms(
                session,
                job.id,
                clean_row_lang,
                excluded_norms={t.normalized_source for t in synthetic_terms},
                fallback_glossary_id=resolved_gid,
            )
            matched_task = match_glossary_terms(seg.text, task_terms)
            combined_terms = [*synthetic_terms, *matched_task]
            hits_count, violations_count, details = verify_glossary_hits(
                combined_terms, clean
            )
            for h, detail in zip(
                existing_hits, details[: len(synthetic_terms)], strict=False
            ):
                h.matched = bool(detail["matched"])
                h.translation_id = row.id
                session.add(h)
            row.expected_term_count = len(combined_terms)
            row.hit_term_count = hits_count
            row.violation_count = violations_count
        elif glossary is not None and resolved_gid is not None:
            terms = list(
                session.exec(
                    select(GlossaryTerm)
                    .where(GlossaryTerm.glossary_id == resolved_gid)
                    .order_by(GlossaryTerm.priority.desc(), GlossaryTerm.id)
                )
            )
            task_terms, _ = _load_task_snapshot_terms(
                session,
                job.id,
                clean_row_lang,
                excluded_norms={t.normalized_source for t in terms},
                fallback_glossary_id=resolved_gid,
            )
            matched_terms = match_glossary_terms(seg.text, [*terms, *task_terms])
            hits_count, violations_count, details = verify_glossary_hits(
                matched_terms, clean
            )
            row.glossary_id = resolved_gid
            row.glossary_version = glossary.version
            row.expected_term_count = len(matched_terms)
            row.hit_term_count = hits_count
            row.violation_count = violations_count
            session.exec(
                delete(GlossaryHit).where(
                    GlossaryHit.segment_id == row.segment_id,
                    GlossaryHit.target_lang == row.target_lang,
                )
            )
            for detail in details:
                if detail.get("term_id") is None:
                    continue
                session.add(
                    GlossaryHit(
                        job_id=job.id,
                        segment_id=row.segment_id,
                        translation_id=row.id,
                        glossary_id=resolved_gid,
                        term_id=detail["term_id"],
                        target_lang=row.target_lang,
                        source_term=detail["source_term"],
                        expected_target=detail["expected_target"],
                        matched=bool(detail["matched"]),
                        created_at=now,
                    )
                )
        else:
            session.exec(
                delete(GlossaryHit).where(
                    GlossaryHit.segment_id == row.segment_id,
                    GlossaryHit.target_lang == row.target_lang,
                )
            )
            task_terms, _ = _load_task_snapshot_terms(
                session,
                job.id,
                clean_row_lang,
                excluded_norms=set(),
                fallback_glossary_id=None,
            )
            matched_task = match_glossary_terms(seg.text, task_terms)
            hits_count, violations_count, _ = verify_glossary_hits(
                matched_task, clean
            )
            row.expected_term_count = len(matched_task)
            row.hit_term_count = hits_count
            row.violation_count = violations_count

        row.translated_text = clean
        row.lines = lines
        row.source_fingerprint = current_fp
        row.status = "DONE"
        row.version += 1
        row.error_message = None
        row.updated_at = now
        session.add(row)
        session.flush()
        return serialize_translation(row, segment=seg)
