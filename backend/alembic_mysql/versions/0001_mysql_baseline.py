"""MySQL equivalent of the MediaScribe SQLite schema at 0010."""

import logging
import re
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0001_mysql_baseline"
down_revision = None
branch_labels = None
depends_on = None

LOGGER = logging.getLogger(__name__)


def _install_index_triggers():
    for table in ("kb_documents", "share_links"):
        for event in ("INSERT", "UPDATE"):
            op.execute(f"""
                CREATE TRIGGER {table}_source_{event.lower()} BEFORE {event} ON {table}
                FOR EACH ROW BEGIN
                    IF (NEW.job_id IS NULL) = (NEW.meeting_id IS NULL) THEN
                        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Expected one resource';
                    END IF;
                END
            """)

    for table, prefix, column, changed in (
        (
            "transcript_segments",
            "kb_segments",
            "job_id",
            ("job_id", "text", "start_ms", "end_ms", "position", "speaker_id"),
        ),
        (
            "meetingchunk",
            "kb_meeting_chunks",
            "meeting_id",
            ("meeting_id", "segments_json", "audio_seconds", "text", "chunk_index"),
        ),
    ):
        for event, row in (("INSERT", "NEW"), ("DELETE", "OLD")):
            op.execute(f"""
                CREATE TRIGGER {prefix}_{event.lower()} AFTER {event} ON {table}
                FOR EACH ROW DELETE FROM kb_documents WHERE {column} = {row}.{column}
            """)
        condition = " OR ".join(
            f"NOT (OLD.{field} <=> NEW.{field})" for field in changed
        )
        op.execute(f"""
            CREATE TRIGGER {prefix}_update AFTER UPDATE ON {table}
            FOR EACH ROW BEGIN
                IF {condition} THEN
                    DELETE FROM kb_documents WHERE {column} IN (OLD.{column}, NEW.{column});
                END IF;
            END
        """)
    op.execute("""
        CREATE TRIGGER kb_jobs_update AFTER UPDATE ON jobs FOR EACH ROW BEGIN
            IF NOT (OLD.title <=> NEW.title)
               OR NOT (OLD.summary_markdown <=> NEW.summary_markdown)
               OR NOT (OLD.status <=> NEW.status)
               OR NOT (OLD.meeting_id <=> NEW.meeting_id)
               OR NOT (OLD.team_id <=> NEW.team_id) THEN
                DELETE FROM kb_documents WHERE job_id = NEW.id
                    OR meeting_id IN (OLD.meeting_id, NEW.meeting_id);
            END IF;
        END
    """)
    op.execute("""
        CREATE TRIGGER kb_meetings_update AFTER UPDATE ON meeting FOR EACH ROW BEGIN
            IF NOT (OLD.title <=> NEW.title)
               OR NOT (OLD.transcript_text <=> NEW.transcript_text)
               OR NOT (OLD.summary_markdown <=> NEW.summary_markdown)
               OR NOT (OLD.done <=> NEW.done)
               OR NOT (OLD.team_id <=> NEW.team_id) THEN
                DELETE FROM kb_documents WHERE meeting_id = NEW.id
                    OR job_id IN (SELECT id FROM jobs WHERE meeting_id = NEW.id);
            END IF;
        END
    """)


def upgrade():
    bind = op.get_bind()
    if set(sa.inspect(bind).get_table_names()) - {"alembic_version"}:
        raise RuntimeError("The initial MySQL migration requires an empty database")
    if bind.exec_driver_sql("SELECT @@ngram_token_size").scalar_one() != 2:
        raise RuntimeError("MediaScribe requires MySQL ngram_token_size=2")
    schema = (
        Path(__file__).with_name("0001_mysql_baseline.sql").read_text(encoding="utf-8")
    )
    created_tables = []
    try:
        for ddl in schema.strip().removesuffix(";").split(";\n\n"):
            bind.exec_driver_sql(ddl)
            table = re.match(r"CREATE TABLE (\w+) \(", ddl)
            if table:
                created_tables.append(table[1])
        _initialize_schema(bind)
    except Exception:
        # MySQL commits DDL independently. Drop only tables this invocation created,
        # in reverse order so dependent tables are removed before their parents.
        try:
            for name in reversed(created_tables):
                bind.exec_driver_sql(f"DROP TABLE `{name}`")
        except sa.exc.SQLAlchemyError:
            LOGGER.exception("Could not clean up the failed initial MySQL migration")
        raise


def _initialize_schema(bind):
    # MediaScribe already removes stopwords before storing terms. Applying the
    # ngram parser's built-in stopwords as well can drop entire short terms.
    stopwords = bind.exec_driver_sql(
        "SELECT @@SESSION.innodb_ft_enable_stopword"
    ).scalar_one()
    op.execute("SET SESSION innodb_ft_enable_stopword = OFF")
    try:
        op.execute(
            "CREATE FULLTEXT INDEX ft_kb_chunks_terms ON kb_chunks (terms) WITH PARSER ngram"
        )
    finally:
        bind.exec_driver_sql(
            "SET SESSION innodb_ft_enable_stopword = %s", (int(stopwords),)
        )
    _install_index_triggers()
    op.execute("INSERT INTO app_write_lock (id) VALUES (1)")
    op.execute("""
        INSERT INTO teams (id, name, created_at)
        VALUES ('00000000000000000000000000000001', 'Imported workspace', 0)
    """)
    op.execute(
        "INSERT INTO auth_signing_key (id, secret) VALUES (1, LOWER(HEX(RANDOM_BYTES(32))))"
    )


def downgrade():
    raise RuntimeError("Restore a backup to revert the initial MySQL schema")
