from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.main as main


def test_session_identity_completes_when_local_account_matches(tmp_path, monkeypatch):
    class Browser:
        async def start(self, url): pass
        async def close(self): pass
    async def start(): return {'url': 'https://auth.example/', 'sessionId': 's1'}
    async def status(session):
        assert session == 's1'
        return {'sessionId': 's1', 'status': 'completed', 'accountId': 'relay-a', 'accountIds': ['relay-a'], 'accounts': [{'accountId': 'relay-a'}]}
    async def accounts():
        return [{'id': 'local-a', 'type': 'tiktok', 'uid': 'platform-uid-a', 'account': 'Alice', 'relayAccountRef': 'relay-a', 'status': 1}]
    async def auth(account_id):
        assert account_id == 'local-a'
        return {'status': 1}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', start)
    monkeypatch.setattr(main.client, 'account_auth_session_status', status)
    monkeypatch.setattr(main.client, 'list_accounts', accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', auth)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as http:
        response = http.post('/api/authorization-session')
        assert response.status_code == 200
        http.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"
        task = http.post('/api/authorization-tasks', json={'expected_username': 'alice'}).json()
        path = f"/api/authorization-tasks/{task['item']['id']}"
        headers = {'X-Viewer-Capability': task['viewer_capability']}
        assert http.post(path + '/start', headers=headers).status_code == 200
        item = http.post(path + '/finish', headers=headers).json()['item']
        assert item['status'] == 'completed'
        assert '绑定成功' in item['review_reason']
        assert '@Alice' in item['review_reason']
        assert 'platform-uid-a' in item['review_reason']
        assert http.get(path).json()['item'] == item


@pytest.mark.anyio
async def test_note_is_used_as_username_when_expected_is_empty(monkeypatch):
    async def auth(account_id):
        assert account_id == 'local-a'
        return {'status': 1}
    monkeypatch.setattr(main.client, 'account_auth_status', auth)
    accounts = [{'id': 'local-a', 'type': 'tiktok', 'uid': 'uid-1', 'account': 'mrmarpvf6k1', 'status': 1}]
    assert (await main._match_completed_account('', 'mrmarpvf6k1', accounts))['id'] == 'local-a'
    assert await main._match_completed_account('', 'mrmarpvf6k1', [*accounts, *accounts]) is None
    assert await main._match_completed_account('', '测试', accounts) is None


@pytest.mark.anyio
async def test_reconcile_promotes_task_when_account_was_synced_later(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path))
    path = main.settings.db_path
    main.init_db(path)
    task = main.create_authorization_task(path, 'task-1', 'mrmarpvf6k1', '')
    main.set_authorization_status(path, 'task-1', 'awaiting_review')
    async def accounts():
        return [{'id': 'local-a', 'type': 'tiktok', 'uid': 'uid-1', 'account': 'mrmarpvf6k1', 'status': 1}]
    async def auth(account_id):
        assert account_id == 'local-a'
        return {'status': 1}
    monkeypatch.setattr(main.client, 'list_accounts', accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', auth)
    await main.reconcile_authorization_tasks()
    item = main.get_authorization_task(path, 'task-1')
    assert item['status'] == 'completed'
    assert '绑定成功' in item['review_reason']
    assert '@mrmarpvf6k1' in item['review_reason']


@pytest.mark.parametrize('result,accounts,expected,auth_status,reason', [
    ({'status':'completed', 'accountId':'r'}, [], 'alice', 1, '会话'),
    ({'sessionId':'s', 'status':'SUCCESS', 'accountId':'r'}, [], 'alice', 1, '会话'),
    ({'sessionId':'s', 'status':'completed', 'accountIds':['r','r2']}, [], 'alice', 1, '多个'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'r','type':'tiktok','account':'alice'}], 'alice', 1, '映射'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'alice','relayAccountRef':'r'}, {'id':'2','type':'tiktok','account':'alice','relayAccountRef':'r'}], 'alice', 1, '映射'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'bob','relayAccountRef':'r'}], 'alice', 1, '用户名'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'alice','relayAccountRef':'r'}, {'id':'2','type':'tiktok','account':'alice','relayAccountRef':'other'}], 'alice', 1, '冲突'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'alice','relayAccountRef':'r'}], 'alice', True, '状态'),
])
@pytest.mark.anyio
async def test_ambiguous_evidence_never_confirms(monkeypatch, result, accounts, expected, auth_status, reason):
    async def list_accounts(): return accounts
    async def status(_): return {'status': auth_status}
    monkeypatch.setattr(main.client, 'list_accounts', list_accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', status)
    assert reason in await main.review_authorization_evidence(result, 's', expected)


@pytest.mark.anyio
async def test_auth_status_uses_authenticated_client_and_escaped_local_id(monkeypatch):
    from app.aitoearn import AiToEarnClient
    client = AiToEarnClient(main.settings)
    calls = []
    async def request(method, path, **kwargs):
        calls.append((method, path))
        return {'status': 1}
    monkeypatch.setattr(client, '_request', request)
    assert await client.account_auth_status('local/a') == {'status': 1}
    assert calls == [('GET', '/v2/channels/accounts/local%2Fa/auth-status')]


@pytest.mark.anyio
async def test_empty_expected_username_still_reports_candidate_identity(monkeypatch):
    async def list_accounts():
        return [{'id': 'local-a', 'type': 'tiktok', 'uid': 'uid-1', 'account': 'Alice', 'relayAccountRef': 'relay-a'}]
    async def status(_):
        return {'status': 1}
    monkeypatch.setattr(main.client, 'list_accounts', list_accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', status)
    reason = await main.review_authorization_evidence(
        {'sessionId': 's1', 'status': 'completed', 'accountId': 'relay-a'}, 's1', ''
    )
    assert '@Alice' in reason
    assert 'uid-1' in reason
    assert '本地授权状态正常' in reason
