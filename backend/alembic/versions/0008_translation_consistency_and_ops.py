"""Segment stable IDs, translation provenance/versions, and derived retranslation jobs.

Revision ID: 0008_translation_consistency_and_ops
Revises: 0007_job_traces
"""

from hashlib import sha256
from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic import op

revision = "0008_translation_consistency_and_ops"
down_revision = "0007_job_traces"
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


def _uuid_variants(value: object) -> list[str]:
    if value is None:
        return []
    raw = str(value).strip()
    if not raw:
        return []
    variants = [raw]
    try:
        parsed = UUID(raw)
        for cand in (str(parsed), parsed.hex):
            if cand not in variants:
                variants.append(cand)
    except ValueError:
        pass
    return variants


def _matches_legacy_cache_key(
    *,
    cache_key: str,
    source_text: str,
    target_lang: str,
    model: str,
    glossary_id: object,
    glossary_version: int,
    team_id: object,
) -> bool:
    if not cache_key:
        return False
    src = source_text.strip()
    lang = target_lang.strip().lower()
    mdl = model.strip()
    ver = str(glossary_version)
    gids = _uuid_variants(glossary_id) or ["none"]
    namespaces = [*_uuid_variants(team_id), ""]

    for gid in gids:
        five_part = f"{src}\x00{lang}\x00{mdl}\x00{gid}\x00{ver}"
        if sha256(five_part.encode()).hexdigest() == cache_key:
            return True
        for ns in namespaces:
            six_part = f"{src}\x00{lang}\x00{mdl}\x00{gid}\x00{ver}\x00{ns}"
            if sha256(six_part.encode()).hexdigest() == cache_key:
                return True
    return False


def upgrade() -> None:
    _begin_ddl()
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TYPE jobtype ADD VALUE IF NOT EXISTS 'TRANSLATE'")

    if bind.dialect.name == "sqlite":
        op.execute(
            "ALTER TABLE jobs ADD COLUMN parent_job_id CHAR(32) REFERENCES jobs(id)"
        )
        op.execute(
            """CREATE TRIGGER jobs_delete_derived BEFORE DELETE ON jobs BEGIN
                DELETE FROM jobs WHERE parent_job_id = OLD.id;
            END"""
        )
    else:
        op.add_column("jobs", sa.Column("parent_job_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            "fk_jobs_parent_job_id",
            "jobs",
            "jobs",
            ["parent_job_id"],
            ["id"],
            ondelete="CASCADE",
        )
    op.create_index("ix_jobs_parent_job_id", "jobs", ["parent_job_id"])
    op.add_column("jobs", sa.Column("input_snapshot", sa.JSON(), nullable=True))

    op.add_column(
        "transcript_segments",
        sa.Column("stable_id", sa.String(length=32), nullable=False, server_default=""),
    )
    op.add_column(
        "transcript_segments",
        sa.Column(
            "source_version", sa.Integer(), nullable=False, server_default="1"
        ),
    )

    op.add_column(
        "translations",
        sa.Column("source_fingerprint", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "translations",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )

    if not op.get_context().as_sql:
        seg_rows = bind.exec_driver_sql(
            "SELECT id FROM transcript_segments WHERE stable_id = ''"
        ).fetchall()
        for (seg_id,) in seg_rows:
            bind.exec_driver_sql(
                "UPDATE transcript_segments SET stable_id = ? WHERE id = ?",
                (uuid4().hex, seg_id),
            )

        tr_rows = bind.exec_driver_sql(
            """
            SELECT t.id, t.target_lang, t.model, t.glossary_id, t.glossary_version,
                   t.cache_key, t.status, s.text, j.team_id
            FROM translations t
            JOIN transcript_segments s ON s.id = t.segment_id
            JOIN jobs j ON j.id = t.job_id
            """
        ).fetchall()
        for (
            tr_id,
            target_lang,
            model,
            glossary_id,
            glossary_version,
            cache_key,
            status,
            seg_text,
            team_id,
        ) in tr_rows:
            if _matches_legacy_cache_key(
                cache_key=cache_key or "",
                source_text=seg_text or "",
                target_lang=target_lang or "",
                model=model or "",
                glossary_id=glossary_id,
                glossary_version=int(glossary_version or 0),
                team_id=team_id,
            ):
                fp = sha256((seg_text or "").strip().encode("utf-8")).hexdigest()
                bind.exec_driver_sql(
                    "UPDATE translations SET source_fingerprint = ? WHERE id = ?",
                    (fp, tr_id),
                )
            elif status == "DONE":
                bind.exec_driver_sql(
                    "UPDATE translations SET status = 'UNVERIFIED' WHERE id = ?",
                    (tr_id,),
                )


def downgrade() -> None:
    _begin_ddl()
    bind = op.get_bind()
    if not op.get_context().as_sql:
        op.execute("DELETE FROM jobs WHERE parent_job_id IS NOT NULL")
        op.execute(
            "UPDATE translations SET status = 'DONE' WHERE status IN ('STALE', 'UNVERIFIED')"
        )

    op.execute("ALTER TABLE translations DROP COLUMN version")
    op.execute("ALTER TABLE translations DROP COLUMN source_fingerprint")
    op.execute("ALTER TABLE transcript_segments DROP COLUMN source_version")
    op.execute("ALTER TABLE transcript_segments DROP COLUMN stable_id")
    op.execute("ALTER TABLE jobs DROP COLUMN input_snapshot")
    if bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS jobs_delete_derived")
    op.drop_index("ix_jobs_parent_job_id", table_name="jobs")
    if bind.dialect.name != "sqlite":
        op.drop_constraint("fk_jobs_parent_job_id", "jobs", type_="foreignkey")
    op.execute("ALTER TABLE jobs DROP COLUMN parent_job_id")
