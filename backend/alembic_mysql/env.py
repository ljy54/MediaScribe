from alembic import context
from app.db.session import get_engine

engine = context.config.attributes.get("engine") or get_engine()
if engine.dialect.name != "mysql" or context.is_offline_mode():
    raise RuntimeError("The MySQL migrations require an online MySQL connection")

with engine.connect() as connection:
    lock_name = connection.exec_driver_sql(
        "SELECT SHA2(CONCAT('mediascribe:migrations:', DATABASE()), 256)"
    ).scalar_one()
    if (
        connection.exec_driver_sql("SELECT GET_LOCK(%s, 30)", (lock_name,)).scalar_one()
        != 1
    ):
        raise RuntimeError("Could not acquire the MySQL migration lock")
    connection.commit()
    try:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()
    finally:
        connection.exec_driver_sql("SELECT RELEASE_LOCK(%s)", (lock_name,))
