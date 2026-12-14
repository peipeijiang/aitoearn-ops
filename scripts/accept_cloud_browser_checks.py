"""Drive the Cloud browser verification UI against an isolated Ops instance."""
from __future__ import annotations

import argparse
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

import uvicorn
from playwright.sync_api import expect, sync_playwright

AUTH = {"username": "operator", "password": "fixture-only"}
API = "/api/cloud-spaces"
BATCH = f"{API}/browser-check-batches"


def exercise(browser, base, out, failed_space):
    context = browser.new_context(http_credentials=AUTH, viewport={"width": 1142, "height": 900})
    client = context.request
    spaces = client.post(base + API + "/batch-create", data={
        "request_id": uuid4().hex, "names": [f"验证工作区 {i:02d}" for i in range(1, 11)],
    }).json()["workspaces"]
    failed_space.append(spaces[0]["id"])
    context.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/cloud-space?view=automation")
    launch = page.get_by_role("button", name="新建浏览器验证")
    dialog = page.get_by_role("dialog", name="新建浏览器验证")
    records = page.locator("#browser-check-batch-list article")

    def cancel_test():
        launch.click()
        for i in range(1, 6):
            dialog.get_by_role("checkbox", name=f"验证工作区 {i:02d}").check()
        dialog.get_by_label("观察时长（秒）").fill("30")
        dialog.get_by_role("button", name="开始浏览器验证").click()
        expect(records).to_have_count(2)
        latest = records.first
        expect(latest.locator('[data-status="running"]').first).to_be_visible(timeout=15_000)
        page.reload()
        expect(latest.get_by_role("button", name="取消批次")).to_be_visible()
        latest.get_by_role("button", name="取消批次").click()
        expect(latest.locator('[data-status="canceled"]')).to_have_count(5, timeout=30_000)
        assert all(client.get(base + API + '/' + row['id']).json()['status'] == 'stopped' for row in spaces[:5])
        page.screenshot(path=out / "browser-check-canceled.png")

    launch.click()
    dialog.get_by_role("checkbox", name="全选当前结果").check()
    dialog.get_by_label("观察时长（秒）").fill("3")
    page.screenshot(path=out / "browser-check-config.png")
    submitted = []

    def drop_receipt(route):
        submitted.append(route.request.post_data_json)
        response = route.fetch()
        assert response.status == 202
        route.abort("timedout")

    page.route("**" + BATCH, drop_receipt, times=1)
    dialog.get_by_role("button", name="开始浏览器验证").click()
    expect(dialog.get_by_role("button", name="核实请求结果")).to_be_visible()
    page.reload()
    page.get_by_role("button", name="核实请求结果").click()
    expect(records).to_have_count(1)
    entry = records.first
    expect(entry.locator('[data-status="succeeded"]')).to_have_count(9, timeout=100_000)
    expect(entry.locator('[data-status="failed"]')).to_have_count(1)
    batch_id = entry.get_attribute("data-batch-id")
    recorded = client.get(base + BATCH).json()["batches"]
    assert [row["id"] for row in recorded] == [batch_id]
    assert client.post(base + BATCH, data=submitted[0]).json()["batch"]["id"] == batch_id
    page.screenshot(path=out / "browser-check-partial.png")
    entry.get_by_role("button", name="重试批次").click()
    expect(entry.locator('[data-status="succeeded"]')).to_have_count(10, timeout=45_000)
    expect(entry.locator('[data-attempt="2"]')).to_have_count(1)
    cancel_test()
    assert not errors, errors
    context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as data, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        os.environ.update(OPS_DATA_DIR=data, OPS_CLOUD_USERNAME=AUTH["username"], OPS_CLOUD_PASSWORD=AUTH["password"],
                          OPS_PUBLIC_BASE_URL=base, OPS_CLOUD_BROWSER_CHECKS="1", OPS_CLOUD_CONTAINERS="0",
                          OPS_AUTH_PROXY_DIR=data, OPS_BROWSER_CHANNEL="chrome", OPS_WARMING_ENABLED="0",
                          AITOEARN_API_BASE=base, AITOEARN_AI_BASE=base, AITOEARN_TOKEN_FILE=data + "/no-token")
        from app import cloud_browser_checks as checks, main as ops

        failed_space: list[str] = []
        actual_check = checks._check_fixture

        async def check_with_one_failure(page, space_id, seconds):
            await actual_check(page, space_id, seconds)
            if failed_space and space_id == failed_space[0]:
                failed_space.pop()
                raise RuntimeError("synthetic one-time failure")

        checks._check_fixture = check_with_one_failure
        server = uvicorn.Server(uvicorn.Config(ops.app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chrome")
                exercise(browser, base, args.out, failed_space)
                browser.close()
        finally:
            server.should_exit = True
            thread.join(15)
    print("10 browser checks passed with one retried synthetic failure; 5 persisted cancellations passed.")


if __name__ == "__main__":
    main()
