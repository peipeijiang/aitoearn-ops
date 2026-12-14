import asyncio
import sqlite3
import struct
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

import app.main as main
from app.batch_docs import parse_account_document
from app.proxy_bridge import LocalProxyBridge, mask_proxy_label, needs_local_bridge, parse_proxy_config


def establish_session(client: TestClient) -> None:
    response = client.post('/api/authorization-session', json={})
    assert response.status_code == 200
    client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"


def test_parse_proxy_formats_and_masking():
    p1 = parse_proxy_config('http://alice:Secret1!@45.12.34.56:8080')
    assert p1['scheme'] == 'http'
    assert p1['server'] == 'http://45.12.34.56:8080'
    assert p1['username'] == 'alice'
    assert p1['password'] == 'Secret1!'
    assert not needs_local_bridge(p1)
    assert mask_proxy_label(p1) == 'http://45.12.34.56:8080'
    assert 'Secret1!' not in mask_proxy_label(p1)

    p2 = parse_proxy_config('45.12.34.56:9000:bob:Secret2!')
    assert p2['server'] == 'http://45.12.34.56:9000'
    assert p2['username'] == 'bob'
    assert p2['password'] == 'Secret2!'

    p3 = parse_proxy_config('socks5://10.0.0.5:1080', username='suser', password='Secret3!', domain_pattern='*.tiktok.com')
    assert p3['scheme'] == 'socks5'
    assert p3['server'] == 'socks5://10.0.0.5:1080'
    assert p3['username'] == 'suser'
    assert p3['password'] == 'Secret3!'
    assert needs_local_bridge(p3)
    assert mask_proxy_label(p3) == 'socks5://10.0.0.5:1080 (*.tiktok.com)'
    assert 'Secret3!' not in mask_proxy_label(p3)


def test_parse_account_document_with_proxy_columns():
    csv_bytes = (
        '账号,密码,代理,预期用户名\n'
        'u1@example.com,Pwd1!,socks5://suser:spass@1.2.3.4:1080,@u1\n'
        'u2@example.com,Pwd2!,,@u2\n'
    ).encode('utf-8-sig')
    rows = parse_account_document('accounts.csv', csv_bytes)
    assert rows[0]['proxy'] == 'socks5://suser:spass@1.2.3.4:1080'
    assert rows[0]['expected_username'] == 'u1'
    assert 'proxy' not in rows[1]


def test_local_proxy_bridge_tunnels_authenticated_socks5():
    async def run():
        # 1. Start a tiny local echo target server
        async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            data = await reader.read(1024)
            writer.write(b'ECHO:' + data)
            await writer.drain()
            writer.close()

        target_server = await asyncio.start_server(echo_handler, '127.0.0.1', 0)
        target_port = target_server.sockets[0].getsockname()[1]

        # 2. Start a minimal SOCKS5 server requiring username/password auth
        auth_seen = []

        async def socks5_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            ver, nmethods = await reader.readexactly(2)
            methods = await reader.readexactly(nmethods)
            assert ver == 5 and 2 in methods
            writer.write(b'\x05\x02')
            await writer.drain()
            aver, ulen = await reader.readexactly(2)
            user = (await reader.readexactly(ulen)).decode()
            plen = (await reader.readexactly(1))[0]
            pwd = (await reader.readexactly(plen)).decode()
            auth_seen.append((user, pwd))
            writer.write(b'\x01\x00')
            await writer.drain()
            head = await reader.readexactly(4)
            assert head[0] == 5 and head[1] == 1 and head[3] == 1
            ip_bytes = await reader.readexactly(4)
            port = struct.unpack('!H', await reader.readexactly(2))[0]
            host = '.'.join(str(b) for b in ip_bytes)
            up_r, up_w = await asyncio.open_connection(host, port)
            writer.write(b'\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00')
            await writer.drain()
            payload = await reader.read(1024)
            up_w.write(payload)
            await up_w.drain()
            reply = await up_r.read(1024)
            writer.write(reply)
            await writer.drain()
            up_w.close()
            writer.close()

        socks_server = await asyncio.start_server(socks5_handler, '127.0.0.1', 0)
        socks_port = socks_server.sockets[0].getsockname()[1]

        cfg = parse_proxy_config(f'socks5://127.0.0.1:{socks_port}', username='demo', password='s5secret')
        bridge = LocalProxyBridge(cfg)
        await bridge.start()
        try:
            cr, cw = await asyncio.open_connection('127.0.0.1', bridge.port)
            cw.write(f'CONNECT 127.0.0.1:{target_port} HTTP/1.1\r\nHost: 127.0.0.1:{target_port}\r\n\r\n'.encode())
            await cw.drain()
            resp = await cr.readuntil(b'\r\n\r\n')
            assert b'200 Connection Established' in resp
            cw.write(b'hello-socks5')
            await cw.drain()
            echoed = await cr.read(1024)
            assert echoed == b'ECHO:hello-socks5'
            assert auth_seen == [('demo', 's5secret')]
            cw.close()
        finally:
            await bridge.close()
            socks_server.close()
            target_server.close()

    asyncio.run(run())


def test_per_task_custom_proxy_is_passed_to_browser_and_never_persists_secret(tmp_path, monkeypatch):
    seen_proxies = []

    class Browser:
        async def start(self, url, proxy=None):
            seen_proxies.append(proxy)
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): pass

    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/{seq}', 'sessionId': f'proxy-sess-{seq}'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        t1 = client.post('/api/authorization-tasks', json={'note': '默认代理任务'}).json()
        t2 = client.post('/api/authorization-tasks', json={
            'note': '自定义代理任务',
            'proxy_server': 'socks5://45.12.34.56:1080',
            'proxy_username': 'u_socks',
            'proxy_password': 'VerySecretProxyPassword!',
            'proxy_domain': '*.tiktok.com',
        }).json()
        assert 'VerySecretProxyPassword!' not in str(t2)
        assert t2['item']['proxy_label'] == 'socks5://45.12.34.56:1080 (*.tiktok.com)'

        assert client.post(f"/api/authorization-tasks/{t1['item']['id']}/start", headers={'X-Viewer-Capability': t1['viewer_capability']}).status_code == 200
        assert client.post(f"/api/authorization-tasks/{t2['item']['id']}/start", headers={'X-Viewer-Capability': t2['viewer_capability']}).status_code == 200
        assert seen_proxies[0] is None
        assert seen_proxies[1]['server'] == 'socks5://45.12.34.56:1080'
        assert seen_proxies[1]['username'] == 'u_socks'
        assert seen_proxies[1]['password'] == 'VerySecretProxyPassword!'

        # Verify proxy password never lands in SQLite or public task listing
        listing = client.get('/api/authorization-tasks')
        assert 'VerySecretProxyPassword!' not in listing.text
        with sqlite3.connect(tmp_path / 'ops.sqlite3') as conn:
            dump = '\n'.join(conn.iterdump())
        assert 'VerySecretProxyPassword!' not in dump


def test_add_dialog_external_proxy_ui_flow(tmp_path, monkeypatch):
    seen_proxies = []

    class Browser:
        async def start(self, url, proxy=None):
            seen_proxies.append(proxy)
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): pass

    async def upstream():
        return {'url': 'https://auth.example/ui', 'sessionId': 'ui-proxy'}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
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
        page.locator('label[data-proxy-mode="external"]').click()
        page.locator('#auth-add-proxy-server').fill('socks5://203.0.113.10:1080')
        page.locator('#auth-add-proxy-user').fill('myuser')
        page.locator('#auth-add-proxy-pass').fill('mypass')
        page.locator('#auth-add-submit').click()
        page.locator('#auth-frame[src]').wait_for()
        page.get_by_role('button', name='关闭窗口').click()
        assert seen_proxies and seen_proxies[0]['server'] == 'socks5://203.0.113.10:1080'
        assert seen_proxies[0]['username'] == 'myuser'
        assert 'socks5://203.0.113.10:1080' in page.locator('#authorization-tasks').inner_text()
        assert 'mypass' not in page.locator('#authorization-tasks').inner_text()
        browser.close()


def test_unified_default_proxy_priority_overridden_by_per_task_proxy(tmp_path, monkeypatch):
    seen_proxies = []

    class Browser:
        async def start(self, url, proxy=None):
            seen_proxies.append(proxy)
        async def screenshot(self): return b'frame'
        async def input(self, action): pass
        async def close(self): pass

    seq = 0
    async def upstream():
        nonlocal seq
        seq += 1
        return {'url': f'https://auth.example/u{seq}', 'sessionId': f'uni-{seq}'}

    selected_nodes = []
    selected_modes = ['rule']
    async def fake_fetch_group():
        return {
            'group_name': 'TikTok',
            'clash_mode': selected_modes[-1],
            'now': selected_nodes[-1] if selected_nodes else '新加坡-自动',
            'all': ['新加坡-自动', '日本-自动', '美国-自动'],
            'delays': {'新加坡-自动': 360},
            'group_now': {'新加坡-自动': '2x专线-新加坡-1'},
        }
    async def fake_select_node(name):
        selected_nodes.append(name)
    async def fake_set_mode(mode):
        selected_modes.append(mode)
    async def fake_test_delays():
        return {'2x专线-新加坡-1': 320, '日本-自动': 410}

    monkeypatch.setattr(main, 'settings', replace(main.settings, data_dir=tmp_path, public_base_url='http://testserver', viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, 'create_viewer_browser', Browser)
    monkeypatch.setattr(main.client, 'start_account_auth', upstream)
    monkeypatch.setattr(main, '_fetch_proxy_controller_group', fake_fetch_group)
    monkeypatch.setattr(main, '_select_proxy_controller_node', fake_select_node)
    monkeypatch.setattr(main, '_set_proxy_controller_mode', fake_set_mode)
    monkeypatch.setattr(main, '_test_proxy_controller_delays', fake_test_delays)

    with TestClient(main.app, headers={'Origin': 'http://testserver'}) as client:
        establish_session(client)
        # 1. Switch subscription node via unified selector
        info = client.get('/api/authorization-proxy').json()
        assert info['selected_node'] == '新加坡-自动'
        assert info['clash_mode'] == 'rule'
        assert info['selected_delay_ms'] == 360
        mode_resp = client.put('/api/authorization-proxy', json={'mode': 'subscription', 'clash_mode': 'global'})
        assert mode_resp.status_code == 200
        assert mode_resp.json()['clash_mode'] == 'global'
        mode_resp2 = client.put('/api/authorization-proxy', json={'mode': 'subscription', 'clash_mode': 'direct'})
        assert mode_resp2.status_code == 200
        assert mode_resp2.json()['clash_mode'] == 'direct'
        tested = client.post('/api/authorization-proxy/test', json={})
        assert tested.status_code == 200
        assert tested.json()['tested_count'] == 2
        assert tested.json()['delays']['日本-自动'] == 410
        sw = client.put('/api/authorization-proxy', json={'mode': 'subscription', 'node': '日本-自动'})
        assert sw.status_code == 200
        assert sw.json()['selected_node'] == '日本-自动'

        # 2. Switch unified default proxy to a global custom proxy
        up = client.put('/api/authorization-proxy', json={
            'mode': 'custom',
            'proxy_server': 'socks5://198.51.100.1:1080',
            'proxy_username': 'global_u',
            'proxy_password': 'GlobalSecretPassword!',
        })
        assert up.status_code == 200
        assert 'GlobalSecretPassword!' not in up.text
        assert up.json()['custom_proxy_label'] == 'socks5://198.51.100.1:1080'

        # 3. Task A (no explicit proxy) inherits unified custom proxy; Task B (explicit proxy) overrides it
        ta = client.post('/api/authorization-tasks', json={'note': '走统一代理'}).json()
        tb = client.post('/api/authorization-tasks', json={
            'note': '走独立代理',
            'proxy_server': 'http://203.0.113.99:8080',
        }).json()
        assert ta['item']['proxy_label'] == '统一 · socks5://198.51.100.1:1080'
        assert tb['item']['proxy_label'] == 'http://203.0.113.99:8080'

        assert client.post(f"/api/authorization-tasks/{ta['item']['id']}/start", headers={'X-Viewer-Capability': ta['viewer_capability']}).status_code == 200
        assert client.post(f"/api/authorization-tasks/{tb['item']['id']}/start", headers={'X-Viewer-Capability': tb['viewer_capability']}).status_code == 200
        assert seen_proxies[0]['server'] == 'socks5://198.51.100.1:1080'
        assert seen_proxies[0]['username'] == 'global_u'
        assert seen_proxies[1]['server'] == 'http://203.0.113.99:8080'


def test_proxy_delay_probe_uses_tiktok_favicon_endpoint(monkeypatch):
    calls = []

    class FakeResp:
        status_code = 200
        def json(self):
            return {'美国洛杉矶-2': 296, '无效节点': 0}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, params=None):
            calls.append((url, params))
            return FakeResp()

    async def fake_group():
        return '节点选择'

    monkeypatch.setattr(main, 'settings', replace(main.settings, proxy_controller_base='http://proxy:9090'))
    monkeypatch.setattr(main, '_resolve_active_controller_group', fake_group)
    monkeypatch.setattr(main.httpx, 'AsyncClient', FakeClient)

    delays = asyncio.run(main._test_proxy_controller_delays())
    assert delays == {'美国洛杉矶-2': 296}
    assert len(calls) == 1
    assert calls[0][1]['url'] == 'https://www.tiktok.com/favicon.ico'
    assert calls[0][1]['timeout'] == '5000'
