"""Read-only execution reporting against a temporary SQLite database."""
from base64 import b64encode
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import cloudspace, cloudspace_api
from app.db import connect


@pytest.fixture
def report(tmp_path, monkeypatch):
    path = tmp_path / "report.sqlite3"
    cloudspace.init_cloud_schema(path)
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (path, tmp_path))
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "report-test")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "fixture-only")
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    client = TestClient(app, base_url="https://testserver")
    client.headers["Authorization"] = "Basic " + b64encode(b"report-test:fixture-only").decode()
    space = cloudspace.create_space(path, name="Synthetic reporting workspace")
    execution = cloudspace.create_execution(path, space_id=space["id"], script_id="tiktok-web-warmup", params={})
    with connect(path) as conn:
        conn.execute("UPDATE cloud_executions SET status='running', started_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), execution["id"]))
    yield path, client, space["id"], execution["id"]
    client.close()


def record(path, execution_id, seq, *, liked=False, reason="not_confirmed", dwell=1000):
    cloudspace.record_execution_item(path, execution_id, {
        "seq": seq, "item_key": f"fixture-{seq}", "author": "Fixture author", "text": f"Fixture {seq}",
        "dwell_ms": dwell, "likeable": True, "liked": liked, "skipped_reason": reason,
    })


def responses(client, space_id, execution_id):
    url = f"/api/cloud-spaces/{space_id}/rpa/executions"
    listed = client.get(url)
    detailed = client.get(f"{url}/{execution_id}")
    assert listed.status_code == detailed.status_code == 200
    return listed.json()["items"][0], detailed.json()


def test_active_execution_reports_persisted_counts_in_list_and_detail(report):
    path, client, space_id, execution_id = report
    record(path, execution_id, 1, liked=True, dwell=2000)
    record(path, execution_id, 2, dwell=4000)
    listing, detail = responses(client, space_id, execution_id)
    observed = [(row["items_done"], row["likes_done"]) for row in (listing, detail)]
    assert observed == [(2, 1), (2, 1)]
    assert detail["stats"]["avg_dwell_ms"] == 3000


def test_empty_legacy_and_historical_timestamp(report):
    path, client, space_id, execution_id = report
    listing, detail = responses(client, space_id, execution_id)
    assert listing["stats"] == detail["stats"] == {
        "watched": 0, "liked": 0, "avg_dwell_ms": None, "missed": None,
        "source": "empty", "updated_at": None,
    }
    with connect(path) as conn:
        conn.execute("UPDATE cloud_executions SET items_done=8, likes_done=2 WHERE id=?", (execution_id,))
    listing, detail = responses(client, space_id, execution_id)
    assert listing["stats"] == detail["stats"] == {
        "watched": 8, "liked": 2, "avg_dwell_ms": None, "missed": None,
        "source": "legacy", "updated_at": None,
    }
    record(path, execution_id, 1, dwell=1200)
    with connect(path) as conn:
        conn.execute("UPDATE cloud_execution_items SET recorded_at=NULL WHERE execution_id=?", (execution_id,))
    listing, detail = responses(client, space_id, execution_id)
    assert listing["stats"] == detail["stats"] == {
        "watched": 1, "liked": 0, "avg_dwell_ms": 1200, "missed": 1,
        "source": "items", "updated_at": None,
    }


@pytest.mark.parametrize("terminal", ["succeeded", "stopped", "failed", "restart"])
def test_saved_outcomes_survive_completion_and_recovery(report, terminal):
    path, client, space_id, execution_id = report
    record(path, execution_id, 1, liked=True, dwell=2000)
    record(path, execution_id, 2, reason="not_confirmed", dwell=4000)
    record(path, execution_id, 1, liked=True, dwell=2000)
    if terminal == "restart":
        cloudspace.recover_cloud(path)
    elif terminal == "stopped":
        result = client.post(f"/api/cloud-spaces/{space_id}/rpa/executions/{execution_id}/stop")
        assert result.status_code == 200
    else:
        cloudspace._finish(path, execution_id, terminal)
    listing, detail = responses(client, space_id, execution_id)
    assert listing["status"] == detail["status"] == ("failed" if terminal == "restart" else terminal)
    assert listing["stats"] == detail["stats"]
    assert (detail["items_done"], detail["likes_done"], len(detail["items"])) == (2, 1, 2)
    assert detail["stats"]["avg_dwell_ms"] == 3000
    assert detail["items"][1]["skipped_reason"] == "not_confirmed"
    assert detail["stats"]["updated_at"] is not None


def test_browser_report_updates_while_detail_is_open(report):
    """Serve the actual UI and reporting API without contacting external sites."""
    import os
    import json
    import subprocess
    from pathlib import Path
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright, expect

    path, client, space_id, execution_id = report
    static = Path(__file__).resolve().parents[1] / "app/static"
    evidence = Path(os.environ["OPS_REPORT_EVIDENCE"]) if os.environ.get("OPS_REPORT_EVIDENCE") else None
    if evidence:
        evidence.mkdir(parents=True, exist_ok=True)
    url = f"https://fixture.test/cloud-space/{space_id}"
    root = f"/api/cloud-spaces/{space_id}/rpa/executions"
    record(path, execution_id, 1, liked=True, dwell=2000)
    record(path, execution_id, 2, reason="not_confirmed", dwell=4000)
    failures = []

    def serve(route, baseline=False):
        request = route.request
        target = urlsplit(request.url)
        if target.netloc != "fixture.test":
            failures.append("unexpected external request")
            return route.abort()
        if target.path.startswith("/cloud-space/"):
            body = (static / "cloud.html").read_text().replace("__OPS_BASE__/", "/")
            return route.fulfill(content_type="text/html", body=body)
        if target.path.startswith("/static/"):
            name = target.path.rsplit("/", 1)[-1]
            file = static / name
            if not file.is_file():
                return route.fulfill(status=404)
            if baseline and name in {"cloud.js", "cloud.css"}:
                data = subprocess.check_output(["git", "show", f"95c0a37:app/static/{name}"], cwd=static)
            else:
                data = file.read_bytes()
            return route.fulfill(content_type="text/javascript" if name.endswith(".js") else "text/css", body=data)
        if target.path.startswith("/api/") and request.method == "GET":
            response = client.get(target.path + ("?" + target.query if target.query else ""))
            if baseline and target.path.startswith(root) and response.status_code == 200:
                payload = response.json()
                rows = payload["items"] if target.path == root else [payload]
                for row in rows:
                    row.update(items_done=0, likes_done=0)
                    if target.path == root:
                        row.pop("stats", None)
                return route.fulfill(json=payload)
            return route.fulfill(status=response.status_code, content_type="application/json", body=response.content)
        failures.append("unexpected request to " + target.path)
        return route.fulfill(status=405)

    with sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("Playwright Chromium is not installed")
        browser = playwright.chromium.launch(headless=True)
        if evidence:
            before = browser.new_page(viewport={"width": 1440, "height": 940})
            before.route("**/*", lambda route: serve(route, baseline=True))
            before.goto(url)
            before.get_by_role("tab", name="执行记录").click()
            expect(before.locator("#records")).to_contain_text("浏览 0 条")
            before.get_by_role("button", name="查看详情").click()
            expect(before.locator("#execution-detail")).to_contain_text("平均停留 3.0 s")
            before.screenshot(path=str(evidence / "before.png"))
            before.close()
        context = browser.new_context(viewport={"width": 1440, "height": 940}, **({"record_video_dir": str(evidence), "record_video_size": {"width": 1440, "height": 940}} if evidence else {}))
        page = context.new_page()
        page.route("**/*", lambda route: serve(route))
        page.goto(url)
        page.get_by_role("tab", name="执行记录").click()
        card = page.locator("#records .record")
        expect(card).to_contain_text("已记录浏览 2 条")
        expect(card).to_contain_text("已记录点赞 1 个")
        if evidence:
            page.screenshot(path=str(evidence / "after-card.png"))
        page.get_by_role("button", name="查看详情").click()
        detail = page.locator("#execution-detail")
        expect(detail).to_contain_text("已记录浏览 2 条")
        expect(detail).to_contain_text("已记录点赞 1 个")
        expect(detail).to_contain_text("未确认")
        expect(detail).to_contain_text("3.0 s")
        record(path, execution_id, 3, reason="not_allowlisted", dwell=6000)
        expect(detail).to_contain_text("已记录浏览 3 条", timeout=9000)
        expect(detail).to_contain_text("4.0 s")
        expect(card).to_contain_text("已记录浏览 3 条")
        expect(detail.locator(".execution-items tr").filter(has=page.locator("td"))).to_have_count(3)
        if evidence:
            page.screenshot(path=str(evidence / "after-detail.png"))
            listing, data = responses(client, space_id, execution_id)
            (evidence / "api-report.json").write_text(json.dumps({"list": listing["stats"], "detail": data["stats"], "items": data["items"]}, indent=2, ensure_ascii=False))
        page.get_by_role("button", name="关闭", exact=True).click()
        page.reload()
        page.get_by_role("tab", name="执行记录").click()
        expect(card).to_contain_text("已记录浏览 3 条")
        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_role("button", name="查看详情").click()
        expect(detail).to_contain_text("已记录浏览 3 条")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if evidence:
            page.screenshot(path=str(evidence / "after-narrow.png"))
            page.wait_for_timeout(700)
        context.close()
        if evidence and page.video:
            page.video.save_as(str(evidence / "execution-report.webm"))
        browser.close()
    assert not failures, failures
