---
name: verify-aitoearn-ops
description: Drive the AiToEarn Ops console (FastAPI + vanilla JS at /ops) the way an operator does — start a cloud workspace, run a TikTok warmup, watch an execution finish, switch a workspace proxy — and capture proof. Use when a change to app/cloudspace*.py, app/warming_runner.py, app/cloud_network.py or app/static/cloud* needs to be shown working on a real instance instead of asserted in prose.
---

# Verify AiToEarn Ops

Surface: a web console. `GET /ops` (素材与发布) and `GET /ops/cloud` (云工作区) are
static pages talking to `/ops/api/*`; cloud workspaces are Playwright browsers
that live on the Ops host, so "browse TikTok" means a real Chrome process with a
persistent profile, not a fetch.

Two instances exist and they are not interchangeable:

| Instance | Base | Data |
|---|---|---|
| deployed (default for proofs) | `https://152.136.42.128:8080/ops` | the operator's real workspaces, logins and relays |
| local dev | `http://127.0.0.1:8091` | `OPS_DATA_DIR`, empty unless seeded |

Proofs about TikTok behaviour (login state, feed, likes) are only meaningful on
the deployed instance or a local one that has been given a logged-in profile.
Everything else — API shape, UI wiring, dialog state — can be proven locally.

## Launch

Deployed: nothing to start. `curl -sk https://152.136.42.128:8080/ops/api/health`
must answer `{"ok": true, "service": "aitoearn-ops"}`.

Local:

```bash
cd /Users/shane/Documents/ChatGPT/aitoearn-ops
OPS_DATA_DIR=/tmp/ops-verify OPS_WARMING_ENABLED=0 \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8091 > /tmp/ops-verify.log 2>&1 &
echo $! > /tmp/ops-verify.pid
```

`OPS_DATA_DIR` is mandatory: the default `/data` is the container path and fails
with `OSError: [Errno 30] Read-only file system: '/data'`. Ready means
`/api/health` answers and `/api/cloud-spaces` returns 200 for a logged-in
operator — a bare TCP connect is not enough, the SQLite schema is created during
lifespan startup.

A bare local instance has no cloud operator configured: `GET /api/cloud-spaces`
answers **503** `{"detail":"Cloud workspace access has not been configured"}` until
`OPS_CLOUD_USERNAME` (and `OPS_CLOUD_PASSWORD`, or a username listed in
`OPS_CLOUD_PASSWORDLESS_ACCOUNTS`) is exported. That is expected — local runs
prove the page and the API wiring, cloud proofs run against the deployed instance.

Teardown: `kill "$(cat /tmp/ops-verify.pid)"`; never `pkill -f uvicorn`, the
operator may have their own instance.

## Doctor

One read-only check, safe to run before anything else:

```bash
BASE=https://152.136.42.128:8080/ops
curl -sk "$BASE/api/health" | jq -e '.ok == true'
```

If it fails, stop and report — a proof against a dead instance proves nothing.
For the local instance use `http://127.0.0.1:8091`.

## Drive

Cloud routes want an operator cookie, not Basic auth. Establish it once and let
the browser carry it:

```python
import asyncio
from playwright.async_api import async_playwright

OPS = "https://152.136.42.128:8080/ops"

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome", headless=True)
        ctx = await b.new_context(ignore_https_errors=True)
        await ctx.request.post(OPS + "/api/cloud-login", data={"username": "gxwang9"})
        page = await ctx.new_page()
        await page.goto(OPS + "/cloud", wait_until="networkidle")
        print(await page.evaluate("() => fetch('/ops/api/cloud-spaces').then(r => r.status)"))
        await b.close()

asyncio.run(main())
```

`channel="chrome"` matters: Playwright's bundled Chromium has no AAC/H.264, so
TikTok's player errors out and the feed never becomes actionable.

Drive the UI when the thing under test is the UI (`app/static/cloud.js`): cards
are `#space-list .card`, the proxy dialog opens from the card's `代理` button and
is `#workspace-dialog`, its source/node selects are `select[name=proxy_source]`
and `select[name=proxy_id]`. Drive the API when the thing under test is server
behaviour; both paths hit the same handlers.

## Evidence

Write proof under `artifacts/verify/<YYYYmmdd-HHMMSS>/` in the repo:
`execution.json` (the execution row the server returned), `page.png` (the screen
the operator would see), and any workspace screenshot bytes fetched from
`GET /api/cloud-spaces/{id}/screenshot`.

Proof standards, learned the hard way in this repo:

- An execution is proof only when its `status` is terminal **and** its own
  numbers back the claim — `items_done > 0` for browsing, `likes_done > 0` for
  liking, `error` empty on success. A `succeeded` row with `items_done: 0`
  proves the loop ran and did nothing.
- Capture the action and the result: the `POST .../rpa/executions` response
  (queued id) next to the finished row.
- A green screenshot is not proof of liking. The like control appears only after
  the action bar mounts (~55 s into an item in the container), so short runs
  legitimately show `likes_done: 0`; say that instead of calling it a pass.
- `tiktok-web-warmup` refuses to like when the profile is not logged in, and it
  says so via `LoginRequired`; that is a finding, not a flake.

## Cleanup

Stop what the run started: `POST /api/cloud-spaces/{id}/stop`, and for local
runs kill the uvicorn PID you recorded. Remove `/tmp/ops-verify` scratch if you
created it. Evidence under `artifacts/verify/` survives — cleanup never deletes
it.

## Helpers

`scripts/verify_tiktok_warmup.py` runs the whole journey (login → start →
execute → poll → capture → stop) and prints the evidence directory:

```bash
python3 .claude/skills/verify-aitoearn-ops/scripts/verify_tiktok_warmup.py \
  --space ws_8d15602c88d8a207 --max-videos 5 --max-seconds 300
```

It exits non-zero when the execution ends `failed`, ends `succeeded` with
`items_done == 0`, or never reaches a terminal state.
