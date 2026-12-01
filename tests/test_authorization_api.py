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
