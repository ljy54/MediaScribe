import datetime as dt
import logging
import shutil
import sqlite3
from pathlib import Path

from sqlalchemy import delete
from sqlmodel import Session, select

from ..config import settings
from ..db.jobs import RUNNING, Job, JobStatus
from ..db.session import get_engine
from ..models import Feedback, Meeting, MeetingChunk, MeetingSection, MeetingTombstone
from ..pipeline.legacy import (
    finalize_meeting_processing,
    get_executor,
    process_transcription_and_summary,
)
from .assets import meeting_directory

LOGGER = logging.getLogger(__name__)
RETENTION_DAYS = 365


def sweep_expired_shares() -> None:
    """
    Take down share links whose window has closed, and forget old tombstones.

    A published meeting is a copy: the browser that made it still has the
    original, and everyone who opened the link in time took their own. So this
    removes content without removing anything that only existed here — which is
    exactly the promise the share sheet makes when it names a date.

    Tombstones outlive the content by 90 days so that "this was made private"
    is still explainable to someone who comes back late. After that it really
    is a 404.
    """
    engine = get_engine()
    now = dt.datetime.utcnow()

    try:
        with Session(engine) as db:
            due = db.exec(
                select(Meeting).where(
                    Meeting.expires_at.is_not(None), Meeting.expires_at <= now
                )
            ).all()
            for mtg in due:
                shutil.rmtree(meeting_directory(mtg.id), ignore_errors=True)
                for chunk in db.exec(
                    select(MeetingChunk).where(MeetingChunk.meeting_id == mtg.id)
                ).all():
                    if chunk.path:
                        Path(chunk.path).unlink(missing_ok=True)
                db.exec(delete(MeetingChunk).where(MeetingChunk.meeting_id == mtg.id))
                db.exec(delete(Feedback).where(Feedback.meeting_id == mtg.id))
                db.exec(
                    delete(MeetingSection).where(MeetingSection.meeting_id == mtg.id)
                )
                if not db.get(MeetingTombstone, mtg.id):
                    db.add(
                        MeetingTombstone(
                            id=mtg.id,
                            team_id=mtg.team_id,
                            title=mtg.title,
                            started_at=mtg.started_at,
                            reason="expired",
                        )
                    )
                db.delete(mtg)
                LOGGER.info("Share for meeting %s expired; content removed.", mtg.id)

            cutoff = now - dt.timedelta(days=90)
            stale = db.exec(
                select(MeetingTombstone).where(MeetingTombstone.removed_at < cutoff)
            ).all()
            for stone in stale:
                db.delete(stone)
            if due or stale:
                db.commit()
                LOGGER.info(
                    "Share sweep: %d expired, %d tombstone(s) forgotten.",
                    len(due),
                    len(stale),
                )
    except Exception:
        LOGGER.exception("Share expiry sweep failed.")


def purge_old_meetings() -> None:
    """
    Forget meetings recorded in cloud mode once they are a year old.

    A recording sent to the server holds other people's words, and the person
    who pressed record is rarely the only one in it. Keeping that forever was
    never a promise anyone made; it was the absence of a decision. This is the
    decision: audio, transcript, summary, feedback and sections all go, and a
    tombstone explains why to anyone who still holds the link.

    Only `origin == 'recorded'` is touched. A published copy of a local meeting
    has its own clock (`expires_at`, swept separately), and "until I take it
    back" is what the share sheet offered — so that promise is kept.
    """
    engine = get_engine()
    cutoff = dt.datetime.utcnow() - dt.timedelta(days=RETENTION_DAYS)

    try:
        with Session(engine) as db:
            due = db.exec(
                select(Meeting).where(
                    Meeting.origin == "recorded",
                    Meeting.started_at < cutoff,
                )
            ).all()
            for mtg in due:
                chunks = db.exec(
                    select(MeetingChunk).where(MeetingChunk.meeting_id == mtg.id)
                ).all()
                for chunk in chunks:
                    if chunk.path:
                        Path(chunk.path).unlink(missing_ok=True)
                shutil.rmtree(meeting_directory(mtg.id), ignore_errors=True)
                db.exec(delete(MeetingChunk).where(MeetingChunk.meeting_id == mtg.id))
                db.exec(delete(Feedback).where(Feedback.meeting_id == mtg.id))
                db.exec(
                    delete(MeetingSection).where(MeetingSection.meeting_id == mtg.id)
                )
                if not db.get(MeetingTombstone, mtg.id):
                    db.add(
                        MeetingTombstone(
                            id=mtg.id,
                            team_id=mtg.team_id,
                            title=mtg.title,
                            started_at=mtg.started_at,
                            reason="retention",
                        )
                    )
                db.delete(mtg)
            if due:
                db.commit()
                LOGGER.info(
                    "Retention: %d meeting(s) older than %d days removed.",
                    len(due),
                    RETENTION_DAYS,
                )
    except Exception:
        LOGGER.exception("Retention purge failed.")


def backup_database() -> None:
    """Nightly backup of the SQLite database with 30-file retention."""
    if settings.database_url:
        LOGGER.warning(
            "Built-in SQLite backup skipped in MySQL mode. "
            "MySQL and media backups must be scheduled externally. See docs/mysql-migration.md."
        )
        return
    db_path = settings.db_path
    backup_dir = db_path.parent / "backups"
    retention_count = 30

    backup_dir.mkdir(exist_ok=True)

    if not db_path.exists():
        LOGGER.error("Database file not found at %s. Skipping backup.", db_path)
        return

    LOGGER.info("Starting nightly database backup...")
    try:
        timestamp = dt.datetime.utcnow().strftime("%Y-%m-%d_%H-%M-%S")
        backup_filename = f"backup_{timestamp}.sqlite3"
        backup_filepath = backup_dir / backup_filename

        source_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        backup_conn = sqlite3.connect(backup_filepath)
        with backup_conn:
            source_conn.backup(backup_conn)
        backup_conn.close()
        source_conn.close()

        LOGGER.info("Backup successful: %s", backup_filename)

        all_backups = sorted(
            [
                f
                for f in backup_dir.iterdir()
                if f.is_file() and f.name.startswith("backup_")
            ],
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        )
        if len(all_backups) > retention_count:
            for f in all_backups[retention_count:]:
                f.unlink()
                LOGGER.info("Deleted old backup: %s", f.name)

        LOGGER.info("Backup and retention policy complete.")
    except Exception as e:
        LOGGER.error("Database backup failed: %s", e, exc_info=True)


def cleanup_stuck_meetings() -> None:
    """
    Finds stuck/inactive meetings and recovers them.
    Re-queues transcription tasks via the module-level executor.
    """
    engine = get_engine()
    STUCK_THRESHOLD_MINUTES = 15
    INACTIVITY_TIMEOUT_MINUTES = 5

    with Session(engine) as db:
        inactivity_threshold = dt.datetime.utcnow() - dt.timedelta(
            minutes=INACTIVITY_TIMEOUT_MINUTES
        )
        inactive_meetings = db.exec(
            select(Meeting).where(
                Meeting.done.is_(False),
                Meeting.final_received.is_(False),
                Meeting.last_activity < inactivity_threshold,
            )
        ).all()

        if inactive_meetings:
            LOGGER.info(
                "Janitor: Found %d inactive, un-finalized meetings. Finalizing them.",
                len(inactive_meetings),
            )
            for mtg in inactive_meetings:
                mtg.final_received = True
                if mtg.expected_chunks is None:
                    mtg.expected_chunks = mtg.received_chunks
                db.add(mtg)
            db.commit()

        stuck_threshold = dt.datetime.utcnow() - dt.timedelta(
            minutes=STUCK_THRESHOLD_MINUTES
        )
        stuck_meetings = db.exec(
            select(Meeting).where(
                Meeting.done.is_(False),
                Meeting.final_received.is_(True),
                Meeting.last_activity < stuck_threshold,
                ~select(Job.id)
                .where(
                    Job.meeting_id == Meeting.id,
                    Job.status.in_((JobStatus.QUEUED, *RUNNING)),
                )
                .exists(),
            )
        ).all()

        if not stuck_meetings:
            return

        LOGGER.info(
            "Janitor: Found %d potentially stuck finalized meetings.",
            len(stuck_meetings),
        )

        for mtg in stuck_meetings:
            unprocessed_chunks = db.exec(
                select(MeetingChunk).where(
                    MeetingChunk.meeting_id == mtg.id, MeetingChunk.text.is_(None)
                )
            ).all()

            if not unprocessed_chunks:
                LOGGER.info(
                    "Janitor: Meeting %s has no unprocessed chunks but isn't done. Re-triggering finalization.",
                    mtg.id,
                )
                finalize_meeting_processing(db, mtg)
                continue

            LOGGER.warning(
                "Meeting %s is stuck. Re-queueing %d chunk(s).",
                mtg.id,
                len(unprocessed_chunks),
            )
            mtg.last_activity = dt.datetime.utcnow()
            db.add(mtg)
            db.commit()

            for chunk in unprocessed_chunks:
                chunk_path = Path(chunk.path)
                if chunk_path.exists():
                    get_executor().submit(
                        process_transcription_and_summary,
                        str(mtg.id),
                        chunk.chunk_index,
                        str(chunk_path.resolve()),
                    )
                else:
                    LOGGER.error(
                        "Janitor: Chunk path %s does not exist. Cannot re-queue.",
                        chunk.path,
                    )
