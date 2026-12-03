from uuid import UUID

from sqlalchemy import BigInteger
from sqlmodel import Field, SQLModel

from .tenant import now_ms


class UsageRecord(SQLModel, table=True):
    __tablename__ = "usage_records"

    id: int | None = Field(default=None, primary_key=True)
    team_id: UUID = Field(foreign_key="teams.id", index=True)
    job_id: UUID | None = None
    meeting_id: UUID | None = None
    stage: str
    provider: str
    model: str
    status: str
    duration_ms: int = Field(sa_type=BigInteger)
    input_tokens: int | None = None
    output_tokens: int | None = None
    audio_ms: int | None = Field(default=None, sa_type=BigInteger)
    cost_microusd: int | None = Field(default=None, sa_type=BigInteger)
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
