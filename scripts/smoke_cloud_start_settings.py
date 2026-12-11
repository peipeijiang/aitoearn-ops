"""Exercise the rendered cloud settings with synthetic API responses and a fixed clock."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import Route, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'app' / 'static'
ORIGIN = 'http://cloud-settings.test'
API = '/ops/api/cloud-spaces'
NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def deadline(page, seconds: int) -> str:
    now = datetime.fromtimestamp(page.evaluate('Date.now()') / 1000, tz=timezone.utc)
    return (now + timedelta(seconds=seconds)).isoformat()


class Fixture:
    def __init__(self) -> None:
        self.spaces = {
            'legacy': {
                'id': 'legacy', 'name': '合成工作区 A', 'platform': 'tiktok', 'status': 'stopped',
                'timeout_seconds': 3600, 'expires_at': None,
                'proxy': {'type': 'external', 'managed': True, 'server': 'http://gateway.example:32000',
                          'has_auth': True, 'has_password': True},
                'pin': {'type': 'pinned', 'relay': {'name': '示例批量绑定'}},
                'network': {'exit_label': '示例出口', 'exit_kind': 'external', 'relay_mode': 'delegated',
                            'exit_server': 'http://exit-a.example:8080', 'relay': '示例中转',
                            'relay_server': 'socks5://relay.example:8081'},
            },
            'external': {
                'id': 'external', 'name': '合成工作区 B', 'platform': 'tiktok', 'status': 'stopped',
                'timeout_seconds': 3600, 'expires_at': None,
                'proxy': {'type': 'external', 'name': '示例出口 B', 'server': 'socks5://exit-b.example:1080',
                          'has_auth': True, 'has_password': True},
                'pin': {'type': 'pinned', 'relay': {'name': '历史绑定 B'}},
                'network': {'exit_label': '示例出口 B', 'exit_kind': 'external', 'relay_mode': 'none'},
            },
        }
        self.mutations: list[tuple[str, str, dict]] = []
        self.pending: Route | None = None
        self.reads = 0
        self.unhandled: list[str] = []

    def handle(self, route: Route) -> None:
        request = route.request
        url = urlsplit(request.url)
        path = url.path.rstrip('/')
        if url.netloc != urlsplit(ORIGIN).netloc:
            self.unhandled.append(request.url)
            route.abort()
            return
        if path.startswith('/ops/cloud-space'):
            html = (STATIC / 'cloud.html').read_text().replace('__OPS_BASE__', '/ops')
            route.fulfill(content_type='text/html; charset=utf-8', body=html)
            return
        if path.startswith('/ops/static/'):
            route.fulfill(path=STATIC / path.rsplit('/', 1)[1])
            return
        if path == API + '/stats':
            route.fulfill(json={'rows': [], 'totals': {}})
            return
        if path == API + '/rpa/scripts':
            route.fulfill(json={'scripts': []})
            return
        if path == API:
            self.reads += 1
            route.fulfill(json={'spaces': list(self.spaces.values())})
            return
        if path.startswith(API + '/'):
            parts = path.removeprefix(API + '/').split('/')
            space = self.spaces.get(parts[0])
            tail = '/'.join(parts[1:])
            if request.method == 'PATCH' and space is not None and not tail:
                changes = request.post_data_json
                self.mutations.append((request.method, path, changes))
                space.update(changes)
                route.fulfill(json=space)
                return
            if request.method == 'POST' and space is not None and tail == 'launch':
                self.mutations.append((request.method, path, request.post_data_json))
                assert self.pending is None, 'duplicate launch request'
                self.pending = route
                return
            if request.method == 'GET' and space is not None and not tail:
                self.reads += 1
                route.fulfill(json=space)
                return
            if tail.endswith('rpa/scripts') or tail.endswith('rpa/executions') or tail.endswith('rpa/schedules'):
                route.fulfill(json={'scripts': [], 'items': [], 'total': 0, 'schedules': []})
                return
            if tail == 'session':
                payload = {'session_id': 'synthetic-session', 'expires_at': space['expires_at'],
                           'tabs': [], 'active_tab_id': None} if space['status'] == 'running' else None
                if payload is None:
                    route.fulfill(body='null', content_type='application/json')
                else:
                    route.fulfill(json=payload)
                return
        if path == '/favicon.ico':
            route.fulfill(status=204)
            return
        self.unhandled.append(f'{request.method} {path}')
        route.fulfill(status=404, json={'detail': 'Unexpected fixture request'})

    def finish_launch(self, page, *, seconds: int | None = None, error: bool = False) -> None:
        assert self.pending is not None
        route = self.pending
        self.pending = None
        _, path, payload = self.mutations[-1]
        space = self.spaces[path.split('/')[-2]]
        if error:
            space.update(status='failed', expires_at=None)
            route.fulfill(status=502, json={'detail': '模拟启动失败'})
            return
        space.update(payload['changes'])
        space.update(status='running', expires_at=deadline(page, seconds) if seconds is not None else None)
        route.fulfill(json={'space_id': space['id'], 'status': 'running', 'expires_at': space['expires_at']})


def until(page, predicate) -> None:
    end = monotonic() + 4
    while not predicate():
        assert monotonic() < end, 'browser did not issue the expected API request'
        page.clock.run_for(50)


def run(page, fixture: Fixture, output: Path) -> None:
    page.goto(ORIGIN + '/ops/cloud-space?embed=1')
    page.clock.run_for(100)
    assert not fixture.unhandled, fixture.unhandled
    a = page.locator('#space-list article').filter(has_text='合成工作区 A')
    b = page.locator('#space-list article').filter(has_text='合成工作区 B')
    settings = page.locator('#workspace-dialog')
    confirm = page.locator('#confirm-dialog')
    duration = settings.locator('[name="timeout_minutes"]')
    external = settings.locator('[name="proxy_type"][value="external"]')

    a.get_by_role('button', name='启动', exact=True).click()
    expect(settings.get_by_text('本次运行时长', exact=False)).to_be_visible()
    expect(duration).to_have_value('60')
    expect(external).to_be_checked()
    expect(settings.get_by_text('示例中转', exact=False).first).to_be_visible()
    expect(settings.get_by_text('http://exit-a.example:8080', exact=False).first).to_be_visible()
    expect(settings.locator('[name="server"]')).to_have_value('')
    page.screenshot(path=output / '01-launch-settings.png')
    settings.get_by_role('button', name='取消', exact=True).click()
    expect(settings).to_be_hidden()
    assert not fixture.mutations

    b.get_by_role('button', name='设置', exact=True).click()
    expect(external).to_be_checked()
    expect(settings.get_by_text('未配置中转', exact=False).first).to_be_visible()
    expect(settings.get_by_text('历史绑定 B', exact=False).first).to_be_visible()
    page.screenshot(path=output / '02-external-without-relay.png')
    duration.fill('75')
    settings.get_by_role('button', name='保存工作区', exact=True).click()
    expect(settings).to_be_hidden()
    assert fixture.mutations[-1][2] == {'timeout_seconds': 4500}
    assert fixture.spaces['external']['proxy']['server'] == 'socks5://exit-b.example:1080'

    network = fixture.spaces['legacy']['network']
    relay_config = {key: network.pop(key) for key in ('relay_mode', 'relay_server')}
    network['relay_mode'] = 'unknown'
    page.reload()
    a.get_by_role('button', name='设置', exact=True).click()
    expect(settings.get_by_text('中转配置未知', exact=True)).to_be_visible()
    settings.get_by_role('button', name='取消', exact=True).click()
    network.update(relay_config)

    fixture.spaces['legacy']['status'] = 'starting'
    page.reload()
    expect(a.get_by_text('启动中 · 计划 60 分钟', exact=False).first).to_be_visible()
    a.get_by_role('button', name='设置', exact=True).click()
    duration.fill('30')
    settings.get_by_role('button', name='保存并重启', exact=True).click()
    expect(confirm.get_by_text('当前启动结束后重启', exact=False).first).to_be_visible()
    page.screenshot(path=output / '03-queued-restart.png')
    submit = confirm.locator('button[type="submit"]')
    submit.evaluate('(button) => { button.click(); button.click(); }')
    until(page, lambda: fixture.pending is not None)
    assert len(fixture.mutations) == 2
    assert fixture.mutations[-1][2]['action'] == 'restart'
    assert fixture.mutations[-1][2]['changes'] == {'timeout_seconds': 1800}
    fixture.finish_launch(page, seconds=1800)
    expect(confirm).to_be_hidden()
    expect(a.get_by_text('剩余 30:00', exact=False).first).to_be_visible()
    page.reload()
    expect(a.get_by_text('剩余 30:00', exact=False).first).to_be_visible()
    page.screenshot(path=output / '04-running-countdown.png')

    page.goto(ORIGIN + '/ops/cloud-space/legacy?embed=1')
    expect(page.locator('#session-countdown')).to_have_text('剩余 30:00')
    page.locator('#open-settings').click()
    duration.fill('45')
    settings.get_by_role('button', name='保存并重启', exact=True).click()
    confirm.get_by_role('button', name='取消', exact=True).click()
    expect(confirm).to_be_hidden()
    expect(duration).to_have_value('45')
    assert len(fixture.mutations) == 2
    settings.get_by_role('button', name='保存并重启', exact=True).click()
    confirm.locator('button[type="submit"]').click()
    until(page, lambda: fixture.pending is not None)
    fixture.finish_launch(page, error=True)
    expect(confirm).to_be_hidden()
    expect(duration).to_have_value('45')
    expect(settings.locator('#workspace-error')).to_contain_text('模拟启动失败')
    expect(settings.locator('#workspace-error')).to_be_in_viewport(ratio=1)
    page.screenshot(path=output / '05-restart-failure.png')

    settings.get_by_role('button', name='保存并重启', exact=True).click()
    confirm.locator('button[type="submit"]').click()
    until(page, lambda: fixture.pending is not None)
    assert fixture.mutations[-1][2]['changes'] == {'timeout_seconds': 2700}
    fixture.finish_launch(page, seconds=2700)
    expect(settings).to_be_hidden()
    expect(page.locator('#session-countdown')).to_have_text('剩余 45:00')

    fixture.spaces['legacy'].update(status='running', expires_at=None)
    page.reload()
    expect(page.locator('#session-countdown')).to_have_text('剩余时间待同步')
    # Use the list here to verify a 2s expiry triggers a read before the 10s poll.
    fixture.spaces['legacy']['expires_at'] = deadline(page, 2)
    page.goto(ORIGIN + '/ops/cloud-space?embed=1')
    expect(a.get_by_text('剩余 00:02', exact=True)).to_be_visible()
    fixture.spaces['legacy'].update(status='stopped', expires_at=None)
    reads = fixture.reads
    page.clock.run_for(1000)
    assert fixture.reads == reads
    page.clock.run_for(1800)
    expect(a.get_by_text('已停止', exact=True)).to_be_visible()
    assert fixture.reads > reads
    assert not fixture.unhandled, fixture.unhandled


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'tmp_cloud_smoke' / 'start-settings')
    parser.add_argument('--chrome-channel', default=None)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.chrome_channel)
        page = browser.new_page(viewport={'width': 1142, 'height': 960}, locale='zh-CN')
        page.set_default_timeout(6000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.clock.install(time=NOW)
        page.clock.pause_at(NOW)
        fixture = Fixture()
        page.route('**/*', fixture.handle)
        try:
            run(page, fixture, args.output)
        finally:
            assert not errors, errors
    print('Cloud settings browser smoke passed')


if __name__ == '__main__':
    main()
