"""The login/workspace browser should look like the Chrome it is running.

These tests cover three levers: headed Chrome when a display exists (Xvfb in
the container), a UA/Client-Hints profile built from the installed Chrome
version, and a per-exit cadence for batch sign-ins.
"""
import asyncio

from app import browser_channel, cloudspace
from app.auth_viewer import ViewerBrowser
from app.browser_profile import build_profile


def test_default_headless_follows_display_and_respects_override(monkeypatch):
    monkeypatch.delenv("OPS_BROWSER_HEADLESS", raising=False)
    monkeypatch.setenv("DISPLAY", ":99")
    assert browser_channel.default_headless() is False
    monkeypatch.delenv("DISPLAY")
    assert browser_channel.default_headless() is True
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setenv("OPS_BROWSER_HEADLESS", "1")
    assert browser_channel.default_headless() is True


def test_installed_chrome_version_reads_the_binary_and_respects_override(tmp_path, monkeypatch):
    browser_channel.installed_chrome_version.cache_clear()
    fake = tmp_path / "chrome"
    fake.write_text('#!/bin/sh\necho "Google Chrome 159.0.8154.107"\n')
    fake.chmod(0o755)
    monkeypatch.setattr(browser_channel, "CHROME_PATHS", (str(fake),))
    monkeypatch.delenv("OPS_BROWSER_CHROMIUM_VERSION", raising=False)
    assert browser_channel.installed_chrome_version() == "159.0.8154.107"

    browser_channel.installed_chrome_version.cache_clear()
    monkeypatch.setenv("OPS_BROWSER_CHROMIUM_VERSION", "158.0.1.2")
    assert browser_channel.installed_chrome_version() == "158.0.1.2"

    browser_channel.installed_chrome_version.cache_clear()
    monkeypatch.delenv("OPS_BROWSER_CHROMIUM_VERSION")
    monkeypatch.setattr(browser_channel, "CHROME_PATHS", (str(tmp_path / "missing"),))
    assert browser_channel.installed_chrome_version("140") == "140"
    browser_channel.installed_chrome_version.cache_clear()


def test_viewer_browser_launches_headed_when_a_display_is_available(monkeypatch):
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.delenv("OPS_BROWSER_HEADLESS", raising=False)
    monkeypatch.setenv("OPS_BROWSER_CHANNEL", "none")
    captured = {}

    class Chromium:
        async def launch(self, **kwargs):
            captured.update(kwargs)
            return object()

    class Playwright:
        chromium = Chromium()

    viewer = ViewerBrowser()
    viewer.playwright = Playwright()
    asyncio.run(viewer._launch_browser(build_profile("159.0.8154.107")))
    assert viewer.headless is False
    assert captured["headless"] is False


def test_cloud_surface_defaults_headless_from_the_display_and_uses_real_chrome(tmp_path, monkeypatch):
    import app.warming_runner as warming_runner

    captured = {}

    class Surface:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(warming_runner, "PlaywrightWarmingSurface", Surface)
    monkeypatch.setattr(cloudspace, "installed_chrome_version", lambda *a, **k: "159.0.8154.107")
    monkeypatch.setattr(cloudspace, "default_headless", lambda: False)
    space = {
        "id": "ws_0123456789abcdef",
        "platform": "tiktok",
        "proxy": {"type": "direct"},
        "home_url": "https://www.tiktok.com/foryou",
    }
    asyncio.run(cloudspace._open_surface(space, tmp_path, headless=None, manual=True))
    assert captured["headless"] is False
    assert "Chrome/159.0.0.0" in captured["context_options"]["user_agent"]
