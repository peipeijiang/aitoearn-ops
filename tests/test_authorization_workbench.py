from dataclasses import replace
from pathlib import Path
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import app.main as main


def test_batch_creation_keeps_each_capability_and_opens_two_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    class Browser:
        async def start(self, url): pass
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): pass
    async def upstream(): return {'url': 'https://auth.example/', 'sessionId': 'x'}
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        def route_request(route):
            request = route.request
            from urllib.parse import urlsplit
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
        page.locator('[name=batch_entries]').fill('工作账号\t@alice\n备用账号\t@bob')
        page.get_by_role('button', name='批量创建任务').click()
        page.get_by_text('成功创建 2 项').wait_for()
        assert page.locator('#authorization-tasks').get_by_text('工作账号').count() == 1
        assert page.locator('#authorization-tasks').get_by_text('备用账号').count() == 1
        page.locator('#authorization-tasks p').filter(has_text='工作账号').get_by_role('button', name='开始授权').click()
        page.get_by_role('button', name='返回列表').click()
        page.locator('#authorization-tasks p').filter(has_text='备用账号').get_by_role('button', name='开始授权').click()
        page.get_by_role('button', name='返回列表').click()
        assert page.locator('#authorization-tasks').get_by_text('等待授权').count() == 2
        browser.close()


def test_batch_stops_after_uncertain_failure_and_preserves_unsubmitted_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client, sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **({} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}))
        page = browser.new_page()
        attempts = []
        def route_request(route):
            from urllib.parse import urlsplit
            request = route.request
            url = urlsplit(request.url)
            if request.method == 'POST' and url.path == '/api/authorization-tasks':
                attempts.append(request.post_data_json)
                if len(attempts) == 2:
                    route.abort()
                    return
            response = client.request(request.method, url.path + ('?' + url.query if url.query else ''), content=request.post_data_buffer, headers={'Origin': 'http://testserver'})
            if url.path == '/api/authorization-session' and response.status_code == 200 and response.cookies:
                client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"
            route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))
        page.route('http://testserver/**', route_request)
        page.goto('http://testserver/')
        page.locator('[name=batch_entries]').fill('一号\t@alice\n二号\t@bob\n三号\t@carol')
        page.get_by_role('button', name='批量创建任务').click()
        page.get_by_text('第 2 项结果未知', exact=False).wait_for()
        assert len(attempts) == 2
        assert page.locator('[name=batch_entries]').input_value() == '三号\t@carol'
        assert page.locator('#authorization-tasks').get_by_text('一号').count() == 1
        browser.close()


def test_input_queue_preserves_order_and_finish_waits(tmp_path, monkeypatch):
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
            const action = url.endsWith('/viewer/input') ? JSON.parse(options.body).type : url.endsWith('/finish') ? 'finish' : 'list';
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
          await endAuth('finish');
          return events;
        }''')
        assert events[:8] == ['start:click', 'end:click', 'start:text', 'end:text', 'start:key', 'end:key', 'start:finish', 'end:finish']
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
            const action = url.endsWith('/viewer/input') ? JSON.parse(options.body).type : url.endsWith('/finish') ? 'finish' : 'list';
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
          await endAuth('finish');
          return {events, error};
        }""")
        assert result['error'] == 'input failed'
        assert result['events'][:3] == ['click', 'text', 'finish']
        browser.close()
