from __future__ import annotations

import hashlib
import logging
import shutil
import uuid

from fastapi import HTTPException
from sqlalchemy import delete
from sqlmodel import Session, select

from ..models import (
    Feedback,
    Meeting,
    MeetingChunk,
    MeetingGone,
    MeetingSection,
    MeetingTombstone,
)

from .assets import meeting_directory

LOGGER = logging.getLogger(__name__)

VALID_SUMMARY_MODES = {"briefing", "essence", "recap", "narrative", "minutes"}


def is_valid_summary_length(length_str: str | None) -> bool:
    """Validates the summary_length parameter."""
    if length_str is None:
        return True
    return length_str in VALID_SUMMARY_MODES


def _build_live_transcript(db: Session, meeting_id: uuid.UUID) -> str:
    mtg = db.get(Meeting, meeting_id)
    if not mtg:
        return ""
    max_chunk_count = mtg.received_chunks
    if mtg.final_received and mtg.expected_chunks is not None:
        max_chunk_count = mtg.expected_chunks
    all_meeting_chunks = db.exec(
        select(MeetingChunk)
        .where(MeetingChunk.meeting_id == meeting_id)
        .order_by(MeetingChunk.chunk_index)
    ).all()
    chunks_map = {chunk.chunk_index: chunk for chunk in all_meeting_chunks}
    display_texts = []
    for i in range(max_chunk_count):
        chunk = chunks_map.get(i)
        if chunk and chunk.text is not None:
            display_texts.append(chunk.text)
        else:
            display_texts.append("[...]")
    return " ".join(display_texts).strip()


def _os_family(user_agent: str | None) -> str | None:
    """
    Reduce a User-Agent to the one thing the dashboard ever reads from it.

    A full UA string is a fingerprint: browser build, OS version, device model.
    Nothing here needs any of that, so nothing here keeps it. Idempotent, so
    it can be run over rows that already hold a family name.
    """
    if not user_agent:
        return None
    ua = user_agent.lower()
    if "iphone" in ua or "ipad" in ua:
        return "iPhone"
    if "android" in ua:
        return "Android"
    if "windows" in ua:
        return "Windows"
    if "macintosh" in ua or ua == "mac":
        return "Mac"
    if "linux" in ua:
        return "Linux"
    return "Other"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _entomb(db: Session, mtg: Meeting, reason: str) -> None:
    """
    Delete a meeting's content, keep its identity.

    Everything that made it readable goes: audio, chunks, transcript, summary,
    feedback, sections. What remains is a marker so anyone still holding the
    link is told what happened rather than shown a bare 404.
    """
    mid = mtg.id
    mtg_dir = meeting_directory(mid)
    if mtg_dir.exists() and mtg_dir.is_dir():
        shutil.rmtree(mtg_dir, ignore_errors=True)

    db.exec(delete(MeetingChunk).where(MeetingChunk.meeting_id == mid))
    db.exec(delete(Feedback).where(Feedback.meeting_id == mid))
    db.exec(delete(MeetingSection).where(MeetingSection.meeting_id == mid))

    if not db.get(MeetingTombstone, mid):
        db.add(
            MeetingTombstone(
                id=mid, team_id=mtg.team_id, title=mtg.title, started_at=mtg.started_at, reason=reason
            )
        )
    db.delete(mtg)
    db.commit()
    LOGGER.info("Meeting %s removed (%s); tombstone kept.", mid, reason)


def _gone(db: Session, mid: uuid.UUID, team_id: uuid.UUID) -> None:
    """Raise 410 with the tombstone's details, if there is one. Else 404."""
    stone = db.get(MeetingTombstone, mid)
    if not stone or stone.team_id != team_id:
        raise HTTPException(404, "Meeting not found")
    raise HTTPException(
        status_code=410,
        detail=MeetingGone(
            id=stone.id,
            title=stone.title,
            started_at=stone.started_at,
            removed_at=stone.removed_at,
            reason=stone.reason,
        ).model_dump(mode="json"),
    )
