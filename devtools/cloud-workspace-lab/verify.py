"""Run browser acceptance checks against the local synthetic fixture."""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent


def verify(output):
    if output:
        output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        # Reuse the same browser pick as the app: the bundled build is not always
        # installed, and a real Chrome is what the deployed workspace drives.
        launch: dict = {}
        for binary in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                       "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable"):
            if Path(binary).exists():
                launch = {"channel": "chrome", "args": ["--no-sandbox"]}
                break
        browser = playwright.chromium.launch(**launch)
        options = {"viewport": {"width": 1504, "height": 1024}}
        if output:
            options["record_video_dir"] = str(output)
            options["record_video_size"] = options["viewport"]
        context = browser.new_context(**options)
        page = context.new_page()
        errors, external = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda request: external.append(request.url)
                if request.url.startswith(("http:", "https:")) else None)
        context.route("http://**/*", lambda route: route.abort())
        context.route("https://**/*", lambda route: route.abort())
        page.clock.install()
        page.goto((ROOT / "index.html").as_uri())

        def screenshot(name):
            if output:
                page.screenshot(path=str(output / (name + ".png")))

        def check_layout():
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        def close_dialog():
            page.locator("#modal [data-close]").last.click()

        expect(page.locator(".space")).to_have_count(6)
        check_layout()
        screenshot("01-card-wide")
        page.locator("[data-view=list]").click()
        expect(page.locator("#spaces")).to_have_class("list")
        screenshot("02-list-wide")
        page.locator("#search").fill("demo-user-02")
        expect(page.locator(".space")).to_have_count(1)
        page.locator("#select-all").check()
        expect(page.locator("#selected-count")).to_have_text("已选 1 项")
        page.locator("#search").fill("")
        expect(page.locator(".space")).to_have_count(6)
        assert page.locator("#select-all").evaluate("el => el.indeterminate")

        page.locator('[data-setting="2"]').click()
        expect(page.locator("#modal")).to_contain_text("未配置中转")
        expect(page.locator("#modal")).to_contain_text("proxy-02.example.invalid")
        screenshot("03-network-settings")
        page.locator("#minutes").fill("4")
        page.locator('[data-save-setting="2"]').click()
        expect(page.locator("#input-error")).to_contain_text("5–360")
        page.locator("#minutes").fill("75")
        page.locator('[data-save-setting="2"]').click()
        page.reload()
        expect(page.locator("#spaces")).to_have_class("list")
        expect(page.locator("#selected-count")).to_have_text("已选 1 项")
        page.locator('[data-setting="2"]').click()
        expect(page.locator("#minutes")).to_have_value("75")
        expect(page.locator("#modal")).to_contain_text("proxy-02.example.invalid")
        close_dialog()
        page.locator('[data-setting="1"]').click()
        expect(page.locator("#modal")).to_contain_text("relay.example.invalid")
        close_dialog()
        print("PASS layout, filtered selection, read-only labels, duration validation and reload")

        page.locator("#select-all").check()
        page.locator('[data-action="restart"]').click()
        page.locator("#minutes").fill("5")
        close_dialog()
        expect(page.locator(".space .badge.running")).to_have_count(2)
        page.locator('[data-action="restart"]').click()
        page.locator("#minutes").fill("5")
        page.locator("#confirm-lifecycle").click()
        page.clock.fast_forward(1500)
        expect(page.locator(".space .badge.running")).to_have_count(5)
        expect(page.locator(".space .badge.failed")).to_have_count(1)
        timer = page.locator('[data-time="1"]').inner_text()
        page.reload()
        assert page.locator('[data-time="1"]').inner_text() <= timer
        page.clock.fast_forward(301_000)
        expect(page.locator(".space .badge.stopped")).to_have_count(5)
        expect(page.locator(".space .badge.running")).to_have_count(0)
        page.locator('[data-action="start"]').click()
        page.locator("#confirm-lifecycle").click()
        page.locator("#reset").click()
        page.clock.fast_forward(5000)
        expect(page.locator(".space .badge.running")).to_have_count(3)
        expect(page.locator("#selected-count")).to_have_text("已选 0 项")
        print("PASS cancel, simulated partial failure, expiry, refresh and reset during pending event")

        page.locator("#select-all").check()
        page.locator("#start-from-browser").click()
        expect(page.locator("#wizard-choices")).to_contain_text("6 项已选")
        screenshot("04-wizard-selection")
        page.locator("#next-step").click()
        page.locator("#session-minutes").fill("45")
        page.locator("#next-step").click()
        page.locator("#task-minutes").fill("46")
        page.locator("#next-step").click()
        expect(page.locator("#input-error")).to_contain_text("1–45")
        page.locator("#task-minutes").fill("8")
        page.locator("#prev-step").click()
        expect(page.locator("#session-minutes")).to_have_value("45")
        page.locator("#next-step").click()
        expect(page.locator("#task-minutes")).to_have_value("8")
        screenshot("05-wizard-test")
        page.locator("#next-step").click()
        expect(page.locator("#modal")).to_contain_text("45 分钟")
        expect(page.locator("#modal")).to_contain_text("8 分钟")
        screenshot("06-confirm")
        page.locator("#next-step").click()
        page.clock.fast_forward(900)
        expect(page.locator(".result-row .badge.running")).to_have_count(6)
        screenshot("07-running")
        page.clock.fast_forward(2000)
        expect(page.locator(".result-row .badge.done")).to_have_count(5)
        expect(page.locator(".result-row .badge.failed")).to_have_count(1)
        expect(page.locator("progress")).to_have_attribute("value", "100")
        expect(page.locator("#batch-count")).to_have_text("2")
        page.reload()
        expect(page.locator(".result-row .badge.done")).to_have_count(5)
        screenshot("08-result")
        page.locator('[data-result="5"]').click()
        expect(page.locator("#modal")).to_contain_text("模拟资源不足")
        screenshot("09-detail")
        close_dialog()
        print("PASS wizard, validation, state transitions, consistent totals and reload")

        for width in (1142, 390):
            page.set_viewport_size({"width": width, "height": 950})
            check_layout()
            screenshot(f"10-tasks-{width}")
            page.locator('[data-tab="browser"]').click()
            page.locator('[data-view="card"]').click()
            check_layout()
            screenshot(f"11-card-{width}")
            page.locator('[data-view="list"]').click()
            check_layout()
            screenshot(f"12-list-{width}")
            page.locator('[data-tab="tasks"]').click()
        assert not errors, errors
        assert not external, external
        assert "connect-src 'none'" in page.locator('meta[http-equiv="Content-Security-Policy"]').get_attribute("content")
        print("PASS 1142px / 390px responsive layouts, zero script errors or external requests")
        video = page.video
        context.close()
        if output and video:
            video.save_as(str(output / "interaction.webm"))
            original = Path(video.path())
            if original != output / "interaction.webm":
                original.unlink(missing_ok=True)
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional screenshot and video directory")
    verify(parser.parse_args().output)
