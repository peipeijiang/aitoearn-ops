---
name: verify-aitoearn-ops
description: Drive the AiToEarn Ops console (FastAPI + vanilla JS at /ops) the way an operator does — create/batch-create cloud workspaces, configure system or external(+relay) proxies, start a workspace, watch its live browser, run a TikTok warmup, and read the card/execution state — capturing proof on a real instance. Use when app/cloudspace*.py, app/cloud_network.py, app/proxy_profiles.py, app/warming_runner.py or app/static/cloud* changes, or when production "cloud workspace does not start / shows 未知".
---

# Verify AiToEarn Ops

Surface: web console. `GET /ops` (素材与发布) and `GET /ops/cloud-space` (云工作区) are static pages talking to `/ops/api/*`. Cloud workspaces are Playwright Chromium processes on the Ops host: "browse TikTok" is a real Chrome with a persistent profile, not a fetch.

| Instance | Base | Data |
|---|---|---|
| deployed (default for proofs) | `https://152.136.42.128:8080/ops` | operator's real workspaces, logins, proxy nodes |
| local dev | `http://127.0.0.1:8091` | `OPS_DATA_DIR`, empty unless seeded |

Cloud pages want an operator cookie. On the deployed instance the login page `#cloud-login` takes a username only (`gxwang9`); pairing code only appears when device auth is not yet trusted. Do the login **from the page** so the cookie lands in the browser context:

```python
await page.goto(BASE + "/cloud-space")
if await page.locator("#cloud-login").count():
    await page.fill("input[name=username]", "gxwang9")
    await page.click("#cloud-login button[type=submit]")
```

`ctx.request.post(.../api/cloud-login, data={"username": ...})` (form-encoded, no Origin) gets 403/401 — never use it.

## Launch

Deployed: nothing to start: `curl -sk https://152.136.42.128:8080/ops/api/health` → `{"ok": true, "service": "aitoearn-ops"}`.

Local:

```bash
cd /Users/shane/Documents/ChatGPT/aitoearn-ops
OPS_DATA_DIR=/tmp/ops-verify OPS_WARMING_ENABLED=0 OPS_CLOUD_USERNAME=operator \
OPS_CLOUD_PASSWORDLESS_ACCOUNTS=operator \
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8091 > /tmp/ops-verify.log 2>&1 &
echo $! > /tmp/ops-verify.pid
```

`OPS_DATA_DIR` is mandatory (`/data` is read-only locally). Ready when `/api/health` answers and `/api/cloud-spaces` is 200 for the logged-in operator (503 without `OPS_CLOUD_*` config; that is expected).

Teardown: `kill "$(cat /tmp/ops-verify.pid)"`.

## Doctor

```bash
BASE=https://152.136.42.128:8080/ops
curl -sk "$BASE/api/health" | jq -e '.ok == true'
```

On production also check the shared proxy side when workspaces show 出口配置未知 / 启动失败:
`docker exec aitoearn-auth-proxy netstat -ltn | grep -E '790[1-5]'` — legacy batch-proof workspaces (SG-01..05) dial `http://aitoearn-auth-proxy:7901..7905`, served by mihomo `listeners` in `config.yaml`.

## Drive

Browser: `channel="chrome"` (bundled Chromium lacks H.264/AAC so TikTok never plays). UI handles:

- Overview `GET /ops/cloud-space`: header buttons `#batch-login` (批量登录), `#batch-create-workspaces` (批量创建工作区), `#new-workspace`; tabs `[role=tab]` = 浏览器管理 / 任务管理; cards are `#space-list > *`, each has name, status pill, account, `已登录/未登录/未检测`, platform, 配置出口 / 配置中转 / 上次实测出口, and buttons 打开工作区 / 画面 / 启动 / 设置 / 删除.
- Detail `GET /ops/cloud-space/<ws_id>`: `#space-title`, `#space-meta` (network summary), `#lifecycle` (启动/重新启动/停止工作区). Clicking 启动 opens the workspace settings dialog first — confirm there to launch. Stream `<img src="/ops/api/cloud-spaces/<id>/stream">`, fallback screenshot `/screenshot`, tabs: 浏览器画面, 自动化 (运行脚本 / 执行记录 / 排程).
- Settings dialog `#workspace-dialog`: name, platform, 代理类型 (默认网络 / 系统代理 / 外部代理). 系统代理 = pick from `/api/cloud-spaces/proxies` (`batch-*` ids resolved from the active proxy profile). 外部代理 = `server` `http://host:port`, username/password, plus optional 中转代理 (HTTP/HTTPS/SOCKS5 → bridge chain 本机→中转→外部代理). Password blank keeps stored value.
- Batch login panel `#batch-screen`: table `#batch-table`, columns 账号 / 密码 / 2FA / 中转代理 / 出口代理 / 协议 / 校验, footer `#batch-legend`, submit `#batch-submit` → `POST /api/cloud-spaces/batch-login {submission_id, rows:[{account,password,totp,relay,exit,protocol,workspace_id,workspace_name}]}`. `exit` is `host:port:user:pass`; `relay` is empty or `host:port[:user:pass]` or a System Proxy node name. A row with `workspace_name` creates a workspace already carrying `proxy={type:external, server, username, password, relay?, name?}` and logs into its persistent profile.

Prefer API calls from inside the page (`page.evaluate(fetch(url, {credentials:'same-origin'}))`) so cookies and Origin are right:

| Call | Proof it gives |
|---|---|
| `GET /api/cloud-spaces/{id}` | `status=running`, `network.exit_label` / `relay` / `relay_mode` resolved (no 未知), `login.state` |
| `GET /api/cloud-spaces/{id}/session` | tabs with real TikTok URL |
| `GET /api/cloud-spaces/{id}/screenshot` | JPEG bytes > 5 KB |
| `POST /api/cloud-spaces/{id}/rpa/executions` `{script_id:"tiktok-web-warmup", params:{...}}` | execution id (202) |
| `GET /api/cloud-spaces/{id}/rpa/executions/{ex}` | terminal `succeeded`, `items_done>0`, `items[]` rows, `stats.source` |

Script params read from `GET /api/cloud-spaces/rpa/scripts`; validation is an object even when only one key changed (`watchDurationSeconds: {min, max}`; unknown keys rejected).

## Evidence

Everything proof-worthy goes to `artifacts/verify/<YYYYmmdd-HHMMSS>-cloud-chain/`:
`summary.json` (per-check PASS/FAIL), `overview.png` (card), `screen.jpg` (browser pixels), `workspace.json`, `execution.json`, `detail.png`.

Proof standards:

- A card is right only if 配置出口/配置中转 show resolved values (e.g. `SG-Resi-3 · SG-Relay` or the system node name) and not 未知 / 无法解析.
- Start proof = 200 `{status:"running"}`, then `network` has `exit_label`; 502 `"Browser did not start. Check the workspace network and retry."` with card `出口配置未知` means the proxy side is broken (missing listener, wrong proxy).
- Execution proof = terminal `succeeded` with `items_done>0`, `items` rows agreeing with the counts (`len(items)==items_done`, `sum(liked)==likes_done`, `stats.source=="items"`). `succeeded` with 0 items proves nothing.
- Likes are probabilistic (default non-target 6%, max 3) and the action bar mounts late (~55 s in a fresh container); `likes_done=0` on a short run is normal, say so rather than pass/fail on likes.
- Screenshot > 5 KB and session tabs show a real page. A tiny black frame means the browser has not navigated yet.

## Cleanup

Stop with `POST /api/cloud-spaces/{id}/stop`; delete temp workspaces with `DELETE /api/cloud-spaces/{id}` (archives, history remains). Never delete an existing operator workspace unless the user asked. Evidence survives cleanup.

## Helpers

`scripts/verify_cloud_chain.py` proves the whole chain and cleans up after itself:

```bash
.venv/bin/python .claude/skills/verify-aitoearn-ops/scripts/verify_cloud_chain.py \
  --base https://152.136.42.128:8080/ops --username gxwang9 \
  --workspace-name verify-cloud-chain --proxy-id <batch-id from GET /api/cloud-spaces/proxies>
# or prove an existing workspace without creating one (it is left stopped):
.venv/bin/python ... --workspace-id ws_598f6937884ef269
```

Checks: health, create (or target) workspace, card text (proxy shown, no 未知), start → running, network summary resolved, screenshot bytes, session tab, warmup succeeded with items>0 and row/count agreement, detail page errors, cleanup. Writes the evidence directory and exits non-zero on any FAIL.

`scripts/verify_tiktok_warmup.py` only drives an existing workspace's warmup (login → start → execute → poll → capture → stop) and expects a logged-in profile.
