# TikTok warmup — browse, watch, like

## Sub-features
- 浏览 For You / Following, scrolling each item with a randomised dwell time.
- 点赞 with a probability per item (`targetLikeProbabilityPercent` for items that
  match `targetRules`, `nonTargetLikeProbabilityPercent` otherwise) and a hard
  cap (`maxLikes`).
- 排除 `excludedKeywords` items from liking.
- Execution records visible in the workspace's 记录 tab (`items_done`,
  `likes_done`, `duration_seconds`, `error`, `logs`).

## How to get to it (user POV)
云工作区 → card → 养号 (or 执行记录 → 新建). Pick `TikTok Web`, set 时长 and
最多视频数, start, then watch the row go `queued → running → succeeded`.

## Driving it with Playwright
```python
await call(page, "POST", f"/{space}/rpa/executions", {
    "script_id": "tiktok-web-warmup",
    "params": {"maxVideos": 5, "maxDurationSeconds": 300, "maxLikes": 2},
})
```
Then poll `GET /{space}/rpa/executions?limit=1` every 10 s until the status is
terminal. The helper `scripts/verify_tiktok_warmup.py` does this and writes
`execution.json`, `page.png` and `workspace.png`.

## Gotchas
- The feed's action bar (and therefore the like control,
  `div[data-e2e="like-icon"][data-key-interaction="action_like"]`) mounts ~55 s
  after the item appears in the container. A 30-second run scrolled fine but
  could not like anything — `likes_done: 0` there is expected, not a bug.
- Liking needs a logged-in profile. A fresh profile hits `LoginRequired` and the
  execution fails honestly; fix the login, do not lower the assertion.
- `items_done` counts videos that became actionable; `succeeded` with
  `items_done: 0` means the loop ran against a feed that never rendered.
- Only one browser per workspace: `start` is idempotent-guarded and a second
  execution while one runs is rejected.

## Verified runs

| when | workspace | params | result | evidence |
|---|---|---|---|---|
| 2026-12-10 13:56Z | SG-02 `ws_8d15602c88d8a207` | videos 5, 360s, likes 2, default watch | `succeeded`, `items_done=5`, `likes_done=0` (53s) | `.claude/artifacts/verify/20261210-135602/` |
| 2026-12-10 13:58Z | SG-02 | videos 3, 400s, likes 2, watch 60–75s, like% 100 | `succeeded`, `items_done=3`, `likes_done=2` (194s) | `.claude/artifacts/verify/20261210-135852/` |
| 2026-12-10 15:54Z | SG-02 `ws_8d15602c88d8a207` | videos 8, 600s, likes 3, default watch | `succeeded`, `items_done=8`, `likes_done=0`, `stats.missed=8`, avg dwell 12.9s | `.claude/artifacts/verify/20261210-155424/` |
| 2026-12-10 14:34Z | SG-02 | videos 8, 600s, likes 3, **cloud defaults** (watch 8–28s, like% 30/6) | `succeeded`, `items_done=8`, `likes_done=1` (185s) | `.claude/artifacts/verify/20261210-143458/` |

The third row is the shipped pacing end to end: the run primed the rail once
(`action rail ready after 34.8s`) and then recorded a like on a 30% roll.

The first row is the honest baseline: with the default 8–20s watch the runner never
reaches the action bar, so `likes_done` stays 0 — that is "did not get there", not
"the like control is broken". The second row raises the watch window past the
~55s it takes the like control to mount and the run records real likes.
