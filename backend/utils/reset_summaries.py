"""
utils/reset_summaries.py
────────────────────────────────────────────────────────
Clear `summary_markdown` and `done` for every Meeting row
so the next frontend request will trigger regeneration.

Usage
─────
# in project root directory:
docker compose exec backend python /app/utils/reset_summaries.py

"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# ─── locate backend package no matter where script is run ───────────
ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))

from app.db import teams as _team_models  # noqa: F401
from app.db.session import get_engine
from app.models import Meeting  # type: ignore
from sqlmodel import Session, select



# ─── CLI parsing ────────────────────────────────────────────────────
parser = argparse.ArgumentParser(description="Reset all stored summaries.")
parser.add_argument(
    "--dry",
    action="store_true",
    help="Print meetings that would be cleared without writing to the DB.",
)
parser.add_argument("--debug", action="store_true", help="Enable DEBUG-level logging")
args = parser.parse_args()

logging.basicConfig(
    level=logging.DEBUG if args.debug else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("reset_summaries")

# ─── main logic ─────────────────────────────────────────────────────
engine = get_engine()
log.info("Using the configured MySQL database.")

with Session(engine) as db:
    meetings = db.exec(select(Meeting)).all()
    log.info("Fetched %d meetings", len(meetings))

    for m in meetings:
        log.debug(
            "Resetting Meeting %s – done=%s, summary len=%s",
            m.id,
            m.done,
            len(m.summary_markdown or ""),
        )
        m.done = False
        m.summary_markdown = None
        m.final_received = True
        m.summary_task_queued = False 
        if not args.dry:
            db.add(m)

    if args.dry:
        log.info("Dry-run complete. No changes committed.")
    else:
        db.commit()
        log.info("Committed changes. %d meetings reset.", len(meetings))

print(f"Reset {len(meetings)} meetings – next access will trigger re-summary.")
