import os
import stat

from app.credential_vault import CredentialVault


def test_vault_round_trip_is_encrypted_and_permission_scoped(tmp_path):
    vault = CredentialVault(tmp_path)
    secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
    vault.put('task-1', 'alice@example.com', 'SuperSecret99!', {'server': 'http://proxy:7890'}, secret)

    assert vault.get('task-1') == {
        'login': 'alice@example.com',
        'password': 'SuperSecret99!',
        'explicit_proxy': {'server': 'http://proxy:7890'},
        'two_factor_secret': secret,
        'workspace_id': '',
    }

    raw = vault.path.read_bytes()
    assert b'SuperSecret99!' not in raw
    assert b'alice@example.com' not in raw
    assert stat.S_IMODE(os.stat(vault.path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(vault.key_path).st_mode) == 0o600

    # A new instance (process restart) decrypts the same entry.
    assert CredentialVault(tmp_path).get('task-1')['password'] == 'SuperSecret99!'


def test_vault_delete_and_corrupt_file_are_safe(tmp_path):
    vault = CredentialVault(tmp_path)
    vault.put('task-2', 'bob@example.com', 'AnotherPass88!')
    vault.delete('task-2')
    assert vault.get('task-2') is None

    vault.path.write_bytes(b'not-a-fernet-token')
    assert vault.get('task-2') is None
    assert list(tmp_path.glob('credential-vault.json.corrupt-*'))


def test_vault_remembers_the_workspace_a_login_belongs_to(tmp_path):
    from app.credential_vault import CredentialVault

    vault = CredentialVault(tmp_path)
    vault.put('t1', 'u1', 'p1', None, '', 'ws_0123456789abcdef')
    entry = vault.get('t1')
    assert entry is not None
    assert entry['workspace_id'] == 'ws_0123456789abcdef'
    vault.put('t2', 'u2', 'p2')
    assert vault.get('t2')['workspace_id'] == ''
