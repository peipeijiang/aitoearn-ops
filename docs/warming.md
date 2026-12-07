# 养号（account warming）

本地部署版 AiToEarn 缺的那一层：一个已完成授权的账号，按自己的节奏每天自动"看起来像个人在用"。

## 它做什么

只做平台允许的最轻动作，登记在 `app/warming.py` 的 `ACTION_SPECS` 里，**不可扩展成别的动作**：

| 动作 | 参数（括号内为默认） | 说明 |
|---|---|---|
| `browse_feed` | `scrolls`(6) `dwell_min_ms`(1200) `dwell_max_ms`(6000) | 上下滑 feed，每滑一次停 1.2–6 秒 |
| `watch` | `seconds`(15) | 停在一个视频上，±25% 抖动 |
| `like` | `chance`(0.15) | 按概率点赞 |
| `search` | `query` | 搜索词，**必须由账号配置提供**，没有就不参与抽取 |
| `pause` | `seconds`(25) | 什么都不做，又不能不做事 |

关注、评论、私信、发布**不在词表里**，因此不可表达——这是设计上的硬约束，不是漏掉的开关。厂商文档自己的结论也是：短时集中关注、私信、改资料才是风控触发点。

## 节奏从哪来

数值对齐厂商公开的养号说明，不是拍脑袋：

- 每天 2 次会话、每次 5–10 分钟（`sessions_per_day=2`、`session_min/max_seconds=300/600`）→ 每天 10–20 分钟，落在文档给的 10–20 min/天区间内；
- 点赞 15%（文档：每 10 条点 1–2 次）；
- 窗口 09:00–23:00 账号本地时间，冷却 180 分钟，按账号时区算"当天"；
- **同一出口 IP 最多 3 个账号**（`MAX_ACCOUNTS_PER_PROXY`），第 4 个直接拒绝——文档明确写了这条，且是连锁封号最快的路径。

官方没公布"每次会话动作数"和"间隔秒数"，这两项是本实现自己的选择，改了不影响其它约束。

## 会话的生命周期

```
queued → running → succeeded | failed | needs_login | skipped
```

`app/warming_store.py` 里 `RUN_TRANSITIONS` 白名单控制迁移。已结束的 run 不能被重新开始（`start_run` 抛 `ValueError`），所以"重跑"永远是新建一条 run，审计链不会断。

判定是否该开新会话（`app/warming.decide_due`）按顺序返回原因：`paused` → `retired` → `in_flight` → `outside_window` → `daily_cap` → `cooldown` → `due`。API 把这串原因直接吐给前端，所以"这个号为什么今天没动"是可解释的，不需要翻日志。

## 失败怎么收敛

- 打开就撞登录墙 → `needs_login`，并把账号 `session_state` 置为 `logged_out`，不再重试到天荒地老；
- 单个动作超时 90 秒即算失败，连续 3 次失败结束会话 → `failed`，原因写进 `error`；
- 每个动作在下一个动作开始**之前**落库，崩在中间也能看出做到哪一步。

## 运营接口

`GET /api/warming/accounts` 返回账号 + `due` + `due_reason`；`PATCH /api/warming/accounts/{id}` 改计划；`POST .../state` 挂起/恢复；`POST .../run` 手动跑一次（异步，返回 `run_id`）；`GET /api/warming/runs` 与 `.../runs/{run_id}` 看历史与逐步动作。

环境变量：

| 变量 | 默认 | 作用 |
|---|---|---|
| `OPS_WARMING_ENABLED` | `0` | 打开后台调度循环；关闭时手动 run 仍可用 |
| `OPS_WARMING_INTERVAL_SECONDS` | `900` | 调度 tick 间隔（最小 60） |
| `OPS_WARMING_MAX_SESSIONS` | `3` | 每个 tick 最多开几个会话 |

**默认关闭**是有意的：一次会话会打开真浏览器、用真账号。

## 身份隔离

每个账号一个持久化配置目录 `data/warming_profiles/<account_id>/`，Cookie、localStorage 存在里面，所以授权一次之后不需要再登；浏览器指纹来自 `app/browser_profile.py`，与授权器同源，保证"同一账号永远是同一台机器、同一个时区语言"。

## 验证

```bash
.venv/bin/python -m pytest tests/test_warming*.py -q     # 域、状态机、循环、API
.venv/bin/python scripts/smoke_warming_browser.py        # 真 Chromium 跑通两条路径
```

冒烟脚本用本地 fixture 页面，不碰真实账号：一条正常 feed 会话（验证滚动/停留/点赞与落库），一条登录墙（验证必须报 `needs_login` 而不是假装成功）。

## 官方预设与养号原理（2026-12-07 实测，不是推测）

### 证据从哪来

| 证据 | 获取方式 | 落到哪 |
|---|---|---|
| 三个脚本的完整参数 schema（含默认值、区间、字段说明） | 登录态下 `GET /api/v1/cloud-spaces/rpa/scripts` | [app/data/rpa_scripts.json](../app/data/rpa_scripts.json)（原样保存） |
| 工作区对象 | `GET /api/v1/cloud-spaces/{id}` | `viewport 1920x1080`、`proxy {type:none}`、`timeoutSeconds 3600`、`status stopped` |
| 面板字段与默认值 | 在线点开 Run limits / Content targeting / Advanced strategy 读 DOM | 与 schema 默认值逐项一致 |
| 官方运营口径 | 官方文档《云工作区》 | 一账号一工作区、固定网络/时区/语言、前期低频、外部代理仅 HTTP、15–360 分钟会话 |

### 脚本到底做什么（schema 描述直接给出的五步）

1. 打开信息流：TikTok `for-you` 或 `following`；Facebook Home 或 Reels；
2. 逐条消费，最多 `maxVideos`/`maxItems` 条，每条随机停留 `watchDurationSeconds`/`dwellDurationSeconds`（默认 8–20 s）；
3. 每条按概率决定点赞：命中目标规则用 `targetLikeProbabilityPercent`，否则 `nonTargetLikeProbabilityPercent`；累计不超过 `maxLikes` 次**确认成功**的赞；命中 `excludedKeywords` 一律不点；Facebook Home 还受 `likeContentTypes` 限制（默认只赞 reel/video）；
4. 连续 `maxConsecutiveLoadFailures`（默认 2）条渲染失败就收工，每条最多等 `transitionTimeoutSeconds`（默认 20 s）；
5. 到 `maxDurationSeconds`（默认 180 s）无条件结束。

**schema 里没有关注、评论、私信、发布任何一步。** 所以"养号"在官方产品里的实现只有一件事：**按人类节奏消费内容**，而不是"模拟一个粉丝"。这一点必须先说清，否则后面所有参数都会被理解错。

### 为什么这件事可能有用（分清"已证"与"未知"）

- **可观测（已证）**：平台侧的输入只有你发出的请求——看了几条、每条停多久、点了几个赞、从哪个 IP/设备/时区来、什么时间活跃。官方脚本调的就是这几个量，说明厂商认为可调的就是这几个量。
- **合理推断（未证实）**：新账号处在冷启动，推荐与风控都会先看"行为分布像不像真人"。养号的目标是把分布推向真人：停留时长有方差、点赞率低而稳定、活跃时段集中在人的作息、设备与网络长期不变。
- **不知道（不要编）**：平台具体的信誉分公式、阈值、以及"养 14 天是否真能提高播放"没有任何公开证据。官方文档自己也只给"7–14 天""10–20 分钟/天"这类经验值，且不同章节给的强度互相矛盾（10–20 min 分 2–3 次 / 7 天内 15–20 min 分 1–2 次 / 日常 10–15 min）。我们不把它当公式，只当区间。

因此我们系统的目标不是"骗过风控"，而是**让自动化产生的行为分布落在官方推荐的区间里，并且可解释、可回滚**。

### 我们上一版的错（已改）

| 错 | 真相 |
|---|---|
| `feed` 取值写成 `for_you` | schema 是 `for-you` / `following` |
| 把 180 s 当成运行时长上限 | 180 是**默认值**，schema 允许 10–21600 s |
| `transitionTimeoutSeconds` 自定 2–120 | schema 是 5–60 |
| `maxConsecutiveLoadFailures` 自定 1–10 | schema 是 1–5 |
| 没有内容定向模型 | 有：`targetRules`（≤30 条，每条含 name/matchMode/关键词/话题/作者名，单类目 ≤30 项）+ `excludedKeywords`（≤30） |
| 只有 `maxItems` | TikTok 叫 `maxVideos`，Facebook 叫 `maxItems`；Facebook Home 另有 `likeContentTypes` |
| 点赞当配额 | 是概率 × 上限：先看是否命中目标规则 → 掷 `35%`/`5%` → 再受 `maxLikes` 与排除词约束 |

现在这些数字全部来自 [app/data/rpa_scripts.json](../app/data/rpa_scripts.json)，[app/rpa_schema.py](../app/rpa_schema.py) 只做校验（区间、枚举、长度、必填、未知字段一律拒绝），[app/automations.py](../app/automations.py) 只做映射。**要改数值就改 JSON，测试会盯着你和官方是否还一致。**

### 与官方仍有差距的三点

1. Facebook 两张卡我们跑不了：`automations.RUNNABLE_PLATFORMS = ("tiktok",)`，`require_runnable()` 直接抛错，`/api/warming/presets` 把 `runnable` 标成 false。
2. 内容定向规则还没有落库：`WarmingScript.runner_params()` 已经把 `target_rules`/`excluded_keywords` 交给 runner，但 runner 尚未实现"按规则判定是否目标内容"。
3. 官方的 `Schedules`（One-time / Cron）我们对应 `RUN_TRIGGERS = (scheduler, manual)`，但还没有"一次性定时"这一档。
