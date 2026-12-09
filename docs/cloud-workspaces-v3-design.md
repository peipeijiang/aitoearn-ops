# 云工作区 v3 设计：一个号一行表，数据按号看

## 目标

三件事，一句话各一条：

1. 加一个**数据**页，按「账号 × 平台」看养号次数和时长，不用翻执行记录。
2. 卡片上把**出口**和**中转**各写成一个短标签，一眼知道这个号从哪出去、从哪中转。
3. 批量登录改成**在线表格**：一行一个账号，中转可空（空 = 默认中转），出口必填，格式 `host:port:用户名:密码`。

设计稿：`docs/design/cloud-workspaces-v3.html`（三屏：数据 / 卡片 / 批量登录表格）。

## 数据页

口径先钉死，否则数字永远对不上：

| 指标 | 定义 |
| --- | --- |
| 次数 | `cloud_executions` 里 `status IN ('succeeded','partial')` 的条数 |
| 时长 | `sum(finished_at - started_at)`，不含排队与等人工；`finished_at IS NULL` 的不计 |
| 分组 | 账号 × 平台 × 出口。同号换出口拆行，不合并 |
| 趋势 | 按天分桶的次数，7 天 7 根柱，最高一根加深 |

页面结构：4 个概览块（今日号数 / 次数 / 时长 / 7 日时长）→ 窗口切换（今日 / 7 日 / 30 日）+ 平台筛选 → 明细表（账号、平台、出口、今日次数、今日时长、7 日次数、7 日时长、最近一次、近 7 天柱状）。

接口一个就够，聚合在 SQL 里做：

```
GET /api/cloud-stats?window=7d&platform=tiktok
→ { totals: {accounts, runs, seconds}, rows: [
     { space_id, account_handle, platform, egress_host,
       today: {runs, seconds}, window: {runs, seconds},
       last_run_at, daily: [0,2,1,3,0,2,1] } ] }
```

实现：`cloud_executions` 已有 `started_at / finished_at / status`，加 `account_handle` 冗余列（工作区登录后回写）省一次 join；`daily` 用 `strftime('%Y-%m-%d', started_at)` 分组。数据量大再谈物化，现在几千行不需要。

## 卡片上的网络

一行两个标签，不展开、不换行长文本：

```
出口 203.166.135.206:443     中转 默认 · SG-Relay
出口 23.177.152.31:443       中转 香港-1 · 180 ms
```

- 出口只显示 `host:port`，用户名密码永不回显。
- 中转三种形态：`默认 · SG-Relay`（表格里留空）、`香港-1 · 180 ms`（指定中转档案）、`直连`（显式关闭中转）。
- 两者都来自 `cloud_spaces.egress_json`，卡片只读不编辑，点「网络」才进编辑面板。

`egress_json` 结构定成：

```json
{
  "relay": {"mode": "default"},
  "exit": {"protocol": "socks5", "host": "203.166.135.206", "port": 443,
           "username": "qcUeYxPbCLNU", "password_ref": "vault:egress:ws_da07…:exit"},
  "delay_ms": 180
}
```

密码只落 `credential_vault`，`egress_json` 里存引用，日志与接口回显一律打码。

## 批量登录表格

列：`# / 账号 / 密码 / 2FA / 中转代理（选填）/ 出口代理（必填）/ 协议 / 校验`。

- 出口格式就按给的样例：`203.166.135.206:443:qcUeYxPbCLNU:5OO7HRzQRj`，正则 `^([\w.\-]+):(\d{2,5}):([^:\s]+):([^:\s]+)$`，四段缺一即报错并在行内说明缺哪段。
- 中转留空 → `{"mode":"default"}`，启动时用系统默认中转（当前 SG-Relay，`172.18.0.10:7890` 那条链路）；填 `host:port` 或档案名就覆盖。
- 协议默认 `socks5`，可切 `http`。住宅代理这两种都常见，不猜。
- 支持从 Excel / CSV 整块粘贴：Tab 或逗号分列，落进从第 N 行开始的位置，粘贴后立即跑一遍校验。
- 同一出口分配给两行标黄提示（允许，方便复检），不做硬拦。
- 底部计数：已填 / 就绪 / 错误 / 空白，按钮「校验表格 / 开始登录（N）」，N = 就绪行数。

提交体就是表格本身，后端一次收全部行：

```json
POST /api/cloud-spaces/batch-login
{ "rows": [{"account":"…","password":"…","totp":"…",
            "relay":"","exit":"203.166.135.206:443:user:pass","protocol":"socks5"}] }
```

每行独立成功失败：成功 → 建工作区、写 vault、起容器、登录、回写 `account_handle` 与 `logged_in_at`；失败 → 行上给 `reason_code`，不影响其他行。

## 与 v2 的关系

v2 定的状态机、容器方案、卡片字段全部保留，v3 只改三处：加数据页、卡片网络行、批量登录从「填向导」换成「填表」。原来那个只读的「系统代理」弹窗仍然删。

## 落地顺序

| 阶段 | 内容 | 验收 |
| --- | --- | --- |
| P1 | 数据页 + `/api/cloud-stats` | 五个账号的数字与 `cloud_executions` 手算一致 |
| P2 | 卡片网络行 + `egress_json` 写入/回显打码 | 卡片显示出口 host:port 与中转标签，无密码泄漏 |
| P3 | 批量登录表格（前端表格 + `rows` 接口 + 每行独立状态） | 粘 5 行、1 行故意写错，只有错的那行红、其余照跑 |
| P4 | 容器化后接同一套表（出口随容器启动注入） | 停容器再启动，登录态与出口都不丢 |

## 风险

- 数据页依赖 `finished_at`，被 kill 的执行没有结束时间，会少算时长。补一条：`status='failed'` 用 `updated_at` 兜底，并在页面上标注「含 X 条异常结束」。
- 表格里明文密码在浏览器内存里存在的时间比向导长。缓解：粘贴后密码列立即转 `type=password`，失焦不清空但不再回显；提交后前端清空整列。
- 出口 `host:port:user:pass` 没有协议前缀，用户可能贴进 `http://`；解析时先剥前缀再校验。

## 实现状态（2026-12-09）

四个阶段全部落地，测试 `327 passed / 20 skipped`。

| 阶段 | 落地位置 | 说明 |
|---|---|---|
| P1 数据 | `GET /api/cloud-spaces/stats?window=today\|7d\|30d&platform=`；`app/cloudspace.py:space_stats` | 三条分组 SQL 聚合，`daily` 桶数随窗口（1/7/30）；无运行的工作区也出行，便于「还没跑过」可见。 |
| P2 卡片网络 | `cloud_spaces.account_handle` + 派生 `network`（`app/cloud_network.py:network_summary`） | 卡片只显示 `host:port` 与中转标签，凭据永不离开服务端。 |
| P3 批量表格 | `app/static/cloud.html#batch-dialog` + `POST /api/cloud-spaces/batch-login` | 出口 `host:port:用户名:密码`，中转留空=默认；逐行校验，坏行不阻塞邻行。 |
| P4 一工作区一容器 | `app/cloud_container.py`、`app/warming_worker.py`、`RemoteWarmingSurface` | 默认关闭；`OPS_CLOUD_CONTAINERS=1` 时工作区启动改为 compose 起该工作区的 warming 容器并 attach CDP，关闭工作区即 `compose down`（profile 是 bind mount，不删）。 |

前端实测（本机 8093，Basic 认证，1440×1000）：数据页 4 行、今日 2 次 / 56m、7 日 2h18m；卡片 3 列、FB-01 显示「未绑定账号」；批量表格 5 空行、TSV 粘贴、行内错误与计数一致。

修掉的两个前端真 bug：今日块误用窗口合计（7 次 / 2h18m 显示在「今日」下）；无 handle 的工作区因缺少 `.space-account` 节点而整列表渲染失败（`Cannot set properties of null`）。

容器路径在服务器上还需要三步才能真跑：`docker build -f docker/Dockerfile.warming -t aitoearn-warming:p0 .`、ops 进程挂 `/var/run/docker.sock`、`OPS_CLOUD_CONTAINERS=1`。本机无 docker daemon，这条路径只由 fake docker 单测覆盖（`tests/test_cloud_container.py`、`tests/test_warming_worker.py`，57 例）。

补充：中转列接受 `host:port[:用户名:密码]`，也接受一个已配置的 System Proxy 节点名（`SG-Relay` 这种），节点名会原样显示在卡片上；没有名字的中转显示「自定义中转」，不打印网桥地址。
