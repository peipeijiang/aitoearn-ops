# Batch login and batch workspace creation

## Sub-features

页面顶部 批量登录 (`#batch-login`) opens `#batch-screen`: editable table `#batch-table` with columns 账号 / 密码 / 2FA / 中转代理 / 出口代理 / 协议 (socks5/http), footer `#batch-legend` counts, buttons 新增一行 `#batch-add`, 从剪贴板粘贴 `#batch-paste`, 校验表格 `#batch-validate`, 提交 N 行 `#batch-submit`, 仅重试失败行 `#batch-retry`, 核实提交结果 `#batch-check`. 批量创建工作区 (`#batch-create-workspaces`) creates many empty workspaces at once.

## How to get to it (user POV)

云工作区 → 批量登录 → paste or type rows (TSV paste fills rows; `exit` = `host:port:username:password`, `relay` optional host:port[:user:pass] or a System Proxy node name) → 校验表格 → 提交.

## Driving it with Playwright / API

`POST /api/cloud-spaces/batch-login` `{submission_id: 32-hex, rows:[...]}`; row fields: account, password, totp, relay, exit, protocol, workspace_id, workspace_name. A row with `workspace_name` creates a new workspace whose proxy is `{type:"external", ...exit, relay}` and queues the auto login into its persistent profile. A row with `workspace_id` binds the login to an existing stopped workspace. Receipt: `GET /api/cloud-spaces/batch-login/submissions/{submission_id}`. `POST /api/cloud-spaces/batch-create` `{names:[...], request_id}` → `{workspaces:[{id,name}]}`.

## Gotchas

- 出口代理 is required; 中转 optional. 中转 can be a stored System Proxy node name (resolved from proxy profiles) or a literal endpoint.
- 2FA accepts a Base32 secret or otpauth config; invalid rows are reported per row without blocking others.
- Batch login only verifies the queue/validation synchronously; actual TikTok login progress lives in the authorization task viewer and ends in the workspace's persistent profile (cookie `sessionid` → card 已登录).
- `exit` protocol socks5 is accepted for the primary server (unlike workspace settings, which only accept HTTP for the direct external server).
