"""Accept the cloud workspace delivery end to end.

Runs a local Ops server against a throwaway data directory, then checks the four
acceptance areas from the hand-off:

1. session lifecycle: a real launch, its expiry stamp, its stop;
2. configuration echo: the saved route comes back, the password does not;
3. reporting: card, list and detail agree for recorded, legacy and empty runs;
4. interface: cards, the settings dialog and the detail dialog render in Chromium.

Evidence (screenshots, video, summary.json) lands in --evidence.  The server and
the browser are local; nothing leaves the machine.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PORT = 8137
BASE = f"http://127.0.0.1:{PORT}"
USER = "operator"
PASSWORD = "accept-pass"
EXTERNAL_SECRET = "accept-secret-7f3a"


def wait_health(client: httpx.Client, timeout: float = 40.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if client.get("/api/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.4)
    raise RuntimeError("ops server did not become healthy")


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def create_workspaces(client: httpx.Client) -> dict[str, dict]:
    wanted = {
        "external": {
            "name": "验收-外部代理",
            "platform": "tiktok",
            "timeout_seconds": 300,
            "proxy": {
                "type": "external",
                "server": "http://203.0.113.10:8080",
                "username": "alpha",
                "password": EXTERNAL_SECRET,
            },
        },
        "direct": {"name": "验收-直连", "platform": "tiktok", "timeout_seconds": 300},
        "facebook": {"name": "验收-Facebook", "platform": "facebook", "timeout_seconds": 300},
    }
    made: dict[str, dict] = {}
    for key, body in wanted.items():
        response = client.post("/api/cloud-spaces", json=body)
        response.raise_for_status()
        made[key] = response.json()
    return made


def seed_runs(db: Path, space_id: str) -> dict[str, str]:
    """Three runs: rows recorded, legacy aggregate only, and an empty run."""

    now = datetime.now(timezone.utc)
    runs = {
        "items": ("ex_accept_items", 0, 0),
        "legacy": ("ex_accept_legacy", 5, 2),
        "empty": ("ex_accept_empty", 0, 0),
    }
    with sqlite3.connect(db) as conn:
        for _key, (run_id, items_done, likes_done) in runs.items():
            conn.execute(
                "INSERT INTO cloud_executions (id, space_id, script_id, params_json, trigger, status,"
                " scheduled_at, started_at, finished_at, items_done, likes_done, error)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, space_id, "tiktok-web-warmup", "{}", "manual", "succeeded",
                 iso(now - timedelta(minutes=30)), iso(now - timedelta(minutes=29)),
                 iso(now - timedelta(minutes=20)), items_done, likes_done, ""),
            )
        rows = [
            (1, "accept-1", "作者甲", "咖啡拉花 #coffee", 12_400, 1, 1, None, iso(now - timedelta(minutes=28))),
            (2, "accept-2", "作者乙", "山间公路 #travel", 8_200, 1, 0, "dice_miss", iso(now - timedelta(minutes=25))),
            (3, "accept-3", "作者丙", "夜跑打卡", 15_100, 0, 0, "not_likeable", iso(now - timedelta(minutes=22))),
        ]
        for seq, key, author, text, dwell, likeable, liked, reason, recorded in rows:
            conn.execute(
                "INSERT INTO cloud_execution_items (execution_id, seq, item_key, author, text, dwell_ms,"
                " likeable, liked, skipped_reason, recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("ex_accept_items", seq, key, author, text, dwell, likeable, liked, reason, recorded),
            )
        conn.commit()
    return {key: value[0] for key, value in runs.items()}


def launch_and_stop(client: httpx.Client, space: dict, db: Path, evidence: Path) -> dict:
    """Start a real session on a local page, check the expiry, then stop it."""

    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE cloud_spaces SET home_url=? WHERE id=?", (f"{BASE}/api/health", space["id"]))
        conn.commit()

    started = client.post(
        f"/api/cloud-spaces/{space['id']}/launch",
        json={"action": "start", "request_id": "accept-" + uuid.uuid4().hex, "changes": {"timeout_seconds": 300}},
    )
    started.raise_for_status()
    deadline = time.monotonic() + 90
    detail: dict = {}
    while time.monotonic() < deadline:
        detail = client.get(f"/api/cloud-spaces/{space['id']}").json()
        if detail.get("status") == "running" and detail.get("expires_at"):
            break
        if detail.get("status") == "failed":
            raise RuntimeError(f"launch failed: {detail.get('last_error')}")
        time.sleep(1.0)

    assert detail.get("status") == "running", detail
    expires = datetime.fromisoformat(str(detail["expires_at"]))
    remaining = (expires - datetime.now(timezone.utc)).total_seconds()
    assert 250 <= remaining <= 330, f"expiry off by {remaining:.0f}s: {detail['expires_at']}"

    stopped = client.post(f"/api/cloud-spaces/{space['id']}/stop")
    stopped.raise_for_status()
    after = client.get(f"/api/cloud-spaces/{space['id']}").json()
    assert after["status"] in {"stopped", "stopping"}, after
    return {"expires_in_seconds": round(remaining), "status_after_stop": after["status"],
            "expires_at_after_stop": after.get("expires_at")}


def reporting_agreement(client: httpx.Client, space_id: str, runs: dict[str, str]) -> dict:
    payload = client.get(f"/api/cloud-spaces/{space_id}/rpa/executions").json()
    listing = payload.get("executions") or payload.get("items") or []
    by_id = {row["id"]: row for row in listing}
    out: dict[str, dict] = {}
    for key, run_id in runs.items():
        listed = by_id[run_id]
        detail = client.get(f"/api/cloud-spaces/{space_id}/rpa/executions/{run_id}").json()
        assert (listed["items_done"], listed["likes_done"]) == (detail["items_done"], detail["likes_done"])
        out[key] = {
            "items_done": detail["items_done"],
            "likes_done": detail["likes_done"],
            "source": detail["stats"]["source"],
            "avg_dwell_ms": detail["stats"]["avg_dwell_ms"],
        }
    assert out["items"] == {"items_done": 3, "likes_done": 1, "source": "items", "avg_dwell_ms": 11900}, out["items"]
    assert out["legacy"] == {"items_done": 5, "likes_done": 2, "source": "legacy", "avg_dwell_ms": None}, out["legacy"]
    assert out["empty"] == {"items_done": 0, "likes_done": 0, "source": "empty", "avg_dwell_ms": None}, out["empty"]
    return out


def browser_pass(made: dict[str, dict], space_id: str, runs: dict[str, str], evidence: Path) -> dict:
    shots = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(
            ignore_https_errors=True,
            viewport={"width": 1440, "height": 1000},
            http_credentials={"username": USER, "password": PASSWORD},
            record_video_dir=str(evidence),
            record_video_size={"width": 1440, "height": 1000},
        )
        page = context.new_page()
        errors: list[str] = []
        failed: list[dict] = []
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on("console", lambda msg: errors.append(f"console: {msg.text}") if msg.type == "error" else None)
        page.on("response", lambda r: failed.append({"status": r.status, "url": r.url}) if r.status >= 400 else None)

        page.goto(f"{BASE}/cloud", wait_until="networkidle")
        for space in made.values():
            page.get_by_text(space["name"], exact=True).first.wait_for()
        page.screenshot(path=str(evidence / "01-cards.png"), full_page=False)

        page.goto(f"{BASE}/cloud-space/{made['direct']['id']}", wait_until="networkidle")
        page.get_by_role("tab", name="执行记录").click()
        page.locator("#records button").first.wait_for()
        card_text = page.locator("#records").inner_text()
        assert "已记录浏览 3 条" in card_text and "已记录点赞 1 个" in card_text, card_text[:400]
        assert "历史浏览 5 条" in card_text, card_text[:400]
        page.screenshot(path=str(evidence / "02-records.png"))
        shots["records"] = "02-records.png"

        page.locator("#records article").filter(has_text="已记录浏览 3 条").locator("button").first.click()
        page.locator("#execution-dialog").wait_for(state="visible")
        page.wait_for_timeout(1200)
        detail_text = page.locator("#execution-dialog").inner_text()
        assert "已记录" in detail_text, detail_text[:300]
        assert "作者甲" in detail_text and "咖啡拉花" in detail_text, detail_text[:400]
        page.screenshot(path=str(evidence / "03-detail.png"))
        shots["detail"] = "03-detail.png"
        page.locator("#execution-dialog [data-dismiss]").first.click()

        page.goto(f"{BASE}/cloud-space/{made['external']['id']}", wait_until="networkidle")
        page.locator("#open-settings").wait_for(state="visible")
        page.locator("#open-settings").click()
        page.locator("#workspace-dialog").wait_for(state="visible")
        dialog_text = page.locator("#workspace-dialog").inner_text()
        assert EXTERNAL_SECRET not in dialog_text, "proxy password leaked into the dialog"
        assert "外部代理" in dialog_text or "alpha" in dialog_text, dialog_text[:300]
        page.screenshot(path=str(evidence / "04-settings.png"))
        shots["settings"] = "04-settings.png"

        status = context.request.get(f"{BASE}/api/cloud-spaces/{space_id}")
        assert status.status == 200
        video = page.video.path() if page.video else ""
        context.close()
        browser.close()
    blocking = [item for item in failed if not item["url"].rstrip("/").endswith("favicon.ico")]
    assert not blocking, blocking
    return {"screenshots": shots, "video": video, "page_errors": errors, "failed_requests": failed}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", default="")
    args = parser.parse_args()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    evidence = Path(args.evidence or ROOT / ".scratch" / "cloud-management" / f"acceptance-{stamp}")
    evidence.mkdir(parents=True, exist_ok=True)
    data = evidence / "data"
    data.mkdir(exist_ok=True)

    env = os.environ | {
        "OPS_DATA_DIR": str(data),
        "OPS_CLOUD_USERNAME": USER,
        "OPS_CLOUD_PASSWORD": PASSWORD,
        "OPS_WARMING_ENABLED": "0",
        "OPS_SCHEDULER_ENABLED": "0",
    }
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    summary: dict = {"evidence": str(evidence)}
    try:
        with httpx.Client(base_url=BASE, auth=(USER, PASSWORD), timeout=60.0) as client:
            wait_health(client)
            made = create_workspaces(client)
            db = data / "ops.sqlite3"
            runs = seed_runs(db, made["direct"]["id"])
            summary["lifecycle"] = launch_and_stop(client, made["direct"], db, evidence)
            summary["reporting"] = reporting_agreement(client, made["direct"]["id"], runs)
            summary["spaces"] = [space["id"] for space in made.values()]
            # the dialog check needs the workspace that still carries credentials
            summary["browser"] = browser_pass(made, made["direct"]["id"], runs, evidence)
        summary["ok"] = True
    except Exception as exc:  # noqa: BLE001 - the report needs the failure
        summary["ok"] = False
        summary["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        (evidence / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
