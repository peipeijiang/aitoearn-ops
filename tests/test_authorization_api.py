from dataclasses import replace

from fastapi.testclient import TestClient

import app.main as main


def test_authorization_task_is_visible_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        created = client.post("/api/authorization-tasks", json={"note": "工作账号", "expected_username": "alice"})
        assert created.status_code == 201
        task = created.json()["item"]
        assert task["status"] == "pending"
        assert task["expected_username"] == "alice"
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        task["status"] = "expired"
        assert client.get("/api/authorization-tasks").json()["items"] == [task]
        assert client.get(f"/api/authorization-tasks/{task['id']}").json()["item"] == task
        assert client.get("/api/authorization-tasks/missing").status_code == 404


def test_workbench_offers_task_creation_and_explains_unavailable_authorization(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert 'id="authorization-form"' in page.text
        assert 'id="authorization-tasks"' in page.text
        assert "身份待核对" in page.text


def test_viewer_capability_is_private_and_required(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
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
            pass
        async def close(self):
            self.closed = True
    browser = Browser()
    async def upstream():
        return {'url': 'https://auth.example/secret', 'sessionId': 'session'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', lambda: browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        created = client.post('/api/authorization-tasks', json={}).json()
        task_id = created['item']['id']
        path = f'/api/authorization-tasks/{task_id}'
        headers = {'X-Viewer-Capability': created['viewer_capability'], 'Origin': 'http://testserver'}
        assert client.post(path + '/start', headers=headers).status_code == 200
        assert client.post(path + '/viewer/frame').status_code == 403
        frame = client.post(path + '/viewer/frame', headers=headers)
        assert frame.content == b'picture'
        assert frame.headers['cache-control'] == 'no-store'
        assert client.post(path + '/finish', headers=headers).json()['item']['status'] == 'awaiting_review'
        assert browser.closed
        assert client.post(path + '/viewer/frame', headers=headers).status_code == 403


def test_same_origin_and_https_are_required(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=False))
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        monkeypatch.setattr(main, 'settings', replace(main.settings, viewer_allow_insecure_test=True))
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
        created = client.post('/api/authorization-tasks', json={}).json()
        task_id = created['item']['id']
        path = f'/api/authorization-tasks/{task_id}'
        headers = {'Origin': 'http://testserver', 'X-Viewer-Capability': created['viewer_capability']}
        assert client.post(path + '/start', headers=headers).status_code == 200
        monkeypatch.setattr(main, 'VIEWER_IDLE_SECONDS', 0)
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
        created = client.post('/api/authorization-tasks', json={}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        result = []
        worker = threading.Thread(target=lambda: result.append(client.post(path + '/start', headers={'X-Viewer-Capability': created['viewer_capability']})))
        worker.start()
        assert entered.wait(5)
        monkeypatch.setattr(main, 'VIEWER_IDLE_SECONDS', 0)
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
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream, raising=False)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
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
        created = client.post('/api/authorization-tasks', json={'expected_username': 'alice'}).json()
        path = f"/api/authorization-tasks/{created['item']['id']}"
        headers = {'X-Viewer-Capability': created['viewer_capability']}
        assert client.post(path + '/start', headers=headers).status_code == 200
        assert client.post(path + '/finish', headers=headers).json()['item']['status'] == 'awaiting_review'
        assert seen == ['relay-session']
        assert client.post(path + '/finish', headers=headers).status_code == 403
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
        return {'status': 'SUCCESS'}
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', start)
    monkeypatch.setattr(main.client, 'account_auth_session_status', status)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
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
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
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
