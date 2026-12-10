#!/usr/bin/env python3
"""Drive one TikTok warmup end to end and leave the evidence behind.

Login -> start workspace -> queue tiktok-web-warmup -> poll the execution row
-> save execution.json + page.png under artifacts/verify/<stamp>/ -> stop.

Exit codes: 0 proved, 1 the execution failed or did nothing, 2 the workspace
never reached running (browser could not start).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
import time

from playwright.async_api import async_playwright

REPO = pathlib.Path(__file__).resolve().parents[3]
TERMINAL = {"succeeded", "failed", "cancelled"}


async def call(page, method, path, body=None):
    script = """async ([m, p, b]) => {
      const r = await fetch('/ops/api/cloud-spaces' + p, {
        method: m,
        headers: b ? {'content-type': 'application/json'} : {},
        body: b ? JSON.stringify(b) : undefined,
      });
      let j = null; try { j = await r.json(); } catch (e) {}
      return {status: r.status, body: j};
    }"""
    return await page.evaluate(script, [method, path, body])


def _params(args):
    params = {"maxVideos": args.max_videos, "maxDurationSeconds": args.max_seconds,
              "maxLikes": args.max_likes,
              "watchDurationSeconds": {"min": args.watch_min, "max": args.watch_max}}
    if args.target_percent is not None:
        params["targetLikeProbabilityPercent"] = args.target_percent
    if args.non_target_percent is not None:
        params["nonTargetLikeProbabilityPercent"] = args.non_target_percent
    return params


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://152.136.42.128:8080")
    ap.add_argument("--username", default="gxwang9")
    ap.add_argument("--space", required=True, help="workspace id, e.g. ws_8d15602c88d8a207")
    ap.add_argument("--max-videos", type=int, default=5)
    ap.add_argument("--max-seconds", type=int, default=300)
    ap.add_argument("--max-likes", type=int, default=2)
    ap.add_argument("--watch-min", type=float, default=8.0)
    ap.add_argument("--watch-max", type=float, default=28.0)
    ap.add_argument("--target-percent", type=int, default=None,
                    help="likelihood on a matched item; omit to use the script default")
    ap.add_argument("--non-target-percent", type=int, default=None)
    ap.add_argument("--startup-timeout", type=int, default=180)
    ap.add_argument("--run-timeout", type=int, default=420)
    args = ap.parse_args()

    ops = args.base.rstrip("/") + "/ops"
    out = REPO / "artifacts" / "verify" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        ctx = await browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 900})
        page = await ctx.new_page()
        await page.goto(ops + "/cloud", wait_until="domcontentloaded")
        # The login endpoint reads a JSON body and answers with the device cookie.
        # Do it from the page so the cookie lands in this context's jar.
        login = await page.evaluate(
            """async (username) => {
              const r = await fetch('/ops/api/cloud-login', {
                method: 'POST',
                headers: {'content-type': 'application/json'},
                body: JSON.stringify({username}),
              });
              return {status: r.status, body: await r.json().catch(() => null)};
            }""",
            args.username,
        )
        if login.get("status") not in (200, 204):
            print("login failed:", login)
            await browser.close()
            return 2
        await page.goto(ops + "/cloud", wait_until="networkidle")

        health = await page.evaluate("() => fetch('/ops/api/health').then(r => r.json())")
        if not health.get("ok"):
            print("doctor failed:", health)
            await browser.close()
            return 2

        row = (await call(page, "GET", f"/{args.space}")).get("body") or {}
        if not row.get("id"):
            print("workspace not found:", args.space)
            await browser.close()
            return 2
        if row.get("status") != "running":
            print("start:", (await call(page, "POST", f"/{args.space}/start", {})).get("status"))
            deadline = time.monotonic() + args.startup_timeout
            while time.monotonic() < deadline:
                await asyncio.sleep(5)
                row = (await call(page, "GET", f"/{args.space}")).get("body") or {}
                if row.get("status") == "running":
                    break
            if row.get("status") != "running":
                print("workspace never started:", row.get("last_error"))
                (out / "workspace.json").write_text(json.dumps(row, ensure_ascii=False, indent=2))
                await browser.close()
                return 2

        queued = await call(page, "POST", f"/{args.space}/rpa/executions", {
            "script_id": "tiktok-web-warmup",
            "params": _params(args),
        })
        print("queued:", json.dumps(queued, ensure_ascii=False)[:200])

        execution = None
        deadline = time.monotonic() + args.run_timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(10)
            rows = (await call(page, "GET", f"/{args.space}/rpa/executions?limit=1")).get("body") or {}
            items = rows.get("executions") or rows.get("items") or []
            if not items:
                continue
            execution = items[0]
            print("poll:", execution.get("status"), execution.get("items_done"), execution.get("likes_done"),
                  (execution.get("error") or "")[:80])
            if execution.get("status") in TERMINAL:
                break

        (out / "execution.json").write_text(json.dumps(execution, ensure_ascii=False, indent=2))
        await page.screenshot(path=str(out / "page.png"))
        if execution:
            shot = await call(page, "GET", f"/{args.space}/screenshot")
            data = (shot.get("body") or {}).get("data")
            if isinstance(data, str) and data:
                import base64
                (out / "workspace.png").write_bytes(base64.b64decode(data.split(",")[-1]))
        await call(page, "POST", f"/{args.space}/stop", {})
        await browser.close()

    print("evidence:", out)
    if not execution or execution.get("status") != "succeeded":
        return 1
    if not execution.get("items_done"):
        print("succeeded but browsed nothing")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
