import hashlib
import json
import logging
import math
import re
from dataclasses import asdict, dataclass
from itertools import zip_longest
from threading import Lock
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, or_
from sqlmodel import Session, col, func, select

from ..db.jobs import Job, JobStatus, MediaAsset, TranscriptSegment
from ..db.knowledge import KnowledgeChunk, KnowledgeDocument
from ..db.session import get_engine, read_snapshot, write_session
from ..db.teams import TeamMember
from ..models import Meeting, MeetingChunk
from ..providers.embeddings import EmbeddingProvider, get_embedding_provider, terms
from ..providers.llm import LLMError
from .usage import usage_scope

LOGGER = logging.getLogger(__name__)
INDEX_BATCH = 6
MAX_CHARS = 400
_index_lock = Lock()


@dataclass(frozen=True)
class SourceRef:
    kind: Literal["job", "meeting"]
    id: UUID

    @property
    def column(self):
        return (
            KnowledgeDocument.job_id
            if self.kind == "job"
            else KnowledgeDocument.meeting_id
        )

    def resource(self) -> dict:
        return {"job_id" if self.kind == "job" else "meeting_id": self.id}


@dataclass(frozen=True)
class PassageSpan:
    offset: int
    length: int
    start_ms: int | None
    end_ms: int | None
    segment_id: int | None


@dataclass(frozen=True)
class Passage:
    text: str
    start_ms: int | None = None
    end_ms: int | None = None
    segment_id: int | None = None
    section: str = "transcript"
    spans: tuple[PassageSpan, ...] = ()


def _eligible_jobs(team_id: UUID):
    return select(Job.id).where(
        Job.team_id == team_id,
        Job.status == JobStatus.DONE,
        col(Job.parent_job_id).is_(None),
    )


def _eligible_meetings(team_id: UUID):
    bridged = select(Job.meeting_id).where(
        Job.team_id == team_id,
        Job.status == JobStatus.DONE,
        col(Job.meeting_id).is_not(None),
    )
    return select(Meeting.id).where(
        Meeting.team_id == team_id,
        Meeting.done.is_(True),
        col(Meeting.id).not_in(bridged),
    )


def eligible(db: Session, team_id: UUID, source: SourceRef) -> bool:
    if source.kind == "job":
        return (
            db.exec(_eligible_jobs(team_id).where(Job.id == source.id)).first()
            is not None
        )
    return (
        db.exec(_eligible_meetings(team_id).where(Meeting.id == source.id)).first()
        is not None
    )


def _clean(text: str | None) -> str:
    return re.sub(r"[ \t]+", " ", (text or "").strip())


def _meeting_passages(db: Session, meeting: Meeting) -> list[Passage]:
    recorded = db.exec(
        select(MeetingChunk)
        .where(MeetingChunk.meeting_id == meeting.id)
        .order_by(MeetingChunk.chunk_index, MeetingChunk.id)
    ).all()
    result = []
    offset = 0.0
    for position, row in enumerate(recorded):
        if (
            row.chunk_index != position
            or not row.audio_seconds
            or not math.isfinite(row.audio_seconds)
            or row.audio_seconds < 0
        ):
            return [Passage(_clean(meeting.transcript_text))]
        try:
            segments = json.loads(row.segments_json or "[]")
            if not segments and row.text:
                return [Passage(_clean(meeting.transcript_text))]
            for seg in segments:
                start, end, text = (
                    float(seg["start"]),
                    float(seg["end"]),
                    _clean(seg["text"]),
                )
                if not 0 <= start < end <= row.audio_seconds + 0.2 or not text:
                    return [Passage(_clean(meeting.transcript_text))]
                result.append(
                    Passage(
                        text,
                        round((offset + start) * 1000),
                        round((offset + end) * 1000),
                    )
                )
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return [Passage(_clean(meeting.transcript_text))]
        offset += row.audio_seconds
    return result or [Passage(_clean(meeting.transcript_text))]


def _pieces(text: str):
    stripped = _clean(text)
    while len(stripped) > MAX_CHARS:
        prefix = stripped[:MAX_CHARS]
        boundary = max(
            prefix.rfind(mark, 195)
            for mark in ("。", "！", "？", "\n", ";", "；", ". ", " ")
        )
        offset = boundary + 1 if boundary >= 195 else MAX_CHARS
        yield stripped[:offset].strip()
        stripped = stripped[offset:].lstrip()
    if stripped:
        yield stripped


def _coalesce(rows: list[Passage], section: str) -> list[Passage]:
    result: list[Passage] = []
    current: Passage | None = None
    for row in rows:
        for part in _pieces(row.text):
            can_join = current and len(current.text) + len(part) + 1 <= MAX_CHARS
            if can_join:
                span = PassageSpan(
                    len(current.text) + 1,
                    len(part),
                    row.start_ms,
                    row.end_ms,
                    row.segment_id,
                )
                current = Passage(
                    current.text + "\n" + part,
                    current.start_ms,
                    row.end_ms,
                    current.segment_id,
                    section,
                    (*current.spans, span),
                )
            else:
                if current:
                    result.append(current)
                span = PassageSpan(
                    0, len(part), row.start_ms, row.end_ms, row.segment_id
                )
                current = Passage(
                    part, row.start_ms, row.end_ms, row.segment_id, section, (span,)
                )
    if current:
        result.append(current)
    return result


@dataclass(frozen=True)
class SourceContent:
    title: str
    passages: list[Passage]

    @property
    def fingerprint(self) -> str:
        content = json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(content.encode()).hexdigest()


def _read_source(db: Session, team_id: UUID, source: SourceRef) -> SourceContent | None:
    if not eligible(db, team_id, source):
        return None
    if source.kind == "job":
        job = db.get(Job, source.id)
        meeting = db.get(Meeting, job.meeting_id) if job.meeting_id else None
        title = meeting.title if meeting else job.title
        if not title:
            asset = db.get(MediaAsset, job.asset_id)
            title = asset.filename if asset else "Media transcript"
        summary = job.summary_markdown if meeting is None else meeting.summary_markdown
        raw = [
            Passage(row.text, row.start_ms, row.end_ms, row.id)
            for row in db.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job.id)
                .order_by(TranscriptSegment.position)
            )
        ]
    else:
        meeting = db.get(Meeting, source.id)
        title, summary = meeting.title, meeting.summary_markdown
        raw = _meeting_passages(db, meeting)
    return SourceContent(
        title,
        _coalesce(raw, "transcript") + _coalesce([Passage(summary or "")], "summary"),
    )


def _pending(db: Session, team_id: UUID, key: str, limit: int) -> list[SourceRef]:
    jobs = db.exec(
        _eligible_jobs(team_id)
        .outerjoin(KnowledgeDocument, KnowledgeDocument.job_id == Job.id)
        .where(
            or_(
                col(KnowledgeDocument.id).is_(None),
                KnowledgeDocument.embedding_key != key,
            )
        )
        .order_by(col(KnowledgeDocument.id).is_not(None), Job.created_at, Job.id)
        .limit(limit)
    ).all()
    meetings = db.exec(
        _eligible_meetings(team_id)
        .outerjoin(KnowledgeDocument, KnowledgeDocument.meeting_id == Meeting.id)
        .where(
            or_(
                col(KnowledgeDocument.id).is_(None),
                KnowledgeDocument.embedding_key != key,
            )
        )
        .order_by(
            col(KnowledgeDocument.id).is_not(None), Meeting.started_at, Meeting.id
        )
        .limit(limit)
    ).all()
    refs = []
    for job, meeting in zip_longest(jobs, meetings):
        if job:
            refs.append(SourceRef("job", job))
        if meeting:
            refs.append(SourceRef("meeting", meeting))
    return refs[:limit]


def _save_source(
    team_id: UUID, source: SourceRef, provider: EmbeddingProvider
) -> tuple[bool, bool]:
    with read_snapshot(get_engine()) as db:
        snapshot = _read_source(db, team_id, source)
    if snapshot is None:
        return False, False
    values = [f"{snapshot.title}\n{passage.text}" for passage in snapshot.passages]
    embedded: list[bytes] = []
    embedding_failed = False
    try:
        with usage_scope(team_id, "KB_INDEX", **source.resource()):
            for start in range(0, len(values), 32):
                embedded.extend(provider.embed(values[start : start + 32]))
        if len(embedded) != len(values):
            raise LLMError("Embedding response count differs from the chunk count.")
    except LLMError:
        # Preserve keyword search during an embedding outage and retry vectors on the next sync.
        embedded = [b""] * len(values)
        embedding_failed = True
    embedding_key = "keyword-only" if embedding_failed else provider.key
    with write_session(get_engine()) as db:
        current = _read_source(db, team_id, source)
        if current is None or current.fingerprint != snapshot.fingerprint:
            return False, embedding_failed
        existing = db.exec(
            select(KnowledgeDocument).where(
                KnowledgeDocument.team_id == team_id,
                source.column == source.id,
            )
        ).first()
        if (
            existing
            and existing.fingerprint == snapshot.fingerprint
            and (existing.embedding_key == embedding_key or embedding_failed)
        ):
            return False, embedding_failed
        if existing:
            db.exec(
                delete(KnowledgeDocument).where(KnowledgeDocument.id == existing.id)
            )
        document = KnowledgeDocument(
            team_id=team_id,
            title=snapshot.title,
            fingerprint=snapshot.fingerprint,
            embedding_key=embedding_key,
            **source.resource(),
        )
        db.add(document)
        db.flush()
        db.add_all(
            [
                KnowledgeChunk(
                    document_id=document.id,
                    embedding=vector,
                    terms=" ".join(terms(value)),
                    **asdict(passage),
                )
                for value, passage, vector in zip(
                    values, snapshot.passages, embedded, strict=True
                )
            ]
        )
    return True, embedding_failed


def sync_workspace(team_id: UUID, limit: int = INDEX_BATCH) -> dict:
    if not _index_lock.acquire(blocking=False):
        return {"indexed": 0, "failed": 0, "busy": True}
    try:
        provider = get_embedding_provider()
        with Session(get_engine()) as db:
            refs = _pending(db, team_id, provider.key, limit)
        updated = failed = 0
        for source in refs:
            written, embedding_failed = _save_source(team_id, source, provider)
            updated += int(written)
            if embedding_failed:
                failed += 1
                LOGGER.warning(
                    "Knowledge vectors unavailable for workspace %s, %s %s",
                    team_id,
                    source.kind,
                    source.id,
                )
        return {"indexed": updated, "failed": failed, "busy": False}
    finally:
        _index_lock.release()


def sync_workspaces() -> None:
    with Session(get_engine()) as db:
        teams = db.exec(select(TeamMember.team_id).distinct()).all()
    for team in teams:
        sync_workspace(team)


def index_status(team_id: UUID) -> dict:
    provider = get_embedding_provider()
    with read_snapshot(get_engine()) as db:
        total = sum(
            db.scalar(select(func.count()).select_from(query.subquery())) or 0
            for query in (_eligible_jobs(team_id), _eligible_meetings(team_id))
        )
        scoped_docs = select(func.count(KnowledgeDocument.id)).where(
            KnowledgeDocument.team_id == team_id
        )
        doc_count = db.scalar(scoped_docs) or 0
        vectors_ready = (
            db.scalar(
                scoped_docs.where(KnowledgeDocument.embedding_key == provider.key)
            )
            or 0
        )
        chunks = (
            db.scalar(
                select(func.count(KnowledgeChunk.id))
                .join(
                    KnowledgeDocument,
                    KnowledgeDocument.id == KnowledgeChunk.document_id,
                )
                .where(KnowledgeDocument.team_id == team_id)
            )
            or 0
        )
    return {
        "eligible_sources": total,
        "indexed_sources": doc_count,
        "chunks": chunks,
        "pending_sources": max(0, total - vectors_ready),
        "embedding": provider.key.split(":")[0],
    }
