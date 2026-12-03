"""Version the existing MeetScribe/MediaScribe P0 schema."""

from alembic import op
import sqlalchemy as sa

branch_labels = None
depends_on = None

revision = "0001_meetings"
down_revision = None

P0_COLUMNS = {
    "feedback": [
        "created_at",
        "feedback_type",
        "id",
        "meeting_id",
        "status",
        "suggestion_text",
    ],
    "meeting": [
        "client_processing",
        "client_stats",
        "context",
        "diarization_attempted",
        "done",
        "duration_seconds",
        "expected_chunks",
        "expires_at",
        "final_received",
        "id",
        "last_activity",
        "origin",
        "owner_hash",
        "processing_stage",
        "processing_total",
        "received_chunks",
        "speaker_count",
        "started_at",
        "summary_custom_language",
        "summary_language_mode",
        "summary_length",
        "summary_markdown",
        "summary_task_queued",
        "timezone",
        "title",
        "transcript_text",
        "user_agent",
        "word_count",
    ],
    "meetingchunk": [
        "audio_seconds",
        "chunk_index",
        "id",
        "meeting_id",
        "path",
        "segments_json",
        "text",
    ],
    "meetingsection": [
        "content",
        "created_at",
        "end_timestamp",
        "extra_data",
        "id",
        "is_generating",
        "meeting_id",
        "position",
        "section_type",
        "speakers",
        "start_timestamp",
        "title",
        "updated_at",
    ],
    "meetingtombstone": ["id", "reason", "removed_at", "started_at", "title"],
}


def upgrade() -> None:
    context = op.get_context()
    if not context.as_sql:
        inspector = sa.inspect(op.get_bind())
        present = set(inspector.get_table_names()) & P0_COLUMNS.keys()
        if present:
            missing = {
                table: sorted(
                    set(columns) - {col["name"] for col in inspector.get_columns(table)}
                )
                if table in present
                else sorted(columns)
                for table, columns in P0_COLUMNS.items()
            }
            if any(missing.values()):
                raise RuntimeError(
                    "This database predates the complete P0 schema. Apply the archived P0 migrations "
                    "to a backup copy before upgrading: "
                    + repr({k: v for k, v in missing.items() if v})
                )
            for table, column in (
                ("meeting", "expires_at"),
                ("feedback", "meeting_id"),
                ("meetingchunk", "meeting_id"),
                ("meetingsection", "meeting_id"),
                ("meetingtombstone", "removed_at"),
            ):
                name = f"ix_{table}_{column}"
                if name not in {
                    index["name"] for index in inspector.get_indexes(table)
                }:
                    op.create_index(name, table, [column])
            return
    op.create_table(
        "meeting",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("last_activity", sa.DateTime(), nullable=False),
        sa.Column("expected_chunks", sa.Integer(), nullable=True),
        sa.Column("received_chunks", sa.Integer(), nullable=False),
        sa.Column("final_received", sa.Boolean(), nullable=False),
        sa.Column("transcript_text", sa.String(), nullable=True),
        sa.Column("summary_markdown", sa.String(), nullable=True),
        sa.Column("done", sa.Boolean(), nullable=False),
        sa.Column("summary_task_queued", sa.Boolean(), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("user_agent", sa.String(), nullable=True),
        sa.Column("summary_length", sa.String(), nullable=False),
        sa.Column("summary_language_mode", sa.String(), nullable=False),
        sa.Column("summary_custom_language", sa.String(), nullable=True),
        sa.Column("context", sa.String(), nullable=True),
        sa.Column("timezone", sa.String(), nullable=True),
        sa.Column("processing_stage", sa.String(), nullable=True),
        sa.Column("processing_total", sa.Integer(), nullable=True),
        sa.Column("speaker_count", sa.Integer(), nullable=True),
        sa.Column("diarization_attempted", sa.Boolean(), nullable=False),
        sa.Column("client_processing", sa.Boolean(), nullable=False),
        sa.Column("client_stats", sa.String(), nullable=True),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("owner_hash", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_meeting_expires_at"), "meeting", ["expires_at"], unique=False)
    op.create_table(
        "meetingtombstone",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("removed_at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_meetingtombstone_removed_at"),
        "meetingtombstone",
        ["removed_at"],
        unique=False,
    )
    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("meeting_id", sa.Uuid(), nullable=False),
        sa.Column("feedback_type", sa.String(), nullable=False),
        sa.Column("suggestion_text", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(
            ["meeting_id"],
            ["meeting.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_feedback_meeting_id"), "feedback", ["meeting_id"], unique=False
    )
    op.create_table(
        "meetingchunk",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("meeting_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("text", sa.String(), nullable=True),
        sa.Column("segments_json", sa.String(), nullable=True),
        sa.Column("audio_seconds", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(
            ["meeting_id"],
            ["meeting.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_meetingchunk_meeting_id"), "meetingchunk", ["meeting_id"], unique=False
    )
    op.create_table(
        "meetingsection",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("meeting_id", sa.Uuid(), nullable=False),
        sa.Column("section_type", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("content", sa.String(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("is_generating", sa.Boolean(), nullable=False),
        sa.Column("start_timestamp", sa.Integer(), nullable=True),
        sa.Column("end_timestamp", sa.Integer(), nullable=True),
        sa.Column("speakers", sa.String(), nullable=True),
        sa.Column("extra_data", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(
            ["meeting_id"],
            ["meeting.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_meetingsection_meeting_id"),
        "meetingsection",
        ["meeting_id"],
        unique=False,
    )


def downgrade() -> None:
    raise RuntimeError(
        "The baseline owns existing meeting data. Keep revision 0001 or restore a backup."
    )
