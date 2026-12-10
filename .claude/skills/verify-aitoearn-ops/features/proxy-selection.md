# Workspace proxy selection

## Sub-features
- Three modes: 默认代理 (container 直出), 系统代理 (a node from the Ops catalog),
  外部代理 (hand-written HTTP proxy, optionally relayed).
- 系统代理 picks a 节点来源 first (batch-login subscription, any clash
  subscription, a pasted YAML bundle, or 本机固定绑定) then a node.
- 测速 returns real latency for the selected node.
- 核验出口 IP asks the running workspace's browser where it actually exits.
- 本机固定绑定: the exit a workspace was provisioned with, kept as the first
  source even after switching to a subscription node.

## How to get to it (user POV)
云工作区 → card → 代理. Choose 系统代理, pick 节点来源 and 代理节点, 保存. The card
then reads e.g. `出口 新加坡 · 61.13.170.93` and `中转 SG-Relay`.

## Driving it with Playwright
Dialog is `#workspace-dialog`; fields are `select[name=proxy_type]`,
`select[name=proxy_source]`, `select[name=proxy_id]`; save by submitting
`#workspace-form`. Read back with `GET /api/cloud-spaces/{id}` → `network`
(`exit_label`, `relay_mode`, `exit`) and `pin`.

## Gotchas
- `proxy_source` and `proxy_id` are rebuilt from the catalog on every open; a
  value you set while the catalog is still loading is dropped. Wait for the
  source select to have more than one option.
- Saving 系统代理 on a pinned workspace does not erase the pin; that is the whole
  point of `pin_json`. `network.relay_mode` tells you which one is live.
- 测速 needs an enabled button: it stays disabled until a node is actually
  selected.
- The 外部代理 panel keeps saved credentials server-side; leaving 密码 blank
  means "unchanged", not "clear".
