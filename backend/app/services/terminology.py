from __future__ import annotations

import json
import unicodedata
from hashlib import sha256
from uuid import UUID

from fastapi import Request
from sqlmodel import Session, select

from ..config import settings
from ..db.jobs import (
    RUNNING,
    Glossary,
    GlossaryTerm,
    Job,
    JobStatus,
    Lease,
    TerminologyDraft,
    TranscriptSegment,
    Translation,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..db.teams import User
from ..db.tenant import LEGACY_TEAM_ID
from ..pipeline.terminology import (
    check_target_lang_sanity,
    extract_topic_and_candidates,
    ground_term_in_segments,
)
from ..providers.llm import LLMProvider, get_llm_provider
from . import jobs as job_service
from .accounts import audit
from .glossaries import match_glossary_terms, normalize_term, verify_glossary_hits
from .job_state import JobConflict, JobError
from .queue import queue
from .usage import usage_scope

VALID_CANDIDATE_STATUSES = {"APPROVED", "SKIPPED", "REMOVED"}


def _confirm_payload_digest(
    expected_version: int,
    topic_summary: str | None,
    candidates: list[dict] | None,
) -> str:
    payload = {
        "expected_version": expected_version,
        "topic_summary": topic_summary.strip() if topic_summary is not None else None,
        "candidates": candidates,
    }
    return sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def _load_workspace_glossaries_map(
    session: Session, team_id: UUID, bound_glossary_id: UUID | None
) -> tuple[
    Glossary | None,
    dict[tuple[str, str], GlossaryTerm],
    dict[tuple[str, str], tuple[Glossary, GlossaryTerm]],
    list[dict],
]:
    glossaries = list(
        session.exec(select(Glossary).where(Glossary.team_id == team_id))
    )
    bound_glossary = (
        next((g for g in glossaries if g.id == bound_glossary_id), None)
        if bound_glossary_id
        else None
    )
    bound_map: dict[tuple[str, str], GlossaryTerm] = {}
    other_map: dict[tuple[str, str], tuple[Glossary, GlossaryTerm]] = {}
    bound_serialized: list[dict] = []

    if glossaries:
        g_by_id = {g.id: g for g in glossaries}
        all_terms = list(
            session.exec(
                select(GlossaryTerm)
                .where(GlossaryTerm.glossary_id.in_(list(g_by_id.keys())))
                .order_by(GlossaryTerm.priority.desc(), GlossaryTerm.id)
            )
        )
        for term in all_terms:
            g = g_by_id.get(term.glossary_id)
            if g is None:
                continue
            lang = g.target_lang.strip().lower()
            key = (lang, term.normalized_source)
            if bound_glossary is not None and g.id == bound_glossary.id:
                bound_map[key] = term
                bound_serialized.append(
                    {
                        "id": term.id,
                        "glossary_id": str(g.id),
                        "glossary_name": g.name,
                        "target_lang": lang,
                        "source_term": term.source_term,
                        "normalized_source": term.normalized_source,
                        "target_term": term.target_term,
                        "priority": term.priority,
                        "case_sensitive": term.case_sensitive,
                        "notes": term.notes,
                    }
                )
            elif key not in other_map:
                other_map[key] = (g, term)

    return bound_glossary, bound_map, other_map, bound_serialized


def verify_and_normalize_candidates(
    raw_items: list[dict],
    *,
    segments: list[TranscriptSegment],
    source_lang: str | None,
    allowed_target_langs: list[str],
    bound_glossary: Glossary | None,
    bound_team_terms: dict[tuple[str, str], GlossaryTerm],
    other_workspace_terms: dict[tuple[str, str], tuple[Glossary, GlossaryTerm]],
    allow_editor_mutations: bool = False,
) -> list[dict]:
    clean_allowed = [lang.strip().lower() for lang in allowed_target_langs if lang.strip()]
    if not clean_allowed:
        clean_allowed = ["en"]
    allowed_set = set(clean_allowed)

    if not allow_editor_mutations:
        # LLM candidate verification: ground against source segments, check language,
        # group homonyms, and apply team glossary priority.
        grouped: dict[tuple[str, str], dict] = {}
        alternatives_map: dict[tuple[str, str], list[str]] = {}

        for raw in raw_items:
            src = unicodedata.normalize("NFKC", str(raw.get("source_term") or "")).strip()
            tgt = unicodedata.normalize("NFKC", str(raw.get("target_term") or "")).strip()
            if not src or not tgt or len(src) > 120 or len(tgt) > 200:
                continue

            raw_lang = str(raw.get("target_lang") or "").strip().lower()
            if not raw_lang and len(clean_allowed) == 1:
                raw_lang = clean_allowed[0]
            if raw_lang not in allowed_set:
                continue

            case_sens = bool(raw.get("case_sensitive", False))
            norm_src = normalize_term(src, case_sensitive=False)
            seg_ids, seg_positions, excerpt = ground_term_in_segments(
                src, segments, case_sensitive=case_sens
            )
            if not seg_ids:
                # Server rejects hallucinated terms that do not occur in the transcript.
                continue

            lang_warn = check_target_lang_sanity(src, tgt, source_lang, raw_lang)
            if lang_warn and src == tgt:
                continue

            key = (raw_lang, norm_src)
            if key not in grouped:
                grouped[key] = {
                    "id": f"{raw_lang}:{norm_src}",
                    "source_term": src,
                    "normalized_source": norm_src,
                    "target_term": tgt,
                    "target_lang": raw_lang,
                    "case_sensitive": case_sens,
                    "priority": 90,
                    "notes": (str(raw.get("notes") or "").strip() or None),
                    "segment_ids": seg_ids,
                    "segment_positions": seg_positions,
                    "source_excerpt": excerpt,
                    "grounded": True,
                    "lang_warning": lang_warn,
                    "status": "APPROVED",
                    "conflict": None,
                }
                alternatives_map[key] = [tgt]
            else:
                existing = grouped[key]
                merged_ids = list(dict.fromkeys([*existing["segment_ids"], *seg_ids]))
                merged_pos = list(
                    dict.fromkeys([*existing["segment_positions"], *seg_positions])
                )
                existing["segment_ids"] = merged_ids
                existing["segment_positions"] = merged_pos
                if tgt not in alternatives_map[key]:
                    alternatives_map[key].append(tgt)

        enriched: list[dict] = []
        for key, item in grouped.items():
            alts = [a for a in alternatives_map[key] if a != item["target_term"]]
            team_term = bound_team_terms.get(key)
            other_entry = other_workspace_terms.get(key)

            if team_term is not None and bound_glossary is not None:
                item["status"] = "SKIPPED"
                item["conflict"] = {
                    "kind": "team_glossary",
                    "glossary_id": str(bound_glossary.id),
                    "glossary_name": bound_glossary.name,
                    "team_term_id": team_term.id,
                    "team_source_term": team_term.source_term,
                    "team_target_term": team_term.target_term,
                    "same_target": team_term.target_term == item["target_term"],
                    "resolution": "team_priority",
                    "alternatives": alts,
                }
            elif other_entry is not None and other_entry[1].target_term != item["target_term"]:
                other_g, other_t = other_entry
                item["conflict"] = {
                    "kind": "workspace_glossary",
                    "glossary_id": str(other_g.id),
                    "glossary_name": other_g.name,
                    "team_term_id": other_t.id,
                    "team_source_term": other_t.source_term,
                    "team_target_term": other_t.target_term,
                    "same_target": False,
                    "resolution": "review_needed",
                    "alternatives": alts,
                }
            elif alts:
                item["conflict"] = {
                    "kind": "homonym",
                    "alternatives": alts,
                    "resolution": "review_needed",
                }
            enriched.append(item)
        return enriched

    # Editor mutation validation: preserve APPROVED / SKIPPED / REMOVED choices,
    # validate language & non-empty fields, detect duplicate APPROVED homonym conflicts,
    # and enforce bound team glossary priority.
    validated: list[dict] = []
    approved_targets_by_key: dict[tuple[str, str], str] = {}

    for idx, raw in enumerate(raw_items):
        status = str(raw.get("status") or "APPROVED").strip().upper()
        if status not in VALID_CANDIDATE_STATUSES:
            raise JobError(
                "ERR_TERMINOLOGY_INVALID",
                f"Unsupported candidate status '{status}'.",
            )
        if status == "REMOVED":
            continue

        src = unicodedata.normalize("NFKC", str(raw.get("source_term") or "")).strip()
        tgt = unicodedata.normalize("NFKC", str(raw.get("target_term") or "")).strip()
        if not src or (status == "APPROVED" and not tgt):
            raise JobError(
                "ERR_TERMINOLOGY_INVALID",
                "Approved candidate terms require both source_term and target_term.",
            )

        raw_lang = str(raw.get("target_lang") or "").strip().lower()
        if not raw_lang and len(clean_allowed) == 1:
            raw_lang = clean_allowed[0]
        if raw_lang not in allowed_set:
            raise JobError(
                "ERR_TERMINOLOGY_LANG",
                f"Candidate target_lang '{raw_lang}' is not in job target_langs ({', '.join(clean_allowed)}).",
            )

        case_sens = bool(raw.get("case_sensitive", False))
        norm_src = normalize_term(src, case_sensitive=False)
        seg_ids, seg_positions, excerpt = ground_term_in_segments(
            src, segments, case_sensitive=case_sens
        )
        lang_warn = check_target_lang_sanity(src, tgt, source_lang, raw_lang) if tgt else None
        key = (raw_lang, norm_src)

        if status == "APPROVED":
            prev_tgt = approved_targets_by_key.get(key)
            if prev_tgt is not None and prev_tgt != tgt:
                raise JobError(
                    "ERR_TERMINOLOGY_CONFLICT",
                    f"Duplicate approved source term '{src}' has conflicting translations ('{prev_tgt}' vs '{tgt}').",
                )
            approved_targets_by_key[key] = tgt

        prev_conflict = raw.get("conflict") if isinstance(raw.get("conflict"), dict) else {}
        prev_alts = [
            str(a)
            for a in (prev_conflict.get("alternatives") or [])
            if str(a) != tgt
        ]
        team_term = bound_team_terms.get(key)
        other_entry = other_workspace_terms.get(key)
        conflict_obj: dict | None = None

        if team_term is not None and bound_glossary is not None:
            # Team glossary always wins: mark overridden and skip task-level override.
            conflict_obj = {
                "kind": "team_glossary",
                "glossary_id": str(bound_glossary.id),
                "glossary_name": bound_glossary.name,
                "team_term_id": team_term.id,
                "team_source_term": team_term.source_term,
                "team_target_term": team_term.target_term,
                "same_target": team_term.target_term == tgt,
                "resolution": "team_priority",
                "alternatives": prev_alts,
            }
            if status == "APPROVED" and team_term.target_term != tgt:
                status = "SKIPPED"
        elif other_entry is not None and other_entry[1].target_term != tgt:
            other_g, other_t = other_entry
            conflict_obj = {
                "kind": "workspace_glossary",
                "glossary_id": str(other_g.id),
                "glossary_name": other_g.name,
                "team_term_id": other_t.id,
                "team_source_term": other_t.source_term,
                "team_target_term": other_t.target_term,
                "same_target": False,
                "resolution": "task_override" if status == "APPROVED" else "skipped",
                "alternatives": prev_alts,
            }
        elif prev_alts:
            conflict_obj = {
                "kind": "homonym",
                "alternatives": prev_alts,
                "resolution": "resolved" if status == "APPROVED" else "skipped",
            }

        prio = int(raw.get("priority") or 90)
        prio = max(1, min(99, prio))
        validated.append(
            {
                "id": str(raw.get("id") or f"{raw_lang}:{norm_src}:{idx}"),
                "source_term": src,
                "normalized_source": norm_src,
                "target_term": tgt,
                "target_lang": raw_lang,
                "case_sensitive": case_sens,
                "priority": prio,
                "notes": (str(raw.get("notes") or "").strip() or None),
                "segment_ids": seg_ids,
                "segment_positions": seg_positions,
                "source_excerpt": excerpt or (str(raw.get("source_excerpt") or "").strip() or None),
                "grounded": bool(seg_ids),
                "lang_warning": lang_warn,
                "status": status,
                "conflict": conflict_obj,
            }
        )

    return validated


def build_frozen_terminology_snapshot(
    *,
    snapshot_version: int,
    topic_summary: str,
    target_langs: list[str],
    bound_glossary: Glossary | None,
    bound_team_terms: dict[tuple[str, str], GlossaryTerm],
    candidates: list[dict],
    confirmed_by: UUID | None,
    confirmed_at: int | None,
    confirm_digest: str | None = None,
) -> dict:
    clean_langs = sorted({lang.strip().lower() for lang in target_langs if lang.strip()})
    terms_by_lang: dict[str, list[dict]] = {}

    for lang in clean_langs:
        merged: list[dict] = []
        team_norms: set[str] = set()
        # 1. Team glossary terms always enter first and take priority.
        for (t_lang, norm_src), t_row in bound_team_terms.items():
            if t_lang != lang:
                continue
            team_norms.add(norm_src)
            merged.append(
                {
                    "origin": "team",
                    "term_id": t_row.id,
                    "glossary_id": str(t_row.glossary_id),
                    "source_term": t_row.source_term,
                    "normalized_source": t_row.normalized_source,
                    "target_term": t_row.target_term,
                    "priority": max(100, t_row.priority),
                    "case_sensitive": bool(t_row.case_sensitive),
                    "notes": t_row.notes,
                }
            )
        # 2. Approved task candidates enter ONLY if not shadowed by team glossary.
        seen_task_norms: set[str] = set()
        for cand in candidates:
            if cand.get("status") != "APPROVED":
                continue
            if str(cand.get("target_lang") or "").strip().lower() != lang:
                continue
            norm_src = str(cand["normalized_source"])
            if norm_src in team_norms or norm_src in seen_task_norms:
                continue
            seen_task_norms.add(norm_src)
            merged.append(
                {
                    "origin": "task",
                    "term_id": None,
                    "glossary_id": None,
                    "source_term": str(cand["source_term"]),
                    "normalized_source": norm_src,
                    "target_term": str(cand["target_term"]),
                    "priority": min(99, max(1, int(cand.get("priority") or 90))),
                    "case_sensitive": bool(cand.get("case_sensitive", False)),
                    "notes": cand.get("notes"),
                }
            )
        terms_by_lang[lang] = merged

    snapshot: dict = {
        "snapshot_version": snapshot_version,
        "topic_summary": topic_summary,
        "glossary_id": str(bound_glossary.id) if bound_glossary else None,
        "glossary_version": bound_glossary.version if bound_glossary else 0,
        "confirmed_by": str(confirmed_by) if confirmed_by else None,
        "confirmed_at": confirmed_at,
        "terms_by_lang": terms_by_lang,
    }
    if confirm_digest:
        snapshot["confirm_digest"] = confirm_digest
    return snapshot


def snapshot_terms_to_models(
    frozen_snapshot: dict | None,
    target_lang: str,
    *,
    fallback_glossary_id: UUID | None = None,
) -> list[GlossaryTerm]:
    if not frozen_snapshot:
        return []
    lang_terms = (frozen_snapshot.get("terms_by_lang") or {}).get(
        target_lang.strip().lower()
    ) or []
    placeholder_gid = fallback_glossary_id or UUID(int=0)
    models: list[GlossaryTerm] = []
    for item in lang_terms:
        raw_gid = item.get("glossary_id")
        gid = UUID(str(raw_gid)) if raw_gid else placeholder_gid
        models.append(
            GlossaryTerm(
                id=item.get("term_id"),
                glossary_id=gid,
                source_term=str(item["source_term"]),
                normalized_source=str(item["normalized_source"]),
                target_term=str(item["target_term"]),
                priority=int(item.get("priority") or 90),
                case_sensitive=bool(item.get("case_sensitive", False)),
                notes=item.get("notes"),
            )
        )
    return models


def serialize_terminology_draft(
    session: Session,
    job: Job,
    draft: TerminologyDraft | None,
) -> dict:
    _, _, _, team_terms = _load_workspace_glossaries_map(
        session, job.team_id, job.glossary_id
    )
    if draft is None:
        return {
            "job_id": str(job.id),
            "terminology_review": bool(job.terminology_review),
            "exists": False,
            "state": "NONE",
            "version": 0,
            "snapshot_version": 0,
            "confirmed_by": None,
            "confirmed_by_name": None,
            "confirmed_at": None,
            "topic_summary": job.summary_markdown or "",
            "summary_degraded": False,
            "degradation_reason": None,
            "chunk_count": 0,
            "model": "",
            "target_langs": list(job.target_langs or []),
            "team_terms": team_terms,
            "candidates": [],
            "frozen_snapshot": {},
            "updated_at": None,
        }

    confirmer_name: str | None = None
    if draft.confirmed_by is not None:
        user = session.get(User, draft.confirmed_by)
        if user is not None:
            confirmer_name = user.display_name or user.email

    return {
        "id": str(draft.id),
        "job_id": str(job.id),
        "terminology_review": bool(job.terminology_review),
        "exists": True,
        "state": draft.state,
        "version": draft.version,
        "snapshot_version": draft.snapshot_version,
        "confirmed_by": str(draft.confirmed_by) if draft.confirmed_by else None,
        "confirmed_by_name": confirmer_name,
        "confirmed_at": draft.confirmed_at,
        "topic_summary": draft.topic_summary,
        "summary_degraded": bool(draft.summary_degraded),
        "degradation_reason": draft.degradation_reason,
        "chunk_count": draft.chunk_count,
        "model": draft.model,
        "target_langs": list(job.target_langs or []),
        "team_terms": team_terms,
        "candidates": list(draft.candidates or []),
        "frozen_snapshot": dict(draft.frozen_snapshot or {}),
        "created_at": draft.created_at,
        "updated_at": draft.updated_at,
    }


def prepare_job_terminology_in_pipeline(
    lease: Lease,
    initial: Job,
    *,
    llm_provider: LLMProvider | None = None,
    model_name: str | None = None,
) -> tuple[TerminologyDraft, bool]:
    targets = [lang.strip().lower() for lang in (initial.target_langs or []) if lang.strip()]

    with Session(get_engine()) as session:
        job = job_service.leased_job(session, lease)
        existing_draft = session.exec(
            select(TerminologyDraft).where(TerminologyDraft.job_id == job.id)
        ).first()
        if existing_draft is not None and existing_draft.state in ("CONFIRMED", "AUTO"):
            return existing_draft, False
        if existing_draft is not None and existing_draft.state == "PENDING" and job.terminology_review:
            pass_through_existing = True
        else:
            pass_through_existing = False
        segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job.id)
                .order_by(TranscriptSegment.position)
            )
        )

    if pass_through_existing:
        with write_session(get_engine()) as session:
            job = job_service.leased_job(session, lease)
            draft = session.exec(
                select(TerminologyDraft).where(TerminologyDraft.job_id == job.id)
            ).one()
            job_service.pause_for_review(
                session,
                job,
                metrics={
                    "candidates": len(draft.candidates or []),
                    "chunk_count": draft.chunk_count,
                    "summary_degraded": draft.summary_degraded,
                },
            )
            return draft, True

    provider = llm_provider or get_llm_provider()
    active_model = model_name or settings.llm_model

    def _check_lease() -> None:
        with Session(get_engine()) as check_db:
            job_service.leased_job(check_db, lease)

    with usage_scope(
        initial.team_id,
        "TRANSLATING",
        job_id=initial.id,
        meeting_id=initial.meeting_id,
    ):
        extracted = extract_topic_and_candidates(
            segments,
            source_lang=initial.language,
            target_langs=targets,
            extract_candidates=bool(initial.terminology_review),
            llm_provider=provider,
            model_name=active_model,
            lease_check=_check_lease,
        )

    now = now_ms()
    with write_session(get_engine()) as session:
        job = job_service.leased_job(session, lease)
        current_segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job.id)
                .order_by(TranscriptSegment.position)
            )
        )
        bound_g, bound_map, other_map, _ = _load_workspace_glossaries_map(
            session, job.team_id, job.glossary_id
        )
        enriched_candidates = (
            verify_and_normalize_candidates(
                extracted.raw_candidates,
                segments=current_segments,
                source_lang=job.language,
                allowed_target_langs=targets,
                bound_glossary=bound_g,
                bound_team_terms=bound_map,
                other_workspace_terms=other_map,
                allow_editor_mutations=False,
            )
            if job.terminology_review
            else []
        )

        if job.terminology_review:
            draft = TerminologyDraft(
                job_id=job.id,
                team_id=job.team_id,
                state="PENDING",
                version=1,
                snapshot_version=0,
                topic_summary=extracted.topic_summary,
                summary_degraded=extracted.summary_degraded,
                degradation_reason=extracted.degradation_reason,
                chunk_count=extracted.chunk_count,
                model=extracted.model,
                candidates=enriched_candidates,
                frozen_snapshot={},
                created_at=now,
                updated_at=now,
            )
            session.add(draft)
            session.flush()
            job_service.pause_for_review(
                session,
                job,
                metrics={
                    "candidates": len(enriched_candidates),
                    "chunk_count": extracted.chunk_count,
                    "summary_degraded": extracted.summary_degraded,
                    "degradation_reason": extracted.degradation_reason,
                },
            )
            return draft, True

        frozen = build_frozen_terminology_snapshot(
            snapshot_version=1,
            topic_summary=extracted.topic_summary,
            target_langs=targets,
            bound_glossary=bound_g,
            bound_team_terms=bound_map,
            candidates=[],
            confirmed_by=None,
            confirmed_at=now,
        )
        draft = TerminologyDraft(
            job_id=job.id,
            team_id=job.team_id,
            state="AUTO",
            version=1,
            snapshot_version=1,
            confirmed_at_version=1,
            confirmed_by=None,
            confirmed_at=now,
            topic_summary=extracted.topic_summary,
            summary_degraded=extracted.summary_degraded,
            degradation_reason=extracted.degradation_reason,
            chunk_count=extracted.chunk_count,
            model=extracted.model,
            candidates=[],
            frozen_snapshot=frozen,
            created_at=now,
            updated_at=now,
        )
        session.add(draft)
        session.flush()
        return draft, False


def get_job_terminology(job_id: UUID, *, team_id: UUID = LEGACY_TEAM_ID) -> dict:
    with Session(get_engine()) as session:
        job = session.exec(
            select(Job).where(Job.id == job_id, Job.team_id == team_id)
        ).first()
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        draft = session.exec(
            select(TerminologyDraft).where(TerminologyDraft.job_id == job_id)
        ).first()
        return serialize_terminology_draft(session, job, draft)


def extract_job_terminology(
    job_id: UUID,
    *,
    target_langs: list[str] | None = None,
    team_id: UUID = LEGACY_TEAM_ID,
    actor_id: UUID | None = None,
    llm_provider: LLMProvider | None = None,
    model_name: str | None = None,
    request: Request | None = None,
) -> dict:
    with Session(get_engine()) as session:
        job = session.exec(
            select(Job).where(Job.id == job_id, Job.team_id == team_id)
        ).first()
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        if job.parent_job_id is not None:
            raise JobConflict("Terminology review applies to source media jobs.")
        if job.status in (JobStatus.QUEUED, *RUNNING):
            raise JobConflict("Wait for active processing to pause or finish before extracting terminology.")
        segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        if not segments:
            raise JobError("ERR_TRANSLATE_EMPTY", "No transcript segments available.")
        resolved_langs = [
            lang.strip().lower()
            for lang in (target_langs or job.target_langs or ["en"])
            if lang.strip()
        ]

    provider = llm_provider or get_llm_provider()
    active_model = model_name or settings.llm_model
    with usage_scope(team_id, "TRANSLATING", job_id=job_id, meeting_id=job.meeting_id):
        extracted = extract_topic_and_candidates(
            segments,
            source_lang=job.language,
            target_langs=resolved_langs,
            extract_candidates=True,
            llm_provider=provider,
            model_name=active_model,
        )

    now = now_ms()
    with write_session(get_engine()) as session:
        job = session.exec(
            select(Job).where(Job.id == job_id, Job.team_id == team_id)
        ).first()
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        for lang in resolved_langs:
            if lang not in (job.target_langs or []):
                job.target_langs = [*(job.target_langs or []), lang]
                session.add(job)

        current_segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        bound_g, bound_map, other_map, _ = _load_workspace_glossaries_map(
            session, job.team_id, job.glossary_id
        )
        enriched = verify_and_normalize_candidates(
            extracted.raw_candidates,
            segments=current_segments,
            source_lang=job.language,
            allowed_target_langs=list(job.target_langs or resolved_langs),
            bound_glossary=bound_g,
            bound_team_terms=bound_map,
            other_workspace_terms=other_map,
            allow_editor_mutations=False,
        )
        draft = session.exec(
            select(TerminologyDraft).where(TerminologyDraft.job_id == job_id)
        ).first()
        if draft is None:
            draft = TerminologyDraft(
                job_id=job_id,
                team_id=team_id,
                state="PENDING",
                version=1,
                snapshot_version=0,
                topic_summary=extracted.topic_summary,
                summary_degraded=extracted.summary_degraded,
                degradation_reason=extracted.degradation_reason,
                chunk_count=extracted.chunk_count,
                model=extracted.model,
                candidates=enriched,
                frozen_snapshot={},
                created_at=now,
                updated_at=now,
            )
            session.add(draft)
        else:
            draft.state = "PENDING"
            draft.version += 1
            draft.topic_summary = extracted.topic_summary
            draft.summary_degraded = extracted.summary_degraded
            draft.degradation_reason = extracted.degradation_reason
            draft.chunk_count = extracted.chunk_count
            draft.model = extracted.model
            draft.candidates = enriched
            draft.updated_at = now
            session.add(draft)
        session.flush()
        if request is not None and actor_id is not None and session.get(User, actor_id):
            audit(
                session,
                request,
                actor_id,
                "terminology.extract",
                team_id=team_id,
                target=str(job_id),
            )
        return serialize_terminology_draft(session, job, draft)


def update_job_terminology(
    job_id: UUID,
    *,
    expected_version: int,
    topic_summary: str | None = None,
    candidates: list[dict] | None = None,
    team_id: UUID = LEGACY_TEAM_ID,
    actor_id: UUID | None = None,
    request: Request | None = None,
) -> dict:
    with write_session(get_engine()) as session:
        job = session.exec(
            select(Job).where(Job.id == job_id, Job.team_id == team_id)
        ).first()
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        if job.status in (JobStatus.QUEUED, *RUNNING):
            raise JobConflict(
                "Terminology draft cannot be edited while translation is queued or running."
            )

        draft = session.exec(
            select(TerminologyDraft).where(TerminologyDraft.job_id == job_id)
        ).first()
        if draft is None:
            if expected_version != 0:
                raise JobError(
                    "ERR_VERSION_CONFLICT",
                    f"Terminology draft version mismatch (expected v{expected_version}, current v0). Refresh and try again.",
                )
            draft = TerminologyDraft(
                job_id=job_id,
                team_id=team_id,
                state="PENDING",
                version=0,
                snapshot_version=0,
                topic_summary=job.summary_markdown or "",
                candidates=[],
                frozen_snapshot={},
            )
            session.add(draft)
            session.flush()
        elif draft.version != expected_version:
            raise JobError(
                "ERR_VERSION_CONFLICT",
                f"Terminology draft was modified concurrently (expected v{expected_version}, current v{draft.version}). Refresh and try again.",
            )

        segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        bound_g, bound_map, other_map, _ = _load_workspace_glossaries_map(
            session, job.team_id, job.glossary_id
        )

        if topic_summary is not None:
            draft.topic_summary = topic_summary.strip()[:1200]
            draft.summary_degraded = False
            draft.degradation_reason = None

        if candidates is not None:
            draft.candidates = verify_and_normalize_candidates(
                candidates,
                segments=segments,
                source_lang=job.language,
                allowed_target_langs=list(job.target_langs or ["en"]),
                bound_glossary=bound_g,
                bound_team_terms=bound_map,
                other_workspace_terms=other_map,
                allow_editor_mutations=True,
            )

        draft.version += 1
        if job.status == JobStatus.REVIEWING:
            draft.state = "PENDING"
        draft.updated_at = now_ms()
        session.add(draft)
        session.flush()

        if request is not None and actor_id is not None and session.get(User, actor_id):
            audit(
                session,
                request,
                actor_id,
                "terminology.update",
                team_id=team_id,
                target=f"{job_id}:v{draft.version}",
            )
        return serialize_terminology_draft(session, job, draft)


def _find_affected_segments_for_snapshot_change(
    segments: list[TranscriptSegment],
    existing_trs: dict[int, Translation],
    old_terms: list[dict],
    new_terms: list[dict],
    *,
    target_lang: str,
    glossary_id: UUID | None,
) -> list[int]:
    old_by_norm = {str(t["normalized_source"]): str(t["target_term"]) for t in old_terms}
    new_by_norm = {str(t["normalized_source"]): str(t["target_term"]) for t in new_terms}
    changed_norms = {
        norm
        for norm in set(old_by_norm) | set(new_by_norm)
        if old_by_norm.get(norm) != new_by_norm.get(norm)
    }

    term_models = snapshot_terms_to_models(
        {"terms_by_lang": {target_lang: new_terms}},
        target_lang,
        fallback_glossary_id=glossary_id,
    )
    changed_models = [
        GlossaryTerm(
            id=None,
            glossary_id=glossary_id or UUID(int=0),
            source_term=str(t["source_term"]),
            normalized_source=str(t["normalized_source"]),
            target_term=str(t["target_term"]),
            case_sensitive=bool(t.get("case_sensitive", False)),
        )
        for t in [*old_terms, *new_terms]
        if str(t["normalized_source"]) in changed_norms
    ]

    affected_ids: list[int] = []
    for seg in segments:
        if seg.id is None:
            continue
        tr = existing_trs.get(seg.id)
        if tr is None or tr.status != "DONE":
            affected_ids.append(seg.id)
            continue
        if changed_models and match_glossary_terms(seg.text, changed_models):
            affected_ids.append(seg.id)
            continue
        matched_active = match_glossary_terms(seg.text, term_models)
        if matched_active:
            _, violations, _ = verify_glossary_hits(matched_active, tr.translated_text)
            if violations > 0:
                affected_ids.append(seg.id)
    return affected_ids


def confirm_job_terminology(
    job_id: UUID,
    *,
    expected_version: int,
    topic_summary: str | None = None,
    candidates: list[dict] | None = None,
    retranslate: bool = True,
    team_id: UUID = LEGACY_TEAM_ID,
    actor_id: UUID | None = None,
    request: Request | None = None,
) -> dict:
    from . import translations as translation_service

    req_digest = _confirm_payload_digest(expected_version, topic_summary, candidates)
    notify_job_id: UUID | None = None
    affected_by_lang: dict[str, list[int]] = {}
    queued_retranslations: list[UUID] = []
    retranslate_jobs: list[dict] = []

    with write_session(get_engine()) as session:
        job = session.exec(
            select(Job).where(Job.id == job_id, Job.team_id == team_id)
        ).first()
        if job is None:
            raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
        if job.parent_job_id is not None:
            raise JobConflict("Terminology review applies to source media jobs.")

        draft = session.exec(
            select(TerminologyDraft).where(TerminologyDraft.job_id == job_id)
        ).first()
        if draft is None:
            raise JobError(
                "ERR_TERMINOLOGY_NOT_FOUND",
                "No terminology draft exists for this job.",
            )

        # Idempotent replay check: if already confirmed at expected_version while queued/running
        # (or identical payload), return the already-submitted state without re-dispatching.
        prev_digest = (draft.frozen_snapshot or {}).get("confirm_digest")
        if (
            draft.state == "CONFIRMED"
            and draft.confirmed_at_version == expected_version
            and (draft.frozen_snapshot or {}).get("retranslate", True) == retranslate
            and ((candidates is None and topic_summary is None) or prev_digest == req_digest)
        ):
            if request is not None:
                request.state.skip_route_audit = True
            return {
                "already_confirmed": True,
                "dispatched": False,
                "job": job_service.job_snapshot(job),
                "terminology": serialize_terminology_draft(session, job, draft),
                "retranslate_jobs": [],
            }

        if draft.version != expected_version:
            raise JobError(
                "ERR_VERSION_CONFLICT",
                f"Terminology draft changed (expected v{expected_version}, current v{draft.version}). Refresh and try again.",
            )

        if job.status not in (JobStatus.REVIEWING, JobStatus.DONE):
            raise JobConflict(
                f"Cannot confirm terminology while job status is {job.status.value}."
            )

        segments = list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )
        targets = [
            lang.strip().lower() for lang in (job.target_langs or ["en"]) if lang.strip()
        ]
        if not job.target_langs and targets:
            job.target_langs = targets
            session.add(job)

        bound_g, bound_map, other_map, _ = _load_workspace_glossaries_map(
            session, job.team_id, job.glossary_id
        )

        if topic_summary is not None:
            draft.topic_summary = topic_summary.strip()[:1200]
            draft.summary_degraded = False
            draft.degradation_reason = None

        if candidates is not None:
            resolved_candidates = verify_and_normalize_candidates(
                candidates,
                segments=segments,
                source_lang=job.language,
                allowed_target_langs=targets,
                bound_glossary=bound_g,
                bound_team_terms=bound_map,
                other_workspace_terms=other_map,
                allow_editor_mutations=True,
            )
        else:
            # Re-verify against current team glossary in case team terms updated before confirmation.
            resolved_candidates = verify_and_normalize_candidates(
                list(draft.candidates or []),
                segments=segments,
                source_lang=job.language,
                allowed_target_langs=targets,
                bound_glossary=bound_g,
                bound_team_terms=bound_map,
                other_workspace_terms=other_map,
                allow_editor_mutations=True,
            )

        now = now_ms()
        valid_actor = (
            actor_id
            if (actor_id is not None and session.get(User, actor_id) is not None)
            else None
        )
        old_terms_by_lang = dict((draft.frozen_snapshot or {}).get("terms_by_lang") or {})
        next_snap_ver = draft.snapshot_version + 1
        frozen = build_frozen_terminology_snapshot(
            snapshot_version=next_snap_ver,
            topic_summary=draft.topic_summary,
            target_langs=targets,
            bound_glossary=bound_g,
            bound_team_terms=bound_map,
            candidates=resolved_candidates,
            confirmed_by=valid_actor,
            confirmed_at=now,
            confirm_digest=req_digest,
        )
        frozen["retranslate"] = retranslate

        draft.candidates = resolved_candidates
        draft.state = "CONFIRMED"
        draft.confirmed_at_version = expected_version
        draft.version += 1
        draft.snapshot_version = next_snap_ver
        draft.confirmed_by = valid_actor
        draft.confirmed_at = now
        draft.frozen_snapshot = frozen
        draft.updated_at = now
        session.add(draft)

        if job.status == JobStatus.REVIEWING:
            job_service.resume_from_review(session, job)
            notify_job_id = job.id
        elif job.status == JobStatus.DONE:
            # Mark segments impacted by terminology updates as STALE so formal export
            # enforces updated terminology, and collect IDs for on-demand retranslation.
            for lang in targets:
                existing_trs = {
                    tr.segment_id: tr
                    for tr in session.exec(
                        select(Translation).where(
                            Translation.job_id == job_id,
                            Translation.target_lang == lang,
                        )
                    )
                }
                if not existing_trs and not retranslate:
                    continue
                affected = _find_affected_segments_for_snapshot_change(
                    segments,
                    existing_trs,
                    old_terms_by_lang.get(lang) or [],
                    (frozen.get("terms_by_lang") or {}).get(lang) or [],
                    target_lang=lang,
                    glossary_id=job.glossary_id,
                )
                for sid in affected:
                    tr = existing_trs.get(sid)
                    if tr is not None and tr.status == "DONE":
                        tr.status = "STALE"
                        tr.version += 1
                        tr.updated_at = now
                        session.add(tr)
                if affected:
                    affected_by_lang[lang] = affected

        session.flush()
        if request is not None and valid_actor is not None:
            audit(
                session,
                request,
                valid_actor,
                "terminology.confirm",
                team_id=team_id,
                target=f"{job_id}:snapshot_v{next_snap_ver}",
            )

        if retranslate:
            for lang, seg_ids in affected_by_lang.items():
                op_res, queued_id = translation_service.stage_translation_operation(
                    session, job_id, target_lang=lang, segment_ids=seg_ids, team_id=team_id,
                )
                retranslate_jobs.append(op_res)
                if queued_id is not None:
                    queued_retranslations.append(queued_id)

        job_snap = job_service.job_snapshot(job)
        term_snap = serialize_terminology_draft(session, job, draft)

    # Notify Worker ONLY AFTER the database transaction has committed!
    if notify_job_id is not None:
        queue.publish(notify_job_id)

    for queued_id in queued_retranslations:
        queue.publish(queued_id)

    return {
        "already_confirmed": False,
        "dispatched": notify_job_id is not None or bool(retranslate_jobs),
        "job": job_snap,
        "terminology": term_snap,
        "retranslate_jobs": retranslate_jobs,
    }
