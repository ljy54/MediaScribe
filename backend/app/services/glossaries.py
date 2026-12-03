from __future__ import annotations

import csv
import io
import re
import unicodedata
from uuid import UUID

from sqlmodel import Session, func, select

from ..db.jobs import (
    Glossary,
    GlossaryHit,
    GlossaryTerm,
    Job,
    Translation,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..db.tenant import LEGACY_TEAM_ID
from .job_state import JobError
from .xlsx_io import read_xlsx_rows, write_xlsx_rows


def normalize_term(text: str, *, case_sensitive: bool = False) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    collapsed = re.sub(r"\s+", " ", nfkc).strip()
    return collapsed if case_sensitive else collapsed.casefold()


def _is_ascii_word(text: str) -> bool:
    return bool(text) and text.isascii() and any(ch.isalnum() for ch in text)


def _term_pattern(term_text: str, *, case_sensitive: bool) -> re.Pattern[str]:
    norm = normalize_term(term_text, case_sensitive=case_sensitive)
    escaped = re.escape(norm)
    if _is_ascii_word(norm):
        left = r"(?<![A-Za-z0-9_])" if norm[0].isalnum() else ""
        right = r"(?![A-Za-z0-9_])" if norm[-1].isalnum() else ""
        pattern = f"{left}{escaped}{right}"
    else:
        pattern = escaped
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(pattern, flags)


def match_glossary_terms(
    source_text: str, terms: list[GlossaryTerm]
) -> list[GlossaryTerm]:
    if not source_text or not terms:
        return []
    norm_exact = normalize_term(source_text, case_sensitive=True)
    norm_folded = normalize_term(source_text, case_sensitive=False)
    sorted_terms = sorted(
        terms,
        key=lambda t: (-t.priority, -len(t.normalized_source), t.id or 0),
    )

    matched: list[GlossaryTerm] = []
    occupied: list[tuple[int, int]] = []
    for term in sorted_terms:
        haystack = norm_exact if term.case_sensitive else norm_folded
        pattern = _term_pattern(term.source_term, case_sensitive=term.case_sensitive)
        found_span = None
        for match in pattern.finditer(haystack):
            start, end = match.span()
            if not any(s < end and start < e for s, e in occupied):
                found_span = (start, end)
                break
        if found_span is not None:
            occupied.append(found_span)
            matched.append(term)
    return matched


def verify_glossary_hits(
    matched_terms: list[GlossaryTerm], translated_text: str
) -> tuple[int, int, list[dict]]:
    if not matched_terms:
        return 0, 0, []
    norm_exact = normalize_term(translated_text, case_sensitive=True)
    norm_folded = normalize_term(translated_text, case_sensitive=False)

    hits = 0
    violations = 0
    details: list[dict] = []
    for term in matched_terms:
        haystack = norm_exact if term.case_sensitive else norm_folded
        pattern = _term_pattern(term.target_term, case_sensitive=term.case_sensitive)
        ok = bool(pattern.search(haystack))
        if ok:
            hits += 1
        else:
            violations += 1
        details.append(
            {
                "term_id": term.id,
                "source_term": term.source_term,
                "expected_target": term.target_term,
                "matched": ok,
            }
        )
    return hits, violations, details


def serialize_glossary(
    glossary: Glossary, *, term_count: int = 0
) -> dict:
    return {
        "id": str(glossary.id),
        "name": glossary.name,
        "source_lang": glossary.source_lang,
        "target_lang": glossary.target_lang,
        "description": glossary.description,
        "version": glossary.version,
        "term_count": term_count,
        "created_at": glossary.created_at,
        "updated_at": glossary.updated_at,
    }


def serialize_term(term: GlossaryTerm) -> dict:
    return {
        "id": term.id,
        "glossary_id": str(term.glossary_id),
        "source_term": term.source_term,
        "normalized_source": term.normalized_source,
        "target_term": term.target_term,
        "priority": term.priority,
        "case_sensitive": term.case_sensitive,
        "notes": term.notes,
        "created_at": term.created_at,
        "updated_at": term.updated_at,
    }


def list_glossaries(team_id: UUID = LEGACY_TEAM_ID) -> list[dict]:
    with Session(get_engine()) as session:
        rows = session.exec(
            select(Glossary, func.count(GlossaryTerm.id))
            .outerjoin(GlossaryTerm, GlossaryTerm.glossary_id == Glossary.id)
            .where(Glossary.team_id == team_id)
            .group_by(Glossary.id)
            .order_by(Glossary.updated_at.desc(), Glossary.name)
        ).all()
        return [serialize_glossary(g, term_count=count) for g, count in rows]


def create_glossary(
    *,
    name: str,
    target_lang: str,
    source_lang: str = "auto",
    description: str | None = None,
    team_id: UUID = LEGACY_TEAM_ID,
) -> dict:
    clean_name = name.strip()
    if not clean_name:
        raise JobError("ERR_GLOSSARY_INVALID", "Glossary name cannot be empty.")
    with write_session(get_engine()) as session:
        glossary = Glossary(
            name=clean_name,
            team_id=team_id,
            source_lang=source_lang.strip().lower() or "auto",
            target_lang=target_lang.strip().lower(),
            description=description.strip() if description else None,
        )
        session.add(glossary)
        session.flush()
        return serialize_glossary(glossary, term_count=0)


def get_glossary(glossary_id: UUID) -> dict:
    with Session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        terms = list(
            session.exec(
                select(GlossaryTerm)
                .where(GlossaryTerm.glossary_id == glossary_id)
                .order_by(GlossaryTerm.priority.desc(), GlossaryTerm.id)
            )
        )
        return {
            **serialize_glossary(glossary, term_count=len(terms)),
            "terms": [serialize_term(t) for t in terms],
        }


def update_glossary(
    glossary_id: UUID,
    *,
    name: str | None = None,
    source_lang: str | None = None,
    target_lang: str | None = None,
    description: str | None = None,
) -> dict:
    with write_session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        if name is not None:
            clean = name.strip()
            if not clean:
                raise JobError("ERR_GLOSSARY_INVALID", "Glossary name cannot be empty.")
            glossary.name = clean
        if source_lang is not None:
            glossary.source_lang = source_lang.strip().lower() or "auto"
        if target_lang is not None:
            glossary.target_lang = target_lang.strip().lower()
        if description is not None:
            glossary.description = description.strip() or None
        glossary.updated_at = now_ms()
        session.add(glossary)
        session.flush()
        count = session.scalar(
            select(func.count(GlossaryTerm.id)).where(
                GlossaryTerm.glossary_id == glossary_id
            )
        ) or 0
        return serialize_glossary(glossary, term_count=count)


def delete_glossary(glossary_id: UUID) -> None:
    with write_session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        session.delete(glossary)


def _bump_glossary_version(session: Session, glossary: Glossary) -> None:
    glossary.version += 1
    glossary.updated_at = now_ms()
    session.add(glossary)


def add_or_upsert_term(
    glossary_id: UUID,
    *,
    source_term: str,
    target_term: str,
    priority: int = 100,
    case_sensitive: bool = False,
    notes: str | None = None,
) -> dict:
    src = unicodedata.normalize("NFKC", source_term).strip()
    tgt = unicodedata.normalize("NFKC", target_term).strip()
    if not src or not tgt:
        raise JobError(
            "ERR_GLOSSARY_TERM_INVALID", "Both source_term and target_term are required."
        )
    norm_src = normalize_term(src, case_sensitive=False)

    with write_session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")

        existing = session.exec(
            select(GlossaryTerm).where(
                GlossaryTerm.glossary_id == glossary_id,
                GlossaryTerm.normalized_source == norm_src,
            )
        ).first()
        now = now_ms()
        if existing:
            existing.source_term = src
            existing.target_term = tgt
            existing.priority = priority
            existing.case_sensitive = case_sensitive
            existing.notes = notes.strip() if notes else None
            existing.updated_at = now
            session.add(existing)
            term = existing
        else:
            term = GlossaryTerm(
                glossary_id=glossary_id,
                source_term=src,
                normalized_source=norm_src,
                target_term=tgt,
                priority=priority,
                case_sensitive=case_sensitive,
                notes=notes.strip() if notes else None,
                created_at=now,
                updated_at=now,
            )
            session.add(term)
        _bump_glossary_version(session, glossary)
        session.flush()
        return {
            "term": serialize_term(term),
            "glossary_version": glossary.version,
        }


def update_term(
    glossary_id: UUID,
    term_id: int,
    *,
    source_term: str | None = None,
    target_term: str | None = None,
    priority: int | None = None,
    case_sensitive: bool | None = None,
    notes: str | None = None,
) -> dict:
    with write_session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        term = session.get(GlossaryTerm, term_id)
        if term is None or term.glossary_id != glossary_id:
            raise JobError("ERR_GLOSSARY_TERM_NOT_FOUND", "Glossary term not found.")

        if source_term is not None:
            src = unicodedata.normalize("NFKC", source_term).strip()
            if not src:
                raise JobError("ERR_GLOSSARY_TERM_INVALID", "source_term cannot be empty.")
            norm_src = normalize_term(src, case_sensitive=False)
            dup = session.exec(
                select(GlossaryTerm).where(
                    GlossaryTerm.glossary_id == glossary_id,
                    GlossaryTerm.normalized_source == norm_src,
                    GlossaryTerm.id != term_id,
                )
            ).first()
            if dup is not None:
                raise JobError(
                    "ERR_GLOSSARY_TERM_DUPLICATE",
                    f"Term '{src}' already exists in this glossary.",
                )
            term.source_term = src
            term.normalized_source = norm_src
        if target_term is not None:
            tgt = unicodedata.normalize("NFKC", target_term).strip()
            if not tgt:
                raise JobError("ERR_GLOSSARY_TERM_INVALID", "target_term cannot be empty.")
            term.target_term = tgt
        if priority is not None:
            term.priority = priority
        if case_sensitive is not None:
            term.case_sensitive = case_sensitive
        if notes is not None:
            term.notes = notes.strip() or None
        term.updated_at = now_ms()
        session.add(term)
        _bump_glossary_version(session, glossary)
        session.flush()
        return {
            "term": serialize_term(term),
            "glossary_version": glossary.version,
        }


def delete_term(glossary_id: UUID, term_id: int) -> dict:
    with write_session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        term = session.get(GlossaryTerm, term_id)
        if term is None or term.glossary_id != glossary_id:
            raise JobError("ERR_GLOSSARY_TERM_NOT_FOUND", "Glossary term not found.")
        session.delete(term)
        _bump_glossary_version(session, glossary)
        session.flush()
        return {"deleted": True, "glossary_version": glossary.version}


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "y", "是"}


def _import_rows(glossary_id: UUID, rows: list[list[str]]) -> dict:
    if not rows:
        raise JobError("ERR_GLOSSARY_IMPORT", "The uploaded file contains no rows.")

    header_raw = [col.strip().lower() for col in rows[0]]
    aliases = {
        "source": "source_term",
        "source_term": "source_term",
        "源词": "source_term",
        "术语": "source_term",
        "target": "target_term",
        "target_term": "target_term",
        "译法": "target_term",
        "目标词": "target_term",
        "priority": "priority",
        "优先级": "priority",
        "case_sensitive": "case_sensitive",
        "区分大小写": "case_sensitive",
        "notes": "notes",
        "note": "notes",
        "备注": "notes",
    }
    col_map: dict[str, int] = {}
    for idx, col in enumerate(header_raw):
        mapped = aliases.get(col)
        if mapped and mapped not in col_map:
            col_map[mapped] = idx

    has_header = "source_term" in col_map and "target_term" in col_map
    data_rows = rows[1:] if has_header else rows
    if not has_header:
        col_map = {"source_term": 0, "target_term": 1, "priority": 2, "case_sensitive": 3, "notes": 4}

    created = 0
    updated = 0
    skipped = 0

    with write_session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        existing_by_norm = {
            t.normalized_source: t
            for t in session.exec(
                select(GlossaryTerm).where(GlossaryTerm.glossary_id == glossary_id)
            )
        }
        now = now_ms()
        for row in data_rows:
            src_idx = col_map["source_term"]
            tgt_idx = col_map["target_term"]
            raw_src = row[src_idx] if src_idx < len(row) else ""
            raw_tgt = row[tgt_idx] if tgt_idx < len(row) else ""
            src = unicodedata.normalize("NFKC", raw_src).strip()
            tgt = unicodedata.normalize("NFKC", raw_tgt).strip()
            if not src or not tgt:
                skipped += 1
                continue

            prio = 100
            if "priority" in col_map and col_map["priority"] < len(row):
                raw_prio = row[col_map["priority"]].strip()
                if raw_prio:
                    try:
                        prio = int(float(raw_prio))
                    except ValueError:
                        prio = 100

            case_sens = False
            if "case_sensitive" in col_map and col_map["case_sensitive"] < len(row):
                case_sens = _parse_bool(row[col_map["case_sensitive"]])

            notes = None
            if "notes" in col_map and col_map["notes"] < len(row):
                notes = row[col_map["notes"]].strip() or None

            norm_src = normalize_term(src, case_sensitive=False)
            existing = existing_by_norm.get(norm_src)
            if existing is not None:
                existing.source_term = src
                existing.target_term = tgt
                existing.priority = prio
                existing.case_sensitive = case_sens
                existing.notes = notes
                existing.updated_at = now
                session.add(existing)
                updated += 1
            else:
                term = GlossaryTerm(
                    glossary_id=glossary_id,
                    source_term=src,
                    normalized_source=norm_src,
                    target_term=tgt,
                    priority=prio,
                    case_sensitive=case_sens,
                    notes=notes,
                    created_at=now,
                    updated_at=now,
                )
                session.add(term)
                existing_by_norm[norm_src] = term
                created += 1

        if created or updated:
            _bump_glossary_version(session, glossary)
        session.flush()
        return {
            "imported": created + updated,
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "version": glossary.version,
        }


def import_terms_file(glossary_id: UUID, filename: str | None, data: bytes) -> dict:
    ext = (filename or "").lower().rsplit(".", 1)[-1]
    if ext == "xlsx":
        try:
            rows = read_xlsx_rows(data)
        except Exception as exc:
            raise JobError("ERR_GLOSSARY_IMPORT", f"Invalid XLSX file: {exc}") from exc
        return _import_rows(glossary_id, rows)

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("gbk")
        except UnicodeDecodeError as exc:
            raise JobError(
                "ERR_GLOSSARY_IMPORT", "Could not decode CSV file as UTF-8 or GBK."
            ) from exc
    reader = csv.reader(io.StringIO(text))
    rows = [list(row) for row in reader]
    return _import_rows(glossary_id, rows)


def export_terms_file(glossary_id: UUID, fmt: str) -> tuple[bytes, str, str]:
    normalized = fmt.lower().strip()
    if normalized not in ("csv", "xlsx"):
        raise JobError("ERR_GLOSSARY_EXPORT", f"Unsupported glossary export format: {fmt}")

    with Session(get_engine()) as session:
        glossary = session.get(Glossary, glossary_id)
        if glossary is None:
            raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        terms = list(
            session.exec(
                select(GlossaryTerm)
                .where(GlossaryTerm.glossary_id == glossary_id)
                .order_by(GlossaryTerm.priority.desc(), GlossaryTerm.id)
            )
        )

    rows: list[list[str]] = [
        ["source_term", "target_term", "priority", "case_sensitive", "notes"]
    ]
    for term in terms:
        rows.append(
            [
                term.source_term,
                term.target_term,
                str(term.priority),
                "true" if term.case_sensitive else "false",
                term.notes or "",
            ]
        )

    safe_name = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", glossary.name).strip("._") or "glossary"
    if normalized == "xlsx":
        return (
            write_xlsx_rows(rows),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            f"{safe_name}.xlsx",
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(rows)
    return (
        buf.getvalue().encode("utf-8-sig"),
        "text/csv; charset=utf-8",
        f"{safe_name}.csv",
    )


def translation_and_glossary_metrics(
    session: Session | None = None, team_id: UUID = LEGACY_TEAM_ID
) -> dict:
    if session is None:
        with Session(get_engine()) as managed:
            return translation_and_glossary_metrics(managed, team_id)

    translations = session.exec(select(Translation).join(Job, Job.id == Translation.job_id).where(Job.team_id == team_id)).all()
    total_translations = len(translations)
    failed_translations = sum(1 for t in translations if t.status == "FAILED")
    failure_rate = (
        round(failed_translations / total_translations, 4)
        if total_translations
        else 0.0
    )

    hits = session.exec(select(GlossaryHit).join(Job, Job.id == GlossaryHit.job_id).where(Job.team_id == team_id)).all()
    total_expected = len(hits)
    total_matched = sum(1 for h in hits if h.matched)
    total_violations = total_expected - total_matched
    consistency_rate = (
        round(total_matched / total_expected, 4) if total_expected else 1.0
    )

    lang_map: dict[str, dict] = {}
    for t in translations:
        entry = lang_map.setdefault(
            t.target_lang,
            {"target_lang": t.target_lang, "total": 0, "failed": 0, "expected": 0, "matched": 0},
        )
        entry["total"] += 1
        if t.status == "FAILED":
            entry["failed"] += 1
        entry["expected"] += t.expected_term_count
        entry["matched"] += t.hit_term_count
    by_target_lang = [
        {
            **entry,
            "consistency_rate": round(entry["matched"] / entry["expected"], 4)
            if entry["expected"]
            else 1.0,
        }
        for entry in sorted(lang_map.values(), key=lambda x: x["target_lang"])
    ]

    glossaries = {g.id: g for g in session.exec(select(Glossary).where(Glossary.team_id == team_id)).all()}
    glossary_map: dict[str, dict] = {}
    term_violations: dict[tuple[str, str], dict] = {}
    for h in hits:
        g = glossaries.get(h.glossary_id)
        gid = str(h.glossary_id)
        g_entry = glossary_map.setdefault(
            gid,
            {
                "glossary_id": gid,
                "name": g.name if g else gid,
                "version": g.version if g else 0,
                "expected": 0,
                "matched": 0,
                "violations": 0,
            },
        )
        g_entry["expected"] += 1
        if h.matched:
            g_entry["matched"] += 1
        else:
            g_entry["violations"] += 1

        t_key = (h.source_term, h.expected_target)
        t_entry = term_violations.setdefault(
            t_key,
            {
                "source_term": h.source_term,
                "expected_target": h.expected_target,
                "total": 0,
                "matched": 0,
                "violations": 0,
            },
        )
        t_entry["total"] += 1
        if h.matched:
            t_entry["matched"] += 1
        else:
            t_entry["violations"] += 1

    by_glossary = [
        {
            **entry,
            "consistency_rate": round(entry["matched"] / entry["expected"], 4)
            if entry["expected"]
            else 1.0,
        }
        for entry in glossary_map.values()
    ]
    top_violated = sorted(
        [t for t in term_violations.values() if t["violations"] > 0],
        key=lambda x: (-x["violations"], -x["total"]),
    )[:10]

    return {
        "total_translations": total_translations,
        "failed_translations": failed_translations,
        "translation_failure_rate": failure_rate,
        "total_expected_terms": total_expected,
        "total_matched_terms": total_matched,
        "total_violations": total_violations,
        "glossary_consistency_rate": consistency_rate,
        "by_target_lang": by_target_lang,
        "by_glossary": by_glossary,
        "top_violated_terms": top_violated,
    }


def get_job_terminology(job_id: UUID, *, team_id: UUID = LEGACY_TEAM_ID) -> dict:
    from .terminology import get_job_terminology as _impl

    return _impl(job_id, team_id=team_id)


def extract_job_terminology(job_id: UUID, **kwargs) -> dict:
    from .terminology import extract_job_terminology as _impl

    return _impl(job_id, **kwargs)


def update_job_terminology(job_id: UUID, **kwargs) -> dict:
    from .terminology import update_job_terminology as _impl

    return _impl(job_id, **kwargs)


def confirm_job_terminology(job_id: UUID, **kwargs) -> dict:
    from .terminology import confirm_job_terminology as _impl

    return _impl(job_id, **kwargs)
