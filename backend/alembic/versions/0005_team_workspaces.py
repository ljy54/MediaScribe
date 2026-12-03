"""Accounts, team workspaces, scoped sharing and usage.

Revision ID: 0005_team_workspaces
Revises: 0004_translation_and_glossary
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_team_workspaces"
down_revision = "0004_translation_and_glossary"
branch_labels = None
depends_on = None

LEGACY_ID = "00000000000000000000000000000001"
SCOPED = ("meeting", "meetingtombstone", "media_assets", "jobs", "glossaries")


def uuid_column(name, reference=None, **options):
    args = [sa.ForeignKey(reference)] if reference else []
    return sa.Column(name, sa.Uuid(), *args, **options)


def timestamp(name, *, nullable=False):
    return sa.Column(name, sa.BigInteger(), nullable=nullable)


def index(table, field):
    op.create_index(f"ix_{table}_{field}", table, [field])


def _begin_ddl():
    # sqlite3's legacy transaction mode leaves DDL outside the transaction
    # until the first write. Enter it before creating or dropping any table.
    if (
        not op.get_context().as_sql
        and not op.get_bind().connection.driver_connection.in_transaction
    ):
        op.execute("BEGIN IMMEDIATE")


def upgrade():
    _begin_ddl()
    op.create_table(
        "users",
        uuid_column("id", primary_key=True),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("display_name", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        timestamp("created_at"),
        timestamp("last_login_at", nullable=True),
    )
    op.create_table(
        "teams",
        uuid_column("id", primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        timestamp("created_at"),
    )
    op.execute(
        f"INSERT INTO teams (id, name, created_at) VALUES ('{LEGACY_ID}', 'Imported workspace', 0)"
    )
    for table in SCOPED:
        # Nullable at the SQLite schema level so ADD COLUMN can add an inline
        # reference to populated tables without rebuilding their CASCADE children.
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN team_id CHAR(32) REFERENCES teams(id)"
        )
        op.execute(f"UPDATE {table} SET team_id = '{LEGACY_ID}'")
        index(table, "team_id")

    op.create_table(
        "team_members",
        uuid_column("team_id", "teams.id", primary_key=True),
        uuid_column("user_id", "users.id", primary_key=True),
        sa.Column("role", sa.String(), nullable=False),
        timestamp("created_at"),
    )
    index("team_members", "user_id")
    op.create_table(
        "team_invites",
        uuid_column("id", primary_key=True),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        uuid_column("team_id", "teams.id", nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        timestamp("expires_at"),
        timestamp("used_at", nullable=True),
        timestamp("revoked_at", nullable=True),
        timestamp("created_at"),
    )
    index("team_invites", "team_id")
    op.create_table(
        "auth_signing_key",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("secret", sa.String(), nullable=False),
    )
    op.execute(
        "INSERT INTO auth_signing_key (id, secret) VALUES (1, lower(hex(randomblob(32))))"
    )
    op.create_table(
        "auth_sessions",
        uuid_column("id", primary_key=True),
        uuid_column("user_id", "users.id", nullable=False),
        uuid_column("refresh_id", nullable=False),
        timestamp("expires_at"),
    )
    index("auth_sessions", "user_id")
    index("auth_sessions", "expires_at")
    op.create_table(
        "auth_throttles",
        sa.Column("key", sa.String(), primary_key=True),
        timestamp("window_ends_at"),
        sa.Column("attempts", sa.Integer(), nullable=False),
    )
    index("auth_throttles", "window_ends_at")
    op.create_table(
        "share_links",
        uuid_column("id", primary_key=True),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        uuid_column("team_id", "teams.id", nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="CASCADE")),
        sa.Column(
            "meeting_id", sa.Uuid(), sa.ForeignKey("meeting.id", ondelete="CASCADE")
        ),
        uuid_column("created_by", "users.id", nullable=False),
        timestamp("expires_at"),
        timestamp("revoked_at", nullable=True),
        timestamp("created_at"),
        sa.CheckConstraint(
            "(job_id IS NULL) != (meeting_id IS NULL)", name="ck_share_one_resource"
        ),
    )
    for field in ("team_id", "job_id", "meeting_id"):
        index("share_links", field)
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        uuid_column("team_id", "teams.id"),
        uuid_column("actor_id", "users.id", nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target", sa.String()),
        sa.Column("ip", sa.String()),
        timestamp("created_at"),
    )
    index("audit_logs", "team_id")
    op.create_table(
        "usage_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        uuid_column("team_id", "teams.id", nullable=False),
        uuid_column("job_id"),
        uuid_column("meeting_id"),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("audio_ms", sa.BigInteger()),
        sa.Column("cost_microusd", sa.BigInteger()),
        timestamp("created_at"),
    )
    index("usage_records", "team_id")


def downgrade():
    _begin_ddl()
    for table in (
        "usage_records",
        "audit_logs",
        "share_links",
        "auth_throttles",
        "auth_sessions",
        "auth_signing_key",
        "team_invites",
        "team_members",
    ):
        op.drop_table(table)
    for table in reversed(SCOPED):
        op.drop_index(f"ix_{table}_team_id", table_name=table)
        op.execute(f"ALTER TABLE {table} DROP COLUMN team_id")
    op.drop_table("teams")
    op.drop_table("users")
