"""Evaluate P3 translation quality, glossary consistency, cache hit rate, and failure rate on Eval Set v1 (10 meetings, 120 sentences)."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from alembic import command
from alembic.config import Config
from sqlmodel import Session, select

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.db import session as db_session
from app.db.jobs import GlossaryHit, Job, JobStatus, JobType, MediaAsset, TranscriptSegment
from app.db.session import get_engine, write_session
from app.pipeline.translator import TRANSLATION_PROMPT_VERSION
from app.providers.llm import get_llm_provider
from app.services import exports as export_service
from app.services import glossaries as glossary_service
from app.services import translations as translation_service
from app.services.job_state import JobError

FIXTURE_PATH = ROOT / "scripts" / "fixtures" / "eval_v1.json"


class BaselineEvalLLM:
    """Deterministic LLM stub exercising JSON validation, retry recovery, and reference compliance."""

    def __init__(self, lookup: dict[str, str]) -> None:
        self._lookup = lookup
        self._calls = 0

    def chat(self, messages: list[dict[str, str]], *, max_tokens: int) -> str:
        self._calls += 1
        user_msg = messages[0]["content"]
        # Simulate occasional malformed JSON on first attempt (every 20th call) to test retry recovery.
        if len(messages) == 1 and self._calls % 20 == 0:
            return "Sure, here is the translation without json wrapper"

        for src, ref in self._lookup.items():
            if f"CURRENT segment to translate: {src}" in user_msg:
                return json.dumps({"translation": ref}, ensure_ascii=False)
        return json.dumps({"translation": "Translated segment."}, ensure_ascii=False)


def run_eval(*, live: bool, fixture_path: Path, output: Path | None,
             review_output: Path | None = None) -> dict:
    dataset = json.loads(fixture_path.read_text(encoding="utf-8"))
    meetings = dataset["meetings"]

    reference_lookup: dict[str, str] = {}
    for mtg in meetings:
        for item in mtg["sentences"]:
            reference_lookup[item["source"]] = item["reference"]

    with tempfile.TemporaryDirectory(prefix="mediascribe-eval-") as tmpdir:
        tmp = Path(tmpdir)
        orig_db = settings.db_path
        orig_data = settings.data_dir
        orig_database_url = settings.database_url
        orig_sqlite_for_tools = db_session._sqlite_for_tools
        settings.db_path = tmp / "eval.sqlite3"
        settings.database_url = None
        db_session._sqlite_for_tools = True
        settings.data_dir = tmp
        get_engine.cache_clear()
        try:
            command.upgrade(Config(str(BACKEND_DIR / "alembic.ini")), "head")
            provider = get_llm_provider() if live else BaselineEvalLLM(reference_lookup)

            t0 = perf_counter()
            meeting_reports = []
            review_rows = []
            model = settings.llm_model if live else "eval-baseline-v1"
            first_job_id = None
            first_target_lang = None
            first_glossary_id = None

            for idx, mtg in enumerate(meetings):
                g = glossary_service.create_glossary(
                    name=f"{mtg['id']}-{mtg['title']}",
                    source_lang=mtg["source_lang"],
                    target_lang=mtg["target_lang"],
                    description=mtg["summary"],
                )
                for term in mtg["glossary"]:
                    glossary_service.add_or_upsert_term(
                        glossary_service.UUID(g["id"]),
                        source_term=term["source_term"],
                        target_term=term["target_term"],
                        priority=term.get("priority", 100),
                    )

                with write_session(get_engine()) as session:
                    asset = MediaAsset(
                        filename=f"{mtg['id']}.mp4",
                        storage_path=str(tmp / f"{mtg['id']}.mp4"),
                        size_bytes=1024,
                        sha256=f"eval-{mtg['id']}",
                    )
                    session.add(asset)
                    session.flush()
                    job = Job(
                        asset_id=asset.id,
                        type=JobType.LOCALIZE,
                        language=mtg["source_lang"],
                        target_langs=[mtg["target_lang"]],
                        glossary_id=glossary_service.UUID(g["id"]),
                        idempotency_key=f"eval-{mtg['id']}",
                        status=JobStatus.DONE,
                        stage=JobStatus.DONE,
                        progress=100,
                        segment_count=len(mtg["sentences"]),
                        title=mtg["title"],
                        summary_markdown=mtg["summary"],
                    )
                    session.add(job)
                    session.flush()
                    for pos, sent in enumerate(mtg["sentences"]):
                        session.add(
                            TranscriptSegment(
                                job_id=job.id,
                                position=pos,
                                start_ms=pos * 3000,
                                end_ms=pos * 3000 + 2600,
                                text=sent["source"],
                                lines=[sent["source"]],
                                words=[],
                            )
                        )
                    job_id = job.id

                res = translation_service.translate_job(
                    job_id,
                    target_lang=mtg["target_lang"],
                    glossary_id=glossary_service.UUID(g["id"]),
                    llm_provider=provider,
                    model_name=model,
                )
                if review_output:
                    with Session(get_engine()) as session:
                        segments = session.exec(
                            select(TranscriptSegment)
                            .where(TranscriptSegment.job_id == job_id)
                            .order_by(TranscriptSegment.position)
                        ).all()
                        misses = session.exec(select(GlossaryHit).where(
                            GlossaryHit.job_id == job_id, GlossaryHit.matched.is_(False)
                        )).all()
                        missed_terms = {}
                        for miss in misses:
                            missed_terms.setdefault(miss.segment_id, []).append({
                                "source": miss.source_term, "expected": miss.expected_target,
                            })
                        matched_by_id = {row["segment_id"]: row for row in res["items"]}
                        for segment, sentence in zip(segments, mtg["sentences"], strict=True):
                            translation = matched_by_id[segment.id]
                            review_rows.append({
                                "id": f"{mtg['id']}-{segment.position + 1:02}",
                                "source": sentence["source"], "reference": sentence["reference"],
                                "candidate": translation["translated_text"], "status": translation["status"],
                                "terms_expected": translation["expected_term_count"],
                                "missed_terms": missed_terms.get(segment.id, []),
                            })
                if idx == 0:
                    first_job_id = job_id
                    first_target_lang = mtg["target_lang"]
                    first_glossary_id = glossary_service.UUID(g["id"])

                meeting_reports.append(
                    {
                        "id": mtg["id"],
                        "title": mtg["title"],
                        "sentences": res["total"],
                        "translated": res["translated"],
                        "failed": res["failed"],
                        "expected_terms": res["expected_terms"],
                        "hit_terms": res["hit_terms"],
                        "consistency_rate": res["consistency_rate"],
                    }
                )

            # Verify translation cache hit on re-run of first meeting.
            cached_rerun = translation_service.translate_job(
                first_job_id,
                target_lang=first_target_lang,
                glossary_id=first_glossary_id,
                llm_provider=provider,
                model_name=model,
            )

            # Verify bilingual subtitle export works on first meeting.
            bilingual_exports = {}
            for fmt in ("srt", "vtt", "ass"):
                try:
                    rec, path = export_service.create_export(
                        first_job_id, fmt, lang=first_target_lang, bilingual=True
                    )
                    bilingual_exports[fmt] = {
                        "filename": rec["filename"],
                        "size_bytes": rec["size_bytes"],
                        "exists": path.is_file(),
                    }
                except JobError as error:
                    bilingual_exports[fmt] = {"exists": False, "error_code": error.code}

            elapsed_ms = round((perf_counter() - t0) * 1000, 2)
            agg = glossary_service.translation_and_glossary_metrics()

            report = {
                "dataset_version": dataset["version"],
                "mode": "live" if live else "baseline",
                "model": model,
                "prompt_version": TRANSLATION_PROMPT_VERSION,
                "meetings_count": len(meetings),
                "sentences_count": sum(m["sentences"] for m in meeting_reports),
                "elapsed_ms": elapsed_ms,
                "total_translations": agg["total_translations"],
                "failed_translations": agg["failed_translations"],
                "translation_failure_rate": agg["translation_failure_rate"],
                "total_expected_terms": agg["total_expected_terms"],
                "total_matched_terms": agg["total_matched_terms"],
                "total_violations": agg["total_violations"],
                "glossary_consistency_rate": agg["glossary_consistency_rate"],
                "cache_rerun_hits": cached_rerun["cache_hits"],
                "bilingual_exports": bilingual_exports,
                "meetings": meeting_reports,
            }
        finally:
            get_engine().dispose()
            get_engine.cache_clear()
            settings.db_path = orig_db
            settings.data_dir = orig_data
            settings.database_url = orig_database_url
            db_session._sqlite_for_tools = orig_sqlite_for_tools

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if output:
        output.write_text(rendered, encoding="utf-8")
    if review_output:
        review_output.write_text(json.dumps(review_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(rendered)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Call configured LLM endpoint instead of offline baseline.")
    parser.add_argument("--fixture", type=Path, default=FIXTURE_PATH)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--review-output", type=Path, help="Save source, reference and candidate per sentence for review.")
    args = parser.parse_args()

    report = run_eval(live=args.live, fixture_path=args.fixture, output=args.output, review_output=args.review_output)
    if (
        report["meetings_count"] < 10
        or report["sentences_count"] < 120
        or report["glossary_consistency_rate"] < 0.95
        or report["translation_failure_rate"] >= 0.02
        or not all(record["exists"] for record in report["bilingual_exports"].values())
    ):
        sys.exit(1)


if __name__ == "__main__":
    main()
