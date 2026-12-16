#!/usr/bin/env python3
"""Drive the Cloud workspace chain on a live Ops instance and keep the proof.

Chain: card (proxy shown) -> create with a system proxy node -> start ->
live browser screen -> short TikTok warmup -> terminal execution -> cleanup.

Usage:
  .venv/bin/python .claude/skills/verify-aitoearn-ops/scripts/verify_cloud_chain.py \
      --base https://152.136.42.128:8080/ops --username gxwang9 \
      --proxy-id batch-3fe879a0fa16e550e8a7a6833b9eeda1

Or prove an existing workspace without creating one (it is left stopped):
  ... verify_cloud_chain.py --base ... --username ... --workspace-id ws_xxx
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from playwright.async_api import async_playwright

REPO = Path(__file__).resolve().parents[4]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://152.136.42.128:8080/ops")
    ap.add_argument("--username", default="gxwang9")
    ap.add_argument("--proxy-id", default="")
    ap.add_argument("--workspace-id", default="")
    ap.add_argument("--workspace-name", default="")
    ap.add_argument("--max-videos", type=int, default=3)
    ap.add_argument("--max-seconds", type=int, default=150)
    ap.add_argument("--run-timeout", type=int, default=240)
    args = ap.parse_args()
    base = args.base.rstrip("/")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = REPO / "artifacts" / "verify" / f"{stamp}-cloud-chain"
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"base": base, "evidence": str(out), "checks": []}

    def check(name: str, ok: bool, detail: str = "") -> None:
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 1000})
        page = await ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        async def api(method: str, path: str, body=None):
            return await page.evaluate(
                """async ({url, method, body}) => {
                    const r = await fetch(url, {
                        method,
                        credentials: 'same-origin',
                        headers: body === null ? {} : {'content-type': 'application/json'},
                        body: body === null ? undefined : JSON.stringify(body),
                    });
                    let data = null; const type = r.headers.get('content-type') || '';
                    if (type.includes('json')) data = await r.json().catch(() => null);
                    return {status: r.status, body: data};
                }""",
                {"url": base + path, "method": method, "body": body},
            )

        # --- launch: log in through the page so the device cookie lands here
        await page.goto(base + "/cloud-space", wait_until="domcontentloaded")
        await page.wait_for_timeout(600)
        if await page.locator("#cloud-login").count():
            await page.fill("input[name=username]", args.username)
            await page.click("#cloud-login button[type=submit]")
            await page.wait_for_timeout(1500)
        health = await page.evaluate("async (u) => (await fetch(u)).json()", base + "/api/health")
        check("doctor: health ok", bool(health.get("ok")), str(health.get("service")))

        created_id = ""
        try:
            if args.workspace_id:
                ws_id = args.workspace_id
            elif args.workspace_name:
                proxy_id = args.proxy_id
                if not proxy_id:
                    cat = await api("GET", "/api/cloud-spaces/proxies")
                    items = [x for x in (cat["body"] or {}).get("proxies", []) if x.get("testable") and x.get("source") == "batch_login"]
                    if not items:
                        check("proxy catalog has a system proxy node", False, f"status {cat['status']}")
                        return 2
                    proxy_id = items[0]["id"]
                res = await api("POST", "/api/cloud-spaces", {"name": args.workspace_name, "platform": "tiktok", "proxy": {"type": "proxy", "id": proxy_id}})
                check("create workspace with system proxy", res["status"] == 201, f"HTTP {res['status']}")
                if res["status"] != 201:
                    return 2
                ws_id = res["body"]["id"]
                created_id = ws_id
            else:
                check("workspace target given", False, "pass --workspace-id or --workspace-name")
                return 2

            # --- card display: the overview must show the resolved proxy, not "未知"
            await page.goto(base + "/cloud-space", wait_until="networkidle")
            await page.wait_for_timeout(1500)
            card = page.locator("#space-list > *").filter(has_text=args.workspace_name).first if args.workspace_name else page.locator("#space-list > *").filter(has_text=ws_id).first
            card_text = (await card.inner_text()) if await card.count() else ""
            await page.screenshot(path=str(out / "overview.png"))
            check("card lists the workspace", bool(card_text), card_text.replace("\n", " | ")[:220])
            check("card does not show an unknown proxy", bool(card_text) and "未知" not in card_text and "无法解析" not in card_text)

            # --- start
            s = await api("POST", f"/api/cloud-spaces/{ws_id}/start", {})
            check("start accepted", s["status"] in (200, 202), f"HTTP {s['status']} {str(s.get('body'))[:160]}")
            ws = {}
            for _ in range(30):
                await page.wait_for_timeout(1000)
                ws = (await api("GET", f"/api/cloud-spaces/{ws_id}"))["body"] or {}
                if ws.get("status") in ("running", "failed"):
                    break
            check("workspace is running", ws.get("status") == "running", f"{ws.get('status')} · {ws.get('last_error','')[:120]}")
            net = ws.get("network") or {}
            check("network summary resolved (exit and relay)", bool(net.get("exit_label")) and "未知" not in json.dumps(net, ensure_ascii=False), f"{net.get('exit_label')} / {net.get('relay')} / {net.get('relay_mode')}")
            (out / "workspace.json").write_text(json.dumps(ws, ensure_ascii=False, indent=2), encoding="utf-8")

            if ws.get("status") != "running":
                return 3

            # --- screen
            shot = await ctx.request.get(f"{base}/api/cloud-spaces/{ws_id}/screenshot")
            content = await shot.body()
            (out / "screen.jpg").write_bytes(content)
            check("workspace screen captured", shot.status == 200 and len(content) > 5000, f"HTTP {shot.status}, {len(content)} bytes, {shot.headers.get('content-type','')}")
            sess = await page.evaluate("async (u) => (await fetch(u)).json()", f"{base}/api/cloud-spaces/{ws_id}/session")
            tabs = sess.get("tabs") or []
            check("browser has an open tab", bool(tabs), ", ".join(t.get("url", "") for t in tabs[:2]))

            # --- warmup
            req = {"script_id": "tiktok-web-warmup", "params": {
                "feed": "for-you", "maxDurationSeconds": args.max_seconds, "maxVideos": args.max_videos,
                "maxLikes": 1, "watchDurationSeconds": {"min": 8, "max": 14}}}
            r = await api("POST", f"/api/cloud-spaces/{ws_id}/rpa/executions", req)
            check("warmup queued", r["status"] == 202, f"HTTP {r['status']} {str(r.get('body'))[:160]}")
            ex_id = (r.get("body") or {}).get("execution_id", "")
            ex = {}
            if ex_id:
                deadline = time.time() + args.run_timeout
                while time.time() < deadline:
                    await page.wait_for_timeout(3000)
                    ex = (await api("GET", f"/api/cloud-spaces/{ws_id}/rpa/executions/{ex_id}"))["body"] or {}
                    if ex.get("status") in ("succeeded", "failed", "needs_login", "stopped"):
                        break
                (out / "execution.json").write_text(json.dumps(ex, ensure_ascii=False, indent=2), encoding="utf-8")
                items = ex.get("items") or []
                check("warmup succeeded with items", ex.get("status") == "succeeded" and (ex.get("items_done") or 0) > 0,
                      f"{ex.get('status')} items={ex.get('items_done')} likes={ex.get('likes_done')} rows={len(items)} error={str(ex.get('error'))[:120]}")
                check("per-item rows agree with counts", len(items) == (ex.get("items_done") or 0))

            # --- detail dialog renders the same execution
            await page.goto(f"{base}/cloud-space/{ws_id}", wait_until="domcontentloaded")
            await page.wait_for_timeout(1800)
            detail_tab = page.get_by_role("tab", name="执行记录")
            if await detail_tab.count():
                await detail_tab.first.click()
                await page.wait_for_timeout(1200)
            await page.screenshot(path=str(out / "detail.png"))
            check("detail page has no page errors", not errors, "; ".join(errors[:3]))
        finally:
            try:
                if ws_id:
                    await api("POST", f"/api/cloud-spaces/{ws_id}/stop", {})
                if created_id:
                    d = await api("DELETE", f"/api/cloud-spaces/{created_id}")
                    report["deleted"] = created_id if d["status"] == 200 else f"delete HTTP {d['status']}"
            except Exception as exc:  # keep evidence even if cleanup fails
                report["cleanup_error"] = f"{type(exc).__name__}: {exc}"
            report["checks"] = report.get("checks", [])
            (out / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            await browser.close()

    failed = [c for c in report["checks"] if not c["ok"]]
    print(f"evidence: {out}  ({len(report['checks']) - len(failed)} passed, {len(failed)} failed)")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
