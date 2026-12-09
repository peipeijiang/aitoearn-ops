# 批量登录直接写入云工作区 profile

批量授权原本只用一次性浏览器，登录产生的 cookie 随浏览器关闭一起丢掉；云工作区每次启动又是干净的临时 profile，于是"登录过"和"能养号"是两件事。现在批量行可以指定工作区，登录浏览器改成 `launch_persistent_context`，凭据直接落进 `data/cloud_spaces/<space_id>`，工作区之后启动就带着登录态。

## 用法

`POST /api/authorization-tasks/batch`，每行可选 `workspace_id`、`proxy_relay`：

```json
{
  "items": [{
    "note": "SG-01",
    "login": "account",
    "password": "secret",
    "workspace_id": "ws_da0798c0f418c941",
    "proxy": "http://61.13.170.93:443",
    "proxy_username": "…",
    "proxy_password": "…",
    "proxy_relay": "http://172.18.0.10:7906",
    "proxy_relay_username": "ops",
    "proxy_relay_password": "…"
  }]
}
```

- `workspace_id` 省略则维持旧行为（一次性 profile）。
- 工作区不存在返回 422「第 N 行工作区不存在」；工作区正在运行返回 409，先停止再登录，否则两边抢同一个 profile 目录。
- 登录与工作区共用一条出网链路：`proxy` 是外部住宅代理，`proxy_relay` 是容器访问它的中转（境内主机直连住宅代理会被判大陆出口）。
- 重试（`POST /api/authorization-tasks/{id}/retry`）从凭据库重灌 `workspace_id`，所以重试仍写回同一工作区。

## 实现

| 位置 | 改动 |
| --- | --- |
| `app/auth_viewer.py` | `ViewerBrowser.profile_dir` 非空时走 `launch_persistent_context`，UA 仍由每页 CDP 覆盖；`_resolve_proxy` 把 relay 挂回解析结果 |
| `app/cloudspace.py` | `profile_dir(data_dir, space_id)`，工作区与登录共用同一目录 |
| `app/credential_vault.py` | 凭据记录 `workspace_id` |
| `app/main.py` | 批量行新增 `workspace_id` / `proxy_relay*`；worker 绑定 `identity` 与 `profile_dir`；手动 `start`、`retry` 同步带上工作区 |
| `app/main.py` | 授权窗口认领：owner 会话已失效或空闲超 600 s 时，新的操作会话可以接管，重启后不再出现"窗口永远 403" |

## 验收

本地 `pytest tests/test_batch_auto_login.py tests/test_authorization_api.py tests/test_credential_vault.py`：45 passed。新增用例覆盖工作区绑定、运行中/不存在工作区拒绝、relay 保留、凭据往返 workspace 字段、失效与空闲会话的窗口认领。

2026-12-09 生产实例：5 个测试账号绑 5 个工作区，`fqlrxbsadtfw` 走完密码 + TOTP 授权，`data/cloud_spaces/ws_ef08f55feb123666` 落盘 `sessionid` / `sessionid_ss` / `sid_tt`（29 个 tiktok cookie），其余 4 个工作区各有 6–13 个 cookie 但没有 session，说明链路与落盘正确，登录本身没过。

另外 4 个账号停在 `needs_human`：画面显示密码已填、登录按钮转圈不结束；有一次命中 `Internal server error. Please try again later.`，另一次命中 TikTok 的 `Please wait…` 拦截页。同一批的第一步（打开授权页、切到账号密码表单、填表）全部成功，卡在提交登录这一步的平台侧校验，与本仓库链路无关。

## 已知限制

- 授权窗口单 worker、单实例；同一工作区同一时间只允许一个浏览器。
- 密码提交后 TikTok 长挂不返回时，任务等 `auto_hold_seconds` 后转 `needs_human`，不会自己重试成功。
- QR 优先的登录页变体已补 `Use phone / email / username` 选择器；点击后若页面未出现密码框，仍会落到 `needs_human`。
