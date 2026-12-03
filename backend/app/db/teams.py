from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint
from sqlmodel import Field, SQLModel

from .tenant import now_ms


class Role(StrEnum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    EDITOR = "EDITOR"
    VIEWER = "VIEWER"


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    email: str = Field(unique=True)
    display_name: str
    password_hash: str
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
    last_login_at: int | None = Field(default=None, sa_type=BigInteger)


class Team(SQLModel, table=True):
    __tablename__ = "teams"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class TeamMember(SQLModel, table=True):
    __tablename__ = "team_members"

    team_id: UUID = Field(primary_key=True, foreign_key="teams.id")
    user_id: UUID = Field(primary_key=True, foreign_key="users.id", index=True)
    role: Role
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class TeamInvite(SQLModel, table=True):
    __tablename__ = "team_invites"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    token_hash: str = Field(unique=True)
    team_id: UUID = Field(foreign_key="teams.id", index=True)
    email: str
    role: Role
    expires_at: int = Field(sa_type=BigInteger)
    used_at: int | None = Field(default=None, sa_type=BigInteger)
    revoked_at: int | None = Field(default=None, sa_type=BigInteger)
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class AuthSigningKey(SQLModel, table=True):
    __tablename__ = "auth_signing_key"

    id: int = Field(primary_key=True)
    secret: str


class AuthSession(SQLModel, table=True):
    __tablename__ = "auth_sessions"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    user_id: UUID = Field(foreign_key="users.id", index=True)
    refresh_id: UUID = Field(default_factory=uuid4)
    expires_at: int = Field(sa_type=BigInteger, index=True)


class AuthThrottle(SQLModel, table=True):
    __tablename__ = "auth_throttles"

    key: str = Field(primary_key=True)
    window_ends_at: int = Field(sa_type=BigInteger, index=True)
    attempts: int


class ShareLink(SQLModel, table=True):
    __tablename__ = "share_links"
    __table_args__ = (
        CheckConstraint(
            "(job_id IS NULL) != (meeting_id IS NULL)", name="ck_share_one_resource"
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    token_hash: str = Field(unique=True)
    team_id: UUID = Field(foreign_key="teams.id", index=True)
    job_id: UUID | None = Field(
        default=None, foreign_key="jobs.id", ondelete="CASCADE", index=True
    )
    meeting_id: UUID | None = Field(
        default=None, foreign_key="meeting.id", ondelete="CASCADE", index=True
    )
    created_by: UUID = Field(foreign_key="users.id")
    expires_at: int = Field(sa_type=BigInteger)
    revoked_at: int | None = Field(default=None, sa_type=BigInteger)
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)


class AuditLog(SQLModel, table=True):
    __tablename__ = "audit_logs"

    id: int | None = Field(default=None, primary_key=True)
    team_id: UUID | None = Field(default=None, foreign_key="teams.id", index=True)
    actor_id: UUID = Field(foreign_key="users.id")
    action: str
    target: str | None = None
    ip: str | None = None
    created_at: int = Field(default_factory=now_ms, sa_type=BigInteger)
