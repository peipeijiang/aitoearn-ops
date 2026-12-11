from __future__ import annotations

import pytest

from app import browser_channel


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("OPS_BROWSER_CHANNEL", raising=False)


def test_chrome_is_preferred_when_the_binary_exists(monkeypatch):
    monkeypatch.setattr(browser_channel, "chrome_installed", lambda: True)
    assert browser_channel.preferred_channel() == "chrome"


def test_bundled_chromium_is_the_fallback(monkeypatch):
    monkeypatch.setattr(browser_channel, "chrome_installed", lambda: False)
    assert browser_channel.preferred_channel() is None


def test_override_wins_over_detection(monkeypatch):
    monkeypatch.setattr(browser_channel, "chrome_installed", lambda: False)
    monkeypatch.setenv("OPS_BROWSER_CHANNEL", "chrome")
    assert browser_channel.preferred_channel() == "chrome"


def test_none_disables_chrome(monkeypatch):
    monkeypatch.setattr(browser_channel, "chrome_installed", lambda: True)
    monkeypatch.setenv("OPS_BROWSER_CHANNEL", "none")
    assert browser_channel.preferred_channel() is None


def test_blank_override_falls_back_to_detection(monkeypatch):
    monkeypatch.setattr(browser_channel, "chrome_installed", lambda: True)
    monkeypatch.setenv("OPS_BROWSER_CHANNEL", "   ")
    assert browser_channel.preferred_channel() == "chrome"


def test_only_chrome_needs_the_sandbox_flag():
    assert browser_channel.channel_args("chrome") == ["--no-sandbox"]
    assert browser_channel.channel_args("chromium") == []
    assert browser_channel.channel_args(None) == []


@pytest.mark.parametrize(
    "binary",
    [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome",
    ],
)
def test_chrome_installed_sees_every_supported_platform(monkeypatch, binary):
    # A workstation hit here matters: the bundled Chromium has no H.264 decoder,
    # so missing the binary turns every video item into "never ready".
    monkeypatch.setattr(browser_channel.os.path, "exists", lambda path: path == binary)
    assert browser_channel.chrome_installed() is True
