from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from time import sleep

from sqlalchemy import URL, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, create_engine

from ..config import settings

# Enabled by offline evaluators and test fixtures in their own process.
_sqlite_for_tools = False


class DatabaseConfigurationError(RuntimeError):
    pass


def build_engine(path: Path) -> Engine:
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        URL.create("sqlite", database=str(path.resolve())),
        connect_args={"timeout": 15, "check_same_thread": False},
        hide_parameters=True,
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def build_mysql_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    engine = create_engine(
        url.update_query_dict({"charset": "utf8mb4", "binary_prefix": "true"}),
        pool_pre_ping=True,
        pool_recycle=1800,
        isolation_level="REPEATABLE READ",
        connect_args={
            "connect_timeout": 5,
            "read_timeout": settings.mysql_read_timeout_seconds,
            "write_timeout": settings.mysql_write_timeout_seconds,
        },
        hide_parameters=True,
    )

    @event.listens_for(engine, "connect")
    def configure_mysql(connection, _record):
        with connection.cursor() as cursor:
            cursor.execute(
                "SET SESSION innodb_lock_wait_timeout = %s",
                (settings.mysql_lock_wait_seconds,),
            )

    return engine


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    if settings.database_url:
        return build_mysql_engine(settings.database_url.get_secret_value())
    if _sqlite_for_tools:
        return build_engine(settings.db_path)
    raise DatabaseConfigurationError("Set DATABASE_URL to a mysql+pymysql connection for MediaScribe")


@contextmanager
def read_snapshot(engine: Engine):
    with Session(engine) as session:
        if engine.dialect.name == "sqlite":
            # sqlite3 in legacy transaction mode does not begin on SELECT.
            session.connection().exec_driver_sql("BEGIN")
        yield session


@contextmanager
def write_session(engine: Engine):
    with Session(engine, expire_on_commit=False) as session:
        if engine.dialect.name == "mysql":
            # Serialize existing read-then-write operations across API and workers.
            for attempt in range(2):
                try:
                    session.connection().exec_driver_sql(
                        "SELECT id FROM app_write_lock WHERE id = 1 FOR UPDATE"
                    ).scalar_one()
                    break
                except OperationalError as error:
                    if attempt or error.orig.args[0] not in {1205, 1213}:
                        raise
                    # Retry only lock acquisition, before the caller does any work.
                    session.rollback()
                    sleep(0.05)
        else:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield session
        session.commit()
