from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.async_api import async_playwright

from app import cloud_browser, cloudspace
from app.db import connect, utc_now


@asynccontextmanager
async def browser(profile):
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Playwright Chromium is not installed")
        context = await playwright.chromium.launch_persistent_context(
            str(profile), channel="chromium", headless=True, viewport={"width": 800, "height": 600},
        )
        try:
            async def serve(route):
                title = route.request.url.rsplit("/", 1)[-1]
                await route.fulfill(content_type="text/html", body=f"""
                    <title>{title}</title>
                    <input aria-label="Remote text">
                    <a href="/popup" target="_blank">Open tab</a>
                    <div style="height: 2400px"></div>
                """)

            await context.route("https://fixture.test/**", serve)
            yield SimpleNamespace(_context=context, _page=context.pages[0])
        finally:
            await context.close()


@asynccontextmanager
async def published(space_id, surface, *, busy=None, ttl=30):
    async def stop():
        await cloud_browser.closed(space_id)
        if cloudspace.LIVE.get(space_id) is surface:
            cloudspace.LIVE.pop(space_id)

    cloudspace.LIVE[space_id] = surface
    cloud_browser.opened({"id": space_id, "timeout_seconds": ttl}, surface, stop, automation_busy=busy)
    try:
        yield cloud_browser.session_state(space_id)
    finally:
        await stop()


def test_tabs_navigation_and_exact_target_input(tmp_path):
    async def run():
        async with browser(tmp_path / "profile") as surface, published("tabs", surface) as state:
            token, first_id = state["session_id"], state["active_tab_id"]

            async def action(kind, page_id="", path=""):
                return await cloud_browser.tab_action("tabs", token, kind, page_id, path)

            first = cloud_browser.selected_page("tabs", token, first_id)
            state = await action("navigate", first_id, "https://fixture.test/first")
            assert state["tabs"] == [{"id": first_id, "title": "first", "url": "https://fixture.test/first"}]
            await action("navigate", first_id, "https://fixture.test/second")
            assert (await action("back", first_id))["tabs"][0]["title"] == "first"
            await first.evaluate("document.title = 'changed'")
            assert (await action("reload", first_id))["tabs"][0]["title"] == "first"

            state = await action("create", path="https://fixture.test/new")
            new_id = state["active_tab_id"]
            assert new_id != first_id
            assert [tab["id"] for tab in state["tabs"]] == [first_id, new_id]
            new_page = cloud_browser.selected_page("tabs", token, new_id)
            with pytest.raises(cloud_browser.TabUnavailable):
                cloud_browser.selected_page("tabs", token, first_id)
            with pytest.raises(cloud_browser.TabUnavailable):
                await action("navigate", first_id, "https://fixture.test/wrong")
            with pytest.raises(cloud_browser.TabUnavailable):
                await cloud_browser.send_input("tabs", token, first_id, {"type": "text", "text": "wrong"})

            async def send(payload):
                await cloud_browser.send_input("tabs", token, new_id, payload)

            await send({"type": "click", "x": 40, "y": 18})
            await send({"type": "text", "text": "中文测试"})
            await send({"type": "key", "key": "Backspace"})
            assert await new_page.get_by_label("Remote text").input_value() == "中文测"
            assert await first.get_by_label("Remote text").input_value() == ""
            await send({"type": "scroll", "x": 400, "y": 300, "delta": 400})
            await new_page.wait_for_function("scrollY > 0")
            with pytest.raises(ValueError):
                await send({"type": "click", "x": 800, "y": 20})

            async with new_page.expect_popup():
                await new_page.get_by_text("Open tab").click()
            state = cloud_browser.session_state("tabs")
            popup_id = next(tab["id"] for tab in state["tabs"] if tab["url"].endswith("/popup"))
            assert state["active_tab_id"] == new_id
            assert (await action("select", popup_id))["active_tab_id"] == popup_id
            assert (await action("close", popup_id))["active_tab_id"] == first_id
            with pytest.raises(cloud_browser.TabUnavailable):
                await action("select", popup_id)
            await action("close", new_id)
            state = await action("close", first_id)
            assert len(state["tabs"]) == 1
            assert state["tabs"][0]["url"] == "about:blank"
            assert state["active_tab_id"] != first_id

    asyncio.run(run())


def test_profile_persists_and_tokens_are_scoped_to_a_runtime(tmp_path):
    async def run():
        profile = tmp_path / "persistent"
        async with browser(profile) as surface, published("persistent", surface) as first:
            await surface._context.add_cookies([{
                "name": "saved", "value": "session", "domain": "fixture.test", "path": "/",
                "expires": int(datetime.now(timezone.utc).timestamp()) + 3600,
            }])
            async with published("other", SimpleNamespace()) as other:
                with pytest.raises(cloud_browser.SessionUnavailable):
                    await cloud_browser.tab_action("persistent", other["session_id"], "create")
        assert cloud_browser.session_state("persistent") is None
        async with browser(profile) as surface, published("persistent", surface) as second:
            assert second["session_id"] != first["session_id"]
            with pytest.raises(cloud_browser.SessionUnavailable):
                await cloud_browser.tab_action("persistent", first["session_id"], "create")
            with pytest.raises(cloud_browser.TabUnavailable):
                cloud_browser.selected_page("persistent", second["session_id"], first["active_tab_id"])
            assert [(item["name"], item["value"]) for item in await surface._context.cookies()] == [("saved", "session")]

    asyncio.run(run())


def test_switch_and_browser_closed_tab_retire_old_casters(tmp_path, monkeypatch):
    async def run():
        async with browser(tmp_path / "profile") as surface, published("casting", surface) as state:
            space_id = "casting"
            token, first_id = state["session_id"], state["active_tab_id"]

            def attach():
                stopped = asyncio.Event()

                async def stop():
                    stopped.set()

                caster = SimpleNamespace(_page=surface._page, stop=stop)
                monkeypatch.setitem(cloudspace.CASTERS, space_id, caster)
                return stopped

            first_stopped = attach()
            state = await cloud_browser.tab_action(space_id, token, "create")
            assert first_stopped.is_set()
            assert space_id not in cloudspace.CASTERS

            next_stopped = attach()
            await cloud_browser.selected_page(space_id, token, state["active_tab_id"]).close()
            assert cloud_browser.session_state(space_id)["active_tab_id"] == first_id
            assert space_id not in cloudspace.CASTERS
            await asyncio.wait_for(next_stopped.wait(), timeout=2)

    asyncio.run(run())


def test_workspace_start_reuses_session_and_stop_retires_it(tmp_path, monkeypatch):
    path = tmp_path / "ops.sqlite3"
    cloudspace.init_cloud_schema(path)
    space_id = "runtime-hooks"
    with connect(path) as conn:
        conn.execute("INSERT INTO cloud_spaces (id, name, timeout_seconds, created_at) VALUES (?, ?, ?, ?)",
                     (space_id, "Browser hooks", 1, utc_now()))

    async def run():
        class Surface:
            def __init__(self):
                self.stopped = asyncio.Event()

            async def open_session(self):
                pass

            async def close(self):
                self.stopped.set()

        monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: Surface())
        try:
            assert not (await cloudspace.start_space(path, tmp_path, space_id))["reused"]
            first = cloud_browser.session_state(space_id)
            surface = cloudspace.LIVE[space_id]
            assert (await cloudspace.start_space(path, tmp_path, space_id))["reused"]
            assert cloud_browser.session_state(space_id) == first

            await asyncio.wait_for(surface.stopped.wait(), timeout=5)
            assert cloud_browser.session_state(space_id) is None
            assert cloudspace.get_space(path, space_id)["status"] == "stopped"
            assert space_id not in cloudspace.LIVE

            assert not (await cloudspace.start_space(path, tmp_path, space_id))["reused"]
            assert cloud_browser.session_state(space_id)["session_id"] != first["session_id"]
            await cloudspace.stop_space(path, space_id)
            assert cloud_browser.session_state(space_id) is None
            assert space_id not in cloudspace.LIVE
        finally:
            if space_id in cloudspace.LIVE:
                await cloudspace.stop_space(path, space_id)

    asyncio.run(run())


def test_cloud_surface_uses_the_coherent_browser_profile(tmp_path, monkeypatch):
    captured = {}

    class Surface:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    import app.warming_runner as warming_runner

    monkeypatch.setattr(warming_runner, "PlaywrightWarmingSurface", Surface)
    space = {
        "id": "ws_profile",
        "platform": "tiktok",
        "proxy": {},
        "viewport": {"width": 1280, "height": 720},
        "home_url": "https://www.tiktok.com/foryou",
    }

    monkeypatch.setattr(cloudspace, "installed_chrome_version", lambda *a, **k: "159.0.8154.107")
    cloudspace._surface_for(space, tmp_path, headless=True, manual=True)

    options = captured["context_options"]
    assert captured["profile_dir"] == tmp_path / "cloud_spaces" / "ws_profile"
    assert options["viewport"] == {"width": 1280, "height": 720}
    # The profile must describe the Chrome that is actually installed, not a
    # stale constant: UA and Client Hints major track the real binary.
    assert "Chrome/159.0.0.0" in options["user_agent"]
    from app.browser_profile import build_profile

    expected = build_profile(
        "159.0.8154.107",
        {"OPS_BROWSER_LOCALE": "en-SG", "OPS_BROWSER_TIMEZONE": "Asia/Singapore"},
        identity="ws_profile",
    )
    assert options["extra_http_headers"] == expected.context_options()["extra_http_headers"]
    assert "--disable-blink-features=AutomationControlled" in captured["launch_args"]
    assert "defineGetter(Navigator.prototype, 'webdriver', false)" in captured["init_script"]
    assert captured["cdp_metadata"]["userAgent"] == options["user_agent"]


def test_expiry_revokes_before_the_stop_callback_finishes():
    async def run():
        stopping = asyncio.Event()
        release = asyncio.Event()
        stopped = asyncio.Event()
        surface = SimpleNamespace()
        space_id = "expires"

        async def stop():
            stopping.set()
            await release.wait()
            await cloud_browser.closed(space_id)
            cloudspace.LIVE.pop(space_id)
            stopped.set()

        cloudspace.LIVE[space_id] = surface
        cloud_browser.opened({"id": space_id, "timeout_seconds": 0.02}, surface, stop)
        try:
            state = cloud_browser.session_state(space_id)
            assert datetime.fromisoformat(state["expires_at"]).utcoffset().total_seconds() == 0
            await asyncio.wait_for(stopping.wait(), timeout=2)
            assert cloud_browser.session_state(space_id) is None
            with pytest.raises(cloud_browser.SessionUnavailable):
                await cloud_browser.tab_action(space_id, state["session_id"], "create")
            release.set()
            await asyncio.wait_for(stopped.wait(), timeout=2)
            assert space_id not in cloudspace.LIVE
        finally:
            release.set()
            await cloud_browser.closed(space_id)
            cloudspace.LIVE.pop(space_id, None)

    asyncio.run(run())


def test_controls_recheck_automation_after_queueing():
    async def run():
        busy = False
        async with published("owned", SimpleNamespace(), busy=lambda: busy) as state:
            async with cloud_browser.control_lock("owned"):
                request = asyncio.create_task(cloud_browser.send_input("owned", state["session_id"], "unused", {}))
                await asyncio.sleep(0)
                busy = True
            with pytest.raises(cloud_browser.AutomationBusy):
                await request
            with pytest.raises(cloud_browser.AutomationBusy):
                await cloud_browser.tab_action("owned", state["session_id"], "create")

    asyncio.run(run())


@pytest.mark.parametrize("url", ["chrome://settings", "file:///tmp/example", "about:blank", "data:text/plain,test",
                                 "//fixture.test/", "http://localhost/", "http://127.0.0.1/"])
def test_address_bar_rejects_non_web_and_local_destinations(url):
    with pytest.raises(ValueError):
        cloud_browser.address_bar_url(url)
