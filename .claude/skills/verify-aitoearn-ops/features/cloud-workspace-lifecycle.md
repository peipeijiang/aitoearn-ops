# Cloud workspace lifecycle

## Sub-features
- List workspaces as cards: name, account handle, login badge, exit/relay chips,
  today's runs, and the buttons 养号 / 画面 / 启动 / 代理 / 删除.
- Start a workspace: launches a persistent Chrome profile and loads the feed.
- Stop it: closes the browser but keeps the profile volume (`卷保留`).
- Screenshot: `GET /api/cloud-spaces/{id}/screenshot` (or the 画面 button).
- Live stream: `GET /api/cloud-spaces/{id}/stream` (multipart JPEG).

## How to get to it (user POV)
Open the console → 云工作区 (`/ops/cloud`). Each card is one account. 启动 turns
the card's badge to 运行中; 停止 reverses it.

## Driving it with Playwright
Cards are `#space-list .card`; the first card's buttons are found by role and
name (`get_by_role("button", name="启动", exact=True)`). API equivalents:
`POST /{id}/start`, `POST /{id}/stop`, `GET /{id}` for status. Poll the row —
startup takes 20–60 s because a browser has to boot under the workspace proxy.

## Gotchas
- A stopped workspace still shows `last_error` from its last failure; read
  `status` first, then decide whether the error is current.
- `status` goes `stopped → starting → running`; `starting` can last a minute on
  a cold profile. Do not treat `starting` as failure.
- `POST /{id}/start` on an already-running workspace returns 409, not 200.
