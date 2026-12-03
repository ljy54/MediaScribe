"""Pre-translation topic context, terminology review drafts, and task terminology snapshots.

Revision ID: 0009_terminology_review
Revises: 0008_translation_consistency_and_ops
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_terminology_review"
down_revision = "0008_translation_consistency_and_ops"
branch_labels = None
depends_on = None


def _begin_ddl() -> None:
    bind = op.get_bind()
    if (
        bind.dialect.name == "sqlite"
        and not op.get_context().as_sql
        and not bind.connection.driver_connection.in_transaction
    ):
        op.execute("BEGIN IMMEDIATE")


def upgrade() -> None:
    _begin_ddl()
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TYPE jobstatus ADD VALUE IF NOT EXISTS 'REVIEWING'")

    op.add_column(
        "jobs",
        sa.Column(
            "terminology_review",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.create_table(
        "terminology_drafts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot_version", sa.Integer(), nullable=False),
        sa.Column("confirmed_at_version", sa.Integer(), nullable=True),
        sa.Column("confirmed_by", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.BigInteger(), nullable=True),
        sa.Column("topic_summary", sa.Text(), nullable=False),
        sa.Column(
            "summary_degraded",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("degradation_reason", sa.String(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("candidates", sa.JSON(), nullable=False),
        sa.Column("frozen_snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["confirmed_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id"),
    )
    op.create_index(
        op.f("ix_terminology_drafts_team_id"),
        "terminology_drafts",
        ["team_id"],
        unique=False,
    )


def downgrade() -> None:
    _begin_ddl()
    if not op.get_context().as_sql:
        op.execute("UPDATE jobs SET status = 'CANCELED' WHERE status = 'REVIEWING'")
        op.execute("UPDATE job_stages SET status = 'CANCELED' WHERE status = 'REVIEWING'")

    op.drop_index(op.f("ix_terminology_drafts_team_id"), table_name="terminology_drafts")
    op.drop_table("terminology_drafts")
    op.execute("ALTER TABLE jobs DROP COLUMN terminology_review")
