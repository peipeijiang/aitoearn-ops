from dataclasses import replace
from pathlib import Path
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import app.main as main


def test_quick_add_creates_and_opens_authorization_without_typing(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    class Browser:
        async def start(self, url): pass
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): pass
    async def upstream(): return {'url': 'https://auth.example/', 'sessionId': 'quick-1'}
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            url = urlsplit(request.url)
            headers = {'Origin': 'http://testserver'}
            if request.headers.get('x-viewer-capability'):
                headers['X-Viewer-Capability'] = request.headers['x-viewer-capability']
            response = client.request(request.method, url.path + ('?' + url.query if url.query else ''), content=request.post_data_buffer, headers=headers)
            if url.path == '/api/authorization-session' and response.status_code == 200 and response.cookies:
                client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        page.get_by_role('tab', name='账号授权').click()
        page.get_by_role('button', name='添加 TikTok 账号').click()
        page.locator('#auth-add-dialog[open]').wait_for()
        page.locator('#auth-add-submit').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='返回列表').click()
        assert page.locator('#auth-viewer[open]').count() == 0
        assert page.locator('#authorization-tasks').get_by_text('等待授权').count() == 1
        page.get_by_role('button', name='打开画面').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='关闭窗口').click()
        assert page.locator('#auth-viewer[open]').count() == 0
        assert page.locator('#authorization-tasks').get_by_text('等待授权').count() == 1
        page.get_by_role('button', name='打开画面').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='取消任务').click()
        page.locator('#authorization-tasks').get_by_text('已取消', exact=True).wait_for()
        assert page.locator('#auth-viewer[open]').count() == 0
        assert page.locator('#authorization-tasks').get_by_role('button', name='删除').count() == 1
        browser.close()


def test_viewer_opens_immediately_while_starting_and_deduplicates_start(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            response = client.request(request.method, urlsplit(request.url).path, content=request.post_data_buffer, headers={'Origin': 'http://testserver'})
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        result = page.evaluate("""async () => {
          let startCalls = 0;
          let releaseStart;
          window.fetch = async (url) => {
            if (url.endsWith('/start')) {
              startCalls++;
              await new Promise(resolve => { releaseStart = resolve; });
              return new Response(JSON.stringify({item: {id: 'slow-1', status: 'waiting'}}), {status: 200, headers: {'Content-Type': 'application/json'}});
            }
            if (url.endsWith('/viewer/frame')) {
              return new Response(new Uint8Array([255, 216, 255]), {status: 200, headers: {'Content-Type': 'image/jpeg'}});
            }
            return new Response(JSON.stringify({items: []}), {status: 200, headers: {'Content-Type': 'application/json'}});
          };
          const firstOpen = openAuth('slow-1', 'secret', 'pending');
          const openedImmediately = document.querySelector('#auth-viewer').open;
          const loadingVisible = !document.querySelector('#auth-loading').hidden;
          const inputDisabled = document.querySelector('#auth-send').disabled;
          document.querySelector('#auth-close').click();
          const closedByX = !document.querySelector('#auth-viewer').open;
          const secondOpen = openAuth('slow-1', 'secret', 'pending');
          releaseStart();
          await Promise.all([firstOpen, secondOpen]);
          const frameShown = !document.querySelector('#auth-frame').hidden;
          const inputEnabled = !document.querySelector('#auth-send').disabled;
          document.querySelector('#auth-return').click();
          return {startCalls, openedImmediately, loadingVisible, inputDisabled, closedByX, frameShown, inputEnabled};
        }""")
        assert result == {
            'startCalls': 1,
            'openedImmediately': True,
            'loadingVisible': True,
            'inputDisabled': True,
            'closedByX': True,
            'frameShown': True,
            'inputEnabled': True,
        }
        browser.close()


def test_online_sheet_submits_batch_auto_and_pins_human_takeover(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main,
        'settings',
        replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True, viewer_limit=2),
    )

    class Browser:
        async def start(self, url): pass
        async def attempt_auto_login(self, login, password, **kwargs):
            if 'captcha' in login:
                return {'state': 'needs_human', 'reason': '检测到验证码，请打开画面手动完成'}
            return {'state': 'syncing', 'reason': '已提交登录，正在同步状态…'}
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): pass

    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/{seq}', 'sessionId': f'sheet-{seq}'}

    async def upstream_status(session_id):
        return {'sessionId': session_id, 'status': 'pending'}

    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main.client, 'account_auth_session_status', upstream_status)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            url = urlsplit(request.url)
            headers = {'Origin': 'http://testserver'}
            if request.headers.get('x-viewer-capability'):
                headers['X-Viewer-Capability'] = request.headers['x-viewer-capability']
            response = client.request(request.method, url.path + ('?' + url.query if url.query else ''), content=request.post_data_buffer, headers=headers)
            if url.path == '/api/authorization-session' and response.status_code == 200 and response.cookies:
                client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        page.get_by_role('tab', name='账号授权').click()
        page.get_by_role('button', name='在线文档批量登录').click()
        rows = page.locator('#auth-sheet-body tr')
        headers = page.locator('#auth-sheet-table thead th').all_text_contents()
        assert headers[3] == '2FA 密钥（可选）'
        assert headers[4] == '代理（可选）'
        field_order = rows.nth(0).locator('input').evaluate_all('els => els.map(el => el.dataset.field)')
        assert field_order == ['login', 'password', 'two_factor_secret', 'proxy', 'expected_username']
        rows.nth(0).locator('[data-field="login"]').fill('normal1@example.com')
        rows.nth(0).locator('[data-field="password"]').fill('PwdNormal1!')
        rows.nth(1).locator('[data-field="login"]').fill('captcha2@example.com')
        rows.nth(1).locator('[data-field="password"]').fill('PwdCaptcha2!')
        page.get_by_role('button', name='提交并开始批量自动登录').click()
        page.locator('#authorization-tasks .auth-task-row.is-pinned').wait_for(timeout=10000)
        first_row = page.locator('#authorization-tasks .auth-task-row').first
        assert 'captcha2@example.com' in first_row.inner_text()
        assert '需人工处理 · 已置顶' in first_row.inner_text()
        first_row.get_by_role('button', name='打开画面处理').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='关闭窗口').click()
        browser.close()


def test_quick_add_stays_clickable_while_previous_task_is_starting(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            url = urlsplit(request.url)
            response = client.request(request.method, url.path + ('?' + url.query if url.query else ''), content=request.post_data_buffer, headers={'Origin': 'http://testserver'})
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        result = page.evaluate("""async () => {
          let seq = 0;
          const tasks = [];
          const startResolvers = [];
          const jsonResp = (obj, status = 200) => new Response(JSON.stringify(obj), {status, headers: {'Content-Type': 'application/json'}});
          window.fetch = async (url, options = {}) => {
            const method = (options.method || 'GET').toUpperCase();
            if (url.endsWith('api/authorization-session')) return jsonResp({ok: true});
            if (url.endsWith('api/authorization-tasks') && method === 'POST') {
              seq += 1;
              const item = {id: `t-${seq}`, note: 'TikTok 授权', expected_username: '', status: 'pending', attempt_count: 1, auto_stage: 'manual', attention_required: 0};
              tasks.unshift(item);
              return jsonResp({item, viewer_capability: `cap-${seq}`}, 201);
            }
            if (url.endsWith('api/authorization-tasks') && method === 'GET') {
              return jsonResp({items: tasks.map(t => ({...t})), scheduler: {recommended: 10, viewer_limit: 10, memory_available_mb: 65536, active_browsers: startResolvers.length, queued_auto_tasks: 0}});
            }
            if (url.endsWith('/start')) {
              const id = url.split('/').slice(-2, -1)[0];
              await new Promise(resolve => startResolvers.push(() => {
                const task = tasks.find(t => t.id === id);
                if (task) task.status = 'waiting';
                resolve();
              }));
              return jsonResp({item: tasks.find(t => t.id === id)});
            }
            if (url.endsWith('/viewer/frame')) {
              return new Response(new Uint8Array([255, 216, 255]), {status: 200, headers: {'Content-Type': 'image/jpeg'}});
            }
            return jsonResp({items: []});
          };
          const addBtn = document.querySelector('#auth-quick-add');
          await quickCreateAuthorization(1, true);
          const openedFirst = document.querySelector('#auth-viewer').open;
          const enabledWhileFirstStarting = !addBtn.disabled;
          document.querySelector('#auth-close').click();
          const closedFirst = !document.querySelector('#auth-viewer').open;
          await quickCreateAuthorization(1, true);
          const openedSecond = document.querySelector('#auth-viewer').open;
          const enabledWhileSecondStarting = !addBtn.disabled;
          const inFlightCount = startResolvers.length;
          await new Promise(r => setTimeout(r, 20));
          const pollScheduledWhileStarting = authPollTimer !== null;
          while (startResolvers.length) startResolvers.shift()();
          await new Promise(r => setTimeout(r, 50));
          const waitingCount = tasks.filter(t => t.status === 'waiting').length;
          const openButtonsAfterStart = [...document.querySelectorAll('#authorization-tasks button')].filter(b => b.textContent === '打开画面').length;
          const startingButtonsAfterStart = [...document.querySelectorAll('#authorization-tasks button')].filter(b => b.textContent === '启动中…').length;
          document.querySelector('#auth-close').click();
          return {
            openedFirst,
            enabledWhileFirstStarting,
            closedFirst,
            openedSecond,
            enabledWhileSecondStarting,
            inFlightCount,
            pollScheduledWhileStarting,
            waitingCount,
            openButtonsAfterStart,
            startingButtonsAfterStart,
          };
        }""")
        assert result == {
            'openedFirst': True,
            'enabledWhileFirstStarting': True,
            'closedFirst': True,
            'openedSecond': True,
            'enabledWhileSecondStarting': True,
            'inFlightCount': 2,
            'pollScheduledWhileStarting': True,
            'waitingCount': 2,
            'openButtonsAfterStart': 2,
            'startingButtonsAfterStart': 0,
        }
        browser.close()


def test_delete_undestroyed_prompts_confirm_and_bulk_multiselect_actions(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    closed = []
    class Browser:
        async def start(self, url): pass
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): closed.append(1)
    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/{seq}', 'sessionId': f'bulk-{seq}'}
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            url = urlsplit(request.url)
            headers = {'Origin': 'http://testserver'}
            if request.headers.get('x-viewer-capability'):
                headers['X-Viewer-Capability'] = request.headers['x-viewer-capability']
            response = client.request(request.method, url.path + ('?' + url.query if url.query else ''), content=request.post_data_buffer, headers=headers)
            if url.path == '/api/authorization-session' and response.status_code == 200 and response.cookies:
                client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')

        # Create 2 active waiting tasks
        page.get_by_role('tab', name='账号授权').click()
        page.get_by_role('button', name='添加 TikTok 账号').click()
        page.locator('#auth-add-dialog[open]').wait_for()
        page.locator('#auth-add-submit').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='关闭窗口').click()
        page.get_by_role('button', name='添加 TikTok 账号').click()
        page.locator('#auth-add-dialog[open]').wait_for()
        page.locator('#auth-add-submit').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='关闭窗口').click()
        assert page.locator('#authorization-tasks .auth-task-row').count() == 2

        # Clicking delete on an undestroyed task prompts confirmation; choosing 仅销毁不删除 keeps row as 已取消
        page.locator('#authorization-tasks .auth-task-row').first.get_by_role('button', name='删除').click()
        page.locator('#auth-confirm-dialog[open]').wait_for()
        assert '尚未销毁' in page.locator('#auth-confirm-dialog').inner_text()
        page.get_by_role('button', name='仅销毁不删除').click()
        page.locator('#authorization-tasks').get_by_text('已取消', exact=True).wait_for()
        assert len(closed) == 1
        assert page.locator('#authorization-tasks .auth-task-row').count() == 2

        # Multi-select all (1 waiting + 1 canceled) -> bulk delete prompts because 1 is undestroyed
        page.locator('#auth-select-all').check()
        assert '已选 2 项' in page.locator('#auth-selected-count').inner_text()
        page.locator('#auth-bulk-delete').click()
        page.locator('#auth-confirm-dialog[open]').wait_for()
        assert '1 项尚未销毁' in page.locator('#auth-confirm-message').inner_text()
        page.get_by_role('button', name='销毁并删除').click()
        page.locator('#authorization-tasks').get_by_text('暂无授权任务').wait_for()
        assert len(closed) == 2
        browser.close()


def test_input_queue_preserves_order_and_cancel_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            response = client.request(request.method, urlsplit(request.url).path, content=request.post_data_buffer, headers={'Origin': 'http://testserver'})
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        events = page.evaluate('''async () => {
          const events = [];
          window.fetch = async (url, options) => {
            // A click now refreshes the frame immediately; frame reads are not
            // part of the input queue and must not appear in the ordering.
            if (url.includes('/viewer/frame')) return new Response('{}', {status: 200});
            const action = url.endsWith('/viewer/input') ? JSON.parse(options.body).type : url.endsWith('/cancel') ? 'cancel' : 'list';
            events.push('start:' + action);
            if (action === 'click') await new Promise(resolve => setTimeout(resolve, 100));
            events.push('end:' + action);
            return new Response(JSON.stringify(action === 'list' ? {items: []} : {item: {}}), {status: 200, headers: {'Content-Type': 'application/json'}});
          };
          activeAuth = {id: 'test', secret: 'secret'};
          authDialog.showModal();
          authInput({type: 'click', x: 1, y: 2});
          authInput({type: 'text', text: 'abc'});
          authInput({type: 'key', key: 'Enter'});
          await cancelActiveAuth();
          return events;
        }''')
        assert [event for event in events if not event.endswith(':list')] == ['start:click', 'end:click', 'start:text', 'end:text', 'start:key', 'end:key', 'start:cancel', 'end:cancel']
        browser.close()


def test_input_failure_reports_error_and_queue_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            response = client.request(request.method, urlsplit(request.url).path, content=request.post_data_buffer, headers={'Origin': 'http://testserver'})
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        result = page.evaluate("""async () => {
          const events = [];
          window.fetch = async (url, options) => {
            if (url.includes('/viewer/frame')) return new Response('{}', {status: 200});
            const action = url.endsWith('/viewer/input') ? JSON.parse(options.body).type : url.endsWith('/cancel') ? 'cancel' : 'list';
            events.push(action);
            if (action === 'click') throw new Error('input failed');
            return new Response(JSON.stringify(action === 'list' ? {items: []} : {item: {}}), {status: 200, headers: {'Content-Type': 'application/json'}});
          };
          activeAuth = {id: 'test', secret: 'secret'};
          authDialog.showModal();
          authInput({type: 'click'});
          await authInputQueues.get('test');
          const error = document.querySelector('#auth-viewer-status').textContent;
          authInput({type: 'text', text: 'next'});
          await cancelActiveAuth();
          return {events, error};
        }""")
        assert result['error'] == 'input failed'
        assert [event for event in result['events'] if event != 'list'] == ['click', 'text', 'cancel']
        browser.close()
