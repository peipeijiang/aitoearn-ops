# 云工作区：登录、持久化与批量开通

目标。一个工作区就是一台带账号的机器。创建时就有稳定设备身份，登录后状态写进自己的 profile 目录，之后随时启停都还是同一台机器、同一个登录态。批量登录只是把「建工作区」和「登录」合并成一步。

范围。本文只讲工作区。AiToEarn 账号池的授权任务（batch-auto）仍按原状态机运行，工作区不参与「绑定」这一步。

## 1. 现状与差距

| 事实 | 位置 | 影响 |
| --- | --- | --- |
| 工作区打开即 `home_url`，未登录直接 `needs_login` | `app/warming_runner.py:268` | 未登录时不能养号，只能先登录 |
| 工作区没有登录动作 | `app/cloudspace_api.py` 路由表 | 登录只能人肉在画面里做，缺状态回写 |
| profile 目录已按工作区隔离 | `app/cloudspace.py:483` `data/cloud_spaces/<space_id>` | 登录态本来就持久，缺的是显式契约 |
| `build_profile` 无 identity | `app/browser_profile.py:242` | 所有工作区同一套指纹 |
| 语言/时区默认美区 | `app/cloudspace.py:496` | 与新加坡出口不匹配 |
| 5 个新加坡住宅代理直连 403 | 实测 | 必须经 SG 节点中转 |

## 2. 领域模型

```
Workspace
  id            ws_xxx            创建即存在，指纹种子来源
  identity      = id              只读；决定设备模板，不随账号变化
  account       @handle | ''      登录成功后写入，仅展示与脚本过滤
  login_state   unknown|ok|expired
  proxy         中转端口 | 统一出口 | 自定义
  profile_dir   data/cloud_spaces/<id>   登录态的唯一边界
  status        stopped|starting|running|needs_login
```

三条不变量。

1. 设备身份在创建时确定，之后不可改。换设备等于删工作区重建。
2. 登录态只存在于 profile 目录。删目录等于登出，停浏览器不等于登出。
3. 启停是幂等的。Stop 写入 `stopped`，Start 复用同一目录，重复调用不产生第二个浏览器。

## 3. 数据模型改动

`cloud_spaces` 新增三列，均为幂等迁移（`ALTER TABLE ... ADD COLUMN`）。

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `identity` | TEXT | 默认等于 `id`，创建时写入 |
| `account` | TEXT | 登录后探测到的 handle，可为空 |
| `login_state` | TEXT | `unknown` / `ok` / `expired`，默认 `unknown` |
| `last_login_at` | TEXT | 最近一次确认登录的时间 |

`status` 增补 `needs_login`，用于 Start 时探测到登录墙。

## 4. 指纹与网络

指纹。`build_profile(version, environ, identity=identity)`，平台按 `seed % 10 < 6` 取 macOS，其余 Windows；模板见 `_DEVICE_VARIANTS`（5 macOS + 5 Windows）。同一 `identity` 在任何机器、任何时间重建都是同一台设备。

网络。默认新加坡。

```
OPS_CLOUD_LOCALE=en-SG
OPS_CLOUD_TIMEZONE=Asia/Singapore
home_url=https://www.tiktok.com/foryou
```

代理。住宅代理全部经中转，浏览器只连本机 listener。

```
mihomo: proxies:
  - {name: SG-Resi-1, type: http, server: <IP>, port: 443,
     username: <user>, password: <pass>, dialer-proxy: <SG 节点>}
listeners:
  - {name: cloud-1, type: http, listen: 0.0.0.0, port: 7901, proxy: SG-Resi-1}
```

工作区 `proxy` 存 `{type: external, server: http://172.18.0.10:7901}`。一个账号固定一个端口，不共享。

## 5. 流程

### A 手动创建（无账号）

1. 创建，填名字、平台、代理。返回卡片显示设备摘要（平台 · 分辨率 · GPU · 核数）。
2. Start 打开浏览器，停在登录页。画面走 `/{id}/stream`，键盘与点击走 `/{id}/input`（已有）。
3. 人完成登录。cookie 落进 `profile_dir`。
4. Stop。再次 Start 直接进入 For You。
5. 需要跑脚本时点 Run script，`tiktok-web-warmup` 检测到已登录即开跑。

登录状态探测。Start 完成后与每次脚本开始前，读一次页面判定。

```
登录墙 (is_login_path) -> status=needs_login, login_state=expired
头像/For You 出现       -> status=running, login_state=ok, account=<handle>
```

### B 批量登录顺带建工作区（可选开关）

表格底部勾选「同时创建云工作区」。每条 entry。

1. `create_space(name=预期用户名, proxy=该行端口)` 得到 `ws_xxx`。
2. 授权任务的 `profile_dir` 指向 `data/cloud_spaces/ws_xxx`。
3. 走登录 → 2FA → 同意页。成功后任务 `completed`，工作区 `login_state=ok`。
4. 不删 profile。任务记录与工作区互不影响，工作区就是那台已登录的机器。

失败时保留工作区，`login_state=unknown`，重试复用同一目录，不新建工作区。

注意。这里的「完成」只表示登录成功。是否把该 TikTok 账号登记进 AiToEarn 账号池，由原有授权流程决定，工作区不参与。

## 6. API 变更

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/cloud-spaces` | 增 `identity`（可选，默认 id） |
| PATCH | `/api/cloud-spaces/{id}` | 允许改 `account`，不允许改 `identity` |
| POST | `/api/cloud-spaces/{id}/check-login` | 读页面判定登录态并回写 |
| GET | `/api/cloud-spaces/{id}/session` | 增 `login_state`、`account`、`identity` |

`start` 返回 409 `login_required` 时前端提示「这台机器还没登录，点画面完成登录」。

## 7. 前端

- 列表卡片加两行。设备摘要、登录状态（已登录 @handle / 未登录 / 登录已失效）。
- 工作区详情右侧 Automation 面板顶部加「登录」区块，显示状态与 `check-login` 按钮。
- 未登录时 Start 的提示从「授权环境…」改成「在这台机器上登录一次，之后就不用再登」。

## 8. 迁移

1. 加列，默认 `identity=id`。
2. 存量工作区 `login_state=unknown`，首次 Start 探测后回填。
3. 老 profile 目录不动，登录态天然可用。

## 9. 验收

每条都可在真机复现。

1. 建 5 个工作区，`identity` 互不相同，设备摘要有 macOS 也有 Windows。
2. 同一工作区停启 3 次，UA、屏幕、canvas 哈希不变（页面 `navigator.userAgent` 与 WebGL renderer 对比）。
3. 手动登录一次，Stop/Start 后直接是 For You，不需要再登。
4. 5 个代理端口各自返回不同新加坡 IP（`curl -x http://172.18.0.10:790X https://ipinfo.io/ip`）。
5. 未登录工作区跑 `tiktok-web-warmup` 返回 `needs_login` 而不是 `failed`。
6. 批量 5 条 → 5 个 completed、5 个 `login_state=ok` 的工作区。

## 9.1 养号节奏与首屏动作栏

`tiktok-web-warmup` 的默认节奏按「像人一样刷」定：`maxVideos=15`、`maxDurationSeconds=900`、单条停留 `watchDurationSeconds={min:8,max:28}`、`maxLikes=3`、目标视频点赞率 30%、非目标 6%、`transitionTimeoutSeconds=45`。

原因是实测出来的，不是拍脑袋：冷启动经住宅出口时，TikTok 的右侧动作栏（点赞/评论/收藏）约在 **55 秒**后才挂载，8–28 秒的停留永远走不到它，于是每条都判 `likeable=False`，`likes_done` 恒为 0。

现在 `drive()` 在第一条视频上做一次预热：`_prime_actions()` 轮询 `feed.read()`，直到 `item.likeable` 为真才继续，预算 `min(70s, 首条预算, 剩余-60s)`，并且只在剩余时间 > 120 秒时启用（短时验证不会被预热拖死）。日志里会出现 `action rail ready after 58.3s`。

证据（SG-02，2026-12-10）：3 条 / 400 秒 / 停留 60–75 秒 → `items_done=3`、`likes_done=2`；同一工作区 5 条 / 360 秒 / 8–20 秒停留 → `items_done=5`、`likes_done=0`。差别只在有没有走到动作栏。

## 9.2 每次 run 的逐条记录

一次养号 run 的「看了什么、为什么没赞」存在 `cloud_execution_items`，一次浏览一行，**看一条写一条**（`drive()` 的 `record` 回调），所以 run 被停止、取消或中途失败时，已经看过的行仍然在库里。

| 列 | 类型 | 含义 |
| --- | --- | --- |
| `id` | INTEGER PK | 自增主键 |
| `execution_id` | TEXT | 对应的 `cloud_executions.id` |
| `seq` | INTEGER | 本次 run 内的序号，从 1 开始 |
| `item_key` | TEXT | 信息流条目的稳定 key（去重用） |
| `author` | TEXT | 作者 handle，缺失时取显示名 |
| `text` | TEXT | 文案，截断到 200 字 |
| `dwell_ms` | INTEGER | 实际停留毫秒 |
| `likeable` | INTEGER | 动作栏是否就绪（0/1） |
| `liked` | INTEGER | 是否确认点赞（0/1） |
| `skipped_reason` | TEXT | 未点赞原因；`liked=1` 时为 NULL |

索引 `idx_cloud_exec_item_seq` 建在 `(execution_id, seq)` 上（唯一）。

`skipped_reason` 只有这 7 个取值，按 `drive()` 的判断顺序：

| 取值 | 含义 |
| --- | --- |
| `not_likeable` | 动作栏没挂载（骨架屏、广告、LIVE 卡片） |
| `max_likes_reached` | 已达本次 `maxLikes` 上限（`maxLikes=0` 时每条都是它） |
| `already_liked` | 控件已经是已赞状态，或读不到可赞状态 |
| `not_allowlisted` | `likeContentTypes` 不覆盖该条目类型 |
| `excluded` | 命中 `excludedKeywords` 被排除 |
| `dice_miss` | 点赞概率没过 |
| `not_confirmed` | 点击了但没确认成功，或控件点不动；自动播放跳走也算这一条 |

**行是唯一事实源**：`cloud_executions.items_done` / `likes_done` 在 `_finish` 时按行数写（`items_done = COUNT(*)`，`likes_done = SUM(liked)`），不另设计数列；平均停留和未命中数在读取时从行算。

接口 `GET /api/cloud-spaces/{space_id}/rpa/executions/{execution_id}` 在原有字段上多两项，列表接口不带：

```json
{
  "items": [
    {"seq": 1, "author": "@roaster", "text": "coffee tasting", "dwell_ms": 18400,
     "likeable": true, "liked": true, "skipped_reason": null},
    {"seq": 2, "author": "@other", "text": "bread baking", "dwell_ms": 9100,
     "likeable": true, "liked": false, "skipped_reason": "dice_miss"}
  ],
  "stats": {"watched": 2, "liked": 1, "avg_dwell_ms": 13750, "missed": 1}
}
```

`watched` 是行数，`missed` 是 `likeable=1` 且 `liked=0` 的行数。历史卡片直接用 `items_done` / `likes_done` 显示「浏览 N 条 · 点赞 M 个」，详情弹窗展开逐条明细。

## 10. 分阶段

| 阶段 | 内容 | 验收 | 风险 |
| --- | --- | --- | --- |
| P0 | mihomo 中转 5 端口 | 5 个不同 SG IP | 需重启 mihomo |
| P1 | identity 列 + build_profile 接线 | 5 个不同设备摘要 | 无 |
| P2 | 新加坡默认 | 时区语言为 SG | 无 |
| P3 | 登录态探测与 needs_login | 验收 3、5 | 探测误判 |
| P4 | 批量建工作区 | 验收 6 | 与授权任务耦合 |
| P5 | 前端卡片与提示 | 验收 1、3 | 无 |

P0 是唯一需要停容器的动作。P1 到 P3 可独立上线，互不阻塞。

## 11. 已知坑

- 进程被 kill 会留下 `SingletonLock`，下次启动静默等待。启动前清理，规则见 `app/warming_runner.py` 的 `_clear_stale_profile_lock`。
- 每个 Chromium 约 600 MB。5 个工作区同时在线约 3 GB，按机器余量控制并发。
- 停浏览器不等于登出。只有删 profile 目录才是登出，这个动作要二次确认。
- 住宅代理的 443 端口需实测是 HTTP CONNECT 还是 SOCKS，决定 listener 类型。
