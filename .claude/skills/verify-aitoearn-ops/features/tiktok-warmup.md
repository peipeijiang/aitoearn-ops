# TikTok warmup and execution report

## Sub-features

Scripts: `tiktok-web-warmup` (platform tiktok), `facebook-web-warmup` / reels (platform facebook). Detail page → 自动化 tab → 运行脚本 (schema-driven form from `GET /api/cloud-spaces/rpa/scripts`), 执行记录 (list + 详情 dialog with per-item rows, 统计, 运行参数), 排程. API: `POST /api/cloud-spaces/{id}/rpa/executions` `{script_id, params}`, `GET /api/cloud-spaces/{id}/rpa/executions?page=&pageSize=&status=`, `GET /api/cloud-spaces/{id}/rpa/executions/{execution_id}` (rows + stats), `POST .../{execution_id}/stop`.

## How to get to it (user POV)

Open a running (or stopped — execution starts the browser) workspace → 自动化 → 运行脚本 → fill parameters (defaults: feed for-you, maxVideos 15, maxDurationSeconds 900, maxLikes 3, watchDurationSeconds 8–28, transitionTimeoutSeconds 45, maxConsecutiveLoadFailures 3) → 开始执行 → read 执行记录.

## Driving it with Playwright / API

Short verification run: `{"script_id":"tiktok-web-warmup","params":{"feed":"for-you","maxDurationSeconds":150,"maxVideos":3,"maxLikes":1,"watchDurationSeconds":{"min":8,"max":14}}}` → 202 `{execution_id, status:"queued"}`. Poll detail until terminal. Success = `status=="succeeded"`, `items_done>0`, `len(items)==items_done`, `stats.source=="items"`.

## Gotchas

- Action bar (like button) mounts late (~55 s after load in containers); short watches count items as `not_likeable` and keep `likes_done` at 0 — that is normal, not a failure.
- `succeeded` with `items_done==0` proves nothing; treat as fail for browse proof.
- Like probability: 30% targeted / 6% non-target (empty targetRules ⇒ everyone non-target), capped by maxLikes; likes are not guaranteed on short runs.
- Login wall / captcha → `needs_login`, not failed; a fresh profile without sessionid normally still browses anonymously.
- Per-item `dwell_ms`, `likeable`, `liked`, `skipped_reason` (`not_likeable`, `max_likes_reached`, `already_liked`, `not_allowlisted`, `excluded`, `dice_miss`, `not_confirmed`).
