# Cloud workspace lifecycle and card display

## Sub-features

Cards (`浏览器管理` tab) list every workspace with status pill, account handle, login badge (已登录 / 未登录 / 未检测), platform, 配置出口 / 配置中转 / 上次实测出口, and per-card actions 打开工作区 / 画面 / 启动 / 设置 / 删除. Detail page shows `#space-title`, `#space-meta` (network summary), the live browser frame (`stream`, fallback `/screenshot`), tabs 浏览器画面 and 自动化. Single create `#new-workspace`, batch create `#batch-create-workspaces`, search `#cloud-browser-search`, tab 任务管理 for browser-check batches.

## How to get to it (user POV)

Log in at `/ops/cloud-space` (`#cloud-login`, username only), land on 浏览器管理. Click 打开工作区 on a card for the detail page. Use 启动 / 重新启动 / 停止工作区 (`#lifecycle`); 启动 first opens the workspace settings dialog, confirm to launch.

## Driving it with Playwright

- Card = `#space-list > *` (text contains name, 配置出口, 配置中转, 已登录). Screenshot the overview for proof.
- `POST /api/cloud-spaces` body `{name, platform:"tiktok", proxy:{...}}` → 201 workspace; `POST /api/cloud-spaces/{id}/start` → 200 `{status:"running"}` or 502 `"Browser did not start. Check the workspace network and retry."`.
- `GET /api/cloud-spaces/{id}` → status, `network` (exit_label, relay, relay_mode, binding_status, measured_egress), `login.state`.
- `GET /api/cloud-spaces/{id}/session` → tabs; `GET .../{id}/screenshot` → JPEG; `GET .../{id}/stream` → MJPEG.
- `POST /api/cloud-spaces/{id}/stop` → 200; `DELETE /api/cloud-spaces/{id}` archives.

## Gotchas

- Cards show 出口配置未知 / 中转配置未知 / 历史代理绑定无法解析 when the proxy binding cannot be resolved. Legacy batch workspaces (SG-01..05) point to shared mihomo listeners `http://aitoearn-auth-proxy:7901..7905`; if `config.yaml` lacks them (e.g. a proxy-profile switch overwrote it) start fails 502 and the card shows unknown. Fixed in app/proxy_profiles.py render_runtime_config (keeps listeners + dialer-proxy chain across profile switches).
- `#lifecycle` on a stopped workspace opens the start dialog, not a direct start — click through the dialog or call the API.
- Login badge comes from the profile's Chromium cookie DB (`sessionid` etc), not from the browser being open.
- Running a warmup needs Chrome (channel="chrome").
