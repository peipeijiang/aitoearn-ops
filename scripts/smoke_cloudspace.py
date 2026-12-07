"""Smoke the cloud-space API path against a local fixture, real Chromium.

Goes through the same functions the HTTP layer calls: create_space ->
start_space -> screenshot -> create_execution -> run_execution -> stop_space.
No TikTok account, no network.

    .venv/bin/python scripts/smoke_cloudspace.py
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import cloudspace  # noqa: E402


def _fixture_module():
    spec = importlib.util.spec_from_file_location("smoke_warming", ROOT / "scripts" / "smoke_warming_browser.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


async def main() -> int:
    tmp = ROOT / "tmp_cloud_smoke"
    fixtures = tmp / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    warming = _fixture_module()
    feed = fixtures / "feed.html"
    feed.write_text(warming.FEED_FIXTURE, encoding="utf-8")

    db = tmp / "cloud.sqlite3"
    if db.exists():
        db.unlink()
    data_dir = tmp / "data"
    cloudspace.init_cloud_schema(db)

    space = cloudspace.create_space(db, name="smoke", home_url=feed.as_uri())
    print("space", space["id"], space["status"])

    started = await cloudspace.start_space(db, data_dir, space["id"])
    print("start", started)

    shot = await cloudspace.screenshot(db, space["id"])
    (tmp / "screenshot.jpg").write_bytes(shot)
    print("screenshot bytes", len(shot))

    execution = cloudspace.create_execution(
        db, space_id=space["id"], script_id="tiktok-web-warmup",
        params={"maxVideos": 2, "maxDurationSeconds": 25, "nonTargetLikeProbabilityPercent": 0},
    )
    status = await cloudspace.run_execution(db, execution["id"], data_dir=data_dir)
    row = cloudspace.get_execution(db, execution["id"])
    print("execution", status, "items", row["items_done"], "likes", row["likes_done"], "err", row["error"])

    stopped = await cloudspace.stop_space(db, space["id"])
    print("stop", stopped)

    ok = status == "succeeded" and row["items_done"] >= 1 and len(shot) > 1000
    print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
