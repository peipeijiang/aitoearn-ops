from dataclasses import replace

from fastapi.testclient import TestClient

import app.main as main


def establish_session(client):
    # TestClient talks directly to the stripped backend path, without nginx.
    response = client.post('/api/authorization-session')
    assert response.status_code == 200
    token = response.cookies[main.OPERATOR_COOKIE]
    client.headers['Cookie'] = f'{main.OPERATOR_COOKIE}={token}'
    return token


def test_authorization_task_is_visible_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        created = client.post("/api/authorization-tasks", json={"note": "工作账号", "expected_username": "alice"})
        assert created.status_code == 201
        task = created.json()["item"]
        assert task["status"] == "pending"
        assert task["expected_username"] == "alice"
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        task["status"] = "expired"
        stable = {k: v for k, v in task.items() if k not in ("outcome", "human_seconds_left")}
        listed = {k: v for k, v in client.get("/api/authorization-tasks").json()["items"][0].items() if k not in ("outcome", "human_seconds_left")}
        assert listed == stable
        single = {k: v for k, v in client.get(f"/api/authorization-tasks/{task['id']}").json()["item"].items() if k not in ("outcome", "human_seconds_left")}
        assert single == stable
        assert client.get("/api/authorization-tasks/missing").status_code == 404


def test_workbench_offers_task_creation_and_explains_unavailable_authorization(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        page = client.get("/")
        assert page.status_code == 200
        assert 'id="auth-quick-add"' in page.text
        assert 'id="auth-open-sheet"' in page.text
        assert 'id="authorization-tasks"' in page.text
        assert "身份待核对" in page.text


def test_viewer_capability_is_private_and_required(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        response = client.post("/api/authorization-tasks", json={})
        assert response.status_code == 201
        task = response.json()["item"]
        secret = response.json()["viewer_capability"]
        assert len(secret) >= 40
        assert secret not in client.get("/api/authorization-tasks").text
        assert secret not in client.get(f"/api/authorization-tasks/{task['id']}").text
        assert client.post(f"/api/authorization-tasks/{task['id']}/start").status_code == 403
        assert client.post(f"/api/authorization-tasks/{task['id']}/start", headers={"X-Viewer-Capability": "wrong"}).status_code == 403


def test_operator_can_use_and_close_isolated_viewer(tmp_path, monkeypatch):
    class Browser:
        closed = False
        async def start(self, url):
            assert url == 'https://auth.example/secret'
        async def screenshot(self):
            return b'picture'
        async def input(self, action):
            return {'hit': 'button「继续」', 'url': 'https://auth.example/secret'}
        async def close(self):
            self.closed = True
    browser = Browser()
    async def upstream():
        return {'url': 'https://auth.example/secret', 'sessionId': 'session'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', lambda: browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        task_id = created['item']['id']
        path = f'/api/authorization-tasks/{task_id}'
        headers = {'X-Viewer-Capability': created['viewer_capability'], 'Origin': 'http://testserver'}
        assert client.post(path + '/start', headers=headers).status_code == 200
        assert client.post(path + '/viewer/frame').status_code == 403
        frame = client.post(path + '/viewer/frame', headers=headers)
        assert frame.content == b'picture'
        assert frame.headers['cache-control'] == 'no-store'
        # The viewer needs to know what a click landed on, otherwise an overlay
        # hit looks exactly like a successful click.
        clicked = client.post(path + '/viewer/input', headers=headers, json={'type': 'click', 'x': 12, 'y': 34})
        assert clicked.status_code == 200
        assert clicked.json() == {'ok': True, 'hit': 'button「继续」'}
        assert client.post(path + '/cancel', headers=headers).json()['item']['status'] == 'canceled'
        assert browser.closed
        assert client.post(path + '/viewer/frame', headers=headers).status_code == 403


def test_same_origin_and_https_are_required(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=False))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        monkeypatch.setattr(main, 'settings', replace(main.settings, viewer_allow_insecure_test=True))
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        monkeypatch.setattr(main, 'settings', replace(main.settings, viewer_allow_insecure_test=False))
        path = f"/api/authorization-tasks/{created['item']['id']}/start"
        secret = created['viewer_capability']
        assert client.post(path, headers={'Origin': 'http://testserver', 'X-Viewer-Capability': secret}).status_code == 403
        monkeypatch.setattr(main, 'settings', replace(main.settings, viewer_allow_insecure_test=True))
        assert client.post(path, headers={'Origin': 'https://evil.example', 'X-Viewer-Capability': secret}).status_code == 403


def test_expired_session_rejects_frames_and_is_cleaned(tmp_path, monkeypatch):
    class Browser:
        closed = False
        async def start(self, url): pass
        async def screenshot(self): return b'frame'
        async def close(self): self.closed = True
    browser = Browser()
    async def upstream(): return {'url': 'https://auth.example/path', 'sessionId': 'abc'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', lambda: browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        task_id = created['item']['id']
        path = f'/api/authorization-tasks/{task_id}'
        headers = {'Origin': 'http://testserver', 'X-Viewer-Capability': created['viewer_capability']}
        assert client.post(path + '/start', headers=headers).status_code == 200
        monkeypatch.setattr(main, 'settings', replace(main.settings, viewer_idle_seconds=0))
        assert client.post(path + '/viewer/frame', headers=headers).status_code == 403
    assert browser.closed


def test_upstream_failure_does_not_expose_secrets_and_revokes_access(tmp_path, monkeypatch):
    class Browser:
        closed = False
        async def close(self): self.closed = True
    browser = Browser()
    async def upstream(): raise RuntimeError('sensitive upstream detail')
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', lambda: browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        headers = {'X-Viewer-Capability': created['viewer_capability']}
        response = client.post(path + '/start', headers=headers)
        assert response.status_code == 502
        assert 'sensitive upstream detail' not in response.text
        assert browser.closed
        assert client.get(path).json()['item']['status'] == 'failed'
        assert client.post(path + '/start', headers=headers).status_code == 403


def test_start_expiring_during_browser_launch_closes_it(tmp_path, monkeypatch):
    import threading
    import asyncio
    entered, release = threading.Event(), threading.Event()
    class Browser:
        closed = False
        async def start(self, url):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
        async def close(self): self.closed = True
    browser = Browser()
    async def upstream(): return {'url': 'https://auth.example/path', 'sessionId': 'abc'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', lambda: browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        result = []
        worker = threading.Thread(target=lambda: result.append(client.post(path + '/start', headers={'X-Viewer-Capability': created['viewer_capability']})))
        worker.start()
        assert entered.wait(5)
        monkeypatch.setattr(main, 'settings', replace(main.settings, viewer_idle_seconds=0))
        release.set()
        worker.join(5)
        assert not worker.is_alive()
        assert result[0].status_code == 502
        assert browser.closed
        assert client.get(path).json()['item']['status'] == 'expired'


def test_viewer_is_task_bound_and_limits_parallel_sessions(tmp_path, monkeypatch):
    class Browser:
        async def start(self, url): pass
        async def close(self): pass
    async def upstream(): return {'url': 'https://auth.example/path', 'sessionId': 'abc'}
    assert main.settings.viewer_limit == 10
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True, viewer_limit=2))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        tasks = [client.post('/api/authorization-tasks', json={}).json() for _ in range(3)]
        path = lambda task: f"/api/authorization-tasks/{task['item']['id']}/start"
        headers = lambda task: {'X-Viewer-Capability': task['viewer_capability']}
        assert client.post(path(tasks[0]), headers=headers(tasks[1])).status_code == 403
        assert client.post(path(tasks[0]), headers=headers(tasks[0])).status_code == 200
        assert client.post(path(tasks[1]), headers=headers(tasks[1])).status_code == 200
        assert client.post(path(tasks[2]), headers=headers(tasks[2])).status_code == 429


def test_failed_task_can_be_retried_with_a_new_private_capability(tmp_path, monkeypatch):
    class Browser:
        async def start(self, url): pass
        async def close(self): pass
    attempts = []
    async def upstream():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('secret')
        return {'url': 'https://auth.example/path', 'sessionId': 'new-session'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        old = created['viewer_capability']
        assert client.post(path + '/start', headers={'X-Viewer-Capability': old}).status_code == 502
        response = client.post(path + '/retry')
        assert response.status_code == 200
        new = response.json()['viewer_capability']
        assert new != old
        assert response.json()['item']['status'] == 'pending'
        assert response.json()['item']['attempt_count'] == 2
        assert client.post(path + '/start', headers={'X-Viewer-Capability': old}).status_code == 403
        assert client.post(path + '/retry').status_code == 409
        assert new not in client.get(path).text
        assert client.post(path + '/start', headers={'X-Viewer-Capability': new}).json()['item']['status'] == 'waiting'
        assert len(attempts) == 2


def test_finish_checks_the_started_session_but_does_not_guess_account_identity(tmp_path, monkeypatch):
    class Browser:
        async def start(self, url): pass
        async def close(self): pass
    async def start(): return {'url': 'https://auth.example/path', 'sessionId': 'relay-session'}
    seen = []
    async def status(session_id):
        seen.append(session_id)
        return {'status': 'SUCCESS', 'accountId': 'relay-account', 'username': 'alice', 'authStatus': 'NORMAL'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', start)
    monkeypatch.setattr(main.client, 'account_auth_session_status', status, raising=False)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={'expected_username': 'alice'}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        headers = {'X-Viewer-Capability': created['viewer_capability']}
        assert client.post(path + '/start', headers=headers).status_code == 200
        assert client.post(path + '/finish', headers=headers).json()['item']['status'] == 'waiting'
        assert seen == ['relay-session']
        assert 'relay-session' not in client.get(path).text


def test_late_session_status_cannot_override_cancellation_and_retry(tmp_path, monkeypatch):
    import asyncio
    import threading
    entered, release = threading.Event(), threading.Event()
    class Browser:
        async def start(self, url): pass
        async def close(self): pass
    async def start(): return {'url': 'https://auth.example/path', 'sessionId': 'one'}
    async def status(_):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return {'sessionId': 'one', 'status': 'completed', 'accountId': 'relay-one'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', start)
    monkeypatch.setattr(main.client, 'account_auth_session_status', status)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        headers = {'X-Viewer-Capability': created['viewer_capability']}
        assert client.post(path + '/start', headers=headers).status_code == 200
        responses = []
        thread = threading.Thread(target=lambda: responses.append(client.post(path + '/finish', headers=headers)))
        thread.start()
        assert entered.wait(5)
        assert client.post(path + '/cancel', headers=headers).json()['item']['status'] == 'canceled'
        retry = client.post(path + '/retry')
        assert retry.status_code == 200
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        assert responses[0].status_code == 409
        assert client.get(path).json()['item']['status'] == 'pending'


def test_task_list_includes_older_than_200(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        for i in range(205):
            assert client.post('/api/authorization-tasks', json={'note': str(i)}).status_code == 201
        items = client.get('/api/authorization-tasks').json()['items']
        assert len(items) == 205
        assert {item['note'] for item in items} == {str(i) for i in range(205)}


def test_closing_browser_keeps_slot_until_close_finishes(tmp_path, monkeypatch):
    import asyncio
    import threading
    started, release = threading.Event(), threading.Event()
    class Browser:
        async def start(self, url): pass
        async def close(self):
            started.set()
            await asyncio.to_thread(release.wait, 5)
    async def upstream(): return {'url': 'https://auth.example/', 'sessionId': 'x'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True, viewer_limit=2))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        tasks = [client.post('/api/authorization-tasks', json={}).json() for _ in range(3)]
        def path(t): return '/api/authorization-tasks/' + t['item']['id']
        def headers(t): return {'X-Viewer-Capability': t['viewer_capability']}
        for t in tasks[:2]: assert client.post(path(t) + '/start', headers=headers(t)).status_code == 200
        worker = threading.Thread(target=lambda: client.post(path(tasks[0]) + '/cancel', headers=headers(tasks[0])))
        worker.start()
        assert started.wait(5)
        assert client.post(path(tasks[2]) + '/start', headers=headers(tasks[2])).status_code == 429
        release.set(); worker.join(5)
        assert client.post(path(tasks[2]) + '/start', headers=headers(tasks[2])).status_code == 200


def test_manual_drag_validates_before_mouse_down():
    import asyncio
    from app.auth_viewer import ViewerBrowser
    class Mouse:
        def __init__(self): self.events = []
        async def move(self, x, y): self.events.append(('move', x, y))
        async def down(self): self.events.append(('down',))
        async def up(self): self.events.append(('up',))
    class Page: pass
    page = Page(); page.mouse = Mouse()
    browser = ViewerBrowser(); browser.page = lambda: page
    asyncio.run(browser.input({'type': 'drag', 'points': [[10, 20], [40, 50], [70, 60]]}))
    assert page.mouse.events == [('move', 10, 20), ('down',), ('move', 40, 50), ('move', 70, 60), ('up',)]
    import pytest
    with pytest.raises(ValueError): asyncio.run(browser.input({'type': 'drag', 'points': [[10, 20], [1024, 0]]}))
    assert len(page.mouse.events) == 5


def test_authorization_browser_uses_optional_shared_proxy(monkeypatch):
    import asyncio
    import playwright.async_api
    from app.auth_viewer import ViewerBrowser

    seen = {}

    class Page:
        async def goto(self, url, **kwargs):
            seen['destination'] = url

    class Context:
        async def new_page(self): return Page()

    class Browser:
        async def new_context(self, **kwargs):
            seen['context'] = kwargs
            return Context()

    class Chromium:
        async def launch(self, **kwargs): return Browser()

    class Manager:
        async def start(self):
            class Playwright: chromium = Chromium()
            return Playwright()

    monkeypatch.setattr(playwright.async_api, 'async_playwright', lambda: Manager())
    monkeypatch.setenv('OPS_AUTH_PROXY_SERVER', 'http://proxy.example:8080')
    monkeypatch.setenv('OPS_BROWSER_EGRESS', 'off')
    monkeypatch.setenv('OPS_AUTH_PROXY_USERNAME', 'synthetic-user')
    monkeypatch.setenv('OPS_AUTH_PROXY_PASSWORD', 'synthetic-password')
    asyncio.run(ViewerBrowser().start('https://auth.example/'))
    assert seen['context']['proxy'] == {
        'server': 'http://proxy.example:8080',
        'username': 'synthetic-user',
        'password': 'synthetic-password',
    }

def test_browser_cookie_binds_viewer_and_retry_is_session_gated(tmp_path, monkeypatch):
    class Browser:
        async def start(self, url): pass
        async def screenshot(self): return b'frame'
        async def close(self): pass
    async def upstream(): return {'url': 'https://auth.example/', 'sessionId': 'x'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='https://testserver/ops', viewer_allow_insecure_test=False))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)

    async def proxy(scope, receive, send):
        if scope['type'] == 'http' and scope['path'].startswith('/ops/'):
            scope = dict(scope, path=scope['path'][4:], raw_path=scope['raw_path'][4:])
        await main.app(scope, receive, send)

    with TestClient(proxy, base_url='https://testserver', headers={'Origin': 'https://testserver'}) as client:
        assert client.post('/ops/api/authorization-tasks', json={}).status_code == 403
        first = client.post('/ops/api/authorization-session')
        cookie = first.headers['set-cookie']
        assert all(flag in cookie.lower() for flag in ['secure', 'httponly', 'samesite=strict', 'path=/ops'])
        token = first.cookies[main.OPERATOR_COOKIE]
        assert len(token) >= 40 and token not in first.text
        assert 'set-cookie' not in client.post('/ops/api/authorization-session').headers
        created = client.post('/ops/api/authorization-tasks', json={}).json()
        path = '/ops/api/authorization-tasks/' + created['item']['id']
        cap = {'X-Viewer-Capability': created['viewer_capability']}
        assert token not in client.get('/ops/api/authorization-tasks').text
        assert client.post(path + '/start', headers=cap).status_code == 200
        client.cookies.clear()
        assert client.post(path + '/viewer/frame', headers=cap).status_code == 403
        assert client.post(path + '/cancel', headers=cap).status_code == 403
        client.post('/ops/api/authorization-session')
        assert client.post(path + '/viewer/frame', headers=cap).status_code == 403
        client.cookies.clear()
        client.cookies.set(main.OPERATOR_COOKIE, token, domain='testserver.local', path='/ops')
        assert client.post(path + '/viewer/frame', headers=cap).status_code == 200
        assert client.post(path + '/cancel', headers=cap).status_code == 200
        client.cookies.clear()
        assert client.post(path + '/retry').status_code == 403
        assert client.post('/ops/api/authorization-session', headers={'Origin': 'https://evil.example'}).status_code == 403
        client.post('/ops/api/authorization-session')
        assert client.post(path + '/retry').status_code == 200


def test_same_operator_cookie_can_restore_owned_capabilities_but_others_cannot(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        assert client.post('/api/authorization-session/capabilities', json={}).status_code == 403
        token = establish_session(client)
        created = client.post('/api/authorization-tasks', json={'note': 'my-task'}).json()
        restored = client.post('/api/authorization-session/capabilities', json={})
        assert restored.status_code == 200
        assert restored.headers.get('cache-control') == 'no-store'
        assert restored.json()['capabilities'] == {created['item']['id']: created['viewer_capability']}
        # Different operator session cannot see first operator's capabilities
        client.headers.pop('Cookie', None)
        client.cookies.clear()
        establish_session(client)
        other = client.post('/api/authorization-session/capabilities', json={})
        assert other.status_code == 200
        assert other.json()['capabilities'] == {}
        # Original operator cookie still restores its capability
        client.headers['Cookie'] = f'{main.OPERATOR_COOKIE}={token}'
        again = client.post('/api/authorization-session/capabilities', json={})
        assert again.json()['capabilities'] == {created['item']['id']: created['viewer_capability']}


def test_old_operator_cookie_is_rejected_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        token = establish_session(client)
        created = client.post('/api/authorization-tasks', json={}).json()
    with TestClient(main.app, headers={'Origin': 'http://testserver', 'Cookie': f'{main.OPERATOR_COOKIE}={token}'}) as client:
        assert client.post('/api/authorization-tasks', json={}).status_code == 403
        path = '/api/authorization-tasks/' + created['item']['id']
        assert client.post(path + '/retry').status_code == 403
        fresh = establish_session(client)
        assert fresh != token
        assert client.post(path + '/retry').status_code == 200


def test_cookie_paths_follow_public_base_url(tmp_path, monkeypatch):
    for base, expected in [('https://testserver', '/'), ('https://testserver/custom/nested/', '/custom/nested')]:
        monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url=base))
        with TestClient(main.app, base_url='https://testserver', headers={'Origin': 'https://testserver'}) as client:
            response = client.post('/api/authorization-session')
            assert f'Path={expected}' in response.headers['set-cookie']


def test_late_viewer_failure_does_not_override_terminal_status(tmp_path, monkeypatch):
    import asyncio
    import threading
    for operation in ('frame', 'input'):
        for terminal in ('canceled', 'awaiting_review', 'expired'):
            entered, release = threading.Event(), threading.Event()
            class Browser:
                async def start(self, url): pass
                async def screenshot(self):
                    entered.set()
                    await asyncio.to_thread(release.wait, 5)
                    raise RuntimeError('late frame error')
                async def input(self, action):
                    entered.set()
                    await asyncio.to_thread(release.wait, 5)
                    raise RuntimeError('late input error')
                async def close(self): pass
            async def upstream(): return {'url': 'https://auth.example/', 'sessionId': 'x'}
            async def status(_): return {}
            monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
            monkeypatch.setattr(main, 'create_viewer_browser', Browser)
            monkeypatch.setattr(main.client, 'start_account_auth', upstream)
            monkeypatch.setattr(main.client, 'account_auth_session_status', status)
            with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
                establish_session(client)
                created = client.post('/api/authorization-tasks', json={}).json()
                task_id = created['item']['id']
                path = '/api/authorization-tasks/' + task_id
                headers = {'X-Viewer-Capability': created['viewer_capability']}
                assert client.post(path + '/start', headers=headers).status_code == 200
                worker = threading.Thread(target=lambda: client.post(path + '/viewer/' + operation, headers=headers, json={}))
                worker.start()
                assert entered.wait(5)
                # Directly initiate the lifecycle transition so input may remain in flight.
                session = main.viewer_sessions[task_id]
                future = client.portal.start_task_soon(main.close_viewer, task_id, terminal)
                for _ in range(500):
                    if session['closing']: break
                    threading.Event().wait(.01)
                assert session['closing']
                release.set()
                worker.join(5)
                future.result(timeout=5)
                assert client.get(path).json()['item']['status'] == terminal


def test_viewer_idle_timeout_environment_bounds():
    import os
    import subprocess
    import sys
    for raw, expected in [('1', '60'), ('999999', '86400'), ('bad', '1800'), ('900', '900')]:
        env = dict(os.environ, OPS_VIEWER_IDLE_SECONDS=raw)
        output = subprocess.check_output([sys.executable, '-c', 'from app.config import settings; print(settings.viewer_idle_seconds)'], env=env, text=True)
        assert output.strip() == expected


def test_attach_viewer_rebinds_a_window_left_open_across_a_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        created = client.post("/api/authorization-tasks", json={})
        task = created.json()["item"]
        # No browser yet: the window must be told to reopen from the row.
        assert client.post(f"/api/authorization-tasks/{task['id']}/viewer/attach").status_code == 409
        main.viewer_sessions[task["id"]] = {"closing": False, "activity": main.time.monotonic()}
        main.viewer_capabilities[task["id"]] = "capability-after-retry"
        try:
            attached = client.post(f"/api/authorization-tasks/{task['id']}/viewer/attach")
            assert attached.status_code == 200
            assert attached.headers["Cache-Control"] == "no-store"
            assert attached.json()["viewer_capability"] == "capability-after-retry"
            # The endpoint is not a capability bypass: another operator cannot
            # reach it without a session cookie.
            client.headers.pop("Cookie", None)
            assert client.post(f"/api/authorization-tasks/{task['id']}/viewer/attach").status_code == 403
        finally:
            main.viewer_sessions.pop(task["id"], None)
            main.viewer_capabilities.pop(task["id"], None)


def test_attach_viewer_refuses_a_different_operator(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        owner = establish_session(client)
        created = client.post("/api/authorization-tasks", json={})
        task = created.json()["item"]
        main.viewer_sessions[task["id"]] = {"closing": False, "activity": main.time.monotonic()}
        main.viewer_capabilities[task["id"]] = "capability-after-retry"
        main.viewer_owners[task["id"]] = owner
        try:
            second = TestClient(main.app, headers={"Origin": "http://testserver"})
            assert second.post("/api/authorization-session").status_code == 200
            token = second.cookies[main.OPERATOR_COOKIE]
            response = second.post(
                f"/api/authorization-tasks/{task['id']}/viewer/attach",
                headers={"Cookie": f"{main.OPERATOR_COOKIE}={token}"},
            )
            assert response.status_code == 403
        finally:
            main.viewer_sessions.pop(task["id"], None)
            main.viewer_capabilities.pop(task["id"], None)
            main.viewer_owners.pop(task["id"], None)


def test_attach_viewer_reclaims_a_window_whose_owner_session_is_gone(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        created = client.post("/api/authorization-session")
        assert created.status_code == 200
        stale = client.cookies[main.OPERATOR_COOKIE]
        main.operator_sessions.discard(stale)
        task_id = "task_reclaim"
        main.viewer_sessions[task_id] = {"closing": False, "activity": main.time.monotonic()}
        main.viewer_capabilities[task_id] = "cap-after-restart"
        main.viewer_owners[task_id] = stale
        try:
            fresh = TestClient(main.app, headers={"Origin": "http://testserver"})
            assert fresh.post("/api/authorization-session").status_code == 200
            token = fresh.cookies[main.OPERATOR_COOKIE]
            response = fresh.post(
                f"/api/authorization-tasks/{task_id}/viewer/attach",
                headers={"Cookie": f"{main.OPERATOR_COOKIE}={token}"},
            )
            assert response.status_code == 200
            assert response.json()["viewer_capability"] == "cap-after-restart"
            assert main.viewer_owners[task_id] == token
        finally:
            main.viewer_sessions.pop(task_id, None)
            main.viewer_capabilities.pop(task_id, None)
            main.viewer_owners.pop(task_id, None)


def test_attach_viewer_takes_over_an_idle_owner_session(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        owner = client.cookies[main.OPERATOR_COOKIE]
        main.viewer_sessions["task_idle"] = {"closing": False, "activity": main.time.monotonic()}
        main.viewer_capabilities["task_idle"] = "cap-idle"
        main.viewer_owners["task_idle"] = owner
        main.operator_seen[owner] = main.time.monotonic() - main.OPERATOR_IDLE_TAKEOVER_SECONDS - 1
        try:
            fresh = TestClient(main.app, headers={"Origin": "http://testserver"})
            assert fresh.post("/api/authorization-session").status_code == 200
            token = fresh.cookies[main.OPERATOR_COOKIE]
            response = fresh.post(
                "/api/authorization-tasks/task_idle/viewer/attach",
                headers={"Cookie": f"{main.OPERATOR_COOKIE}={token}"},
            )
            assert response.status_code == 200
            assert main.viewer_owners["task_idle"] == token
        finally:
            main.viewer_sessions.pop("task_idle", None)
            main.viewer_capabilities.pop("task_idle", None)
            main.viewer_owners.pop("task_idle", None)
