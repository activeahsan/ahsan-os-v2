from __future__ import annotations

from logging.config import fileConfig

from alembic import context

from ahsan_os.database import Base
from ahsan_os.settings import get_settings
from ahsan_os import models  # noqa: F401


config = context.config
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    from sqlalchemy import engine_from_config, pool

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        hide_parameters=True,
    )
    with connectable.connect() as connection:
        if connection.dialect.name == 'postgresql':
            from sqlalchemy import text
            connection.execute(text('SELECT pg_advisory_lock(716013, 2)'))
            connection.commit()
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        try:
            with context.begin_transaction():
                context.run_migrations()
        finally:
            if connection.dialect.name == 'postgresql':
                connection.rollback()
                connection.execute(text('SELECT pg_advisory_unlock(716013, 2)'))
                connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
