"""Tests for the in-container worker and the ops-side CDP attach surface.

The worker is exercised without a browser: ``build_chromium_argv`` is a pure
function, the health server is real but bound to a loopback port, and ``main``
runs against a fake process.  ``RemoteWarmingSurface`` is exercised against a
fake playwright object that records every call, which is how the two promises
that matter get checked — the surface attaches over CDP and never launches a
local browser.
"""
from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime

import pytest

from app import warming_runner, warming_worker


# -- chromium argv ---------------------------------------------------------


def test_argv_carries_profile_and_debug_port():
    argv = warming_worker.build_chromium_argv({}, chromium="/usr/bin/chromium")

    assert argv[0] == "/usr/bin/chromium"
    assert "--remote-debugging-port=9222" in argv
    assert "--remote-debugging-address=0.0.0.0" in argv
    assert "--user-data-dir=/data/warming_profiles" in argv
    assert "--headless=new" in argv
    assert "--no-sandbox" in argv
    assert "--disable-dev-shm-usage" in argv
    assert "--disable-gpu" in argv
    assert not any(arg.startswith("--proxy-server") for arg in argv)


def test_argv_uses_the_configured_profile_dir():
    argv = warming_worker.build_chromium_argv(
        {"WARMING_PROFILE_DIR": "/data/elsewhere"}, chromium="chromium", profile_dir="/tmp/p"
    )
    assert "--user-data-dir=/tmp/p" in argv


@pytest.mark.parametrize("proxy", ["socks5://user:pass@203.0.113.7:1080", "http://10.0.0.2:3128"])
def test_proxy_flag_only_when_configured(proxy):
    argv = warming_worker.build_chromium_argv(
        {"WARMING_PROXY": proxy}, chromium="/usr/bin/chromium"
    )
    assert argv.count(f"--proxy-server={proxy}") == 1


@pytest.mark.parametrize("env", [{}, {"WARMING_PROXY": ""}, {"WARMING_PROXY": "   "}])
def test_no_proxy_flag_without_a_proxy(env):
    argv = warming_worker.build_chromium_argv(env, chromium="/usr/bin/chromium")
    assert not any(arg.startswith("--proxy-server") for arg in argv)


def test_extra_args_are_split_and_appended():
    argv = warming_worker.build_chromium_argv(
        {"CHROMIUM_EXTRA_ARGS": "--disable-features=Foo --lang=en-US"},
        chromium="/usr/bin/chromium",
    )
    assert argv[-2:] == ["--disable-features=Foo", "--lang=en-US"]


# -- health ----------------------------------------------------------------


def test_health_payload_shape():
    payload = warming_worker.health_payload()

    assert payload["ok"] is True
    assert payload["cdp"] == "http://127.0.0.1:9222"
    assert payload["pid"] == os.getpid()
    assert datetime.fromisoformat(payload["started_at"]).tzinfo is not None
    assert json.loads(json.dumps(payload)) == payload


def test_health_endpoint_answers_on_loopback():
    server = warming_worker.make_health_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/health", timeout=5) as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "application/json"
            body = json.loads(response.read())
        assert body["ok"] is True and body["cdp"] == "http://127.0.0.1:9222"

        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"{base}/screenshot", timeout=5)
        assert caught.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


# -- main ------------------------------------------------------------------


class FakeProcess:
    """Enough of ``subprocess.Popen`` for the supervision loop."""

    def __init__(self, exit_code: int | None = None) -> None:
        self.exit_code = exit_code
        self.pid = 4242
        self.terminated = 0
        self.killed = 0
        self.argv: list[str] = []

    def poll(self):
        return 0 if (self.terminated or self.killed) else self.exit_code

    def terminate(self) -> None:
        self.terminated += 1

    def kill(self) -> None:
        self.killed += 1

    def wait(self, timeout=None):
        return 0


ENV = {"CHROME_BIN": "/usr/bin/chromium"}


def test_main_exits_nonzero_when_chromium_dies():
    process = FakeProcess(exit_code=7)
    seen: list[list[str]] = []

    def spawn(argv):
        seen.append(list(argv))
        return process

    code = warming_worker.main(ENV, spawn=spawn, serve=False)

    assert code == 1
    assert seen and seen[0][0] == "/usr/bin/chromium"
    assert process.terminated == 0


def test_main_missing_chromium_reports_three():
    def spawn(argv):
        raise FileNotFoundError("chromium")

    assert warming_worker.main(ENV, spawn=spawn, serve=False) == 3


def test_main_on_signal_terminates_chromium_and_exits_zero():
    process = FakeProcess(exit_code=None)
    stop = threading.Event()
    stop.set()

    code = warming_worker.main(ENV, spawn=lambda argv: process, stop=stop, serve=False)

    assert code == 0
    assert process.terminated == 1


# -- RemoteWarmingSurface --------------------------------------------------


class FakePage:
    def __init__(self) -> None:
        self.url = "about:blank"
        self.visited: list[str] = []

    async def goto(self, url, **kwargs):
        self.visited.append(url)
        self.url = url


class FakeContext:
    def __init__(self, pages=None) -> None:
        self.pages = list(pages or [])
        self.timeout: int | None = None
        self.listeners: dict[str, object] = {}
        self.closed = 0
        self.created = 0

    async def new_page(self):
        self.created += 1
        page = FakePage()
        self.pages.append(page)
        return page

    def set_default_timeout(self, ms):
        self.timeout = ms

    def on(self, event, handler):
        self.listeners[event] = handler

    async def close(self):
        self.closed += 1


class FakeBrowser:
    def __init__(self, contexts) -> None:
        self.contexts = list(contexts)
        self.closed = 0

    async def close(self):
        self.closed += 1


class FakeChromium:
    def __init__(self, browser) -> None:
        self.browser = browser
        self.connected: list[str] = []
        self.launched: list[dict] = []

    async def connect_over_cdp(self, url):
        self.connected.append(url)
        return self.browser

    async def launch_persistent_context(self, **kwargs):
        self.launched.append(kwargs)
        raise AssertionError("RemoteWarmingSurface must never launch a browser")


class FakePlaywright:
    def __init__(self, chromium) -> None:
        self.chromium = chromium
        self.stopped = 0

    async def stop(self):
        self.stopped += 1


def attach_surface(*, context, home_url="https://example.invalid/"):
    chromium = FakeChromium(FakeBrowser([context]))
    playwright = FakePlaywright(chromium)

    class Surface(warming_runner.RemoteWarmingSurface):
        async def _start_playwright(self):
            return playwright

    surface = Surface(url="http://127.0.0.1:39200", home_url=home_url, interactive=True)
    return surface, chromium, playwright


def test_remote_surface_attaches_over_cdp_without_launching():
    import asyncio

    page = FakePage()
    context = FakeContext([page])
    surface, chromium, _playwright = attach_surface(context=context)

    asyncio.run(surface.open_session())

    assert chromium.connected == ["http://127.0.0.1:39200"]
    assert chromium.launched == []
    assert page.visited == ["https://example.invalid/"]
    assert surface._context is context
    assert surface.page is page
    assert context.timeout == 20_000
    assert "page" in context.listeners


def test_remote_surface_creates_a_page_when_the_container_has_none():
    import asyncio

    context = FakeContext([])
    surface, chromium, _playwright = attach_surface(context=context)

    asyncio.run(surface.open_session())

    assert context.created == 1
    assert surface.page is context.pages[0]
    assert context.pages[0].visited == ["https://example.invalid/"]
    assert chromium.launched == []


def test_remote_surface_close_keeps_the_container_context_alive():
    import asyncio

    context = FakeContext([FakePage()])
    surface, _chromium, playwright = attach_surface(context=context)

    async def scenario():
        await surface.open_session()
        await surface.close()

    asyncio.run(scenario())

    assert context.closed == 0, "the ops side must not close the container's context"
    assert surface._browser is None
    assert playwright.stopped == 1


def test_remote_surface_requires_a_url():
    with pytest.raises(ValueError):
        warming_runner.RemoteWarmingSurface(url="")


def test_remote_surface_inherits_perform_and_item_signals():
    assert issubclass(warming_runner.RemoteWarmingSurface, warming_runner.PlaywrightWarmingSurface)
    assert callable(warming_runner.RemoteWarmingSurface.perform)
    assert callable(warming_runner.RemoteWarmingSurface.item_signals)
