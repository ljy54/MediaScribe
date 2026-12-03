"""Workspace knowledge index and reversible action tool proposals.

Revision ID: 0006_knowledge_actions
Revises: 0005_team_workspaces
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_knowledge_actions"
down_revision = "0005_team_workspaces"
branch_labels = None
depends_on = None


def _begin_ddl():
    if (
        not op.get_context().as_sql
        and not op.get_bind().connection.driver_connection.in_transaction
    ):
        op.execute("BEGIN IMMEDIATE")


def _uuid(name, ref=None, *, ondelete=None, **kwargs):
    fk = [sa.ForeignKey(ref, ondelete=ondelete)] if ref else []
    return sa.Column(name, sa.Uuid(), *fk, **kwargs)


def _time(name, nullable=False):
    return sa.Column(name, sa.BigInteger(), nullable=nullable)


def upgrade():
    _begin_ddl()
    op.create_table(
        "kb_documents",
        _uuid("id", primary_key=True),
        _uuid("team_id", "teams.id", nullable=False),
        _uuid("job_id", "jobs.id", unique=True, ondelete="CASCADE"),
        _uuid("meeting_id", "meeting.id", unique=True, ondelete="CASCADE"),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("embedding_key", sa.String(), nullable=False),
        _time("indexed_at"),
        sa.CheckConstraint(
            "(job_id IS NULL) != (meeting_id IS NULL)", name="ck_kb_document_source"
        ),
    )
    op.create_index("ix_kb_documents_team_id", "kb_documents", ["team_id"])
    op.create_table(
        "kb_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        _uuid("document_id", "kb_documents.id", nullable=False, ondelete="CASCADE"),
        sa.Column("section", sa.String(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("terms", sa.String(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=False),
        sa.Column("start_ms", sa.Integer()),
        sa.Column("end_ms", sa.Integer()),
        sa.Column("segment_id", sa.Integer()),
        sa.Column("spans", sa.JSON(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_kb_chunks_document_id", "kb_chunks", ["document_id"])
    op.execute("CREATE VIRTUAL TABLE kb_fts USING fts5(terms)")
    op.execute("""CREATE TRIGGER kb_chunks_search_insert AFTER INSERT ON kb_chunks BEGIN
        INSERT INTO kb_fts(rowid, terms) VALUES (NEW.id, NEW.terms);
    END""")
    op.execute("""CREATE TRIGGER kb_chunks_search_delete AFTER DELETE ON kb_chunks BEGIN
        DELETE FROM kb_fts WHERE rowid = OLD.id;
    END""")
    for event, row in [
        ("INSERT", "NEW"),
        ("UPDATE OF text, start_ms, end_ms, position, speaker_id", "NEW"),
        ("DELETE", "OLD"),
    ]:
        op.execute(f"""CREATE TRIGGER kb_segments_{event.split()[0].lower()}
            AFTER {event} ON transcript_segments BEGIN
            DELETE FROM kb_documents WHERE job_id = {row}.job_id;
        END""")
    op.execute("""CREATE TRIGGER kb_jobs_update AFTER UPDATE OF title, summary_markdown, status, meeting_id ON jobs
        WHEN NEW.title IS NOT OLD.title OR NEW.summary_markdown IS NOT OLD.summary_markdown
          OR NEW.status IS NOT OLD.status OR NEW.meeting_id IS NOT OLD.meeting_id
        BEGIN
            DELETE FROM kb_documents WHERE job_id = NEW.id
                OR meeting_id IN (OLD.meeting_id, NEW.meeting_id);
        END""")
    op.execute("""CREATE TRIGGER kb_meetings_update AFTER UPDATE OF title, transcript_text, summary_markdown, done ON meeting
        WHEN NEW.title IS NOT OLD.title OR NEW.transcript_text IS NOT OLD.transcript_text
          OR NEW.summary_markdown IS NOT OLD.summary_markdown OR NEW.done IS NOT OLD.done
        BEGIN
            DELETE FROM kb_documents WHERE meeting_id = NEW.id
                OR job_id IN (SELECT id FROM jobs WHERE meeting_id = NEW.id);
        END""")
    for event, row in [
        ("INSERT", "NEW"),
        ("UPDATE OF segments_json, audio_seconds, text", "NEW"),
        ("DELETE", "OLD"),
    ]:
        op.execute(f"""CREATE TRIGGER kb_meeting_chunks_{event.split()[0].lower()}
            AFTER {event} ON meetingchunk BEGIN
            DELETE FROM kb_documents WHERE meeting_id = {row}.meeting_id;
        END""")
    op.create_table(
        "action_items",
        _uuid("id", primary_key=True),
        _uuid("team_id", "teams.id", nullable=False),
        _uuid("job_id", "jobs.id", ondelete="SET NULL"),
        _uuid("meeting_id", "meeting.id", ondelete="SET NULL"),
        _uuid("created_by", "users.id", nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("owner_name", sa.String()),
        sa.Column("due_date", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        _time("created_at"),
        _time("updated_at"),
    )
    op.create_index("ix_action_items_team_id", "action_items", ["team_id"])
    op.create_table(
        "action_proposals",
        _uuid("id", primary_key=True),
        _uuid("team_id", "teams.id", nullable=False),
        _uuid("actor_id", "users.id", nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("operations", sa.JSON(), nullable=False),
        sa.Column("effects", sa.JSON(), nullable=False),
        _time("expires_at"),
        _time("created_at"),
        _time("resolved_at", nullable=True),
    )
    for field in ("team_id", "actor_id"):
        op.create_index(f"ix_action_proposals_{field}", "action_proposals", [field])


def downgrade():
    _begin_ddl()
    for name in (
        "kb_segments_insert",
        "kb_segments_update",
        "kb_segments_delete",
        "kb_meeting_chunks_insert",
        "kb_meeting_chunks_update",
        "kb_meeting_chunks_delete",
        "kb_jobs_update",
        "kb_meetings_update",
        "kb_chunks_search_insert",
        "kb_chunks_search_delete",
    ):
        op.execute(f"DROP TRIGGER {name}")
    op.execute("DROP TABLE kb_fts")
    for table in ("action_proposals", "action_items", "kb_chunks", "kb_documents"):
        op.drop_table(table)
