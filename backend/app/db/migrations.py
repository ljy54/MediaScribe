import argparse
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Engine

from .session import DatabaseConfigurationError, get_engine

BACKEND = Path(__file__).resolve().parents[2]


def migration_config(dialect: str) -> Config:
    location = "alembic_mysql" if dialect == "mysql" else "alembic"
    config = Config()
    config.set_main_option(
        "script_location", str(BACKEND / location).replace("%", "%%")
    )
    return config


def upgrade(engine: Engine) -> None:
    config = migration_config(engine.dialect.name)
    config.attributes["engine"] = engine
    command.upgrade(config, "head")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Upgrade the configured application database."
    )
    parser.parse_args()
    try:
        engine = get_engine()
    except DatabaseConfigurationError as error:
        parser.error(str(error))
    upgrade(engine)


if __name__ == "__main__":
    main()
