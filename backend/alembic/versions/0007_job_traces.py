"""Persist initial request trace IDs across worker leases.

Revision ID: 0007_job_traces
Revises: 0006_knowledge_actions
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_job_traces"
down_revision = "0006_knowledge_actions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("jobs", sa.Column("trace_id", sa.String(length=32), nullable=True))


def downgrade():
    op.execute("ALTER TABLE jobs DROP COLUMN trace_id")
