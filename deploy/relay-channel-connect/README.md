# Relay 频道列表建连补丁

自建频道管理通过 Relay 读取官网账号资料。腾讯云生产容器实测默认单地址建连等待为 250 ms。将频道列表接口的单地址等待调整为 4 秒，并增加连接复用与 15 秒的请求超时。现有的定时同步也通过该接口读取账号。

从容器读取当前生效的脱敏版 `relay-client.service.js` 到专用临时目录。在该目录核对基线并生成候选文件。`PATCH` 为本目录下 `relay-client.patch` 的绝对路径。

```bash
printf '%s  %s\n' ce81c704a013ca079d9bdab18d0cf660e20990892702a3326e29ea92f097dcd6 relay-client.service.js | sha256sum -c - &&
  git apply --check "$PATCH" &&
  git apply "$PATCH" &&
  node --check relay-client.service.js
```

生产发布前备份当前挂载文件。沿用现有脱敏挂载与 Compose 配置，只重建 `aitoearn-server`。核对频道列表连续返回真实昵称与在线状态，确认定时同步恢复。回滚时恢复备份并重建同一个服务。

在腾讯云容器中单独加载候选文件，通过同一 Relay 配置连续执行 5 次只读查询，每次均返回 10 个在线的 TikTok 频道。单次耗时约 0.9–2.0 秒。现有账号同步的 6 项测试通过。

频道状态展示及验收记录见 [#13](https://github.com/peipeijiang/aitoearn-ops/issues/13)。
