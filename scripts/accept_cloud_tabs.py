"""Exercise the served Cloud workspace using isolated data and localhost only."""
from __future__ import annotations

import argparse
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
AUTH = {"username": "operator", "password": "local-testing"}
SECRET = "fixture-secret-for-redaction-check"


def seed(client, data):
    (data / "config.yaml").write_text(f"""
proxies:
  - name: Test exit
    type: socks5
    server: exit.example
    port: 1080
    username: fixture-exit-user
    password: {SECRET}
    dialer-proxy: Test relay
  - name: Test relay
    type: http
    server: relay.example
    port: 8080
    username: fixture-relay-user
    password: {SECRET}
listeners:
  - name: legacy-fixture
    type: http
    port: 7901
    proxy: Test exit
""")
    spaces = {}
    for name in ("样例 A · 历史代理", "样例 B · 无中转", "样例 C · 直连", "样例 D · 直连", "样例 E · 直连", "样例 F · 历史绑定缺失"):
        response = client.post("/api/cloud-spaces", json={"name": name})
        response.raise_for_status()
        spaces[name[3]] = response.json()["id"]
    with sqlite3.connect(data / "ops.sqlite3") as conn:
        conn.execute("UPDATE cloud_spaces SET proxy_json=?, pin_json=? WHERE id=?", (
            '{"type":"pinned","server":"http://aitoearn-auth-proxy:7901","relay":{"name":"历史批量导入"}}', '{"type":"pinned","relay":{"name":"历史批量导入"}}', spaces["A"],
        ))
        conn.execute("UPDATE cloud_spaces SET proxy_json=?, pin_json=? WHERE id=?", (
            '{"type":"pinned","server":"http://aitoearn-auth-proxy:7902","relay":{"name":"旧线路"}}',
            '{"type":"pinned","relay":{"name":"旧线路"}}', spaces["F"],
        ))
    client.patch(f"/api/cloud-spaces/{spaces['B']}", json={"proxy": {
        "type": "external", "server": "http://192.0.2.4:8200", "password": SECRET, "username": "fixture-user",
    }}).raise_for_status()
    return spaces


def exercise(browser, base, spaces, evidence):
    for width in (1504, 1142):
        viewport = {"width": width, "height": 900}
        context = browser.new_context(viewport=viewport, http_credentials=AUTH,
                                      record_video_dir=evidence if width == 1142 else None, record_video_size=viewport)
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/cloud-space")
        browsers = page.get_by_role("tab", name="浏览器管理")
        tasks = page.get_by_role("tab", name="任务管理")
        expect(browsers).to_have_attribute("aria-selected", "true", timeout=4000)
        expect(page.locator("#space-list .card")).to_have_count(6)
        expect(tasks).to_be_in_viewport()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.screenshot(path=evidence / f"cloud-cards-{width}.png")
        page.get_by_role("button", name="紧凑列表").click()
        expect(page.get_by_role("button", name="紧凑列表")).to_have_attribute("aria-pressed", "true")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.screenshot(path=evidence / f"cloud-list-{width}.png")
        if width == 1504:
            context.close()
            continue

        card = page.locator("#space-list .card").filter(has_text="样例 A")
        expect(card).to_contain_text("socks5://exit.example:1080 · 已配置认证")
        expect(card).to_contain_text("http://relay.example:8080 · 已配置认证")
        expect(card).to_contain_text("历史批量导入")
        card.get_by_role("button", name="设置").click()
        settings = page.locator("#workspace-dialog")
        current = settings.locator("#external-proxy-current")
        expect(current).to_contain_text("socks5://exit.example:1080 · 已配置认证")
        expect(current).to_contain_text("http://relay.example:8080 · 已配置认证")
        expect(settings.get_by_role("radio", name="外部代理", exact=False)).to_be_checked()
        assert SECRET not in settings.inner_text()
        page.screenshot(path=evidence / "cloud-proxy.png")
        settings.get_by_label("会话时长（分钟）").fill("30")
        target = f"/api/cloud-spaces/{spaces['A']}"
        with page.expect_request(lambda req: req.method == "PATCH" and req.url.endswith(target)) as request:
            settings.get_by_role("button", name="保存工作区").click()
        assert request.value.post_data_json == {"timeout_seconds": 1800}
        expect(settings).to_be_hidden()
        page.reload()
        expect(card).to_contain_text("30 分钟")
        expect(card).to_contain_text("http://relay.example:8080 · 已配置认证")
        response = context.request.get(base + target)
        assert response.ok and SECRET not in response.text()
        expect(page.locator("#space-list .card").filter(has_text="样例 B")).to_contain_text("未配置中转")

        unresolved = page.locator("#space-list .card").filter(has_text="样例 F")
        expect(unresolved).to_contain_text("历史代理绑定无法解析")
        expect(unresolved).to_contain_text("已保存的代理监听器 http://aitoearn-auth-proxy:7902")
        unresolved.get_by_role("button", name="设置").click()
        expect(current).to_contain_text("历史代理绑定无法解析")
        expect(current).to_contain_text("待恢复代理绑定")
        expect(settings.locator("#external-proxy-note")).to_contain_text("当前代理配置无法解析已保存的监听器")
        expect(settings.get_by_role("radio", name="外部代理", exact=False)).to_be_checked()
        page.screenshot(path=evidence / "cloud-proxy-unresolved.png")
        settings.get_by_role("button", name="取消", exact=True).click()

        tasks.click()
        expect(page.get_by_role("heading", name="批量任务模拟")).to_be_visible()
        page.get_by_role("button", name="批量登录", exact=True).click()
        expect(browsers).to_have_attribute("aria-selected", "true")
        expect(page.locator("#batch-screen")).to_be_visible()
        expect(page.locator("#batch-screen input").first).to_be_focused()
        page.locator("#batch-close").click()
        tasks.click()
        page.get_by_role("button", name="新建批量模拟").click()
        dialog = page.get_by_role("dialog", name="新建批量模拟")
        expect(dialog.get_by_role("button", name="运行本地模拟")).to_be_disabled()
        dialog.get_by_label("会话状态").select_option("running")
        expect(dialog.get_by_text("没有匹配的工作区。")).to_be_visible()
        dialog.get_by_label("会话状态").select_option("stopped")
        dialog.get_by_label("搜索").fill("样例 A")
        dialog.get_by_role("checkbox", name="全选当前结果").check()
        dialog.get_by_label("搜索").fill("")
        dialog.get_by_role("checkbox", name="样例 B", exact=False).check()
        dialog.get_by_role("checkbox", name="样例 C", exact=False).check()
        dialog.get_by_label("计划运行时长").fill("45")
        dialog.get_by_label("测试模板").select_option("partial")
        dialog.get_by_label("模拟耗时").fill("4")
        expect(dialog.get_by_text("3 个工作区 · 模拟部分失败 · 会话 45 分钟 · 模拟 4 秒")).to_be_visible()
        page.screenshot(path=evidence / "cloud-batch-config-1142.png")
        dialog.get_by_role("button", name="运行本地模拟").click()
        first = page.locator(".cloud-batch-record").filter(has_text="模拟批次 1")
        expect(first).to_contain_text("待执行 3")
        expect(first).to_contain_text("运行中 3")
        expect(first).to_contain_text("已完成 2 · 失败 1")
        first.locator("summary").first.click()
        expect(first.get_by_text("失败 · 模拟状态检查失败")).to_be_visible()
        page.screenshot(path=evidence / "cloud-batch-results-1142.png")
        page.get_by_role("button", name="新建批量模拟").click()
        dialog.get_by_role("checkbox", name="全选当前结果").check()
        dialog.get_by_role("button", name="运行本地模拟").click()
        second = page.locator(".cloud-batch-record").filter(has_text="模拟批次 2")
        second.get_by_role("button", name="取消批次").click()
        expect(second).to_contain_text("已取消 6")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        assert not errors, errors
        video = page.video
        context.close()
        video.save_as(evidence / "cloud-interactions.webm")
        video.delete()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ops-cloud-tabs-") as temp:
        data = Path(temp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ | {"OPS_DATA_DIR": temp, "OPS_AUTH_PROXY_DIR": temp, "OPS_CLOUD_USERNAME": AUTH["username"],
                            "OPS_CLOUD_PASSWORD": AUTH["password"], "OPS_WARMING_ENABLED": "0", "OPS_SCHEDULER_ENABLED": "0"}
        base = f"http://127.0.0.1:{port}"
        env.update(AITOEARN_TOKEN_FILE=str(data / "no-upstream-token"), AITOEARN_API_BASE=base,
                   AITOEARN_AI_BASE=base, OPS_AUTH_PROXY_CONTROLLER=base)
        from accept_cloud_management import wait_health
        with subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "error"],
                              cwd=args.repo_root, env=env) as server:
            try:
                with httpx.Client(base_url=base, auth=tuple(AUTH.values())) as client:
                    wait_health(client)
                    spaces = seed(client, data)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel="chrome")
                    exercise(browser, base, spaces, args.evidence.resolve())
            finally:
                server.terminate()
    print("Cloud tabs passed at 1504px and 1142px with six synthetic workspaces")


if __name__ == "__main__":
    main()
