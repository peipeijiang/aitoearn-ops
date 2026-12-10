# Batch account authorization

## Sub-features
- Paste a CSV of `username,password,2fa` rows; the server parses and validates
  per row (bad rows are reported with their line number).
- Queue authorization tasks; each opens a viewer browser the operator can watch
  and type into (verification codes, 2FA).
- Per-account proxy: `exit` (the site-facing proxy) and `relay` (the hop to it).
- Status model: `queued → running → needs_human → done|failed`, with
  `reason_code` and a hold period (`auto_hold_seconds` 90 s, `human_hold_seconds`
  1800 s) so a human has time before the viewer is closed.

## How to get to it (user POV)
`/ops` → 在线文档批量登录, paste rows, 开始登录. Each account becomes a card with
its state; 打开画面 attaches to the viewer to finish the challenge.

## Driving it with Playwright
`POST /api/batch-login` with `{items:[{username,password,2fa,...}]}`; poll
`GET /api/batch-login` and read `state`, `attention_reason`, `reason_code`.
Batch login and cloud workspaces are separate surfaces — a successful row here
does not create a workspace.

## Gotchas
- Authorization writes into the batch profile, not into
  `data/cloud_spaces/<id>`; a cloud workspace only sees the login when batch
  login provisioned it with that workspace id.
- `needs_human` is not a failure. Closing the viewer too early turns it into
  `expired`, which looks like a failure but is a timeout.
- Login from a mainland IP is refused by many exits; the workspace proxy chain
  must terminate outside the firewall or TikTok answers `Internal server error`.
