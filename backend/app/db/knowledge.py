from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import JSON, BigInteger, CheckConstraint, Column, LargeBinary, Text
from sqlmodel import Field, SQLModel

from .tenant import now_ms


class KnowledgeDocument(SQLModel, table=True):
    __tablename__ = "kb_documents"
    __table_args__ = (
        CheckConstraint(
            "(job_id IS NULL) != (meeting_id IS NULL)", name="ck_kb_document_source"
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    team_id: UUID = Field(foreign_key="teams.id", index=True)
    job_id: UUID | None = Field(
        default=None, foreign_key="jobs.id", unique=True, ondelete="CASCADE"
    )
    meeting_id: UUID | None = Field(
        default=None, foreign_key="meeting.id", unique=True, ondelete="CASCADE"
    )
    title: str
    fingerprint: str
    embedding_key: str
    indexed_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class KnowledgeChunk(SQLModel, table=True):
    __tablename__ = "kb_chunks"
    __table_args__ = {"sqlite_autoincrement": True}

    id: int | None = Field(default=None, primary_key=True)
    document_id: UUID = Field(
        foreign_key="kb_documents.id", index=True, ondelete="CASCADE"
    )
    section: str
    text: str = Field(sa_column=Column(Text, nullable=False))
    terms: str
    embedding: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    start_ms: int | None = None
    end_ms: int | None = None
    segment_id: int | None = None
    spans: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )


class ActionStatus(StrEnum):
    TODO = "TODO"
    DOING = "DOING"
    DONE = "DONE"


class ActionItem(SQLModel, table=True):
    __tablename__ = "action_items"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    team_id: UUID = Field(foreign_key="teams.id", index=True)
    job_id: UUID | None = Field(
        default=None, foreign_key="jobs.id", ondelete="SET NULL"
    )
    meeting_id: UUID | None = Field(
        default=None, foreign_key="meeting.id", ondelete="SET NULL"
    )
    created_by: UUID = Field(foreign_key="users.id")
    title: str
    owner_name: str | None = None
    due_date: str | None = None
    status: ActionStatus = ActionStatus.TODO
    version: int = 1
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    updated_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class ActionProposal(SQLModel, table=True):
    __tablename__ = "action_proposals"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    team_id: UUID = Field(foreign_key="teams.id", index=True)
    actor_id: UUID = Field(foreign_key="users.id", index=True)
    state: str = "PENDING"
    operations: list[dict] = Field(sa_column=Column(JSON, nullable=False))
    effects: list[dict] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False)
    )
    expires_at: int = Field(sa_type=BigInteger)
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    resolved_at: int | None = Field(default=None, sa_type=BigInteger)
