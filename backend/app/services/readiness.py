import shutil
from functools import lru_cache
from tempfile import TemporaryFile

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import SQLAlchemyError

from ..config import settings
from ..db.migrations import migration_config
from ..db.session import DatabaseConfigurationError, get_engine
from .queue import queue


@lru_cache(maxsize=2)
def _application_heads(dialect: str = "sqlite") -> set[str]:
    return set(ScriptDirectory.from_config(migration_config(dialect)).get_heads())


def database_ready() -> bool:
    if not settings.database_url and not settings.db_path.is_file():
        return False
    try:
        engine = get_engine()
        with engine.connect() as conn:
            return (
                set(MigrationContext.configure(conn).get_current_heads())
                == _application_heads(engine.dialect.name)
            )
    except (DatabaseConfigurationError, OSError, SQLAlchemyError):
        return False


def storage_ready() -> bool:
    try:
        if shutil.disk_usage(settings.data_dir).free < settings.min_storage_free_bytes:
            return False
        with TemporaryFile(dir=settings.data_dir) as probe:
            probe.write(b"ok")
            probe.flush()
        return True
    except OSError:
        return False


def readiness() -> dict:
    states = {
        "database": "ok" if database_ready() else "unavailable",
        "storage": "ok" if storage_ready() else "unavailable",
        "redis": queue.health(),
    }
    return {
        "status": "degraded" if "unavailable" in states.values() else "ok",
        "checks": states,
    }
