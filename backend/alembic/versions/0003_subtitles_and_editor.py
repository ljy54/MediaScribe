"""Add segmenting stage, subtitle files, transcript revisions, and exports."""

import sqlalchemy as sa
from alembic import op

branch_labels = None
depends_on = None

revision = "0003_subtitles_and_editor"
down_revision = "0002_media_jobs"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TYPE jobstatus ADD VALUE IF NOT EXISTS 'SEGMENTING'")

    with op.batch_alter_table("transcript_segments") as batch_op:
        batch_op.add_column(
            sa.Column("lines", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(
            sa.Column(
                "timing_overflow",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )

    op.create_table(
        "transcript_revisions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_version", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "version"),
    )
    op.create_index(
        op.f("ix_transcript_revisions_job_id"),
        "transcript_revisions",
        ["job_id"],
        unique=False,
    )

    op.create_table(
        "subtitles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("format", sa.String(), nullable=False),
        sa.Column("language", sa.String(), nullable=False),
        sa.Column(
            "bilingual", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("revision_version", sa.Integer(), nullable=False),
        sa.Column("storage_path", sa.String(), nullable=False),
        sa.Column("cue_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", "format", "language", "bilingual"),
    )
    op.create_index(
        op.f("ix_subtitles_job_id"), "subtitles", ["job_id"], unique=False
    )

    op.create_table(
        "exports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("format", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("storage_path", sa.String(), nullable=False),
        sa.Column("mime_type", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_exports_expires_at"), "exports", ["expires_at"], unique=False
    )
    op.create_index(op.f("ix_exports_job_id"), "exports", ["job_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_exports_job_id"), table_name="exports")
    op.drop_index(op.f("ix_exports_expires_at"), table_name="exports")
    op.drop_table("exports")
    op.drop_index(op.f("ix_subtitles_job_id"), table_name="subtitles")
    op.drop_table("subtitles")
    op.drop_index(
        op.f("ix_transcript_revisions_job_id"), table_name="transcript_revisions"
    )
    op.drop_table("transcript_revisions")
    with op.batch_alter_table("transcript_segments") as batch_op:
        batch_op.drop_column("timing_overflow")
        batch_op.drop_column("lines")
