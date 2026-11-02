import importlib.util
import json
from pathlib import Path

from ahsan_os.crypto import generate_symmetric_key
from ahsan_os.services.stream_backup import write_snapshot


def test_metadata_reader_authenticates_complete_snapshot(session, tmp_path):
    path = Path(__file__).resolve().parents[2] / 'deploy/windows/inspect_snapshot.py'
    spec = importlib.util.spec_from_file_location('desktop_metadata', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    key = generate_symmetric_key()
    key_file = tmp_path / 'key'
    key_file.write_text(key, encoding='ascii')
    archive = tmp_path / 'snapshot'
    info = write_snapshot(session.get_bind(), archive, key, batch_rows=32)
    result = module.inspect(archive, key_file)
    assert result['authenticated_footer'] is True
    assert sum(result['table_counts'].values()) == info['rows']
    assert result['sha256'] == info['sha256']
    assert 'ciphertext' not in json.dumps(result)
