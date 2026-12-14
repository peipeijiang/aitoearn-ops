"""Run the served Ops tab acceptance against an isolated loopback server.

With requirements.txt installed, run python -m playwright install chromium,
then python scripts/accept_ops_tabs.py. Use --baseline-ref REV to run the
narrow dock case with REV's three Ops layout files. A regression exits nonzero.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image, ImageDraw
from playwright.sync_api import Frame, Locator, Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = ROOT / ".scratch/workspace-tabs/evidence/ops"
LAYOUT_FILES = ("index.html", "app.js", "styles.css")
SERVED_PATHS = {
    "/zh-CN", "/favicon.ico", "/ops/favicon.ico", "/ops/", "/ops/api/meta", "/ops/api/drafts",
}
QUERY = "家居"
RETRY_ID = "accept-retry"
RETRY_NOTE = "验收 · 模拟授权重试"
CAPABILITY = "synthetic-viewer-capability"
MATERIAL_COUNT = 48
IFRAME_LEFT = 224
# The dock adds a 1px left border inside its width.
SIDEBAR_WIDTH = IFRAME_LEFT - 1

# The host supplies the sidebar DOM expected by the deployed script. Only the
# repository's actual dock script creates, sizes, opens and hides the iframe.
HARNESS = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>Ops same-origin dock acceptance</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: #eef2f6; font: 14px system-ui; color: #172033; }}
  nav {{ width: {SIDEBAR_WIDTH}px; height: 100vh; background: #fff; }}
  a {{ display: block; padding: 14px 16px; color: inherit; text-decoration: none; }}
  a:hover {{ background: #eff6ff; }}
  a div {{ display: flex; gap: 10px; align-items: center; }}
</style>
<nav aria-label="验收工作台">
  <a data-testid="sidebar-nav-item-header" href="/zh-CN">AiToEarn · 验收</a>
  <a data-testid="sidebar-nav-item-cloudWorkspace" href="#cloud">
    <div><span aria-hidden="true">▣</span><span>云工作区</span></div>
  </a>
</nav>
<script src="/ops/static/ops-dock.js" defer></script>
</html>"""


def fixture_image(number: int, *, viewer: bool = False) -> Image.Image:
    palette = ("#17434d", "#72506f", "#3a5176", "#88644e", "#416756", "#73524a")
    width, height = (1024, 576) if viewer else (640, 360)
    image = Image.new("RGB", (width, height), palette[number % len(palette)])
    draw = ImageDraw.Draw(image)
    if viewer:
        draw.rounded_rectangle((252, 164, 772, 412), 20, fill="#f8fafc")
        for xy, message in (((310, 230), "Synthetic authorization frame"),
                            ((310, 310), "Local fixture - no platform sign-in")):
            draw.text(xy, message, fill="#172033", font_size=22)
    else:
        draw.ellipse((290, -94, 720, 330), fill="#92a3ad")
        draw.rounded_rectangle((44, 52, 268, 305), 20, fill="#f1ede5")
        draw.rounded_rectangle((69, 80, 241, 278), 12, fill=palette[(number + 2) % len(palette)])
        draw.text((87, 156), f"{number:02d}", fill="white", font_size=40)
    return image


def seed_library(data: Path) -> list[dict]:
    from app.db import connect, init_db, insert_draft

    media = data / "media"
    thumbs = data / "thumbnails"
    media.mkdir()
    thumbs.mkdir()
    db = data / "ops.sqlite3"
    init_db(db)
    # VP8 works in both bundled Chromium and installed Chrome.
    movie = media / "sample.webm"
    fixture_image(0).save(data / "video-source.png")
    subprocess.run(
        [get_ffmpeg_exe(), "-v", "error", "-loop", "1", "-i", str(data / "video-source.png"),
         "-t", "2", "-c:v", "libvpx", "-pix_fmt", "yuv420p", str(movie)],
        check=True,
    )
    sample_size = movie.stat().st_size
    materials = []
    start = datetime(2026, 1, 10, 9, tzinfo=timezone.utc)
    for number in range(1, MATERIAL_COUNT + 1):
        draft_id = f"material-{number:02d}"
        thumb = f"{draft_id}.png"
        image = fixture_image(number)
        image.save(thumbs / thumb)
        is_video = number % 4 != 0
        if not is_video:
            image.save(media / thumb)
        category = QUERY if number <= 36 else "户外"
        status = "draft" if number % 6 == 0 else "published"
        row = {
            "id": draft_id,
            "original_filename": draft_id + (".webm" if is_video else ".png"),
            "stored_filename": movie.name if is_video else thumb,
            "thumbnail_filename": thumb,
            "mime_type": "video/webm" if is_video else "image/png",
            "media_type": "video" if is_video else "image",
            "size_bytes": sample_size if is_video else (media / thumb).stat().st_size,
            "sha256": hashlib.sha256(draft_id.encode()).hexdigest(),
            "width": 640,
            "height": 360,
            "duration_seconds": 2 if is_video else None,
            "title": f"{category}素材 · {number:02d}",
            "body": f"合成验收文案 {number:02d}",
            "tags": [category, "验收"],
            "notes": f"素材备注 {number:02d}",
        }
        insert_draft(db, row)
        stamp = (start + timedelta(minutes=number)).isoformat()
        with connect(db) as conn:
            conn.execute("UPDATE drafts SET created_at=?, updated_at=?, status=? WHERE id=?",
                         (stamp, stamp, status, draft_id))
        materials.append({**row, "status": status})
    return materials[::-1]


class SyntheticAuthorization:
    def __init__(self):
        frame = BytesIO()
        fixture_image(0, viewer=True).save(frame, format="PNG")
        self.frame = frame.getvalue()
        self.reset()

    def reset(self):
        self.events = []
        self.session = False
        self.task = {"id": RETRY_ID, "note": RETRY_NOTE, "status": "failed", "attempt_count": 1,
                     "attention_reason": "模拟的首次启动失败", "proxy_label": "验收代理"}
        self.other_tasks = [
            {"id": f"synthetic-{index:02}", "note": f"验收 · 历史任务 {index:02}",
             "status": ("completed", "expired", "canceled")[index % 3],
             "proxy_label": "验收代理", "auto_stage": "done", "attempt_count": 1}
            for index in range(1, 13)
        ]

    async def respond(self, request: Request) -> Response:
        path = request.url.path.removeprefix("/ops/api/")
        key = (request.method, path)
        if key == ("POST", "authorization-session/capabilities"):
            return JSONResponse({"capabilities": {}})
        if key == ("GET", "authorization-proxy"):
            return JSONResponse({"active_label": "验收代理 · 规则", "mode": "subscription",
                                 "clash_mode": "rule", "profiles_available": True})
        if key == ("GET", "authorization-tasks"):
            return JSONResponse({"items": [self.task, *self.other_tasks], "scheduler": {
                "active_browsers": int(self.task["status"] == "waiting"),
                "recommended": 4, "queued_auto_tasks": 0, "memory_available_mb": 8192,
            }})
        if key == ("POST", "authorization-session"):
            self.session = True
            self.events.append("session")
            return JSONResponse({"ok": True})
        action = path.removeprefix(f"authorization-tasks/{RETRY_ID}/")
        if request.method == "POST" and action == "retry" and self.session and self.task["status"] == "failed":
            self.task.update(status="pending", attempt_count=2, attention_reason=None, auto_stage="manual")
            self.events.append("retry")
            return JSONResponse({"item": self.task, "auto_restarted": False, "viewer_capability": CAPABILITY})
        if request.method == "POST" and request.headers.get("X-Viewer-Capability") == CAPABILITY:
            if action == "start" and self.task["status"] == "pending":
                self.task["status"] = "waiting"
                self.events.append("start")
                return JSONResponse({"ok": True})
            if action == "viewer/frame" and self.task["status"] in {"waiting", "completed"}:
                if "frame" not in self.events:
                    self.events.append("frame")
                return Response(self.frame, media_type="image/png")
            if action == "viewer/input" and self.task["status"] == "waiting":
                if await request.json() == {"type": "authorize"}:
                    self.task["status"] = "completed"
                    self.events.append("synthetic-callback")
                    return JSONResponse({"ok": True})
        return JSONResponse({"detail": f"Unexpected fixture request {key}"}, status_code=400)


def baseline_assets(revision: str | None) -> dict[str, bytes]:
    if revision is None:
        return {}
    return {
        name: subprocess.check_output(["git", "show", f"{revision}:app/static/{name}"], cwd=ROOT)
        for name in LAYOUT_FILES
    }


@contextmanager
def serve(data: Path, baseline: dict[str, bytes]):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        os.environ.update({
            "OPS_DATA_DIR": str(data), "OPS_PUBLIC_BASE_URL": origin + "/ops",
            "OPS_WARMING_ENABLED": "false", "OPS_AUTH_PROXY_DIR": str(data / "proxy"),
            "AITOEARN_TOKEN_FILE": str(data / "no-upstream-token"),
            "AITOEARN_API_BASE": origin, "AITOEARN_AI_BASE": origin,
            "OPS_AUTH_PROXY_CONTROLLER": origin,
        })
        from app.main import app as ops, client

        async def empty_publish_records():
            return []

        client.list_publish_records = empty_publish_records
        fixtures = SyntheticAuthorization()
        outer = FastAPI()

        @outer.get("/zh-CN")
        async def host():
            return HTMLResponse(HARNESS)

        @outer.get("/favicon.ico")
        @outer.get("/ops/favicon.ico")
        async def favicon():
            return Response(status_code=204)

        @outer.middleware("http")
        async def isolate(request: Request, call_next):
            path = request.url.path
            if path.startswith("/ops/api/authorization-"):
                return await fixtures.respond(request)
            if request.method == "GET" and path == "/ops/api/accounts":
                return JSONResponse({"items": []})
            if request.method not in {"GET", "HEAD"} or not (
                path in SERVED_PATHS or path.startswith(("/ops/static/", "/ops/media/"))
            ):
                return JSONResponse({"detail": "Request outside acceptance fixture"}, status_code=403)
            if baseline and path == "/ops/":
                return HTMLResponse(baseline["index.html"])
            name = path.removeprefix("/ops/static/")
            if name in baseline:
                kind = "text/css" if name.endswith(".css") else "text/javascript"
                return Response(baseline[name], media_type=kind)
            return await call_next(request)

        outer.mount("/ops", ops)
        config = uvicorn.Config(outer, lifespan="off", access_log=False, log_level="warning")
        server = uvicorn.Server(config)
        # The seeded DB is all the draft API needs. Keep production background jobs off.
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Loopback server did not start")
                time.sleep(0.03)
            yield origin, fixtures
        finally:
            server.should_exit = True
            worker.join(timeout=10)


def frame_geometry(page: Page) -> dict:
    return page.locator("#ops-workbench-dock iframe").evaluate("""frame => ({
        parent_width: innerWidth,
        parent_scroll_width: document.documentElement.scrollWidth,
        iframe_outer_width: frame.getBoundingClientRect().width,
        iframe_inner_width: frame.contentWindow.innerWidth,
        left: frame.getBoundingClientRect().left,
        right: frame.getBoundingClientRect().right,
        same_origin: frame.contentWindow.location.origin === location.origin,
        child_path: frame.contentWindow.location.pathname,
        parent_path: location.pathname,
        nested_docks: frame.contentDocument.querySelectorAll('#ops-workbench-dock').length,
    })""")


def assert_dock_geometry(geometry: dict, parent_width: int, expected_width: int) -> None:
    assert geometry == {
        "parent_width": parent_width, "parent_scroll_width": parent_width,
        "iframe_outer_width": expected_width, "iframe_inner_width": expected_width,
        "left": IFRAME_LEFT, "right": parent_width,
        "same_origin": True, "child_path": "/ops/", "parent_path": "/zh-CN", "nested_docks": 0,
    }, geometry


def no_overflow(doc: Page | Frame, selector: str) -> dict:
    geometry = doc.locator(selector).evaluate("""node => {
        const root = document.documentElement;
        const rect = node.getBoundingClientRect();
        return {viewport: innerWidth, root_width: root.clientWidth, root_scroll_width: root.scrollWidth,
                root_height: root.clientHeight, root_scroll_height: root.scrollHeight,
                width: node.clientWidth, scroll_width: node.scrollWidth, left: rect.left, right: rect.right};
    }""")
    assert geometry["root_width"] == geometry["root_scroll_width"] == geometry["viewport"], geometry
    assert geometry["root_height"] == geometry["root_scroll_height"], geometry
    assert geometry["width"] == geometry["scroll_width"], (selector, geometry)
    assert 0 <= geometry["left"] < geometry["right"] <= geometry["viewport"], (selector, geometry)
    return geometry


def draft_ids(cards: Locator) -> list[str]:
    return cards.evaluate_all("nodes => nodes.map(node => node.dataset.draftId)")


def detail_snapshot(doc: Page | Frame, draft: dict) -> dict:
    doc.locator(f'[data-draft-id="{draft["id"]}"]').click()
    editor = doc.locator("#editor-dialog")
    expect(editor).to_be_visible()
    expect(editor.locator("#draft-title")).to_have_value(draft["title"])
    expect(editor.locator("#draft-body")).to_have_value(draft["body"])
    expect(editor.locator("#draft-tags")).to_have_value(" ".join("#" + tag for tag in draft["tags"]))
    expect(editor.locator("#creative-notes")).to_have_value(draft["notes"])
    expect(editor.locator("#editor-status")).to_have_text("已发布")
    expect(editor.locator("#file-facts dd").first).to_have_text(draft["original_filename"])
    expect(editor.locator("#file-facts")).to_contain_text("640 × 360")
    preview = editor.locator("#editor-media video")
    doc.wait_for_function("document.querySelector('#editor-media video')?.readyState >= 1", timeout=5000)
    assert preview.evaluate("video => new URL(video.currentSrc).pathname") == f'/ops/media/{draft["stored_filename"]}'
    no_overflow(doc, "#editor-dialog")
    return editor.evaluate("""node => ({
        title: node.querySelector('#draft-title').value, body: node.querySelector('#draft-body').value,
        tags: node.querySelector('#draft-tags').value, notes: node.querySelector('#creative-notes').value,
        status: node.querySelector('#editor-status').textContent,
        facts: node.querySelector('#file-facts').innerText,
        media: new URL(node.querySelector('#editor-media video').currentSrc).pathname,
    })""")


def scroll_down(doc: Page | Frame, panel: Locator, amount: int) -> int:
    point = panel.bounding_box()
    page = doc if isinstance(doc, Page) else doc.page
    page.mouse.move(point["x"] + point["width"] / 2, point["y"] + point["height"] * 0.75)
    page.mouse.wheel(0, amount)
    doc.wait_for_function("node => node.scrollTop > 0", arg=panel.element_handle())
    # Wheel scrolling is asynchronous. This waits for the compositor to settle.
    return panel.evaluate("""async node => {
        let previous = -1;
        let stable = 0;
        while (stable < 4) {
            await new Promise(requestAnimationFrame);
            stable = node.scrollTop === previous ? stable + 1 : 0;
            previous = node.scrollTop;
        }
        return node.scrollTop;
    }""")


def visible_anchor(library: Locator) -> str:
    return library.evaluate("""node => {
        const top = node.querySelector('.toolbar').getBoundingClientRect().bottom;
        return [...node.querySelectorAll('[data-draft-id]')]
            .find(row => row.getBoundingClientRect().bottom > top).dataset.draftId;
    }""")


def check_page(page: Page, origin: str, label: str, width: int, iframe_width: int | None,
               materials: list[dict], evidence: Path, result: dict) -> None:
    def shot(name: str) -> None:
        filename = f"{label}-{name}.png"
        page.screenshot(path=evidence / filename, animations="disabled")
        result["screenshots"].append(filename)
        page.wait_for_timeout(350)  # Give each evidence state time on screen in the recording.

    if iframe_width is None:
        response = page.goto(origin + "/ops/")
        assert response and response.status == 200
        doc = page
        expect(doc.locator(".topbar")).to_be_visible()
    else:
        response = page.goto(origin + "/zh-CN")
        assert response and response.status == 200
        page.get_by_test_id("sidebar-nav-item-ops").click()
        frame_element = page.locator("#ops-workbench-dock iframe")
        doc = frame_element.element_handle().content_frame()
        assert doc is not None
        doc.wait_for_url(origin + "/ops/", wait_until="domcontentloaded")
        expect(doc.locator(".topbar")).to_be_hidden()
        result["dock"] = frame_geometry(page)
        assert_dock_geometry(result["dock"], width, iframe_width)
    result["viewport_width"] = doc.evaluate("innerWidth")
    assert result["viewport_width"] == (iframe_width or width)

    cards = doc.locator("#draft-grid [data-draft-id]")
    expect(cards).to_have_count(len(materials))
    assert draft_ids(cards) == [row["id"] for row in materials]
    result["initial_materials"] = len(materials)
    library_tab = doc.get_by_role("tab", name="素材与发布", exact=True)
    auth_tab = doc.get_by_role("tab", name="账号授权", exact=True)
    library = doc.get_by_role("tabpanel", name="素材与发布", include_hidden=True)
    authorization = doc.locator("#authorization-panel")
    expect(library_tab, "Missing top workspace tabs after the served materials rendered").to_be_visible(timeout=2000)
    expect(library_tab).to_have_attribute("aria-selected", "true")
    expect(auth_tab).to_have_attribute("aria-selected", "false")
    expect(auth_tab).to_be_in_viewport()
    expect(library).to_be_visible()
    expect(authorization).to_be_hidden()
    result["geometry"] = {"cards": no_overflow(doc, "#library-panel")}
    expect(doc.locator("#metric-total")).to_have_text(str(len(materials)))
    first_thumbnail = cards.first.locator("img")
    first_thumbnail.evaluate("img => img.decode()")
    card_height = cards.first.bounding_box()["height"]
    assert abs(cards.first.bounding_box()["y"] - cards.nth(1).bounding_box()["y"]) < 2, "Expected a multi-column card grid"
    shot("01-cards")

    search = doc.get_by_role("searchbox", name="搜索素材")
    published = doc.get_by_role("button", name="已发布", exact=True)
    search.fill(QUERY)
    expect(cards).to_have_count(36)
    expect(published).to_have_attribute("aria-pressed", "false")
    published.click()
    filtered = [row for row in materials if QUERY in row["title"] and row["status"] == "published"]
    expected_ids = [row["id"] for row in filtered]
    expect(cards).to_have_count(len(filtered))
    assert draft_ids(cards) == expected_ids
    target = filtered[0]
    card_detail = detail_snapshot(doc, target)
    doc.locator("#editor-close").click()

    list_toggle = doc.get_by_role("button", name="列表", exact=True)
    list_toggle.click()
    expect(list_toggle).to_have_attribute("aria-pressed", "true")
    expect(doc.locator("#draft-grid")).to_have_attribute("data-view", "list")
    assert draft_ids(cards) == expected_ids
    first, second = cards.first.bounding_box(), cards.nth(1).bounding_box()
    assert first["width"] > 2 * first["height"] and first["height"] < card_height / 2, (first, card_height)
    assert second["y"] >= first["y"] + first["height"] and abs(first["x"] - second["x"]) < 1, (first, second)
    result["geometry"]["list"] = no_overflow(doc, "#library-panel")
    list_detail = detail_snapshot(doc, target)
    assert card_detail == list_detail, (card_detail, list_detail)
    result["matching_detail"] = {"id": target["id"], **list_detail}
    shot("02-detail")
    doc.locator("#editor-close").click()
    expect(doc.locator("#editor-dialog")).to_be_hidden()

    before = scroll_down(doc, library, 520)
    assert before >= 400, before
    anchor_before = visible_anchor(library)
    assert anchor_before != expected_ids[0], anchor_before
    shot("03-filtered-list")
    expect(auth_tab).to_be_in_viewport()
    library_tab.press("ArrowRight")
    expect(auth_tab).to_be_focused()
    expect(auth_tab).to_have_attribute("aria-selected", "true")
    expect(library_tab).to_have_attribute("aria-selected", "false")
    expect(library).to_be_hidden()
    expect(authorization).to_be_visible()
    expect(authorization.get_by_role("button", name="添加 TikTok 账号")).to_be_in_viewport()
    expect(authorization.get_by_role("button", name="在线文档批量登录")).to_be_in_viewport()
    assert authorization.evaluate("node => node.scrollTop") == 0
    rows = authorization.locator(".auth-task-row")
    expect(rows).to_have_count(13)
    task = rows.filter(has_text=RETRY_NOTE)
    expect(task).to_contain_text("模拟的首次启动失败")
    result["geometry"]["authorization"] = no_overflow(doc, "#authorization-panel")
    shot("04-authorization")

    task.get_by_role("button", name="重试", exact=True).click()
    viewer = doc.locator("#auth-viewer")
    frame = viewer.locator("#auth-frame")
    expect(viewer).to_be_visible()
    expect(frame).to_be_visible()
    frame.evaluate("img => img.decode()")
    assert frame.evaluate("img => img.naturalWidth") == 1024
    result["geometry"]["authorization_viewer"] = no_overflow(doc, "#auth-viewer")
    shot("05-synthetic-retry")
    viewer.locator("#auth-authorize").click()
    expect(viewer).to_be_hidden(timeout=8000)
    expect(task).to_contain_text("第 2 次尝试")
    expect(task).to_contain_text("绑定成功")
    expect(task.get_by_role("button", name="重试", exact=True)).to_have_count(0)
    shot("06-synthetic-success")

    library_tab.click()
    expect(library_tab).to_have_attribute("aria-selected", "true")
    expect(library).to_be_visible()
    expect(authorization).to_be_hidden()
    expect(search).to_have_value(QUERY)
    expect(published).to_have_attribute("aria-pressed", "true")
    expect(list_toggle).to_have_attribute("aria-pressed", "true")
    expect(doc.locator("#draft-grid")).to_have_attribute("data-view", "list")
    assert draft_ids(cards) == expected_ids
    after = library.evaluate("node => node.scrollTop")
    anchor_after = visible_anchor(library)
    assert abs(after - before) <= 1 and anchor_after == anchor_before, (before, after, anchor_before, anchor_after)
    result["restored"] = {"search": QUERY, "filter": "published", "view": "list",
                          "material_ids": expected_ids, "scroll_before": before, "scroll_after": after,
                          "first_visible_material": anchor_after}
    result["geometry"]["restored_list"] = no_overflow(doc, "#library-panel")
    shot("07-restored-list")

    if iframe_width is not None:
        page.get_by_test_id("sidebar-nav-item-cloudWorkspace").click()
        expect(page.locator("#ops-workbench-dock")).to_be_hidden()
        page.get_by_test_id("sidebar-nav-item-ops").click()
        expect(library).to_be_visible()
        assert page.frame(url=origin + "/ops/") == doc
        assert abs(library.evaluate("node => node.scrollTop") - before) <= 1
        assert_dock_geometry(frame_geometry(page), width, iframe_width)
        result["dock_reopen_preserved"] = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--baseline-ref", metavar="REV")
    parser.add_argument("--channel", help="Optional Chromium channel such as chrome")
    args = parser.parse_args()
    evidence = args.evidence.resolve() / "baseline" if args.baseline_ref is not None else args.evidence.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT))
    baseline = baseline_assets(args.baseline_ref)
    cases = [("standalone", 1504, 1000, None), ("dock-1504", 1728, 1000, 1504), ("dock-1142", 1366, 900, 1142)]
    if baseline:
        cases = cases[-1:]
    report = {"baseline_ref": args.baseline_ref, "authorization": "synthetic", "cases": []}
    with tempfile.TemporaryDirectory(prefix="accept-ops-tabs-") as temp_dir, sync_playwright() as playwright:
        data = Path(temp_dir)
        materials = seed_library(data)
        with serve(data, baseline) as (origin, fixtures):
            browser = playwright.chromium.launch(channel=args.channel)
            report["chromium"] = browser.version
            for label, width, height, iframe_width in cases:
                fixtures.reset()
                viewport = {"width": width, "height": height}
                context = browser.new_context(viewport=viewport, record_video_dir=str(data),
                                              record_video_size=viewport, service_workers="block")
                page = context.new_page()
                errors: list[str] = []
                result = {"case": label, "screenshots": [], "browser_errors": errors}
                report["cases"].append(result)

                def local_only(route):
                    url = urlsplit(route.request.url)
                    if f"{url.scheme}://{url.netloc}" == origin or url.scheme in {"blob", "data"}:
                        route.continue_()
                    else:
                        errors.append(f"Blocked non-fixture request: {url.scheme}://{url.netloc}{url.path}")
                        route.abort()

                context.route("**/*", local_only)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.on("response", lambda res: errors.append(f"HTTP {res.status} {res.url}") if res.status >= 400 else None)
                try:
                    check_page(page, origin, label, width, iframe_width, materials, evidence, result)
                    assert fixtures.events == ["session", "retry", "start", "frame", "synthetic-callback"], fixtures.events
                    assert not errors, errors
                    result["status"] = "pass"
                    print(f"PASS {label} ({result['viewport_width']}px, {result['initial_materials']} materials, "
                          f"scroll {result['restored']['scroll_before']} → {result['restored']['scroll_after']})", flush=True)
                except Exception as exc:
                    result.update(status="fail", failure=str(exc))
                    print(f"FAIL {label}: {exc}", file=sys.stderr, flush=True)
                    filename = f"{label}-failure.png"
                    page.screenshot(path=evidence / filename, animations="disabled")
                    result["screenshots"].append(filename)
                finally:
                    result["authorization_events"] = list(fixtures.events)
                    video = page.video
                    context.close()
                    filename = f"{label}.webm"
                    video.save_as(evidence / filename)
                    result["video"] = filename
            browser.close()
    report["status"] = "pass" if all(case["status"] == "pass" for case in report["cases"]) else "fail"
    (evidence / "summary.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Evidence: {evidence}")
    return int(report["status"] != "pass")


if __name__ == "__main__":
    raise SystemExit(main())
