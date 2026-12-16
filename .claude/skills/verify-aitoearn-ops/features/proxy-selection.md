# Workspace proxy configuration

## Sub-features

Settings dialog `#workspace-dialog` proxy type: 默认网络 (`none`), 系统代理 (`{type:"proxy", id}` from the catalog), 外部代理 (`{type:"external", server:"http://host:port", username?, password?, relay?:{server,username?,password?}}`). 系统代理 catalog comes from `GET /api/cloud-spaces/proxies` (entries `batch-<hash>` with profile_id/name, testable via `POST /api/cloud-spaces/proxies/{id}/test`). 外部代理 fields sit in `#external-proxy-fields` with optional 中转代理 (HTTP/HTTPS/SOCKS5) shown as 已启用中转. Batch login rows carry 中转代理 + 出口代理 and create workspaces already configured.

## How to get to it (user POV)

Open a card' 设置 (or 开始启动), choose the proxy type, for 系统代理 pick 订阅来源 + 节点 and save; for 外部代理 fill host:port, credentials, optional relay; save and start.

## Driving it with Playwright / API

`PATCH /api/cloud-spaces/{id}` (or create with `proxy`) then `POST .../start`. Catalog: `GET /api/cloud-spaces/proxies`. `POST /api/cloud-spaces/{id}/egress` measures the live exit IP. Read `GET /api/cloud-spaces/{id}` → `network` (`exit_kind`: direct/system/external; `exit_label`; `relay`; `relay_mode` none/custom/delegated/unknown).

## Gotchas

- Password fields blank mean "keep stored"; clear the relay server to turn relay off.
- 中转 is meant for external proxies that only accept overseas IPs (e.g. residential proxy rejecting the Tencent Cloud IP): browser → relay → external proxy → target, bridged by the local proxy bridge at start.
- Legacy `pinned`/managed proxy records use the shared auth-proxy listeners 7901..7905; they depend on `/etc/aitoearn-proxy/config.yaml` listeners + proxy chain (SG-Resi-N + SG-Relay). `render_runtime_config` now preserves them when switching profiles.
- Errors surface as 400 "Invalid or unavailable workspace proxy. Check the network settings." or start 502 "Browser did not start. Check the workspace network and retry."
