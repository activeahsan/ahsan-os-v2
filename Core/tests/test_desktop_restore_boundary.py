import importlib.util
from pathlib import Path
import pytest
from sqlalchemy import create_engine


@pytest.mark.parametrize('url',[
    'sqlite+pysqlite:///:memory:',
    'postgresql+psycopg://postgres:synthetic@remote.example/ahsan_desktop_test',
    'postgresql+psycopg://postgres:synthetic@127.0.0.1/existing_production',
])
def test_restore_rejects_unsafe_destinations_without_connecting(url):
    path=Path(__file__).resolve().parents[2]/'deploy/windows/materialize_snapshot.py'
    spec=importlib.util.spec_from_file_location('desktop_restore',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    engine=create_engine(url,hide_parameters=True)
    with pytest.raises(ValueError):
        module.require_local_destination(engine)
    engine.dispose()
