"""Run the served Cloud login sheet against a local queue and synthetic inputs."""
from __future__ import annotations

import argparse
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI
from playwright.sync_api import expect, sync_playwright

AUTH = {"username": "operator", "password": "fixture-only"}
ENDPOINT = "**/api/cloud-spaces/batch-login"


def exercise(browser, origin, evidence, main, set_authorization_status, update_authorization_attention):
    for width, prefix in ((1504, ""), (1142, "/ops")):
        context = browser.new_context(http_credentials=AUTH, viewport={"width": width, "height": 900})
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(origin + prefix + "/cloud-space")
        page.get_by_role("button", name="批量登录", exact=True).click()
        screen = page.locator("#batch-screen")
        rows = screen.locator("tbody tr")
        submit = screen.locator("#batch-submit")
        expect(rows).to_have_count(1)
        rows.first.get_by_role("button", name="删除第 1 行").click()
        expect(rows).to_have_count(1)
        expect(rows.first.get_by_role("textbox", name="第 1 行账号")).to_have_value("")
        expect(submit).to_be_disabled()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        batch_size = 20 if not prefix else 3
        run = "wide" if not prefix else "narrow"
        example_exit = "192.0.2.100:443:fixture-user:fixture-exit-password"
        names = [f"demo-{run}-{i:02d}" for i in range(1, batch_size + 1)]
        table = "\n".join("\t".join((name, "fixture-password", "JBSWY3DPEHPK3PXP", "",
                                    example_exit if i in (0, 1) else f"192.0.2.{i}:443:fixture-user:fixture-exit-password", "socks5"))
                          for i, name in enumerate(names))
        screen.evaluate("""(target, value) => {
            const clipboardData = new DataTransfer();
            clipboardData.setData("text/plain", value);
            target.dispatchEvent(new ClipboardEvent("paste", { clipboardData, bubbles: true, cancelable: true }));
        }""", table)
        expect(rows).to_have_count(batch_size)
        expect(rows.first).to_contain_text("使用同一出口（允许）")
        rows.nth(1).get_by_role("button", name="删除第 2 行").click()
        expect(screen.get_by_text("使用同一出口（允许）", exact=False)).to_have_count(0)
        if not prefix:
            rows.nth(9).get_by_role("button", name="删除第 10 行").click()
            del names[10]
        del names[1]
        expect(rows).to_have_count(len(names))
        expect(rows.nth(1).locator(".batch-index")).to_have_text("2")
        expect(rows.nth(1).get_by_role("textbox", name="第 2 行账号")).to_have_value(names[1])
        exit_input = rows.nth(1).get_by_label("第 2 行出口代理", exact=True)
        saved_exit = exit_input.input_value()
        exit_input.fill("invalid-format")
        posts = []
        page.on("request", lambda req: posts.append(req.post_data_json) if req.method == "POST" and req.url.endswith("/batch-login") else None)
        submit.click()
        expect(screen.get_by_role("alert")).to_contain_text("第 2 行有误")
        expect(exit_input).to_be_focused()
        assert not posts
        page.screenshot(path=evidence / f"{run}-validation.png")
        exit_input.fill(saved_exit)
        expect(submit).to_have_text(f"提交 {len(names)} 行")
        expect(screen.locator("#batch-legend")).to_contain_text(f"就绪 {len(names)} · 错误 0")
        before = len(main.auto_queue)
        missing_row = names[1]

        def incomplete_reordered_response(route):
            payload = route.request.post_data_json
            row = next(row for row in payload["rows"] if row["account"] == missing_row)
            row["workspace_id"] = "ws_fixture_missing"
            response = route.fetch(post_data=payload)
            assert response.ok
            receipt = response.json()
            omitted_id = payload["rows"][-1]["row_id"]
            receipt["items"] = [item for item in reversed(receipt["items"]) if item["row_id"] != omitted_id]
            route.fulfill(response=response, json=receipt)

        def response_dropped(route):
            response = route.fetch()
            assert response.ok
            route.abort("timedout")

        page.route(ENDPOINT, incomplete_reordered_response if not prefix else response_dropped, times=1)
        submit.evaluate("button => { button.click(); button.click(); }")
        if not prefix:
            expect(rows.nth(1)).to_contain_text("工作区不存在")
            expect(rows.nth(1).get_by_label("第 2 行密码", exact=True)).to_have_value("fixture-password")
            expect(rows.nth(0).get_by_text("已入队", exact=True)).to_be_visible()
            expect(rows.nth(0).get_by_label("第 1 行密码", exact=True)).to_have_value("")
            expect(rows.nth(0).get_by_label("第 1 行2FA", exact=True)).to_have_value("")
            expect(rows.nth(0).get_by_label("第 1 行出口代理", exact=True)).to_have_value("")
            assert [row["account"] for row in posts[0]["rows"]] == names
            assert len(posts) == 1 and len(main.auto_queue) == before + len(names) - 1
            expect(rows.get_by_text("登录成功", exact=True)).to_have_count(0)
            expect(rows.last.get_by_text("待确认", exact=True)).to_be_visible()
            expect(screen.get_by_role("button", name="仅重试失败行")).to_be_disabled()
            page.screenshot(path=evidence / "wide-partial.png")
            screen.get_by_role("button", name="核实提交结果").click()
            expect(rows.last.get_by_text("已入队", exact=True)).to_be_visible()
            expect(rows.first.get_by_text("已入队", exact=True)).to_be_visible()
            assert len(posts) == 1
            screen.get_by_role("button", name="仅重试失败行").click()
            expect(rows.nth(1).get_by_text("已入队", exact=True)).to_be_visible()
            assert [row["account"] for row in posts[1]["rows"]] == [missing_row]
        else:
            expect(rows.get_by_text("待确认", exact=True)).to_have_count(len(names))
            assert len(main.auto_queue) == before + len(names)
            page.screenshot(path=evidence / "narrow-pending.png")
            screen.get_by_role("button", name="核实提交结果").click()
            expect(rows.get_by_text("已入队", exact=True)).to_have_count(len(names))
            assert len(posts) == 1
        assert len(main.auto_queue) == before + len(names)
        link = rows.first.get_by_role("link", name="查看任务")
        task = link.get_attribute("href").split("authorization_task=")[1]
        for row, name in zip(rows.all(), names):
            row_task = row.get_by_role("link", name="查看任务").get_attribute("href").split("authorization_task=")[1]
            assert main.pending_auto_credentials[row_task]["login"] == name
        set_authorization_status(main.settings.db_path, task, "completed")
        expect(rows.first.get_by_text("登录成功", exact=True)).to_be_visible(timeout=5000)
        if prefix:
            other_link = rows.nth(1).get_by_role("link", name="查看任务")
            other_task = other_link.get_attribute("href").split("authorization_task=")[1]
            update_authorization_attention(main.settings.db_path, other_task,
                                           attention_reason="net::ERR_TUNNEL_CONNECTION_FAILED")
            set_authorization_status(main.settings.db_path, other_task, "failed")
            expect(rows.nth(1)).to_contain_text("代理隧道未建立，浏览器尚未打开授权页。", timeout=5000)
            with page.expect_popup() as popup:
                link.click()
            target = popup.value
            expect(target.get_by_role("tab", name="账号授权")).to_have_attribute("aria-selected", "true")
            expect(target.locator(f"#authorization-task-{task}")).to_be_focused()
        else:
            row = rows.first
            row.get_by_role("button", name="删除第 1 行").click()
            expect(rows).to_have_count(len(names) - 1)
            assert len(main.auto_queue) == before + len(names)
        assert not errors, errors
        context.close()


def exercise_batch_create(browser, origin, evidence):
    for width, prefix, suffix in ((1504, "", "wide"), (1142, "/ops", "narrow")):
        page = browser.new_page(http_credentials=AUTH, viewport={"width": width, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
        list_path = prefix + "/cloud-space"
        page.goto(origin + list_path)
        cards = page.locator("#space-list [data-workspace]")
        expect(page.locator("#space-list")).not_to_contain_text("正在加载工作区")
        before = cards.count()
        page.get_by_role("button", name="批量创建工作区", exact=True).click()
        dialog = page.get_by_role("dialog", name="批量创建工作区")
        names = [f"演示工作区-{suffix}-{i:02d}" for i in range(1, 11)]
        inputs = dialog.get_by_role("textbox", name="工作区名称")
        inputs.fill("\n".join(names))
        expect(dialog).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        requests = []
        page.on("request", lambda req: requests.append(req.post_data_json)
                if req.method == "POST" and req.url.endswith("/batch-create") else None)

        def drop_response(route):
            response = route.fetch()
            assert response.status == 201
            assert len({space["id"] for space in response.json()["workspaces"]}) == 10
            route.abort("timedout")

        if prefix:
            page.route("**/api/cloud-spaces/batch-create", drop_response, times=1)
        button = dialog.get_by_role("button", name="确认创建")
        button.evaluate("button => { button.click(); button.click(); }")
        if prefix:
            expect(dialog.get_by_role("alert")).to_contain_text("创建结果待确认")
            assert inputs.get_attribute("readonly") is not None
            dialog.get_by_role("button", name="核实创建结果").click()
        expect(dialog).not_to_be_visible()
        expect(page.locator("#batch-create-result")).to_have_text("已创建 10 个工作区。")
        expect(cards).to_have_count(before + 10)
        assert len(requests) == (2 if prefix else 1) and requests[0] == requests[-1]
        assert requests[0]["names"] == names
        assert urlsplit(page.url).path == list_path
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        new_cards = cards.filter(has_text=f"演示工作区-{suffix}-")
        expect(new_cards).to_have_count(10)
        for card, name in zip(new_cards.all(), names):
            expect(card.locator(".name")).to_have_text(name)
            expect(card).to_contain_text("已停止")
        page.screenshot(path=evidence / f"workspace-{suffix}.png")
        for offset in (0, 9):
            card = new_cards.nth(offset)
            workspace_id = card.get_attribute("data-workspace")
            card.get_by_role("link", name="打开工作区").click()
            expect(page.locator("#space-title")).to_have_text(names[offset])
            assert urlsplit(page.url).path == f"{list_path}/{workspace_id}"
            page.get_by_role("link", name="返回工作区").click()
            expect(new_cards).to_have_count(10)
            assert urlsplit(page.url).path == list_path
        assert not errors, errors
        page.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--channel", default="chrome")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as data, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        os.environ.update(OPS_DATA_DIR=data, OPS_CLOUD_USERNAME=AUTH["username"], OPS_CLOUD_PASSWORD=AUTH["password"],
                          OPS_PUBLIC_BASE_URL=origin, AITOEARN_API_BASE=origin)
        from app import main as ops
        from app.cloudspace import init_cloud_schema
        from app.db import init_db, set_authorization_status, update_authorization_attention

        init_db(ops.settings.db_path)
        init_cloud_schema(ops.settings.db_path)
        ops.schedule_auto_logins = lambda: 0
        root = FastAPI()
        root.mount("/ops", ops.app)
        root.mount("/", ops.app)
        server = uvicorn.Server(uvicorn.Config(root, log_level="error", lifespan="off"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Local Ops did not start")
                time.sleep(0.02)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=args.channel)
                exercise(browser, origin, args.out, ops, set_authorization_status, update_authorization_attention)
                exercise_batch_create(browser, origin, args.out)
                browser.close()
        finally:
            server.should_exit = True
            worker.join(5)
    print("Cloud workspace creation and login sheet passed at /cloud-space and /ops/cloud-space (1504 px and 1142 px).")


if __name__ == "__main__":
    main()
