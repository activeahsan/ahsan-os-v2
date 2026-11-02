from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy import text

from ahsan_os.models import Base
from ahsan_os.settings import get_settings


def test_initial_migration_builds_the_complete_schema(tmp_path, monkeypatch):
    database = tmp_path / "migration.sqlite3"
    url = f"sqlite+pysqlite:///{database.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    try:
        config = Config("alembic.ini")
        command.upgrade(config, "head")
        actual = set(inspect(create_engine(url)).get_table_names())
        assert set(Base.metadata.tables) <= actual
        assert "alembic_version" in actual
    finally:
        get_settings.cache_clear()


def test_additive_plan_migrations_preserve_existing_rows(tmp_path,monkeypatch):
    database=tmp_path/'existing.sqlite3'
    url=f'sqlite+pysqlite:///{database.as_posix()}'
    engine=create_engine(url)
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE daily_pulses (pulse_id VARCHAR(36) PRIMARY KEY)'))
        connection.execute(text('CREATE TABLE commitments (commitment_id VARCHAR(36) PRIMARY KEY)'))
        connection.execute(text("INSERT INTO daily_pulses VALUES ('existing-pulse')"))
        connection.execute(text("INSERT INTO commitments VALUES ('existing-commitment')"))
    monkeypatch.setenv('DATABASE_URL',url);monkeypatch.setenv('ENVIRONMENT','test');get_settings.cache_clear()
    try:
        config=Config('alembic.ini')
        command.stamp(config,'0010_delivery_narratives')
        command.upgrade(config,'0012_commitment_archive')
        with engine.connect() as connection:
            assert connection.execute(text('SELECT pulse_id,submission_meta FROM daily_pulses')).one()==('existing-pulse',None)
            assert connection.execute(text('SELECT commitment_id,archived_at FROM commitments')).one()==('existing-commitment',None)
    finally:
        engine.dispose();get_settings.cache_clear()

