# 云工作区 v2 设计：账号一个容器，网络一套订阅

## 目标

把「云工作区」从"服务器里开一个浏览器窗口"改成"**每个账号一个容器**"，网络出口从"系统代理 / 外部代理二选一"改成一套像订阅客户端那样的东西：订阅来源、规则模式、节点测速，批量登录直接落在这个体系上。卡片上要看得到账号、登录时间、出口和状态。

最小改动的一句话：删掉右上角那个只读的「系统代理」弹窗，把网络选项收敛成「直连 / 订阅节点」，把每个工作区的浏览器进程搬进它自己的容器。

## 现在的问题（按实测）

| 现象 | 根因 |
| --- | --- |
| 右上角「系统代理」点了只能看列表 | 它打开的是 `#proxy-dialog`，只读展示 `available-proxies`，真正能选的入口在编辑面板里，属于重复入口 |
| 一个工作区的浏览器退出后 cookie 还在，但进程和宿主机共享内存与 CPU | 浏览器起在 ops 主进程里，profile 只在磁盘上隔离，运行期没有隔离 |
| 批量登录与工作区是两套状态机 | 批量任务写 profile，工作区自己再起浏览器，两边抢同一个目录只能靠"先停止再登录"的人为约定 |
| 卡片只有一个名称、状态、会话时长 | 没有账号、登录时间、出口节点这些用户第一眼要的信息 |

## 领域模型

工作区是一个有生命周期的东西，状态只能沿一条线走：

```
provisioning → stopped → starting → logging_in ─┬→ needs_human → logging_in
                                                ├→ ready（已登录，可养号）
                                                └→ failed（带 error_code）
ready → warming → ready
任意状态 → stopping → stopped
```

`account_handle` 只在 `logged_in_at` 有值时才有意义，两个字段一起写；`needs_human` 必须带 `reason_code`（验证码 / 2FA / 密码错误 / 平台拦截），否则卡片没法给出下一步动作。

`cloud_spaces` 增列（一张表够，不为容器单开表，1:1 关系硬塞进去更省）：

```sql
ALTER TABLE cloud_spaces ADD COLUMN account_handle TEXT NOT NULL DEFAULT '';
ALTER TABLE cloud_spaces ADD COLUMN logged_in_at TEXT;
ALTER TABLE cloud_spaces ADD COLUMN container_id TEXT NOT NULL DEFAULT '';
ALTER TABLE cloud_spaces ADD COLUMN container_port INTEGER NOT NULL DEFAULT 0;
ALTER TABLE cloud_spaces ADD COLUMN image_digest TEXT NOT NULL DEFAULT '';
ALTER TABLE cloud_spaces ADD COLUMN egress_json TEXT NOT NULL DEFAULT '{}';
-- {"mode":"node","profile_id":"...","node":"2x专线-新加坡-1","relay":"http://…:7906","delay_ms":180}
ALTER TABLE cloud_spaces ADD COLUMN last_action_at TEXT;
ALTER TABLE cloud_spaces ADD COLUMN reason_code TEXT NOT NULL DEFAULT '';
-- login_required | captcha | two_factor | password_rejected | platform_blocked | container_failed
```

标签不落库，从状态派生：`已登录 / 待验证 / 需要 2FA / 正在养号 / 已停止 / 出口异常`。落库的标签迟早和状态打架。

## 容器方案

每账号一个容器，镜像里跑浏览器，ops 只做编排。

```
镜像 ops-browser:<digest>
  chromium + playwright + agent.py
  agent.py 暴露：CDP 9222 · GET /health · GET /screenshot · GET /stream · POST /login · POST /action
容器启动：
  docker run -d --name ops-ws-<space_id> \
    -v /data/cloud_spaces/<space_id>:/profile \
    --network aitoearn_default \
    -e OPS_EGRESS='http://aitoearn-auth-proxy:7906' \
    --shm-size=1g --memory=1.5g --cpus=1 \
    ops-browser:<digest> --profile /profile --egress "$OPS_EGRESS"
```

四个决定和理由：

1. **登录动作在容器里跑，ops 只看流**。密码和 2FA 种子不出容器，ops 只发 `POST /login {login, password, totp}`，容器自己驱动表单，把 `screenshot` 和状态推回来。中间任何一次网络抖动都不会让凭据在进程间多传一遍。
2. **CDP 只绑 127.0.0.1 的随机端口**，通过 `docker port` 解析后由 ops 代理给 viewer；不暴露到公网，也不给容器开 host 网络。
3. **profile 是卷，容器是耗材**。容器退出、重建、换镜像，登录态都在 `/data/cloud_spaces/<id>`。`stop` 只 `docker rm -f`，不删卷。
4. **并发上限 4，超出排队**。Chromium 一个 400–600 MB，按 1.5 G 配额算，8 G 机器最多 4 个同时在线，第 5 个进 `queued`，卡片显示排队位次。

失败回滚：容器起不来 → `failed / container_failed`，卷保留；镜像拉取失败 → 不写 `container_id`；健康检查 3 次不过 → 重建一次，再失败就停手报错，不无限重启。

## 网络：订阅、规则、测速

去掉右上角按钮，也去掉「系统代理」这个说法。编辑工作区的网络区只有三种出口，横排单选：

| 出口 | 说明 |
| --- | --- |
| 直连 | 走服务器默认出口，仅用于调试 |
| 订阅节点（默认） | 从 Ops 订阅里选来源和节点，带延迟徽标 |
| 自定义 HTTP | 手填 `http://host:port`，折叠在"更多"里 |

订阅节点面板（复刻截图里的交互）：

```
出口  ◉ 直连   ○ 订阅节点   ○ 自定义 HTTP
────────────────────────────────────────
模式      [规则] [全局] [直连] [自定义]        ← 与订阅的分流规则一致
订阅来源  [三毛机场·批量登录  4 节点 ▾]  刷新列表
代理节点  [2x专线-新加坡-1        ▾]  [测速]
节点表    复选框 · 节点名 · 地区 · 延迟 · 最近测速 · 操作
          [全部测速]  [批量测速 选中]  [全选 70 项]
```

- 测速 = 真实连一次 TikTok 的 `favicon.ico`，不是只做 TCP 握手。返回 `delay_ms` 或 `unreachable`，失败给原因（超时 / TLS / 被拒），否则"180 ms 但打不开站"这种数字会骗人。
- 模式只影响容器内的分流：`规则` 走订阅自带的规则集，`全局` 全部走选中节点，`直连` 绕过，`自定义` 允许按域名覆盖——和订阅客户端语义一致，用户不用学第二套。
- 每个容器一套出口：mihomo 按节点开一个监听端口（`7901+`），容器 `HTTP_PROXY` 指向它；切换节点 = 换端口重建容器，profile 不动。

## 页面设计

### 云工作区（主页面）

```
┌ 云工作区                                   [批量登录]  [创建新工作区] ┐
│ 为每个平台账号保留独立容器、登录状态和网络出口                          │
│ [全部 6] [已登录 3] [待验证 1] [已停止 2]        🔍 搜索账号            │
├────────────────────────────────────────────────────────────────────┤
│ ┌──────────────────────┐ ┌──────────────────────┐                  │
│ │ SG-01      ● 运行中   │ │ SG-02      ● 待验证   │                  │
│ │ @fqlrxbsadtfw         │ │ 未登录                │                  │
│ │ 登录 12-09 14:32      │ │ 登录 —                │                  │
│ │ 出口 新加坡-1 · 180ms │ │ 出口 新加坡-2 · 210ms │                  │
│ │ 容器 ops-ws-…c941     │ │ 容器 —                │                  │
│ │ [养号] [画面] [停止]  │ │ [登录] [画面] [停止]  │                  │
│ └──────────────────────┘ └──────────────────────┘                  │
└────────────────────────────────────────────────────────────────────┘
```

卡片字段就六个：名称+状态、账号、登录时间、出口+延迟、容器短 ID+运行时长、主操作。标签只放状态派生出来的那几种，不再塞"TikTok"这种全局已知信息。

主操作随状态变：`stopped → 启动`，`ready → 养号 / 画面`，`needs_human → 继续登录`，`warming → 停止养号`。

### 编辑工作区

左侧基本信息（名称、平台、会话时长、启动时打开地址），右侧网络（上面的出口面板），底部「保存并重启容器」——改出口必然要重建容器，文案直接说清楚，不让用户以为立刻生效。

### 批量登录

不再是独立页面，是工作区页右上角的一个向导，三步：

1. 选账号：粘贴 CSV 或勾选已有工作区；每行自动分配一个空工作区（没空的就新建，命名规则 `账号首字母-序号`）。
2. 选出口：沿用某个工作区的出口，或整批指定一个订阅节点；预览每行的延迟。
3. 执行：每行一个容器，状态实时回流到卡片；失败的停在卡片上，不阻塞其他行。

## API 变更

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/cloud-spaces` | 卡片字段：`account_handle`、`logged_in_at`、`egress`、`container`、`reason_code` |
| POST | `/api/cloud-spaces/{id}/container` | 确保容器存在并启动（幂等） |
| DELETE | `/api/cloud-spaces/{id}/container` | 停并删容器，保留卷 |
| POST | `/api/cloud-spaces/{id}/login` | 在容器内登录；返回任务 id 与流地址 |
| GET | `/api/cloud-spaces/{id}/stream` | 复用现有实现，源改成容器 CDP |
| GET | `/api/egress/profiles` | 订阅来源与节点数（复用 proxy_profiles） |
| GET | `/api/egress/profiles/{id}/nodes` | 节点列表与上次延迟 |
| POST | `/api/egress/test` | 单节点或批量测速 |
| POST | `/api/cloud-spaces/batch-login` | 批量，返回每行的 space 与任务 |

删掉：`GET /api/cloud-spaces/proxies`（只读列表，页面已不再需要）、`#proxy-dialog`。

## 分阶段

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| P0 | 删右上角按钮与只读弹窗；卡片改版（账号、登录时间、出口、容器、标签） | 卡片信息齐全，无重复入口 |
| P1 | 出口面板：订阅来源、节点、模式、单点/批量测速 | 测速数字与实际打开 TikTok 一致 |
| P2 | 容器化：镜像、agent、卷、CDP 代理，先灰度 1 个账号 | 该账号登录态重启 ops 后仍在 |
| P3 | 批量登录向导接容器，标签回填 | 5 个账号 5 个容器，各自出口 |
| P4 | 删进程内浏览器路径与旧接口，补文档 | 全量测试通过，无死代码 |

P0/P1 只动前端和少量接口，可以先上；P2 是分水岭，灰度期间两套并存，用 `image_digest` 为空表示走旧路径。

## 验收标准

- 一张卡片回答四个问题：这个账号是谁、登没登、从哪出去、现在在干什么。
- 停掉容器再启动，`logged_in_at` 不变，账号还在。
- 换出口只需要一次点击加重启，不需要手改配置文件。
- 批量登录 5 个账号时，任何一个失败都不影响其他四个的状态和卡片。
- ops 重启后，卡片状态与 `docker ps` 一致（容器在跑就 `running`，不在就 `stopped`）。

## 风险

- Docker socket 挂进 ops 等于给容器管理权限，只挂 `/var/run/docker.sock` 并限制命令白名单（create/start/stop/rm/inspect），不做 `exec`。
- 镜像首次拉取与 Chromium 冷启动 20–30 s，卡片要给 `provisioning` 的中间态，不能白屏。
- 本次实测的 TikTok 登录提交长挂，容器化不解决平台侧校验；`needs_human` 的闭环仍是人工，设计里不假装能自动过。
- 每容器 1.5 G 配额 × 4 个 = 6 G，服务器余量要先量一遍再定并发上限。
