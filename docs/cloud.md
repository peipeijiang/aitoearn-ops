# Cloud Space（云工作区）

官网的「Cloud」是：**一个工作区 = 一个有持久登录态的浏览器**，加上一套脚本执行（Run script / Execution records / Schedules）和一把截图。这个模块把那条链路在本项目里实现，接口按官网的形状命名，脚本参数逐字节照抄官网（见 `app/presets/rpa_scripts.json`）。

## 三层

| 层 | 表 | 说明 |
|---|---|---|
| 工作区 | `cloud_spaces` | 一个工作区 = 一个持久 profile 目录 `data/cloud_spaces/<id>`。登录态存在 profile 里，重启不丢；换工作区 = 换账号身份 |
| 执行 | `cloud_executions` | 一次跑一条脚本。`queued → running → succeeded/failed/stopped`，结束时间与 `items_done/likes_done/error` 都落库，用来回答「昨天跑了什么」 |
| 排程 | `cloud_schedules` | `one_time`（跑完禁用）或 `cron`（5 字段，跑完推进下一次）。同一工作区有在飞执行时跳过，不叠加浏览器 |

`app/cloudspace.py` 是全部领域逻辑，`app/cloudspace_api.py` 只是 HTTP 外壳，`app/cloudspace.scheduler_loop` 每 60 秒扫一次到期排程（随 app 启动，不依赖 `OPS_WARMING_ENABLED`）。

## 接口

前缀 `/api/cloud-spaces`，与官网同名同义：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/rpa/scripts` | 三个脚本 + 参数 schema + 默认值（`runnable` 标出本机能不能跑） |
| GET | `/rpa/executions` | 全局执行记录，分页 |
| GET/POST | `` | 列出 / 新建工作区（`name`、`platform`、`proxy`、`viewport`、`home_url`） |
| GET | `/{id}` | 工作区详情 |
| POST | `/{id}/start` \| `/{id}/stop` | 起停浏览器；起失败把浏览器原话写进 `last_error` |
| GET | `/{id}/screenshot` | jpeg；没在跑就 409 |
| POST | `/{id}/rpa/executions` | 跑一条脚本，202；同一工作区已在飞则 409 |
| GET | `/{id}/rpa/executions` | 该工作区的执行记录 |
| GET/POST | `/{id}/rpa/schedules` | 排程列表 / 新建 |
| DELETE | `/rpa/schedules/{sid}` | 删排程 |

## 与官网的差异（写清楚，不假装对齐）

- **Facebook 两个脚本只存不跑**：`runnable=false`。本机没有 Facebook 的 DOM 驱动实现，接口照样返回 schema，但 `POST .../executions` 会落到 `platform_of()` 判定上——跑不了就是跑不了，不做「跑一半再说」。
- **没有 VNC/实时画面**：只有 `screenshot`。要看实时画面需要另做 WebRTC 通道。
- **单租户**：没有账号体系，整台机器属于一个运营者；一工作区一 profile、一工作区一出口由部署方保证（本机 v1 靠 `proxy` 字段，容器化路径见 `docker/Dockerfile.warming`）。
- **内容定向未接线**：`targetRules`/`excludedKeywords` 已经过 schema 校验并进库，但会话循环仍按「非目标」概率点赞，因为还没有实现页面内容打分。这一点在 `docs/specs/warming.md` 的「未决」里也记着。

## 页面

`GET /cloud`（`app/static/cloud.html` + `cloud.js` + `cloud.css`）按官网的骨架摆：左侧导航、中间是工作区画面、右侧是 Automation 面板（Run script / Execution records / Schedules 三页）。参数表单**由 `GET /rpa/scripts` 的 schema 现场生成**，所以官网改了默认值，这里不需要改前端；`runnable=false` 的脚本带「未接线」标记。

画面上是截图轮询（4 秒一张，`screenshot` 返回 jpeg），不是实时画面。按钮用的是项目原有的 `.primary-button` / `.ghost-button`，没有另起一套样式。

## 内容定向

`targetRules` / `excludedKeywords` 现在参与决策，规则语言在 [app/targeting.py](app/targeting.py)：大小写不敏感的子串匹配，四条可选条件（关键词 / 话题 / 作者用户名 / 作者展示名），`matchMode=any|all`；**空规则永远不匹配**（否则一次误存就把所有点赞抬到目标概率）。命中排除词则不点赞、连鼠标都不动。

信号来自页面：`item_signals()` 读当前条目的文案、话题、作者。选择器全是可选的——页面改版时退化成「没有信号、按非目标概率」，不会让会话崩掉。

## 实时画面

`GET /{id}/stream` 返回 `multipart/x-mixed-replace` 的 JPEG，浏览器 `<img>` 原生就能显示，页面不需要 WebSocket 或 canvas。

帧在发送前降到 1280 宽（Pillow，LANCZOS）再编码成 q45：1920 全尺寸约 **250 KB/s**，降完实测 **70 KB/s**（4 秒 277 KB / 10 帧）。

实现用**截图循环**（约 5 帧/秒）而不是 `Page.startScreencast`：CDP 只在页面真的产生新帧时才发图，页面静止（登录墙、暂停的 feed）时会**一帧都不发**——实测 cast 启动后 4 秒 0 帧。截图每次都强制重绘，任何页面都是活的，代价约 250 KB/s。

踩过的坑：把 `_last` 每次循环都 yield 会给端口灌水（6 秒 3 GB、150k 帧），现在按帧队列节奏走。

## 部署到腾讯云

官网那台机上 **GitHub 连不上**（`fatal: unable to access … SSL connection timeout`），所以 `git pull` 这条路不通，改成本机推：

```bash
rsync -az --exclude .git --exclude .venv --exclude __pycache__ --exclude data \
      ./ tencent-gpu:/home/gxwang9/AiToEarn/aitoearn-ops/
ssh tencent-gpu 'cd …/aitoearn-ops && docker compose build --no-cache && docker compose up -d --force-recreate'
```

三个坑，都踩过：

1. **不要加 `--delete`**：本地没有 `.env`，会把服务器上的删掉，`docker compose up` 直接报 `env file … not found`。丢了就从运行中的容器捞回来：`docker inspect <name> --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^(OPS_|AITOEARN_)' > .env`。
2. `git pull` 前要 `git config --global --add safe.directory <repo>`，否则报 dubious ownership，然后你以为 pull 成功了。
3. 宿主机 **8090 端口不是我们**（是 X-MinimaxH3），验证只能走 HTTPS：`curl -sk https://<host>:8080/ops/cloud`。

## 跑起来

```bash
# 本地
.venv/bin/python -m uvicorn app.main:app --port 8090

# 真浏览器冒烟（本地 fixture，不碰真账号）
.venv/bin/python scripts/smoke_cloudspace.py
```

冒烟走的就是 HTTP 层调的那几个函数：`create_space → start_space → screenshot → create_execution → run_execution → stop_space`。2026-12-07 的结果：截图 15,537 字节，执行 `succeeded`、`items_done=2`、`likes_done=0`。

同一台机器上还跑了一次**真站点**：headless Chromium 打开 `tiktok.com/foryou`（未登录），`POST .../rpa/executions` 跑 30 秒上限的 `tiktok-web-warmup`，结果 `succeeded / items_done=3 / likes_done=0`——说明工作区、脚本执行、记录落库这条链路对真站可用；未登录时页面能看、不能赞，正好落在「非目标概率」这一档。

## 冒烟抓到的两个真 bug（单测抓不到）

1. `screenshot` 读 `surface.page`，而 `PlaywrightWarmingSurface` 只暴露 `_page` → `AttributeError`。在 `app/warming_runner.py` 加了 `page` 属性（只为看，不给改）。
2. 点赞决策曾交给页面：`chance=0` 时 surface 仍可能点到赞。改成在循环里先 `script.decide_like(...)` 摇骰子，输了根本不碰鼠标；surface 只负责点。
3. 执行循环把 surface 的**散文结果**（`"scrolled 3x"`、`"skipped like"`、`"no like control on page"`）当失败计数，于是任何脚本跑 3 个动作后必然 `failed`。改成 `_outcome()` 归一化：`failed/error/空` → failed，`skipped/no …/not …` → skipped，其余 → done；并补了回归测试 `test_prose_outcomes_are_classified_not_counted_as_failures`。

## 测试

`tests/test_cloudspace.py`：cron 表达式与非法串、工作区状态机（`started_at` 只写一次）、执行在飞阻塞、`one_time` 只触发一次、`cron` 推进、假 surface 下点赞率取「非目标」档、连续失败 3 次终止、散文结果不算失败、HTTP 全端点。全仓 `185 passed / 1 skipped`。
