"""Add glossaries, glossary terms, translations, glossary hits, and localization jobs."""

import sqlalchemy as sa
from alembic import op

branch_labels = None
depends_on = None

revision = "0004_translation_and_glossary"
down_revision = "0003_subtitles_and_editor"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("ALTER TYPE jobstatus ADD VALUE IF NOT EXISTS 'TRANSLATING'")
        op.execute("ALTER TYPE jobtype ADD VALUE IF NOT EXISTS 'LOCALIZE'")

    op.create_table(
        "glossaries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("source_lang", sa.String(), nullable=False),
        sa.Column("target_lang", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_glossaries_name"), "glossaries", ["name"], unique=False)

    op.create_table(
        "glossary_terms",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("glossary_id", sa.Uuid(), nullable=False),
        sa.Column("source_term", sa.String(), nullable=False),
        sa.Column("normalized_source", sa.String(), nullable=False),
        sa.Column("target_term", sa.String(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column(
            "case_sensitive", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["glossary_id"], ["glossaries.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("glossary_id", "normalized_source"),
    )
    op.create_index(
        op.f("ix_glossary_terms_glossary_id"),
        "glossary_terms",
        ["glossary_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_glossary_terms_normalized_source"),
        "glossary_terms",
        ["normalized_source"],
        unique=False,
    )

    with op.batch_alter_table("jobs") as batch_op:
        batch_op.add_column(
            sa.Column("target_langs", sa.JSON(), nullable=False, server_default="[]")
        )
        batch_op.add_column(sa.Column("glossary_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_jobs_glossary_id",
            "glossaries",
            ["glossary_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "translations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("target_lang", sa.String(), nullable=False),
        sa.Column("translated_text", sa.Text(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("glossary_id", sa.Uuid(), nullable=True),
        sa.Column("glossary_version", sa.Integer(), nullable=False),
        sa.Column("cache_key", sa.String(), nullable=False),
        sa.Column("expected_term_count", sa.Integer(), nullable=False),
        sa.Column("hit_term_count", sa.Integer(), nullable=False),
        sa.Column("violation_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error_message", sa.String(), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["glossary_id"], ["glossaries.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["segment_id"], ["transcript_segments.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("segment_id", "target_lang"),
    )
    op.create_index(
        op.f("ix_translations_cache_key"), "translations", ["cache_key"], unique=False
    )
    op.create_index(
        op.f("ix_translations_job_id"), "translations", ["job_id"], unique=False
    )
    op.create_index(
        op.f("ix_translations_segment_id"), "translations", ["segment_id"], unique=False
    )
    op.create_index(
        op.f("ix_translations_target_lang"),
        "translations",
        ["target_lang"],
        unique=False,
    )

    op.create_table(
        "glossary_hits",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("segment_id", sa.Integer(), nullable=False),
        sa.Column("translation_id", sa.Integer(), nullable=True),
        sa.Column("glossary_id", sa.Uuid(), nullable=False),
        sa.Column("term_id", sa.Integer(), nullable=True),
        sa.Column("target_lang", sa.String(), nullable=False),
        sa.Column("source_term", sa.String(), nullable=False),
        sa.Column("expected_target", sa.String(), nullable=False),
        sa.Column("matched", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(["glossary_id"], ["glossaries.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["segment_id"], ["transcript_segments.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["term_id"], ["glossary_terms.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["translation_id"], ["translations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_glossary_hits_glossary_id"),
        "glossary_hits",
        ["glossary_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_glossary_hits_job_id"), "glossary_hits", ["job_id"], unique=False
    )
    op.create_index(
        op.f("ix_glossary_hits_segment_id"),
        "glossary_hits",
        ["segment_id"],
        unique=False,
    )

    op.create_table(
        "translation_cache",
        sa.Column("cache_key", sa.String(), nullable=False),
        sa.Column("translated_text", sa.Text(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("cache_key"),
    )


def downgrade() -> None:
    op.drop_table("translation_cache")
    op.drop_index(op.f("ix_glossary_hits_segment_id"), table_name="glossary_hits")
    op.drop_index(op.f("ix_glossary_hits_job_id"), table_name="glossary_hits")
    op.drop_index(op.f("ix_glossary_hits_glossary_id"), table_name="glossary_hits")
    op.drop_table("glossary_hits")
    op.drop_index(op.f("ix_translations_target_lang"), table_name="translations")
    op.drop_index(op.f("ix_translations_segment_id"), table_name="translations")
    op.drop_index(op.f("ix_translations_job_id"), table_name="translations")
    op.drop_index(op.f("ix_translations_cache_key"), table_name="translations")
    op.drop_table("translations")

    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("glossary_id")
        batch_op.drop_column("target_langs")

    op.drop_index(
        op.f("ix_glossary_terms_normalized_source"), table_name="glossary_terms"
    )
    op.drop_index(op.f("ix_glossary_terms_glossary_id"), table_name="glossary_terms")
    op.drop_table("glossary_terms")
    op.drop_index(op.f("ix_glossaries_name"), table_name="glossaries")
    op.drop_table("glossaries")
