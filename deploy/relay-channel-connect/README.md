# 腾讯云 Relay 频道列表补丁

Relay 的频道列表接口每次最多接受 20 个账号 ID。一次提交 21 个或更多 ID 会触发参数校验错误，自建频道管理会把整批标为离线。补丁将带 ID 筛选的请求按每批最多 20 个 ID 拆分，再合并结果。

频道列表请求沿用 4 秒单地址建连等待、连接复用和 15 秒请求超时。其他 Relay 客户端请求使用腾讯云部署的 IPv4 设置。

在临时目录准备脱敏后、尚未应用网络补丁的 `relay-client.service.js`。使用以下命令检查基线并生成待部署的文件。`PATCH` 为本目录下 `relay-client.patch` 的绝对路径。

```bash
printf '%s  %s\n' ce81c704a013ca079d9bdab18d0cf660e20990892702a3326e29ea92f097dcd6 relay-client.service.js | sha256sum -c - &&
  git apply --check "$PATCH" &&
  git apply "$PATCH" &&
  node --check relay-client.service.js
```

备份当前挂载文件。将生成的文件替换到脱敏挂载目录，重建 `aitoearn-server`，并重载 Nginx。核对公网频道列表中的账号数量、昵称和状态。确认账号同步定时器至少成功运行一轮。回滚时恢复备份，再重建同一服务并重载 Nginx。

2026-12-08 腾讯云上线后，公网接口连续两次返回 23 个在线 TikTok 频道，昵称全部恢复。随后一轮账号同步定时器退出码为 0。回滚脚本位于部署目录下的 `.relay-channel-ids.8j0Xcl/rollback.sh`。

此前的建连故障见 [#13](https://github.com/peipeijiang/aitoearn-ops/issues/13)。
