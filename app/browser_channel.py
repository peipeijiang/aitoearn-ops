"""Which browser build the cloud workspaces should drive.

Playwright's bundled Chromium ships without proprietary codecs, so any H.264
video (TikTok, Facebook) stays at ``readyState === 0`` and the DOM driver never
sees a playable item.  A real Google Chrome install decodes those codecs, so we
use it whenever it is present and keep Chromium as the fallback.
"""
from __future__ import annotations

import functools
import os
import re
import subprocess

CHROME_PATHS = (
    # Linux containers
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/opt/google/chrome/chrome",
    # macOS workstations: the same code runs there during development, and the
    # bundled Chromium has no H.264 decoder, so a miss here hides the failure.
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    # Windows workstations
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def chrome_installed() -> bool:
    return any(os.path.exists(path) for path in CHROME_PATHS)


def preferred_channel() -> str | None:
    """Return the Playwright channel to launch, or None for the bundled build.

    ``OPS_BROWSER_CHANNEL`` wins when set: a channel name, or ``none`` to force
    the bundled Chromium (tests, or an image without Chrome).
    """
    override = (os.getenv("OPS_BROWSER_CHANNEL") or "").strip()
    if override:
        return None if override.lower() == "none" else override
    return "chrome" if chrome_installed() else None


def channel_args(channel: str | None) -> list[str]:
    """Flags a channel needs to run as a non-root container user.

    Chrome's setuid sandbox cannot start without user namespaces, so the
    renderer hangs instead of failing loudly; the bundled Chromium does not
    need the flag.
    """
    return ["--no-sandbox"] if channel == "chrome" else []


def default_headless() -> bool:
    """Headed when a display exists, headless elsewhere.

    The production container runs Xvfb and exports DISPLAY, so a login browser
    there gets a real window; a workstation without DISPLAY (macOS dev, CI)
    stays headless.  OPS_BROWSER_HEADLESS overrides both ways.
    """
    override = (os.getenv("OPS_BROWSER_HEADLESS") or "").strip().lower()
    if override:
        return override in {"1", "true", "yes", "on"}
    return not (os.getenv("DISPLAY") or "").strip()


@functools.lru_cache(maxsize=4)
def installed_chrome_version(fallback: str = "140") -> str:
    """Version reported by the installed Chrome, for the UA/Client Hints profile.

    A hard-coded version drifts away from the browser that is actually driving
    the page, and a UA whose Chrome major is older than the real engine is a
    common fingerprint mismatch.  OPS_BROWSER_CHROMIUM_VERSION still wins.
    """
    override = (os.getenv("OPS_BROWSER_CHROMIUM_VERSION") or "").strip()
    if override:
        return override
    executable = (os.getenv("OPS_BROWSER_EXECUTABLE_PATH") or "").strip()
    paths = [executable] if executable else list(CHROME_PATHS)
    for path in paths:
        if not path or not os.path.exists(path):
            continue
        try:
            output = subprocess.run(
                [path, "--version"], capture_output=True, text=True, timeout=5,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        match = re.search(r"\d+\.\d+\.\d+\.\d+", output)
        if match:
            return match.group(0)
    return fallback
