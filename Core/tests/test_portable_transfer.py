import json,zipfile
import pytest
from tools.portable_transfer import encrypt_state,decrypt_state,save,unlock,verify,update_integrity
import base64


def test_portable_state_and_snapshots_keep_secrets_encrypted(tmp_path):
    root=tmp_path/'package';root.mkdir();(root/'Protected').mkdir();(root/'Workspace/Core').mkdir(parents=True)
    key=b'1'*32;keyfile=tmp_path/'separate.key';keyfile.write_text(base64.urlsafe_b64encode(key).decode())
    hidden={'Workspace/Core/.env':b'CORE_SERVICE_SECRET=some-real-secret-value-longer-than-24',
        'Workspace/Core/legacy.json':b'{"secret":"some-real-secret-value-longer-than-24"}'}
    sealed=encrypt_state(hidden,key);assert b'some-real-secret' not in sealed
    (root/'Protected/Private-State.aossecure').write_bytes(sealed)
    (root/'Workspace/Core/readme.md').write_text('Safe source')
    assert decrypt_state(sealed,key)==hidden
    with pytest.raises(Exception):decrypt_state(sealed,b'2'*32)
    unlock(root,keyfile)
    first=save(root,keyfile);second=save(root,keyfile)
    assert first['verified_snapshot']!=second['verified_snapshot']
    assert verify(root)>0
    for result in [first,second]:
        with zipfile.ZipFile(result['verified_snapshot']) as z:
            assert 'Workspace/Core/.env' not in z.namelist()
            assert 'Workspace/Core/legacy.json' not in z.namelist()
            assert all(not n.startswith('Snapshots/') for n in z.namelist())
            assert z.read('Workspace/Core/readme.md')==b'Safe source'


def test_unlock_refuses_differing_data_before_any_write(tmp_path):
    root=tmp_path/'package';root.mkdir();(root/'Protected').mkdir()
    key=b'3'*32;keyfile=tmp_path/'key';keyfile.write_text(base64.urlsafe_b64encode(key).decode())
    (root/'Protected/Private-State.aossecure').write_bytes(encrypt_state({'new.txt':b'new','existing.txt':b'original'},key))
    (root/'existing.txt').write_bytes(b'newer local content')
    with pytest.raises(ValueError):unlock(root,keyfile)
    assert not (root/'new.txt').exists() and (root/'existing.txt').read_bytes()==b'newer local content'


def test_new_hardcoded_credentials_are_protected_on_save(tmp_path):
    root=tmp_path/'package';root.mkdir();(root/'Protected').mkdir()
    key=b'4'*32;keyfile=tmp_path/'key';keyfile.write_text(base64.urlsafe_b64encode(key).decode())
    (root/'Protected/Private-State.aossecure').write_bytes(encrypt_state({},key))
    (root/'bad.py').write_text('token="sk-'+'a'*40+'"')
    result=save(root,keyfile)
    with zipfile.ZipFile(result['verified_snapshot']) as z:assert 'bad.py' not in z.namelist()
    assert 'bad.py' in decrypt_state((root/'Protected/Private-State.aossecure').read_bytes(),key)
