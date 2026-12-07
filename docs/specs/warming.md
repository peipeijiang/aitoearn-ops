# 账号养号（Warming）规格

状态：P0 已实现并跑通真浏览器冒烟；P0.5 行为层修复在本文档登记。2026-12-07。

## Problem Statement

自建的 AiToEarn 没有养号能力，官方云端有（Cloud Space + Account Automation）。官方的养号脚本只公开了**参数契约**（`GET /api/v1/cloud-spaces/rpa/scripts` 返回 inputSchema），执行步骤、选择器、节奏实现都在闭源服务里：公开镜像 `aitoearn/{web,server,channel,ai}` 全量解包后搜 `targetLikeProbability` / `tiktok-web-warmup` / `cloud-space` **零命中**，`aitoearn-server` 的模块清单里也没有 `cloud-space` 或 `rpa`。

因此目标不是“把官方脚本导出来”，而是：**按官方契约 + 可观测行为，在我们的部署里复刻等价能力**，并让每个参数、每次动作、每次失败都可追溯。

## Solution

一个账号 = 一个浏览器 profile = 一个出口地址。调度器按账号时区算日界，在时间窗内按冷却间隔投递会话；会话由词表里的原子动作组成（浏览/观看/点赞/搜索/暂停），每个动作落库后才执行下一个；点赞受内容定向与双层概率约束；登录墙、平台阻断、连续失败各自收敛到明确的终止原因。

明确不做的事写进词表而不是开关里：**关注、评论、私信、发布不存在的动作种类**，无法表达，也就无法被误开。

## 契约（唯一数值来源）

`app/data/rpa_scripts.json` 是官方响应原样落盘，`app/rpa_schema.py` 只读它：

| 字段 | 区间 | 默认 |
|---|---|---|
| `feed` | `for-you` \| `following` | `for-you` |
| `maxDurationSeconds` | 10–21600 | 180 |
| `maxVideos` / `maxItems` | 1–100 | 20 |
| `maxLikes` | 0–100 | 5 |
| `watchDurationSeconds` / `dwellDurationSeconds` | `{min,max}`，各 1–120 | 8–20 |
| `targetRules` | ≤30 条；`{name 1–50, matchMode any\|all, keywords/hashtags/authorHandles/authorDisplayNames 各 ≤30×100}` | `[]` |
| `excludedKeywords` | ≤30 | `[]` |
| `targetLikeProbabilityPercent` | 0–100 | 35 |
| `nonTargetLikeProbabilityPercent` | 0–100 | 5 |
| `transitionTimeoutSeconds` | 5–60 | 20 |
| `maxConsecutiveLoadFailures` | 1–5 | 2 |
| `likeContentTypes`（Facebook） | `reel\|video\|photo\|text\|link` | `["reel","video"]` |

校验只做 `type/enum/min/max/minLength/maxLength/maxItems/required`，**未知字段直接拒绝**（防止悄悄传了官方不认的参数还以为生效）。`True` 不当整数。

可执行性：只有 `RUNNABLE_PLATFORMS = ("tiktok",)`。Facebook 预设返回 `runnable: false`，因为它的落地页需要登录态与内容类型判定，尚未实现——不是“暂时关掉”。

## 数据模型

三张表 + 一张待加的明细表（`warming_seen` 属 P0.5）。

`warming_accounts`：`id, platform, handle, display_name, credential_ref, proxy_label, proxy_json, egress_json, search_terms_json, profile_seed, state(active|paused|retired), session_state(unknown|logged_in|logged_out), created_at, updated_at`。

`warming_plans`：`account_id(PK), sessions_per_day, session_min_seconds, session_max_seconds, window_start, window_end, cooldown_minutes, timezone, weights_json, updated_at`。

`warming_runs`：`id, account_id, status(queued|running|succeeded|failed|skipped|needs_login), trigger(scheduler|manual), scheduled_at, started_at, finished_at, skip_reason, error, actions_done, actions_failed, proxy_used`。

`warming_actions`：`id, run_id, seq, kind, params_json, outcome(done|failed|skipped), duration_ms, detail, created_at`，`UNIQUE(run_id, seq)`。

索引：`idx_warming_runs_account(account_id, scheduled_at DESC)`、`idx_warming_runs_status(status)`。

约束落在库里，不只在代码里：状态是 `CHECK` 枚举，run 已终态不能重启（重跑必是新行），一个账号同时只有一条非终态 run（`409 a session is already in flight`）。

## 动作词表

`ACTION_SPECS`（`app/warming.py`），边界即权限：

| kind | 参数边界 | 默认 | 权重 |
|---|---|---|---|
| `browse_feed` | scrolls 1–20；dwell 800–30000 / 800–60000 ms | 6 次、1.2–6 s | 40 |
| `watch` | seconds 3–180 | 15 | 35 |
| `like` | chance 0–1 | 0.15 | 15 |
| `search` | query 必填；dwell 1000–60000 ms | — | 5 |
| `pause` | seconds 5–300 | 25 | 5 |

## 会话算法

```
run = create_run(account, trigger)            # 落库，先有记录再有动作
deadline = min(now + plan.session_max_seconds, now + script.maxDurationSeconds)
for seq in 1..MAX_ACTIONS_PER_SESSION(60):
    if now > deadline: break
    kind, params = choose_action(weights, rng)
    record_action(run, seq, kind, params)      # 先写后做
    ok = surface.perform(kind, params)         # 单动作超时 90 s
    finish_action(seq, outcome, duration_ms)
    if not ok: failures += 1
    else: failures = 0
    if failures >= MAX_CONSECUTIVE_FAILURES(3): break
```

终止原因必须互斥且可解释：`succeeded`（正常到点）、`failed`（连续失败或异常）、`needs_login`（URL 路径段判定为登录路由）、`skipped`（计划层面的 `skip_reason`：不在时间窗 / 冷却未到 / 日上限已满 / 账号暂停）。

登录墙判定用**路径段相等**，不用子串：`/logged-in`、`/login.html` 曾被误判为登录墙，一次误判会静默结束整个会话。

## 编排

官方口径：单次 ≤180 s，日总时长 10–20 分钟，分 2–3 次。算术结论是 **4–6 次 × 180 s**。

| 阶段 | 日次数 | 单次 | 日总时长 | 赞上限 |
|---|---|---|---|---|
| 第 1–3 天 | 2 | 180 s | 6 min | 2 |
| 第 4–7 天 | 4 | 180 s | 12 min | 5 |
| 第 8 天起 | 4–6 | 180 s | 12–18 min | 5 |

代码现状（P0.5 待改）：`WarmingPlan` 默认 `sessions_per_day=2`、`session_min_seconds=240~600`、`cooldown_minutes=180`、`timezone=America/Mexico_City`。**单次时长与日次数都与契约冲突**，应改为 `4 / 180 / 120`，时区按账号实际出口落。

调度是一个 in-app asyncio 循环（`scheduler_loop`），间隔 `OPS_WARMING_INTERVAL_SECONDS`（60–86400，默认 900），每次最多 `OPS_WARMING_MAX_SESSIONS`（1–10，默认 3）个账号各跑一个会话。总开关 `OPS_WARMING_ENABLED` 默认 **false**。

## 环境隔离

- 一账号一 profile 目录（`<data>/warming_profiles/<account>`），Cookie 长期存活；
- 一个出口 IP 最多 3 个账号，第 4 个在 `create_account` 就被拒；
- 指纹按 profile 固定：locale / timezone / UA / Client Hints 由出口 IP 反查（`detect_egress`；`WARMING_EXPECTED_IP` 不一致时拒绝启动，避免“以为在别处”；
- `OPS_BROWSER_PROFILE`（macos|windows|linux）+ `OPS_BROWSER_LOCALE/TIMEZONE` 可覆盖；
- 容器内 Chromium 以 `--no-sandbox` 运行，容器本身是沙箱（只读 rootfs、drop caps、pids 限制）。

## 失败与收敛

| 情形 | 判定 | 结果 |
|---|---|---|
| 登录墙 | 路径段 ∈ {login, signin, auth} | `needs_login`，不再重试 |
| 平台阻断 / 验证 | 阻断页文本或 4xx | `failed`，`error` 记原始文案 |
| 单动作超时 | 90 s | 记 `failed`，连续 3 次结束 |
| 连续加载失败 | `maxConsecutiveLoadFailures` | 提前收工（`succeeded`，动作数少于预期） |
| 冷却未到 / 日上限 | 计划层 | `skipped` + `skip_reason` |

`run.actions_done / actions_failed` 是幂等计数，由动作表聚合，不靠内存累加。

## API

前缀 `/api/warming`：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/presets` | 三个官方预设 + `input_schema` + `defaults` + `runnable` |
| GET | `/accounts` | 账号列表（含 state / session_state / 最近 run） |
| POST | `/accounts` | 建账号（校验出口 IP 的 3 账号上限） |
| POST | `/accounts/{id}/proxy` | 绑定/更换代理 |
| PATCH | `/accounts/{id}` | 改 handle / display_name / search_terms / profile_seed |
| POST | `/accounts/{id}/state` | active / paused / retired |
| POST | `/accounts/{id}/run` | 手动跑一次（202，返回 `run_id`；在飞时 409） |
| GET | `/runs` | 运行列表（可按 `account_id` 过滤，默认 50 条） |
| GET | `/runs/{id}` | 单次运行 + 动作明细 |

## 部署

单容器拓扑（`compose.yml`）：uvicorn 监听 8090 → 主机 `127.0.0.1:8090` → nginx `8080→80` → `https://<host>:8080/ops`。

- 构建：`Dockerfile`（python:3.12-slim，腾讯云 pip/debian 镜像，`playwright install --with-deps chromium`，非 root 用户 `ops`）；
- 数据：`./data:/data`（sqlite + profiles），`shm_size: 2gb`（Chromium 需要）；
- 健康检查：`GET /api/health`，15 s 间隔；
- 网络：外部 `aitoearn-network`（要能解析 `aitoearn-server`）；
- 账号容器方案（`docker-compose.warming.yml` + `docker/Dockerfile.warming`）是扩容路径，一账号一容器一出口，P2 才接 worker。

## 验收

**单元**：schema 边界（含 `True` 不是整数）、未知字段拒绝、计划层跳过原因、登录墙路径段判定、动作参数边界、run 状态机不可复活。

**冒烟**：`scripts/smoke_warming_browser.py` 用真 Chromium + 本地 fixture 跑两条路径——feed 会话应 `succeeded done≥2`，登录墙应 `needs_login`。

**真账号 checklist**（每条都要人工看一遍 DOM 结果，不看日志）：
1. 会话结束时间 ≤ 180 s；
2. 点赞数 ≤ `maxLikes`，且只落在 `likeContentTypes` 允许的媒介；
3. 命中 `excludedKeywords` 的内容零点赞；
4. 同一条内容不在两次运行里被点赞两次（P0.5 依赖 `warming_seen`）；
5. 出口 IP 与绑定代理一致（`egress_json` 比对）。

## 未决（P0.5 登记）

1. `app/targeting.py`：`excludedKeywords` 优先、`matchMode any|all`、`#`/`@` 归一化——现在 35%/5% 是空转的；
2. 编排默认改 `4 × 180 s`、`cooldown 120`；
3. `warming_seen` 去重表（包括“已赞跳过”）；
4. dwell 分布加 20% × 1 s 长尾；
5. 间隔以“每 N 条”计而非秒；
6. 停滞看门狗：页面 60 s 无变化即结束会话。
