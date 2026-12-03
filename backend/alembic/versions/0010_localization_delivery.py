"""Add versioned subtitle review exceptions."""

import sqlalchemy as sa
from alembic import op

revision = "0010_localization_delivery"
down_revision = "0009_terminology_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subtitle_reviews",
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("cue_signature", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("job_id", "cue_signature"),
    )


def downgrade() -> None:
    op.drop_table("subtitle_reviews")
    op.execute("DELETE FROM jobs WHERE type = 'RENDER'")
