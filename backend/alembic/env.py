import os

from alembic import context
from app import models as _meeting_models  # noqa: F401
from app.config import settings
from app.db import jobs as _job_models  # noqa: F401
from app.db import knowledge as _knowledge_models  # noqa: F401
from app.db import session as db_session
from app.db import teams as _team_models  # noqa: F401
from app.db import usage as _usage_models  # noqa: F401
from app.db.session import build_engine
from sqlalchemy import URL
from sqlmodel import SQLModel

target_metadata = SQLModel.metadata


def include_name(name, type_, _parents):
    # FTS5 and its backing tables are managed by the knowledge migration.
    return type_ != "table" or not (name == "kb_fts" or name.startswith("kb_fts_"))


if context.is_offline_mode():
    context.configure(
        url=URL.create("sqlite", database=str(settings.db_path.resolve())),
        target_metadata=target_metadata,
        include_name=include_name,
        literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    supplied_engine = context.config.attributes.get("engine")
    if supplied_engine is None and not (db_session._sqlite_for_tools or os.getenv("DB_PATH")):
        raise RuntimeError("Use python -m app.db.migrations for MySQL, or set DB_PATH to an explicit SQLite source")
    engine = supplied_engine if supplied_engine is not None else build_engine(settings.db_path)
    if engine.dialect.name != "sqlite":
        raise RuntimeError("Use python -m app.db.migrations for DATABASE_URL")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            connection.commit()
            context.configure(connection=connection, target_metadata=target_metadata, include_name=include_name)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        if supplied_engine is None:
            engine.dispose()
