"""Run the 100-question P5 evaluation against an isolated MediaScribe instance."""

import argparse
import json
import logging
import math
import sys
import tempfile
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.db import session as db_session  # noqa: E402
from app.db.migrations import upgrade  # noqa: E402
from app.db.session import get_engine, write_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Meeting  # noqa: E402
from app.services.knowledge_index import sync_workspace  # noqa: E402
from app.services.knowledge_search import chat_enabled  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import inspect  # noqa: E402

FIXTURE = ROOT / "scripts/fixtures/kb_eval_v2.json"


class StreamTimer:
    def __init__(self):
        self.times: dict[str, float] = {}

    async def __call__(self, scope, receive, send):
        if scope.get("path") != "/api/v1/kb/query":
            await app(scope, receive, send)
            return
        self.times = {}
        start = perf_counter()

        async def observe(message):
            if message["type"] == "http.response.body":
                payload = message.get("body", b"")
                if payload.startswith(b"event: "):
                    event = payload.split(b"\n", 1)[0][7:].decode()
                    self.times.setdefault(event, (perf_counter() - start) * 1000)
            await send(message)

        await app(scope, receive, observe)


def seed(client, corpus):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "knowledge-eval@example.com",
            "password": "isolated-evaluation-password",
            "display_name": "Evaluation",
        },
    )
    response.raise_for_status()
    from uuid import UUID

    team_id = UUID(response.json()["teams"][0]["id"])
    identifiers = {}
    with write_session(get_engine()) as db:
        for source in corpus:
            row = Meeting(
                team_id=team_id,
                title=source["title"],
                done=True,
                final_received=True,
                transcript_text="\n".join(source["transcript"]),
            )
            db.add(row)
            identifiers[source["id"]] = str(row.id)
    result = sync_workspace(team_id, limit=len(corpus))
    if result["failed"] or result["indexed"] != len(corpus):
        raise RuntimeError(f"Could not index the entire evaluation corpus: {result}")
    return identifiers


def run_case(client, timer, case, source_ids):
    response = client.post("/api/v1/kb/query", json={"question": case["question"]})
    response.raise_for_status()
    events: dict[str, list] = {}
    for record in response.text.strip().split("\n\n"):
        if not record.strip():
            continue
        kind, data = record.splitlines()
        events.setdefault(kind[7:], []).append(json.loads(data[6:]))
    candidates = events["sources"][0]["items"]
    claims = events.get("claim", [])
    expected = case["expected"]
    expected_id = source_ids[expected["source"]] if expected else None
    correct = bool(expected) and any(
        expected["answer"].casefold() in claim["text"].casefold() for claim in claims
    )
    evidence = sum(
        bool(expected)
        and claim["citation"]["meeting_id"] == expected_id
        and claim["citation"]["excerpt"].casefold() in expected["evidence"].casefold()
        and expected["answer"].casefold() in claim["citation"]["excerpt"].casefold()
        for claim in claims
    )
    return {
        "question": case["question"],
        "answerable": expected is not None,
        "retrieval_hit": bool(expected)
        and any(
            item["meeting_id"] == expected_id
            and expected["evidence"] in item["excerpt"]
            for item in candidates
        ),
        "answer_match": correct,
        "correct_citations": evidence,
        "citations": len(claims),
        "refused": "refusal" in events,
        "mode": events["done"][0]["mode"],
        "first_sources_ms": timer.times["sources"],
        "first_answer_or_refusal_ms": timer.times["claim" if claims else "refusal"],
        "answer": [claim["text"] for claim in claims],
    }


def summarize(rows):
    def p95(key):
        samples = sorted(row[key] for row in rows)
        return round(samples[math.ceil(0.95 * len(samples)) - 1], 2)

    def ratio(numerator, denominator):
        return round(numerator / denominator, 4) if denominator else None

    answerable = [row for row in rows if row["answerable"]]
    unknown = [row for row in rows if not row["answerable"]]
    return {
        "questions": len(rows),
        "answerable": len(answerable),
        "unanswerable": len(unknown),
        "retrieval_hit_rate": ratio(
            sum(row["retrieval_hit"] for row in answerable), len(answerable)
        ),
        "answer_match_rate": ratio(
            sum(row["answer_match"] for row in answerable), len(answerable)
        ),
        "citation_accuracy": ratio(
            sum(row["correct_citations"] for row in rows),
            sum(row["citations"] for row in rows),
        ),
        "refusal_accuracy": ratio(sum(row["refused"] for row in unknown), len(unknown)),
        "overall_refusal_rate": ratio(sum(row["refused"] for row in rows), len(rows)),
        "first_sources_p95_ms": p95("first_sources_ms"),
        "first_answer_or_refusal_p95_ms": p95("first_answer_or_refusal_ms"),
        "answer_modes": sorted({row["mode"] for row in rows}),
    }


def main():
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Send the synthetic corpus to the configured model endpoints.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the aggregate and per-case evaluation results.",
    )
    parser.add_argument(
        "--mysql",
        action="store_true",
        help="Use the dedicated, empty MySQL database configured by DATABASE_URL.",
    )
    args = parser.parse_args()
    if args.mysql and settings.database_url is None:
        parser.error("--mysql requires DATABASE_URL for an empty evaluation database.")
    if not args.mysql:
        settings.database_url = None
        db_session._sqlite_for_tools = True
    if not args.live:
        settings.kb_answer_mode = "extractive"
        settings.kb_embedding_base_url = None
    elif not chat_enabled():
        parser.error(
            "Configure a chat model and set KB_ANSWER_MODE=auto or model before using --live."
        )
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="mediascribe-kb-eval-") as root:
        settings.data_dir = Path(root)
        settings.db_path = settings.data_dir / "kb.sqlite3"
        get_engine.cache_clear()
        engine = get_engine()
        if args.mysql and inspect(engine).get_table_names():
            parser.error("--mysql requires a fresh database with no existing tables.")
        upgrade(engine)
        timer = StreamTimer()
        try:
            client = TestClient(timer, base_url=settings.frontend_origin)
            source_ids = seed(client, fixture["sources"])
            rows = [
                run_case(client, timer, case, source_ids)
                for case in fixture["questions"]
            ]
            client.close()
        finally:
            engine.dispose()
            get_engine.cache_clear()
    metrics = summarize(rows)
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(
            json.dumps(
                {"metrics": metrics, "cases": rows}, ensure_ascii=False, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
    if args.live and "model" not in metrics["answer_modes"]:
        raise SystemExit(
            "No question received a model response. Check the configured chat endpoint."
        )


if __name__ == "__main__":
    main()
