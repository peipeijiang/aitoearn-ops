# Relay 账号同步维护工具

将当前 Server Relay Key 所属官网账号的已有授权映射到当前自建用户，不复制平台密码或 token。支持两种模式：

- `sync.sh`：精确处理指定的一个账号，适合人工核对；
- `sync-all.sh`：只导入 `SYNC_SINCE` 之后新建、且尚未映射的账号，由 systemd timer 周期执行，用来兜底 relay 浏览器回调 504/超时的情况。

## 使用

服务器需要运行 `aitoearn-server` 和 `aitoearn-ops` 容器；运行者需有 Docker 权限。两个容器须属于同一自建实例；工具使用 Ops 当前配置的自建用户和 Server Relay Key。此命令具有写入账号映射的权限，只应在可信服务器上运行。

```bash
cd /home/gxwang9/AiToEarn/aitoearn-ops
bash deploy/relay-account-sync/sync.sh tiktok wibly26 --check
bash deploy/relay-account-sync/sync.sh tiktok wibly26 --apply
```

`--check` 只读；`ready` 表示找到唯一的、状态正常的官网账号，且没有匹配或冲突的本地映射。`already_mapped` 表示已存在对应映射；`--apply` 调用服务端 `AccountService.createRelayAccount`，成功后重新读取检查。请串行执行同步，不要并发导入同一账号。工具不打印 API Key、TikTok 凭证或完整授权链接。

脚本从 Ops 的令牌读取自建用户 ID，从 server 配置使用 Relay 服务和 Key；要求官网账号的 `account` 精确匹配输入（不区分大小写），并检查状态、UID、重复结果和本地 UID 冲突。无法可靠判断时终止，不修改现有账号。同步只是本地映射，不代表真实发布已验证。

## 自动同步（推荐）

relay 的 OAuth 回调由官方页面在浏览器里 POST 到自建实例；官方回调一旦 504，浏览器就不会把 ticket 交回本地，但官方账号通常已经创建。自动同步不依赖这个 POST，而是直接对比官方账号列表和本地映射，补上缺失的新账号。

```bash
cd /home/gxwang9/AiToEarn/aitoearn-ops
bash deploy/relay-account-sync/install-auto-sync.sh
```

安装脚本会：

1. 在 `/etc/aitoearn-relay-sync/env` 写入首次 `SYNC_SINCE`（默认 10 分钟前，之后重装不覆盖）；
2. 安装 `aitoearn-relay-sync.service` 和 `aitoearn-relay-sync.timer`，每 2 分钟执行一次；
3. 立即跑一次 `--apply`，并串行锁住并发执行。

只导入 `createdAt >= SYNC_SINCE`、`status === 1`、有 `id/uid/nickname` 的账号；已有 `relayAccountRef` 或同平台 UID 冲突时跳过，不会动旧账号。手动检查：

```bash
SYNC_SINCE=2026-12-03T09:00:00Z bash deploy/relay-account-sync/sync-all.sh --check
SYNC_SINCE=2026-12-03T09:00:00Z bash deploy/relay-account-sync/sync-all.sh --apply
```

查看定时器与最近一次结果：

```bash
systemctl status aitoearn-relay-sync.timer
journalctl -u aitoearn-relay-sync.service -n 30 --no-pager
```

## 升级和回退

此工具依赖当前镜像的编译模块路径、Nest 服务签名、账号字段及状态码。它启动一个短生命周期应用上下文，但禁用 BullMQ 的 worker 注册与 Nest 定时任务发现；不会重启线上容器。升级 AiToEarn 后，先在测试环境运行单元测试和 `--check`，核对这些内部接口及禁用后台任务的方法；不要在不兼容的版本执行 `--apply`。

同步后的账号属于正常的自建账号映射。如果要撤销，请在自建 AiToEarn 页面确认正确账号后使用账号管理功能删除该本地映射；具体操作对官网账号及历史任务的影响取决于上游实现，应先核实。脚本不会自动删除或修改官网账号。
