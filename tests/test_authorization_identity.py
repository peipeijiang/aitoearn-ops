from dataclasses import replace
import threading
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main


def test_approved_session_binds_automatically_when_its_mapping_arrives(tmp_path, monkeypatch):
    mapping_visible = threading.Event()
    closed = threading.Event()

    class Browser:
        async def start(self, url): pass
        async def close(self): closed.set()

    async def start():
        return {'url': 'https://auth.example/', 'sessionId': 's1'}

    async def status(session):
        assert session == 's1'
        return {'sessionId': 's1', 'status': 'completed', 'accountId': 'relay-a', 'accountIds': ['relay-a']}

    async def accounts():
        return [{
            'id': 'local-a', 'type': 'tiktok', 'uid': 'platform-uid-a', 'account': 'Alice',
            'relayAccountRef': 'relay-a' if mapping_visible.is_set() else 'relay-existing', 'status': 1,
        }]

    async def auth(account_id):
        assert account_id == 'local-a'
        return {'status': 1}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'AUTH_STATUS_POLL_SECONDS', 0.02)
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

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            item = http.get(path).json()['item']
            if item['auto_stage'] == 'binding':
                break
            time.sleep(0.02)
        assert item['auto_stage'] == 'binding'
        assert item['status'] == 'waiting'
        assert not closed.is_set()

        mapping_visible.set()
        assert closed.wait(3)
        item = http.get(path).json()['item']
        assert item['status'] == 'completed'
        assert item['outcome']['reason_code'] == 'bound'
        assert '绑定成功' in item['review_reason']
        assert '@Alice' in item['review_reason']
        assert 'platform-uid-a' in item['review_reason']


def test_listing_legacy_task_does_not_bind_preexisting_username(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path))

    async def accounts():
        return [{'id': 'local-a', 'type': 'tiktok', 'account': 'alice', 'status': 1}]

    monkeypatch.setattr(main.client, 'list_accounts', accounts)
    with TestClient(main.app) as http:
        path = main.settings.db_path
        main.create_authorization_task(path, 'old-task', 'alice', '')
        main.set_authorization_status(path, 'old-task', 'awaiting_review')
        assert http.get('/api/authorization-tasks/old-task').json()['item']['status'] == 'awaiting_review'


@pytest.mark.parametrize('result,accounts,expected,auth_status,reason', [
    ({'status':'completed', 'accountId':'r'}, [], 'alice', 1, '会话'),
    ({'sessionId':'s', 'status':'SUCCESS', 'accountId':'r'}, [], 'alice', 1, '会话'),
    ({'sessionId':'s', 'status':'completed', 'accountIds':['r','r2']}, [], 'alice', 1, '多个'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'r','type':'tiktok','account':'alice'}], 'alice', 1, '映射'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'alice','relayAccountRef':'r'}, {'id':'2','type':'tiktok','account':'alice','relayAccountRef':'r'}], 'alice', 1, '映射'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'bob','relayAccountRef':'r','status':1}], 'alice', 1, '用户名'),
    ({'sessionId':'s', 'status':'completed', 'accountId':'r'}, [{'id':'1','type':'tiktok','account':'alice','relayAccountRef':'r','status':1}], 'alice', True, '状态'),
])
@pytest.mark.anyio
async def test_ambiguous_evidence_never_confirms(monkeypatch, result, accounts, expected, auth_status, reason):
    async def list_accounts(): return accounts
    async def status(_): return {'status': auth_status}
    monkeypatch.setattr(main.client, 'list_accounts', list_accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', status)
    state, detail = await main.review_authorization_evidence(result, 's', expected)
    assert state != 'completed'
    assert reason in detail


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
        return [{'id': 'local-a', 'type': 'tiktok', 'uid': 'uid-1', 'account': 'Alice', 'relayAccountRef': 'relay-a', 'status': 1}]
    async def status(_):
        return {'status': 1}
    monkeypatch.setattr(main.client, 'list_accounts', list_accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', status)
    state, reason = await main.review_authorization_evidence(
        {'sessionId': 's1', 'status': 'completed', 'accountId': 'relay-a'}, 's1', ''
    )
    assert state == 'completed'
    assert '@Alice' in reason
    assert 'uid-1' in reason
    assert '本地授权状态正常' in reason
