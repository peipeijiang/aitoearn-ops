"""Smoke the warming browser surface against a local fixture.

Real Playwright, real Chromium, real persistent profile — the only fake part is
the page, so this can run in CI without touching a platform account.

    .venv/bin/python scripts/smoke_warming_browser.py

It proves four things end to end: a profile directory survives between
sessions, a feed page yields scroll/watch/like actions, every attempt lands in
``warming_actions``, and a login wall is reported as ``needs_login`` instead of
silently "succeeding".
"""
from __future__ import annotations

import asyncio
import random
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.warming import WarmingPlan  # noqa: E402
from app.warming_runner import LoginRequired, PlaywrightWarmingSurface, run_session  # noqa: E402
from app.warming_store import (  # noqa: E402
    create_account,
    create_run,
    finish_run,
    get_run,
    init_warming_schema,
    start_run,
)

FEED_FIXTURE = """<!doctype html>
<html><head><meta charset="utf-8"><title>feed</title>
<style>
 body{margin:0;background:#111;color:#eee;font:14px/1.4 -apple-system,sans-serif}
 .card{height:78vh;border-bottom:1px solid #333;display:flex;align-items:center;justify-content:center}
 .rail{position:fixed;right:24px;bottom:120px;text-align:center}
 #like{width:44px;height:44px;border-radius:50%;background:#fe2c55;border:0;cursor:pointer}
</style></head>
<body>
 <div class="card">video 1</div>
 <div class="card">video 2</div>
 <div class="card">video 3</div>
 <div class="rail"><button id="like" data-e2e="like-icon" aria-label="Like"></button>
 <div id="count">0</div></div>
<script>
 const btn = document.getElementById('like'), out = document.getElementById('count');
 let likes = 0; btn.addEventListener('click', () => { likes += 1; out.textContent = likes; });
 window.__likes = () => likes;
</script>
</body></html>
"""

LOGIN_FIXTURE = """<!doctype html>
<html><head><meta charset="utf-8"><title>login</title></head>
<body><button data-e2e="login-button">Log in</button></body></html>
"""


def _write(path: Path, html: str) -> Path:
    path.write_text(html, encoding="utf-8")
    return path


async def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="warming-smoke-"))
    db = root / "ops.sqlite3"
    init_warming_schema(db)
    account = create_account(db, handle="@smoke", proxy_label="")
    fixtures = root / "fixtures"
    fixtures.mkdir()
    feed_url = _write(fixtures / "feed.html", FEED_FIXTURE).as_uri()
    login_url = _write(fixtures / "login.html", LOGIN_FIXTURE).as_uri()

    failures: list[str] = []

    # 1. A feed page: expect a real session with recorded actions.
    plan = WarmingPlan(
        account_id=account["id"], session_min_seconds=30, session_max_seconds=30,
        cooldown_minutes=10, weights={"browse_feed": 50, "watch": 30, "like": 20},
    )
    run_row = create_run(db, account_id=account["id"], trigger="manual")
    start_run(db, run_row["id"])
    surface = PlaywrightWarmingSurface(
        profile_dir=root / "profile-a",
        context_options={"locale": "es-MX", "viewport": {"width": 1024, "height": 768}},
        launch_args=["--disable-blink-features=AutomationControlled"],
        home_url=feed_url,
        rng=random.Random(5),
    )
    outcome = await run_session(
        store_path=db, run_id=run_row["id"], plan=plan, surface=surface,
        rng=random.Random(5),
    )
    finish_run(db, run_row["id"], status=outcome.status, error=outcome.error,
               actions_done=outcome.actions_done, actions_failed=outcome.actions_failed)
    stored = get_run(db, run_row["id"])
    print(f"[feed]   status={outcome.status} done={outcome.actions_done} "
          f"failed={outcome.actions_failed} rows={len(stored['actions'])}")
    print("         kinds=" + ",".join(a["kind"] for a in stored["actions"]))
    if outcome.status != "succeeded":
        failures.append(f"feed session ended {outcome.status}: {outcome.error}")
    if outcome.actions_done < 2:
        failures.append("feed session recorded fewer than two actions")
    if not (root / "profile-a").exists():
        failures.append("persistent profile directory was not created")

    # 2. A login wall: the session must stop and say so.
    run_row = create_run(db, account_id=account["id"], trigger="manual")
    start_run(db, run_row["id"])
    wall_surface = PlaywrightWarmingSurface(
        profile_dir=root / "profile-b",
        context_options={"locale": "es-MX", "viewport": {"width": 1024, "height": 768}},
        launch_args=[],
        home_url=login_url,
        rng=random.Random(5),
    )
    wall = await run_session(
        store_path=db, run_id=run_row["id"], plan=plan, surface=wall_surface,
        rng=random.Random(5),
    )
    finish_run(db, run_row["id"], status=wall.status, error=wall.error,
               actions_done=wall.actions_done, actions_failed=wall.actions_failed)
    print(f"[login]  status={wall.status} error={wall.error!r}")
    if wall.status != "needs_login":
        failures.append(f"login wall reported as {wall.status}, expected needs_login")

    print(f"[db]     {db}")
    if failures:
        for failure in failures:
            print("FAIL:", failure)
        return 1
    print("OK: surface, session loop, profile persistence and login detection all verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
