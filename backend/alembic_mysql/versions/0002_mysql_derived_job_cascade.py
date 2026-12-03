"""Delete derived jobs when their source job is deleted."""

import sqlalchemy as sa
from alembic import op

revision = "0002_mysql_derived_job_cascade"
down_revision = "0001_mysql_baseline"
branch_labels = None
depends_on = None


def _replace_parent_fk(new_constraint: str, on_delete: str) -> None:
    bind = op.get_bind()
    (parent_fk,) = [
        fk
        for fk in sa.inspect(bind).get_foreign_keys("jobs")
        if fk["constrained_columns"] == ["parent_job_id"]
        and fk["referred_table"] == "jobs"
        and fk["referred_columns"] == ["id"]
    ]
    # Recover if the DDL committed before Alembic recorded the revision.
    current_action = parent_fk["options"].get("ondelete", "RESTRICT")
    if current_action == on_delete:
        return

    constraint = bind.dialect.identifier_preparer.quote(parent_fk["name"])
    checks = bind.exec_driver_sql("SELECT @@SESSION.foreign_key_checks").scalar_one()
    # InnoDB allows both changes in one INPLACE statement with checks disabled
    # on this connection. The reference stays the same and is never absent.
    bind.exec_driver_sql("SET SESSION foreign_key_checks = OFF")
    try:
        bind.exec_driver_sql(f"""
            ALTER TABLE jobs
                DROP FOREIGN KEY {constraint},
                ADD CONSTRAINT {new_constraint}
                    FOREIGN KEY (parent_job_id) REFERENCES jobs (id) ON DELETE {on_delete},
                ALGORITHM=INPLACE
        """)
    finally:
        bind.exec_driver_sql("SET SESSION foreign_key_checks = %s", (int(checks),))


def upgrade() -> None:
    _replace_parent_fk("fk_jobs_parent_job_id", "CASCADE")


def downgrade() -> None:
    _replace_parent_fk("fk_jobs_parent_job_id_legacy", "RESTRICT")
