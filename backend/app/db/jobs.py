from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlmodel import Field, SQLModel

from .tenant import LEGACY_TEAM_ID
from .tenant import now_ms as now_ms  # noqa: PLC0414


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    INGESTING = "INGESTING"
    TRANSCRIBING = "TRANSCRIBING"
    DIARIZING = "DIARIZING"
    SEGMENTING = "SEGMENTING"
    REVIEWING = "REVIEWING"
    TRANSLATING = "TRANSLATING"
    SUMMARIZING = "SUMMARIZING"
    RENDERING = "RENDERING"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


RUNNING = (
    JobStatus.INGESTING,
    JobStatus.TRANSCRIBING,
    JobStatus.DIARIZING,
    JobStatus.SEGMENTING,
    JobStatus.TRANSLATING,
    JobStatus.SUMMARIZING,
    JobStatus.RENDERING,
)
TERMINAL = (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELED)


class JobType(StrEnum):
    TRANSCRIBE = "TRANSCRIBE"
    MEETING = "MEETING"
    LOCALIZE = "LOCALIZE"
    TRANSLATE = "TRANSLATE"
    RENDER = "RENDER"


class MediaAsset(SQLModel, table=True):
    __tablename__ = "media_assets"

    team_id: UUID = Field(default=LEGACY_TEAM_ID, foreign_key="teams.id", index=True, nullable=True)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    meeting_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid, ForeignKey("meeting.id", ondelete="CASCADE"), index=True
        ),
    )
    filename: str
    storage_path: str
    size_bytes: int
    sha256: str
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    media_info: dict | None = Field(default=None, sa_column=Column(JSON))


class Job(SQLModel, table=True):
    __tablename__ = "jobs"

    team_id: UUID = Field(default=LEGACY_TEAM_ID, foreign_key="teams.id", index=True, nullable=True)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    parent_job_id: UUID | None = Field(
        default=None, foreign_key="jobs.id", index=True, nullable=True
    )
    input_snapshot: dict | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    asset_id: UUID = Field(
        sa_column=Column(
            Uuid,
            ForeignKey("media_assets.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    meeting_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid, ForeignKey("meeting.id", ondelete="CASCADE"), unique=True
        ),
    )
    type: JobType
    language: str | None = None
    target_langs: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False, server_default="[]"),
    )
    glossary_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid, ForeignKey("glossaries.id", ondelete="SET NULL"), nullable=True
        ),
    )
    terminology_review: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="0"),
    )
    idempotency_key: str = Field(unique=True)
    trace_id: str | None = Field(default=None, max_length=32)
    status: JobStatus = Field(default=JobStatus.QUEUED, index=True)
    stage: JobStatus = JobStatus.INGESTING
    progress: int = 0
    revision: int = 0
    attempts: int = 0
    lease_token: UUID | None = None
    lease_expires_at: int | None = Field(default=None, sa_type=BigInteger)
    attempt_deadline: int | None = Field(default=None, sa_type=BigInteger)
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    error_code: str | None = None
    error_message: str | None = None
    audio_path: str | None = None
    audio_frames: int = 0
    next_frame: int = 0
    segment_count: int = 0
    title: str | None = None
    summary_markdown: str | None = Field(default=None, sa_column=Column(Text))


class JobStage(SQLModel, table=True):
    __tablename__ = "job_stages"
    __table_args__ = (UniqueConstraint("job_id", "stage"),)

    id: int | None = Field(default=None, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
        ),
    )
    stage: JobStatus
    status: str = "RUNNING"
    attempt: int = 1
    started_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    finished_at: int | None = Field(default=None, sa_type=BigInteger)
    metrics: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


class Speaker(SQLModel, table=True):
    __tablename__ = "speakers"
    __table_args__ = (UniqueConstraint("job_id", "label"),)

    id: int | None = Field(default=None, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
        ),
    )
    label: str


class TranscriptSegment(SQLModel, table=True):
    __tablename__ = "transcript_segments"
    __table_args__ = (UniqueConstraint("job_id", "position"),)

    id: int | None = Field(default=None, primary_key=True)
    stable_id: str = Field(
        default_factory=lambda: uuid4().hex,
        sa_column=Column(String(32), nullable=False, server_default=""),
    )
    source_version: int = Field(
        default=1,
        sa_column=Column(Integer, nullable=False, server_default="1"),
    )
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
        ),
    )
    position: int
    start_ms: int
    end_ms: int
    text: str = Field(sa_column=Column(Text, nullable=False))
    words: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    lines: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    timing_overflow: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    speaker_id: int | None = Field(default=None, foreign_key="speakers.id")


class TranscriptRevision(SQLModel, table=True):
    __tablename__ = "transcript_revisions"
    __table_args__ = (UniqueConstraint("job_id", "version"),)

    id: int | None = Field(default=None, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    version: int
    parent_version: int | None = None
    source: str
    note: str | None = None
    snapshot: dict = Field(sa_column=Column(JSON, nullable=False))
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class SubtitleFile(SQLModel, table=True):
    __tablename__ = "subtitles"
    __table_args__ = (UniqueConstraint("job_id", "format", "language", "bilingual"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    format: str
    language: str = Field(default="source")
    bilingual: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    revision_version: int = 0
    storage_path: str
    cue_count: int = 0
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class SubtitleReview(SQLModel, table=True):
    __tablename__ = "subtitle_reviews"

    job_id: UUID = Field(
        sa_column=Column(Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True),
    )
    cue_signature: str = Field(primary_key=True)
    reason: str
    actor_id: UUID = Field(foreign_key="users.id")
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class ExportRecord(SQLModel, table=True):
    __tablename__ = "exports"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    format: str
    filename: str
    storage_path: str
    mime_type: str
    size_bytes: int
    sha256: str
    options: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    expires_at: int = Field(sa_type=BigInteger, index=True)
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class Glossary(SQLModel, table=True):
    __tablename__ = "glossaries"

    team_id: UUID = Field(default=LEGACY_TEAM_ID, foreign_key="teams.id", index=True, nullable=True)

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(index=True)
    source_lang: str = Field(default="auto")
    target_lang: str
    description: str | None = None
    version: int = 1
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class GlossaryTerm(SQLModel, table=True):
    __tablename__ = "glossary_terms"
    __table_args__ = (UniqueConstraint("glossary_id", "normalized_source"),)

    id: int | None = Field(default=None, primary_key=True)
    glossary_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("glossaries.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    source_term: str
    normalized_source: str = Field(index=True)
    target_term: str
    priority: int = 100
    case_sensitive: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    notes: str | None = None
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class Translation(SQLModel, table=True):
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("segment_id", "target_lang"),)

    id: int | None = Field(default=None, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    segment_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("transcript_segments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    target_lang: str = Field(index=True)
    translated_text: str = Field(sa_column=Column(Text, nullable=False))
    lines: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    model: str
    glossary_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid, ForeignKey("glossaries.id", ondelete="SET NULL"), nullable=True
        ),
    )
    glossary_version: int = 0
    cache_key: str = Field(index=True)
    source_fingerprint: str | None = Field(
        default=None,
        sa_column=Column(String(64), nullable=True),
    )
    version: int = Field(
        default=1,
        sa_column=Column(Integer, nullable=False, server_default="1"),
    )
    expected_term_count: int = 0
    hit_term_count: int = 0
    violation_count: int = 0
    status: str = Field(default="DONE")
    error_message: str | None = None
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class GlossaryHit(SQLModel, table=True):
    __tablename__ = "glossary_hits"

    id: int | None = Field(default=None, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    segment_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("transcript_segments.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    translation_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("translations.id", ondelete="CASCADE"), nullable=True
        ),
    )
    glossary_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("glossaries.id", ondelete="CASCADE"), nullable=False, index=True
        ),
    )
    term_id: int | None = Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey("glossary_terms.id", ondelete="SET NULL"), nullable=True
        ),
    )
    target_lang: str
    source_term: str
    expected_target: str
    matched: bool = Field(
        default=True, sa_column=Column(Boolean, nullable=False, server_default="1")
    )
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class TranslationCache(SQLModel, table=True):
    __tablename__ = "translation_cache"

    cache_key: str = Field(primary_key=True)
    translated_text: str = Field(sa_column=Column(Text, nullable=False))
    lines: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    model: str
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class TerminologyDraft(SQLModel, table=True):
    __tablename__ = "terminology_drafts"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, unique=True
        ),
    )
    team_id: UUID = Field(
        default=LEGACY_TEAM_ID, foreign_key="teams.id", index=True, nullable=False
    )
    state: str = Field(default="PENDING")
    version: int = 1
    snapshot_version: int = 0
    confirmed_at_version: int | None = None
    confirmed_by: UUID | None = Field(
        default=None,
        sa_column=Column(
            Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
    )
    confirmed_at: int | None = Field(default=None, sa_type=BigInteger)
    topic_summary: str = Field(default="", sa_column=Column(Text, nullable=False))
    summary_degraded: bool = Field(
        default=False, sa_column=Column(Boolean, nullable=False, server_default="0")
    )
    degradation_reason: str | None = None
    chunk_count: int = 1
    model: str = ""
    candidates: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    frozen_snapshot: dict = Field(
        default_factory=dict, sa_column=Column(JSON, nullable=False)
    )
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class JobEvent(SQLModel, table=True):
    __tablename__ = "job_events"

    job_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
        ),
    )
    revision: int = Field(sa_column=Column(Integer, primary_key=True))
    payload: dict = Field(sa_column=Column(JSON, nullable=False))


@dataclass(frozen=True)
class Lease:
    job_id: UUID
    token: UUID
    trace_id: str | None = None
