# 日志脱敏补丁（待验证，禁止直接上线）

这是对 2026-12-01 只读检查到的编译文件的**局部**补丁生成器，尚未在完整服务中做合成凭据端到端测试，不能证明日志安全。它不修改服务器，不安装覆盖层；生产授权及上线仍被阻塞。不要输出、复制真实授权 URL、请求头、日志或凭据到工单。

## 生成与校验

在隔离的相同镜像测试环境，将以下四个文件原样复制到私有的 `BASELINE` 目录（禁止使用含真实日志的数据）：

- `/app/libs/common/src/starter.js`
- `/app/libs/common/src/loggers/error.serializer.js`
- `/app/apps/aitoearn-server/src/core/channels/relay/relay-exception.filter.js`
- 已安装的 MCP 覆盖层 `relay-client.service.js`（必须与本仓库 MCP 版本相同）

运行 `python3 deploy/log-redaction/build.py BASELINE NEW_OUTPUT_DIR`；输出目录必须不存在。生成器先验证所有 SHA-256，再进行唯一匹配替换；不匹配时拒绝，升级后必须重新审计源码并更新补丁和测试。对生成的每个 JS 文件运行 `node --check`。同时记录镜像 digest、所有输入及输出 SHA-256、compose 覆盖配置和测试结果，不记录配置值。

本补丁删除 Relay 代理的请求及响应 debug 数据，错误日志改为固定文本，Pino 请求序列化不记录请求内容、响应只留状态码，请求 ID 自行生成，Error 序列化仅保留固定类型，并关闭配置输出；MCP Relay 客户端日志不再打印 URL、错误对象或响应内容。外层 Relay 异常统一返回服务不可用，诊断信息及部分错误细节会减少。其它直接记录字符串、未走此序列化器的异常、第三方服务及历史日志均未覆盖。Pino 以外的输出必须独立检查。

## 上线前必须完成

1. 在隔离环境用合成值（不能用真实账号）构造授权请求、回调、响应、Axios 网络异常和错误响应；采集所有启用的服务日志，逐一搜索合成票据、URL、头、密码及 token。验证请求链、回调及 MCP 原行为，审计 Pino、Nest、所有日志 sink、Nginx、Relay 和其他代理；通过后才评估合并。
2. 当前 Nginx access log 包含 `$request` 和 `$http_referer`，也会泄漏查询串及来源；独立审计全部 server/location 继承的 access/error 日志，调整为不包含路径、查询、来源及请求头的安全格式，或关闭受影响访问日志。`nginx -t` 及 reload 后以合成串验证所有相关路径；本生成器不改 Nginx。清理或按策略保护已有敏感日志。
3. 验证已有 MCP overlay 与生成版 Relay client 只挂载一次同一容器目标；勿让两套 compose 配置互相覆盖。启动/回调、素材库和 MCP 验证均通过后才可计划上线。

## 覆盖部署和回滚原则

先备份原 compose 文件、原覆盖层文件、Nginx 配置、数据与镜像 digest；避免把配置内容或密钥打印到终端/报告。将生成文件在隔离环境以只读 bind mount 覆盖各自同名目标。变更须与现有 MCP override 合并，保留其他挂载，检查最终 compose 渲染后再创建容器；不得覆盖持久卷或 `.env`。记录具体修改、哈希与备份位置。验证健康和上述合成测试，不通过即阻止对外访问。

回滚时先停止授权入口；恢复先前备份的 compose 和覆盖层，使用原先记录的镜像 digest 重建相关容器，恢复 Nginx 配置并先测试再 reload；验证健康和现有素材、账号数据。回滚会重新暴露旧日志泄密风险，保持授权入口关闭，直至修复并重验；恢复配置不等于回收已经泄漏的凭据。不要删除数据卷。
