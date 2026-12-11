"""Which browser build the cloud workspaces should drive.

Playwright's bundled Chromium ships without proprietary codecs, so any H.264
video (TikTok, Facebook) stays at ``readyState === 0`` and the DOM driver never
sees a playable item.  A real Google Chrome install decodes those codecs, so we
use it whenever it is present and keep Chromium as the fallback.
"""
from __future__ import annotations

import os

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
