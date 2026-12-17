import asyncio
import io
import sqlite3
import time
import zipfile
from dataclasses import replace

import pytest

from fastapi.testclient import TestClient

import app.main as main
from app.batch_docs import compute_smart_concurrency, parse_account_document


def establish_session(client: TestClient) -> None:
    response = client.post('/api/authorization-session', json={})
    assert response.status_code == 200
    client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"


def _make_xlsx(rows: list[list[str]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        xml_rows = []
        for r_idx, row in enumerate(rows, start=1):
            cells = []
            for c_idx, val in enumerate(row):
                col = chr(ord('A') + c_idx)
                cells.append(f'<c r="{col}{r_idx}" t="inlineStr"><is><t>{val}</t></is></c>')
            xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
        sheet = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(xml_rows)}</sheetData>'
            '</worksheet>'
        )
        zf.writestr('xl/worksheets/sheet1.xml', sheet)
    return buf.getvalue()


def test_parse_account_document_supports_csv_tsv_and_xlsx():
    csv_bytes = '账号,密码,备注,预期用户名\nalice@example.com,Pass123!,主号1,@alice_mx\nbob@example.com,Pass456!,主号2,bob_mx\n'.encode('utf-8-sig')
    rows = parse_account_document('accounts.csv', csv_bytes)
    assert rows == [
        {'login': 'alice@example.com', 'password': 'Pass123!', 'note': '主号1', 'expected_username': 'alice_mx'},
        {'login': 'bob@example.com', 'password': 'Pass456!', 'note': '主号2', 'expected_username': 'bob_mx'},
    ]

    tsv_bytes = b'carol@example.com\tSecret789\t\xe5\xa4\x87\xe7\x94\xa8\n'
    tsv_rows = parse_account_document('accounts.tsv', tsv_bytes)
    assert tsv_rows == [
        {'login': 'carol@example.com', 'password': 'Secret789', 'note': '备用', 'expected_username': ''},
    ]

    xlsx_bytes = _make_xlsx([
        ['Login', 'Password', 'Note', 'Expected Username'],
        ['dave@example.com', 'DavePwd!', 'Excel号', '@dave_tt'],
    ])
    xlsx_rows = parse_account_document('batch.xlsx', xlsx_bytes)
    assert xlsx_rows == [
        {'login': 'dave@example.com', 'password': 'DavePwd!', 'note': 'Excel号', 'expected_username': 'dave_tt'},
    ]


@pytest.fixture(autouse=True)
def _reset_auto_start_clock():
    """Stagger is process state; every test starts from a clean clock."""
    main._last_auto_start_at = 0.0
    main._last_exit_start_at.clear()
    yield
    main._last_auto_start_at = 0.0
    main._last_exit_start_at.clear()


def test_compute_smart_concurrency_respects_viewer_limit():
    info = compute_smart_concurrency(viewer_limit=4)
    assert 1 <= info['recommended'] <= 4
    assert info['viewer_limit'] == 4
    assert info['memory_available_mb'] > 0
    assert info['cpu_count'] >= 1


def test_batch_auto_login_respects_concurrency_pins_captcha_and_never_persists_passwords(tmp_path, monkeypatch):
    seen_logins = []
    closed_count = 0
    session_seq = 0

    class Browser:
        def __init__(self):
            self.login = ''
        async def start(self, url):
            await asyncio.sleep(0.02)
        async def attempt_auto_login(self, login, password, **kwargs):
            self.login = login
            seen_logins.append((login, password))
            await asyncio.sleep(0.02)
            if 'captcha' in login:
                return {'state': 'needs_human', 'reason': '检测到验证码，请打开画面手动完成'}
            return {'state': 'syncing', 'reason': '已提交登录，正在自动同步状态…'}
        async def screenshot(self):
            return b'frame'
        async def close(self):
            nonlocal closed_count
            closed_count += 1

    async def upstream_start():
        nonlocal session_seq
        session_seq += 1
        return {'url': f'https://auth.example/{session_seq}', 'sessionId': f'sess-{session_seq}'}

    async def upstream_status(session_id):
        # First account (ok1) completes immediately after submit; others stay pending.
        if session_id == 'sess-1':
            return {'sessionId': session_id, 'status': 'completed', 'accountId': 'relay-1'}
        return {'sessionId': session_id, 'status': 'pending'}

    async def list_accounts():
        return [{'id': 'local-1', 'type': 'tiktok', 'relayAccountRef': 'relay-1', 'account': 'ok1', 'uid': 'u1', 'status': 1}]

    async def auth_status(account_id):
        return {'status': 1}

    monkeypatch.setattr(
        main,
        'settings',
        replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True, viewer_limit=2, auto_stagger_seconds=0),
    )
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream_start)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)
    monkeypatch.setattr(main.client, 'list_accounts', list_accounts)
    monkeypatch.setattr(main.client, 'account_auth_status', auth_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={
                'entries': [
                    {'login': 'ok1@example.com', 'password': 'SuperSecretPassword1!', 'note': '顺畅账号1'},
                    {'login': 'captcha2@example.com', 'password': 'SuperSecretPassword2!', 'note': '验证码账号2'},
                    {'login': 'sync3@example.com', 'password': 'SuperSecretPassword3!', 'note': '排队账号3'},
                ]
            },
        )
        assert resp.status_code == 201
        payload = resp.json()
        assert len(payload['items']) == 3
        assert 'SuperSecretPassword' not in resp.text

        # Wait for worker queue to finish launching all 3 (slot freed when ok1 auto-completed).
        deadline = time.time() + 5
        items = []
        while time.time() < deadline:
            listing = client.get('/api/authorization-tasks')
            assert listing.status_code == 200
            assert 'SuperSecretPassword' not in listing.text
            items = listing.json()['items']
            by_note = {item['note']: item for item in items}
            if (
                by_note['顺畅账号1']['status'] == 'completed'
                and by_note['验证码账号2']['attention_required'] == 1
                and by_note['排队账号3']['status'] == 'waiting'
            ):
                break
            time.sleep(0.05)

        assert len(seen_logins) == 3
        assert closed_count >= 1
        assert main.pending_auto_credentials == {}

        # Pinned CAPTCHA task must be sorted first!
        assert items[0]['note'] == '验证码账号2'
        assert items[0]['attention_required'] == 1
        assert '验证码' in (items[0]['attention_reason'] or '')
        assert by_note['顺畅账号1']['status'] == 'completed'
        # A finished task must not keep the in-flight reason from its binding
        # poll: the row would read "已完成" while the text says "正在等待同步".
        assert by_note['顺畅账号1']['attention_reason'] in (None, '')
        assert by_note['排队账号3']['status'] == 'waiting'

        # Verify passwords never landed in SQLite.
        with sqlite3.connect(tmp_path / 'ops.sqlite3') as conn:
            dump = '\n'.join(conn.iterdump())
        assert 'SuperSecretPassword' not in dump


def test_parse_document_endpoint_requires_session_and_returns_no_store(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main,
        'settings',
        replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True),
    )
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        unauth = client.post(
            '/api/authorization-tasks/parse-document',
            files={'file': ('accounts.csv', b'a@b.com,pwd123,note1\n', 'text/csv')},
        )
        assert unauth.status_code == 403

        establish_session(client)
        ok = client.post(
            '/api/authorization-tasks/parse-document',
            files={'file': ('accounts.csv', b'a@b.com,pwd123,note1,@alice\n', 'text/csv')},
        )
        assert ok.status_code == 200
        assert ok.headers.get('cache-control') == 'no-store'
        assert ok.json()['rows'] == [
            {'login': 'a@b.com', 'password': 'pwd123', 'note': 'note1', 'expected_username': 'alice'},
        ]


def test_auto_login_skips_passkey_hack_input_and_fills_email_form():
    from pathlib import Path
    from playwright.sync_api import sync_playwright
    from app.auth_viewer import ViewerBrowser

    html = """<!doctype html><html><body>
    <div id="step-phone">
      <input type="text" name="mobile" placeholder="Phone number" style="width:300px;height:40px" />
      <input type="text" placeholder="Enter 6-digit code" style="width:300px;height:40px" />
      <input type="password" tabindex="-1" class="tiktok-InputPasskeyHack" style="width:1px;height:1px;opacity:0" />
      <a href="/login/phone-or-email/email" id="to-email">Log in with email or username</a>
    </div>
    <div id="step-email" style="display:none">
      <input type="text" name="username" placeholder="Email or username" style="width:300px;height:40px" />
      <input type="password" placeholder="Password" style="width:300px;height:40px" />
      <button type="submit" data-e2e="login-button" disabled>Log in</button>
    </div>
    <div id="captcha" style="display:none">Drag the slider to verify to continue</div>
    <script>
      document.getElementById('to-email').onclick = (e) => {
        e.preventDefault();
        document.getElementById('step-phone').style.display = 'none';
        document.getElementById('step-email').style.display = 'block';
      };
      const u = document.querySelector('input[name="username"]');
      const p = document.querySelector('#step-email input[type="password"]');
      const btn = document.querySelector('button[data-e2e="login-button"]');
      const update = () => { btn.disabled = !(u.value && p.value); };
      u.oninput = update; p.oninput = update;
      btn.onclick = () => {
        window.__submitted = {user: u.value, pwdLen: p.value.length};
        document.getElementById('captcha').style.display = 'block';
      };
    </script></body></html>"""

    async def run():
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            exe = Path(pw.chromium.executable_path)
            browser = await pw.chromium.launch(headless=True, **({} if exe.exists() else {'channel': 'chrome'}))
            ctx = await browser.new_context(viewport={'width': 1024, 'height': 768})
            page = await ctx.new_page()
            await page.set_content(html)
            vb = ViewerBrowser()
            vb.context = ctx
            stages = []

            async def on_stage(stage, message):
                stages.append(stage)

            outcome = await vb.attempt_auto_login('demo_user_01', 'SecretPass123!', on_stage=on_stage)
            submitted = await page.evaluate('() => window.__submitted || null')
            await browser.close()
            return outcome, submitted, stages

    outcome, submitted, stages = asyncio.run(run())
    assert submitted == {'user': 'demo_user_01', 'pwdLen': 14}
    assert outcome['state'] == 'needs_human'
    assert '验证码' in outcome['reason']
    assert stages[:4] == ['opening_login_form', 'filling_credentials', 'submitting', 'waiting_verification']


def test_viewer_reload_input_reloads_remote_page():
    from app.auth_viewer import ViewerBrowser

    class FakePage:
        def __init__(self):
            self.calls = []

        async def reload(self, **kwargs):
            self.calls.append(kwargs)

    class FakeContext:
        def __init__(self, page):
            self.pages = [page]

    page = FakePage()
    vb = ViewerBrowser()
    vb.context = FakeContext(page)
    asyncio.run(vb.input({'type': 'reload'}))
    assert page.calls == [{'wait_until': 'domcontentloaded', 'timeout': 30000}]


def test_viewer_authorize_input_clicks_consent_button():
    from app.auth_viewer import ViewerBrowser

    class FakePage:
        pass

    class FakeContext:
        def __init__(self, page):
            self.pages = [page]

    page = FakePage()
    vb = ViewerBrowser()
    vb.context = FakeContext(page)
    seen = []

    async def fake_click(target):
        seen.append(target)
        return True

    vb._click_authorize = fake_click
    asyncio.run(vb.input({'type': 'authorize'}))
    assert seen == [page]


def test_auto_login_clicks_login_method_chooser_before_filling_form():
    from pathlib import Path
    from playwright.sync_api import sync_playwright
    from app.auth_viewer import ViewerBrowser

    html = """<!doctype html><html><body>
    <div id="chooser">
      <button type="button" id="choose-email">Use phone / email / username</button>
      <button type="button">Use QR code</button>
    </div>
    <div id="email-form" style="display:none">
      <input type="text" name="username" placeholder="Email or username" style="width:300px;height:40px" />
      <input type="password" placeholder="Password" style="width:300px;height:40px" />
      <button type="submit" data-e2e="login-button" disabled>Log in</button>
    </div>
    <div id="captcha" style="display:none">Drag the slider to verify to continue</div>
    <script>
      document.getElementById('choose-email').onclick = () => {
        document.getElementById('chooser').style.display = 'none';
        document.getElementById('email-form').style.display = 'block';
      };
      const u = document.querySelector('input[name="username"]');
      const p = document.querySelector('#email-form input[type="password"]');
      const btn = document.querySelector('button[data-e2e="login-button"]');
      const update = () => { btn.disabled = !(u.value && p.value); };
      u.oninput = update; p.oninput = update;
      btn.onclick = () => {
        window.__submitted = {user: u.value, pwdLen: p.value.length};
        document.getElementById('captcha').style.display = 'block';
      };
    </script></body></html>"""

    async def run():
        from playwright.async_api import async_playwright
        async with async_playwright() as pw:
            exe = Path(pw.chromium.executable_path)
            browser = await pw.chromium.launch(headless=True, **({} if exe.exists() else {'channel': 'chrome'}))
            ctx = await browser.new_context(viewport={'width': 1024, 'height': 768})
            page = await ctx.new_page()
            await page.set_content(html)
            vb = ViewerBrowser()
            vb.context = ctx
            outcome = await vb.attempt_auto_login('demo_user_02', 'SecretPass456!')
            submitted = await page.evaluate('() => window.__submitted || null')
            await browser.close()
            return outcome, submitted

    outcome, submitted = asyncio.run(run())
    assert submitted == {'user': 'demo_user_02', 'pwdLen': 14}
    assert outcome['state'] == 'needs_human'
    assert '验证码' in outcome['reason']


def test_post_ready_auto_login_error_keeps_browser_alive_and_pins_task(tmp_path, monkeypatch):
    closed = []

    class Browser:
        async def start(self, url): pass
        async def attempt_auto_login(self, login, password, **kwargs):
            raise RuntimeError('unexpected dom error')
        async def screenshot(self): return b'frame'
        async def close(self): closed.append(1)

    async def upstream():
        return {'url': 'https://auth.example/recover', 'sessionId': 'sess-recover'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [{'login': 'u1', 'password': 'p1'}]})
        assert resp.status_code == 201
        deadline = time.time() + 5
        item = None
        while time.time() < deadline:
            items = client.get('/api/authorization-tasks').json()['items']
            if items and items[0]['attention_required'] == 1:
                item = items[0]
                break
            time.sleep(0.05)
        assert item is not None
        assert item['status'] == 'waiting'
        assert item['attention_required'] == 1
        assert closed == []


def test_retry_replays_auto_login_in_memory_and_clears_on_delete(tmp_path, monkeypatch):
    seen_logins = []

    class Browser:
        async def start(self, url, proxy=None): pass
        async def attempt_auto_login(self, login, password, **kwargs):
            seen_logins.append((login, password))
            return {'state': 'needs_human', 'reason': '检测到验证码'}
        async def screenshot(self): return b'frame'
        async def close(self): pass

    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/r{seq}', 'sessionId': f'rs-{seq}'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [{'login': 'retry_user', 'password': 'RetryPassword99!'}]})
        assert resp.status_code == 201
        task_id = resp.json()['items'][0]['item']['id']
        cap = resp.json()['items'][0]['viewer_capability']

        deadline = time.time() + 5
        while time.time() < deadline and len(seen_logins) < 1:
            time.sleep(0.05)
        assert seen_logins == [('retry_user', 'RetryPassword99!')]

        # Cancel first attempt -> credentials stay in container RAM for retry
        assert client.post(f'/api/authorization-tasks/{task_id}/cancel', headers={'X-Viewer-Capability': cap}, json={}).status_code == 200
        assert task_id in main.retryable_auto_credentials

        # Retry should automatically re-queue and run auto-login again
        retry = client.post(f'/api/authorization-tasks/{task_id}/retry', json={})
        assert retry.status_code == 200
        assert retry.json()['auto_restarted'] is True
        assert 'RetryPassword99!' not in retry.text

        deadline = time.time() + 5
        while time.time() < deadline and len(seen_logins) < 2:
            time.sleep(0.05)
        assert len(seen_logins) == 2

        # Deleting the task clears retryable credentials immediately
        assert client.delete(f'/api/authorization-tasks/{task_id}').status_code == 200
        assert task_id not in main.retryable_auto_credentials


def test_queued_tasks_report_position_do_not_expire_and_resume_when_slots_open(tmp_path, monkeypatch):
    seen_logins = []
    recommended_slots = {'value': 1}

    class Browser:
        async def start(self, url, proxy=None):
            await asyncio.sleep(0.01)
        async def attempt_auto_login(self, login, password, **kwargs):
            seen_logins.append(login)
            return {'state': 'needs_human', 'reason': '检测到验证码'}
        async def screenshot(self): return b'frame'
        async def close(self): pass

    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/q{seq}', 'sessionId': f'qs-{seq}'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    def fake_smart_concurrency(viewer_limit):
        return {
            'recommended': recommended_slots['value'],
            'viewer_limit': viewer_limit,
            'memory_available_mb': 4096,
            'cpu_count': 4,
        }

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True, viewer_limit=3, viewer_idle_seconds=60, auto_stagger_seconds=0))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main, 'compute_smart_concurrency', fake_smart_concurrency)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={
                'entries': [
                    {'login': 'q1@example.com', 'password': 'P1!', 'note': 'q1'},
                    {'login': 'q2@example.com', 'password': 'P2!', 'note': 'q2'},
                    {'login': 'q3@example.com', 'password': 'P3!', 'note': 'q3'},
                ]
            },
        )
        assert resp.status_code == 201
        ids = {entry['item']['note']: entry['item']['id'] for entry in resp.json()['items']}
        caps = {entry['item']['note']: entry['viewer_capability'] for entry in resp.json()['items']}

        deadline = time.time() + 5
        while time.time() < deadline and len(seen_logins) < 1:
            time.sleep(0.05)
        assert seen_logins == ['q1@example.com']

        listing = client.get('/api/authorization-tasks').json()['items']
        by_note = {item['note']: item for item in listing}
        assert by_note['q2']['queue_position'] == 1
        assert by_note['q3']['queue_position'] == 2

        # Backdate viewer_issued well past viewer_idle_seconds for queued tasks
        old_ts = time.monotonic() - 9999
        main.viewer_issued[ids['q2']] = old_ts
        main.viewer_issued[ids['q3']] = old_ts
        asyncio.run(main._expire_idle_viewers_once())

        # Queued tasks must NOT expire and capabilities must still restore
        listing_after = client.get('/api/authorization-tasks').json()['items']
        by_note_after = {item['note']: item for item in listing_after}
        assert by_note_after['q2']['status'] == 'pending'
        assert by_note_after['q3']['status'] == 'pending'
        restored = client.post('/api/authorization-session/capabilities', json={}).json()['capabilities']
        assert ids['q2'] in restored and ids['q3'] in restored

        # Simulate load easing: recommended concurrency rises from 1 to 2, sync loop picks up q2
        recommended_slots['value'] = 2
        deadline = time.time() + 6
        while time.time() < deadline and len(seen_logins) < 2:
            time.sleep(0.1)
        assert seen_logins == ['q1@example.com', 'q2@example.com']
        assert main.viewer_issued[ids['q2']] > old_ts

        # Cancel queued q3 using its capability even though it waited past idle_seconds
        cancel_q3 = client.post(
            f"/api/authorization-tasks/{ids['q3']}/cancel",
            headers={'X-Viewer-Capability': caps['q3']},
            json={},
        )
        assert cancel_q3.status_code == 200


def test_retry_after_restart_rehydrates_encrypted_vault(tmp_path, monkeypatch):
    seen_logins = []

    class Browser:
        async def start(self, url, proxy=None): pass
        async def attempt_auto_login(self, login, password, **kwargs):
            seen_logins.append((login, password))
            return {'state': 'needs_human', 'reason': '检测到验证码'}
        async def screenshot(self): return b'frame'
        async def close(self): pass

    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/vault-{seq}', 'sessionId': f'vs-{seq}'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [{'login': 'vault_user', 'password': 'VaultPassword77!'}]})
        assert resp.status_code == 201
        task_id = resp.json()['items'][0]['item']['id']
        cap = resp.json()['items'][0]['viewer_capability']

        deadline = time.time() + 5
        while time.time() < deadline and len(seen_logins) < 1:
            time.sleep(0.05)
        assert seen_logins == [('vault_user', 'VaultPassword77!')]

        assert client.post(f'/api/authorization-tasks/{task_id}/cancel', headers={'X-Viewer-Capability': cap}, json={}).status_code == 200
        # Simulate a process restart: the in-memory cache is empty, the
        # encrypted vault survives on disk.
        main.retryable_auto_credentials.clear()
        assert main._credential_vault().get(task_id)['password'] == 'VaultPassword77!'

        retry = client.post(f'/api/authorization-tasks/{task_id}/retry', json={})
        assert retry.status_code == 200
        assert retry.json()['auto_restarted'] is True

        deadline = time.time() + 5
        while time.time() < deadline and len(seen_logins) < 2:
            time.sleep(0.05)
        assert len(seen_logins) == 2

        assert client.delete(f'/api/authorization-tasks/{task_id}').status_code == 200
        assert main._credential_vault().get(task_id) is None


def test_viewer_auto_login_button_reuses_saved_credentials(tmp_path, monkeypatch):
    seen_logins = []

    class Browser:
        async def start(self, url, proxy=None): pass
        async def attempt_auto_login(self, login, password, **kwargs):
            seen_logins.append((login, password, kwargs.get("fill_credentials", True), kwargs.get("two_factor_secret", "")))
            return {'state': 'needs_human', 'reason': '检测到 2FA 验证码，请打开画面完成'}
        async def screenshot(self): return b'frame'
        async def close(self): pass

    async def upstream():
        return {'url': 'https://auth.example/button', 'sessionId': 'button-session'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [{'login': 'button_user', 'password': 'ButtonPassword66!', 'two_factor_secret': 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'}]})
        assert resp.status_code == 201
        task_id = resp.json()['items'][0]['item']['id']
        cap = resp.json()['items'][0]['viewer_capability']

        deadline = time.time() + 5
        while time.time() < deadline and len(seen_logins) < 1:
            time.sleep(0.05)
        assert seen_logins[0] == ('button_user', 'ButtonPassword66!', True, 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ')
        assert client.get('/api/authorization-tasks').json()['items'][0]['status'] == 'waiting'

        button = client.post(
            f'/api/authorization-tasks/{task_id}/auto-login',
            headers={'X-Viewer-Capability': cap},
            json={},
        )
        assert button.status_code == 200
        assert button.json()['outcome']['state'] == 'needs_human'
        assert '2FA' in button.json()['outcome']['reason']
        assert seen_logins[-1] == ('button_user', 'ButtonPassword66!', True, 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ')
        item = client.get('/api/authorization-tasks').json()['items'][0]
        assert item['attention_required'] == 1
        assert '2FA' in item['attention_reason']


def test_parse_account_document_supports_two_factor_column():
    secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
    csv_bytes = f'账号,密码,2FA密钥,预期用户名\nmfa@example.com,Pass123!,{secret},@mfa_user\n'.encode('utf-8-sig')
    rows = parse_account_document('accounts.csv', csv_bytes)
    assert rows[0]['two_factor_secret'] == secret
    assert rows[0]['expected_username'] == 'mfa_user'

    # Positional five-column form: account, password, proxy, expected, 2FA secret.
    tsv_bytes = f'pos@example.com\tPass456\t\tpos_user\t{secret}\n'.encode('utf-8')
    positional = parse_account_document('accounts.tsv', tsv_bytes)
    assert positional[0]['two_factor_secret'] == secret

    # Web sheet layout: account, password, 2FA secret, expected username.
    third = parse_account_document('web.csv', f'web@example.com,Pass789,{secret},@web_user\n'.encode('utf-8'))
    assert third[0]['two_factor_secret'] == secret
    assert third[0]['expected_username'] == 'web_user'

    # Account, password, 2FA secret only.
    only = parse_account_document('only.csv', f'only@example.com,Pass000,{secret}\n'.encode('utf-8'))
    assert only[0]['two_factor_secret'] == secret
    assert only[0]['note'] == ''


def test_batch_auto_login_retries_transient_relay_error_and_staggers(tmp_path, monkeypatch):
    started_urls = []
    call_times = []

    class Browser:
        async def start(self, url, proxy=None):
            started_urls.append(url)

        async def attempt_auto_login(self, login, password, two_factor_secret='', on_stage=None):
            return {'state': 'needs_human', 'reason': '等待确认授权'}

        async def close(self):
            pass

    attempts = {'count': 0}

    async def flaky_upstream():
        call_times.append(time.monotonic())
        attempts['count'] += 1
        if attempts['count'] <= 2:
            raise main.AiToEarnError('Relay server unavailable', status_code=502)
        return {'url': f"https://auth.example/ok-{attempts['count']}", 'sessionId': f"s-{attempts['count']}"}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True, viewer_limit=3, auto_stagger_seconds=0))
    # The fixture keeps all three browsers open, so host load must not hide a slot.
    monkeypatch.setattr(main, 'compute_smart_concurrency', lambda limit: {'recommended': limit})
    monkeypatch.setattr(main, 'AUTH_START_MIN_INTERVAL_SECONDS', 0.05)
    monkeypatch.setattr(main, 'AUTH_START_RETRY_DELAYS', (0.02, 0.02, 0.02))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', flaky_upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={
                'entries': [
                    {'login': 'acc1', 'password': 'pw1'},
                    {'login': 'acc2', 'password': 'pw2'},
                    {'login': 'acc3', 'password': 'pw3'},
                ]
            },
        )
        assert resp.status_code == 201
        deadline = time.time() + 5
        while time.time() < deadline and len(started_urls) < 3:
            time.sleep(0.05)
        assert len(started_urls) == 3
        assert attempts['count'] == 5
        assert call_times[1] - call_times[0] >= 0.04
        items = client.get('/api/authorization-tasks').json()['items']
        assert all(item['status'] == 'waiting' for item in items)


def test_batch_auto_login_reports_relay_reason_when_retries_exhausted(tmp_path, monkeypatch):
    class Browser:
        async def start(self, url, proxy=None):
            raise AssertionError('browser should not start when relay fails')

        async def close(self):
            pass

    attempts = {'count': 0}

    async def always_unavailable():
        attempts['count'] += 1
        raise main.AiToEarnError('Relay server unavailable', status_code=502)

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'AUTH_START_MIN_INTERVAL_SECONDS', 0.0)
    monkeypatch.setattr(main, 'AUTH_START_RETRY_DELAYS', (0.01, 0.01))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', always_unavailable)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={'entries': [{'login': 'fail_acc', 'password': 'pw'}]},
        )
        assert resp.status_code == 201
        deadline = time.time() + 5
        item = None
        while time.time() < deadline:
            item = client.get('/api/authorization-tasks').json()['items'][0]
            if item['status'] == 'failed':
                break
            time.sleep(0.05)
        assert item is not None
        assert item['status'] == 'failed'
        assert attempts['count'] == 3
        assert 'Relay' in (item.get('attention_reason') or '')


def test_stagger_spaces_batch_starts_instead_of_firing_all_slots(tmp_path, monkeypatch):
    started = []

    class Browser:
        async def start(self, url, proxy=None):
            await asyncio.sleep(0.01)

        async def attempt_auto_login(self, login, password, **kwargs):
            started.append(login)
            return {'state': 'needs_human', 'reason': '检测到验证码'}

        async def screenshot(self):
            return b'frame'

        async def close(self):
            pass

    async def upstream():
        return {'url': 'https://auth.example/s', 'sessionId': 'st-1'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(
        main,
        'settings',
        replace(
            main.settings,
            data_dir=tmp_path,
            public_base_url='http://testserver',
            viewer_allow_insecure_test=True,
            viewer_limit=3,
            auto_stagger_seconds=30,
        ),
    )
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)
    main._last_auto_start_at = 0.0

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={'entries': [
                {'login': 's1@example.com', 'password': 'P1!', 'note': 's1'},
                {'login': 's2@example.com', 'password': 'P2!', 'note': 's2'},
                {'login': 's3@example.com', 'password': 'P3!', 'note': 's3'},
            ]},
        )
        assert resp.status_code == 201
        snapshot = resp.json()['scheduler']
        assert snapshot['active_browsers'] == 1
        assert snapshot['queued_auto_tasks'] == 2
        deadline = time.time() + 4
        while time.time() < deadline and not started:
            time.sleep(0.05)
        assert started == ['s1@example.com']


def test_parked_auto_task_returns_its_slot_after_the_hold(tmp_path, monkeypatch):
    started = []
    provider_reason = 'TikTok 登录服务返回错误，请打开画面查看，稍后重试'

    class Browser:
        async def start(self, url, proxy=None):
            await asyncio.sleep(0.01)

        async def attempt_auto_login(self, login, password, **kwargs):
            started.append(login)
            if len(started) == 1:
                return {'state': 'provider_error', 'reason': provider_reason}
            return {'state': 'needs_human', 'reason': '检测到验证码'}

        async def screenshot(self):
            return b'frame'

        async def close(self):
            pass

    async def upstream():
        return {'url': 'https://auth.example/h', 'sessionId': 'h-1'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(
        main,
        'settings',
        replace(
            main.settings,
            data_dir=tmp_path,
            public_base_url='http://testserver',
            viewer_allow_insecure_test=True,
            viewer_limit=1,
            auto_stagger_seconds=0,
            auto_hold_seconds=30,
        ),
    )
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)
    monkeypatch.setattr(main, 'compute_smart_concurrency', lambda limit: {
        'recommended': 1, 'viewer_limit': limit, 'memory_available_mb': 4096, 'cpu_count': 4,
    })
    main._last_auto_start_at = 0.0

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={'entries': [
                {'login': 'h1@example.com', 'password': 'P1!', 'note': 'h1'},
                {'login': 'h2@example.com', 'password': 'P2!', 'note': 'h2'},
            ]},
        )
        assert resp.status_code == 201
        first = resp.json()['items'][0]['item']['id']
        deadline = time.time() + 5
        while time.time() < deadline and main.viewer_sessions.get(first, {}).get('human_since') is None:
            time.sleep(0.05)
        assert main.viewer_sessions.get(first, {}).get('human_since') is not None

        # Still inside the hold: the slot stays with the human.
        listing = client.get('/api/authorization-tasks').json()['items']
        assert [i['status'] for i in listing if i['id'] == first] == ['waiting']

        # Past the hold the running expiry loop hands the slot back; the queue
        # then drains on its own without a second submission.
        main.viewer_sessions[first]['human_since'] -= 31
        deadline = time.time() + 15
        while time.time() < deadline and len(started) < 2:
            time.sleep(0.1)
        assert started == ['h1@example.com', 'h2@example.com']
        assert main.viewer_sessions[first]['slot_released'] is True
        listing = client.get('/api/authorization-tasks').json()['items']
        parked = {i['id']: i for i in listing}[first]
        assert parked['status'] == 'waiting'
        assert parked['attention_reason'] == provider_reason
        assert parked['outcome']['label'] == '待你处理'
        assert '保留' in parked['outcome']['sentence']


def test_batch_auto_signs_into_the_named_workspace_profile(tmp_path, monkeypatch):
    from app import cloudspace

    seen = []

    class Browser:
        def __init__(self):
            self.identity = ''
            self.profile_dir = ''

        async def start(self, url, proxy=None):
            seen.append((self.identity, self.profile_dir))

        async def attempt_auto_login(self, login, password, **kwargs):
            return {'state': 'needs_human', 'reason': '需要人工处理验证码'}

        async def screenshot(self):
            return b'frame'

        async def close(self):
            pass

    async def upstream():
        return {'url': 'https://auth.example/start', 'sessionId': 'sess-ws'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'settings', replace(
        main.settings, data_dir=tmp_path,
        public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)
    cloudspace.init_cloud_schema(main.settings.db_path)
    space = cloudspace.create_space(main.settings.db_path, name='SG-01')

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [
            {'login': 'u1', 'password': 'p1', 'workspace_id': space['id']},
        ]})
        assert resp.status_code == 201
        deadline = time.time() + 5
        while time.time() < deadline and not seen:
            time.sleep(0.05)
        assert seen == [(space['id'], str(tmp_path / 'cloud_spaces' / space['id']))]


def test_batch_auto_rejects_running_or_unknown_workspaces(tmp_path, monkeypatch):
    from app import cloudspace

    monkeypatch.setattr(main, 'settings', replace(
        main.settings, data_dir=tmp_path,
        public_base_url='http://testserver', viewer_allow_insecure_test=True))
    cloudspace.init_cloud_schema(main.settings.db_path)
    space = cloudspace.create_space(main.settings.db_path, name='SG-02')

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        # Startup recovers leftover spaces back to stopped, so mark it running
        # once the app is up.
        with sqlite3.connect(main.settings.db_path) as conn:
            conn.execute("UPDATE cloud_spaces SET status = 'running' WHERE id = ?", (space['id'],))
        running = client.post('/api/authorization-tasks/batch-auto', json={'entries': [
            {'login': 'u1', 'password': 'p1', 'workspace_id': space['id']},
        ]})
        assert running.status_code == 409
        missing = client.post('/api/authorization-tasks/batch-auto', json={'entries': [
            {'login': 'u1', 'password': 'p1', 'workspace_id': 'ws_0000000000000000'},
        ]})
        assert missing.status_code == 422


def test_login_proxy_keeps_the_relay_hop():
    from app.auth_viewer import ViewerBrowser

    parsed = ViewerBrowser()._resolve_proxy({
        'server': 'http://61.13.170.93:443',
        'username': 'resi-user',
        'password': 'resi-pass',
        'relay': {'server': 'http://10.0.0.9:7906', 'username': 'ops', 'password': 'relay-pass'},
    })
    assert parsed is not None
    assert parsed['relay']['server'] == 'http://10.0.0.9:7906'

    plain = ViewerBrowser()._resolve_proxy({'server': 'http://61.13.170.93:443'})
    assert plain is not None and 'relay' not in plain


def test_batch_auto_carries_external_proxy_into_named_workspace(tmp_path, monkeypatch):
    from dataclasses import replace

    from app import cloudspace

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'schedule_auto_logins', lambda: None)
    monkeypatch.setattr(main, '_resolve_effective_proxy', lambda proxy: (proxy, 'sheet-exit'))

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        entry = {'login': 'sheet@example.com', 'password': 'pw', 'workspace_name': 'Sheet WS',
                 'exit': 'gate.example:8080:user:pass', 'protocol': 'http'}
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [entry]})
        assert resp.status_code == 201
        resp = client.post('/api/authorization-tasks/batch-auto', json={'entries': [entry]})
        assert resp.status_code == 201

    spaces = [space for space in cloudspace.list_spaces(main.settings.db_path) if space['name'] == 'Sheet WS']
    assert len(spaces) == 1
    assert spaces[0]['proxy']['type'] == 'external'
    assert spaces[0]['proxy']['server'] == 'http://gate.example:8080'
    task = main.list_authorization_tasks(main.settings.db_path)[-1]
    saved = main._load_task_credentials(task['id'])
    assert saved['workspace_id'] == spaces[0]['id']


def test_batch_auto_paces_logins_per_exit(tmp_path, monkeypatch):
    started = []

    class Browser:
        async def start(self, url, proxy=None):
            await asyncio.sleep(0.01)

        async def attempt_auto_login(self, login, password, **kwargs):
            started.append(login)
            return {'state': 'needs_human', 'reason': '检测到验证码'}

        async def screenshot(self):
            return b'frame'

        async def close(self):
            pass

    async def upstream():
        return {'url': 'https://auth.example/s', 'sessionId': 'st-1'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(
        main,
        'settings',
        replace(
            main.settings,
            data_dir=tmp_path,
            public_base_url='http://testserver',
            viewer_allow_insecure_test=True,
            viewer_limit=3,
            auto_stagger_seconds=0.05,
            auto_exit_gap_seconds=60,
            auto_hold_seconds=30,
        ),
    )
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)
    monkeypatch.setattr(main, 'compute_smart_concurrency', lambda limit: {
        'recommended': 3, 'viewer_limit': limit, 'memory_available_mb': 4096, 'cpu_count': 4,
    })

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        resp = client.post(
            '/api/authorization-tasks/batch-auto',
            json={'entries': [
                {'login': 'a1@example.com', 'password': 'P1!', 'note': 'a1', 'proxy': 'http://127.0.0.1:7101'},
                {'login': 'a2@example.com', 'password': 'P2!', 'note': 'a2', 'proxy': 'http://127.0.0.1:7101'},
                {'login': 'b1@example.com', 'password': 'P3!', 'note': 'b1', 'proxy': 'http://127.0.0.1:7102'},
            ]},
        )
        assert resp.status_code == 201
        ids = {entry['item']['note']: entry['item']['id'] for entry in resp.json()['items']}
        deadline = time.time() + 4
        while time.time() < deadline and not started:
            time.sleep(0.05)
        assert started == ['a1@example.com']

        # Exit B becomes free after the stagger interval; a2 stays queued
        # behind a1 because they share exit 1.
        deadline = time.time() + 12
        while time.time() < deadline and len(started) < 2:
            time.sleep(0.1)
        assert started == ['a1@example.com', 'b1@example.com']

        # a1 parked on a human check still owns exit 1.
        time.sleep(4)
        assert started == ['a1@example.com', 'b1@example.com']

        # Slot released and the 60 s exit gap elapsed: a2 can start.
        main.viewer_sessions[ids['a1']]['human_since'] -= 31
        assert 'http://127.0.0.1:7101' in main._last_exit_start_at
        main._last_exit_start_at['http://127.0.0.1:7101'] -= 61
        deadline = time.time() + 15
        while time.time() < deadline and len(started) < 3:
            time.sleep(0.1)
        assert started == ['a1@example.com', 'b1@example.com', 'a2@example.com']
