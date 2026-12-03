"""Copy a SQLite workspace snapshot into a newly migrated MySQL database."""

import argparse
import json
import math
import os
import sqlite3
from contextlib import closing
from itertools import zip_longest
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from app.db.migrations import migration_config, upgrade
from app.db.session import build_engine, get_engine, write_session
from app.db.tenant import LEGACY_TEAM_ID
from sqlalchemy.engine import Engine
from utils.workspace_backup import _rebase_paths, _snapshot, _verify_database

INDEX_TABLES = {"kb_documents", "kb_chunks"}
MYSQL_INTERNAL = {"alembic_version", "app_write_lock", *INDEX_TABLES}
SEED_KEYS = {"teams": LEGACY_TEAM_ID.hex, "auth_signing_key": 1}
BATCH_SIZE = 250


def _same_json_value(left, right) -> bool:
    if left == right:
        return True
    if isinstance(left, float) and isinstance(right, float):
        # MySQL's JSON serialization can round-trip as the adjacent binary64 value.
        return (
            math.isfinite(left)
            and math.isfinite(right)
            and math.nextafter(left, right) == right
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same_json_value(left[key], right[key]) for key in left
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_json_value(a, b) for a, b in zip(left, right, strict=True)
        )
    return False


def _verify_rows(source, target, original, current) -> None:
    columns = source.c.keys()
    json_columns = {
        column.name for column in source.c if isinstance(column.type, sa.JSON)
    }
    left_query = sa.select(source).order_by(*source.primary_key.columns)
    right_query = sa.select(*(target.c[name] for name in columns)).order_by(
        *target.primary_key.columns
    )
    with (
        original.execute(left_query) as left_rows,
        current.execute(right_query) as right_rows,
    ):
        pairs = zip_longest(left_rows.mappings(), right_rows.mappings())
        for left, right in pairs:
            if left is None or right is None:
                raise ValueError(
                    f"Row counts differ for {source.name}. The import was rolled back."
                )
            for name in columns:
                a, b = left[name], right[name]
                if a == b or (name in json_columns and _same_json_value(a, b)):
                    continue
                raise ValueError(
                    f"Data verification failed for {source.name}.{name}. The import was rolled back."
                )


def _copy_data(source: Engine, target: Engine) -> dict[str, int]:
    source_names = {
        name
        for name in sa.inspect(source).get_table_names()
        if name != "alembic_version"
        and name != "kb_fts"
        and not name.startswith("kb_fts_")
    }
    source_schema = sa.MetaData()
    source_schema.reflect(source, only=sorted(source_names))
    target_schema = sa.MetaData()
    target_schema.reflect(target)
    if source_names - INDEX_TABLES != target_schema.tables.keys() - MYSQL_INTERNAL:
        raise ValueError("SQLite and MySQL business table inventories differ.")

    counts = {}
    deferred_parents = []
    with source.connect() as original, write_session(target) as writer:
        current = writer.connection()
        heads = set(MigrationContext.configure(current).get_current_heads())
        expected_heads = set(
            ScriptDirectory.from_config(migration_config("mysql")).get_heads()
        )
        if heads != expected_heads:
            raise ValueError("Upgrade the target database before importing.")
        for table in target_schema.tables.values():
            if table.name in {"alembic_version", "app_write_lock"}:
                continue
            row_query = sa.select(table).limit(2)
            if table.name in SEED_KEYS:
                seed_column = next(iter(table.primary_key.columns))
                row_query = row_query.where(seed_column != SEED_KEYS[table.name])
            if current.execute(row_query).first() is not None:
                raise ValueError(
                    f"The target has data in {table.name}. Use a fresh database."
                )

        for src in source_schema.sorted_tables:
            if src.name in INDEX_TABLES:
                continue
            dst = target_schema.tables[src.name]
            if set(src.c.keys()) != {
                column.name for column in dst.c if column.computed is None
            }:
                raise ValueError(f"Column inventories differ for {src.name}.")
            counts[src.name] = 0
            rows = original.execute(sa.select(src)).mappings()
            try:
                for partition in rows.partitions(BATCH_SIZE):
                    batch = []
                    for row in partition:
                        values = dict(row)
                        if (
                            src.name in SEED_KEYS
                            and values["id"] == SEED_KEYS[src.name]
                        ):
                            current.execute(
                                dst.update()
                                .where(dst.c.id == values["id"])
                                .values(values)
                            )
                            continue
                        if src.name == "jobs" and values["parent_job_id"] is not None:
                            deferred_parents.append(
                                {
                                    "child": values["id"],
                                    "parent": values["parent_job_id"],
                                }
                            )
                            values["parent_job_id"] = None
                        batch.append(values)
                    if batch:
                        current.execute(dst.insert(), batch)
                    counts[src.name] += len(partition)
            except sa.exc.SQLAlchemyError as error:
                raise ValueError(
                    f"Import failed for {src.name} ({type(error).__name__})."
                ) from None
            finally:
                rows.close()

        if deferred_parents:
            table = target_schema.tables["jobs"]
            current.execute(
                table.update()
                .where(table.c.id == sa.bindparam("child"))
                .values(parent_job_id=sa.bindparam("parent")),
                deferred_parents,
            )

        for name in counts:
            _verify_rows(
                source_schema.tables[name],
                target_schema.tables[name],
                original,
                current,
            )
    return counts


def import_workspace(
    sqlite_path: Path,
    target: Engine,
    *,
    source_root: Path | str | None = None,
    runtime_root: str | None = None,
) -> dict[str, int]:
    if target.dialect.name != "mysql":
        raise ValueError("The target must use DATABASE_URL with MySQL.")
    sqlite_path = sqlite_path.resolve(strict=True)
    with TemporaryDirectory(prefix="mediascribe-sqlite-import-") as scratch:
        snapshot = Path(scratch) / "db.sqlite3"
        _snapshot(sqlite_path, snapshot)
        source = build_engine(snapshot)
        try:
            upgrade(source)
            if runtime_root is not None:
                original_root = str(source_root or sqlite_path.parent)
                if PureWindowsPath(original_root).is_absolute():
                    original_os = "nt"
                elif PurePosixPath(original_root).is_absolute():
                    original_os = "posix"
                else:
                    original_os = os.name
                    original_root = str(Path(original_root).resolve())
                with closing(sqlite3.connect(snapshot)) as database, database:
                    _rebase_paths(
                        database,
                        {
                            "source_os": original_os,
                            "source_root": original_root,
                        },
                        runtime_root,
                    )
                    _verify_database(database)
            return _copy_data(source, target)
        finally:
            source.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite_path", type=Path)
    parser.add_argument("--source-root", help="Original root for recorded media paths.")
    parser.add_argument(
        "--runtime-root", help="Absolute media root as seen by the new service."
    )
    args = parser.parse_args()
    if args.source_root and not args.runtime_root:
        parser.error("--source-root requires --runtime-root")
    target = get_engine()
    try:
        counts = import_workspace(
            args.sqlite_path,
            target,
            source_root=args.source_root,
            runtime_root=args.runtime_root,
        )
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    finally:
        target.dispose()
    print(json.dumps({"tables": counts, "rows": sum(counts.values())}, indent=2))


if __name__ == "__main__":
    main()
