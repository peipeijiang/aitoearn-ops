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

`compose.overlay.yml` 提供四个只读挂载示例，路径以 AiToEarn 的主 Compose 文件所在目录为基准。已有 MCP 的 `relay-client.service.js` 挂载时，必须以生成后的文件替换该目标，不能在最终配置中出现同一目标的两个挂载。若使用独立覆盖文件，每次重建后端都要显式带上它；也可将这些挂载合并进经过备份的默认 override，之后检查 `docker compose config` 的最终挂载。

回滚时先停止授权入口；恢复先前备份的 compose 和覆盖层，使用原先记录的镜像 digest 重建相关容器，恢复 Nginx 配置并先测试再 reload；验证健康和现有素材、账号数据。回滚会重新暴露旧日志泄密风险，保持授权入口关闭，直至修复并重验；恢复配置不等于回收已经泄漏的凭据。不要删除数据卷。

## Nginx 访问日志补丁（单独生成，未部署）

2026-12-02 只读检查的有效 `nginx -T` 配置中，`http` 层有一处 `access_log /var/log/nginx/access.log main`，普通 server/location 继承它；`/_nhealth` 单独设置 `access_log off`。`main` 原格式含 `$request`（含查询串）、`$http_referer`、User-Agent、转发头等，因此可能记录凭据。原有 `error_log ... warn` 会在部分错误路径记录完整请求及查询串。检查仅针对当时实际加载的配置；独立 sidecar、负载均衡器、应用及后续修改均须重新检查。

`python3 deploy/log-redaction/build_nginx.py BASELINE_CONFIG NEW_OUTPUT_DIR` 对完整配置做 SHA-256 校验，仅接受当时 `/etc/nginx/nginx.conf` 的 `804fd6038d049a3e76bee7b551bee6ff55e52f9b6eda382c896a028b9130359f`。它将唯一 `main` 格式替换为时间、状态码、字节数和请求时长，并为 `/api/v2/channels/relay/callback` 及其尾斜杠变体添加精确 location，将这两个 location 的 error log 指向 `/dev/null`；复制原 `/api/` 的 rewrite 和 proxy_pass，全局 error log 保留。**回调路径的所有 Nginx 错误诊断会丢失**，须用不包含请求数据的安全监控补足。精确 location 会影响 location 选择；已针对当前配置和隔离代理行为测试，升级后须重新核验。它创建权限受限的原始配置 `nginx.conf.original` 和 `nginx.conf.patched`，不改源配置、运行服务或自动部署。配置可能含敏感值，准备、传输及备份时须限制访问，禁止打印或提交到仓库。完整文件有任何变化均拒绝生成，需重新审计 `nginx -T` 中所有 `include` 和所有 server/location 的 `access_log` 继承及其它日志出口，并针对新版本重新测试，不得直接改哈希跳过校验。

测试环境部署前备份当前配置和镜像 digest；验证服务器实际加载的配置与输入一致、路径和挂载关系正确，检查配置是否在生成后发生变化；配置不一致就停止。以原子替换方式放入生成配置，运行 `nginx -t`，失败立即恢复原始配置；通过后 reload 并确认 reload 成功。若 reload 失败，恢复原始配置、再次测试并 reload；若恢复 reload 也失败，记录状态并保持授权入口关闭，排查正在运行的 worker。切勿将此操作理解为本工具自动执行。

在隔离环境向全部相关路由、回调和失败路径发送合成 ticket、token、Referer 和请求头，并分别检查访问日志和错误日志及所有上游日志；还要核对配置生效、代理路由、健康检查、并发和服务状态。本补丁处理已核对配置的 Nginx access log 与两个精确回调路径的 error log；其他路径的 error log 仍可记录完整请求，包括查询参数。任何其他会携带敏感信息的路径、启动前的 stderr、其他代理和上游仍须审计，不能据此证明整个链路安全。回滚前停止授权入口，若现有配置仍与已部署补丁完全一致，恢复保存的原始字节，执行 `nginx -t` 和 reload 并验证；有其他修改时先人工合并，避免覆盖它们。回滚会恢复不安全的旧访问日志格式，须保持授权入口关闭，并按策略处理先前可能泄露的日志。

本地验证：`python3 -m unittest discover -s tests -p test_nginx_log_patch.py` 覆盖拒绝未知版本、精确回滚和模拟字段；设置 `NGINX_BINARY` 后另运行隔离 Nginx 的真实访问日志合成请求测试。2026-12-02 使用本地构建的 Nginx 1.26.3 运行通过；这不是生产镜像或完整代理链验收。

## 同镜像隔离错误路径测试

`tests/nginx_error_isolation.py` 只运行 disposable 容器，`--network none`、独立 tmpfs，不挂载线上配置或卷，也不暴露端口；须提供本机已有的 `NGINX_IMAGE` 镜像 ID，测试结束自动删除容器。2026-12-02 在服务器使用正在运行的镜像 ID `sha256:df221db836e1754089190208cee7eeda94f233197056426eda74a43ab1abeac2`（Nginx 1.31.6）执行。合成配置复制原 `/api/` 的 rewrite 和 proxy 行为，用隔离上游验证回调 POST 的 404、502、成功转发，以及带和不带尾斜杠的路径；确认旧配置的回调 502 泄漏合成 ticket，修补后合成 ticket 未出现在日志，其他路由的错误日志仍正常记录。成功请求检查转发方法与 rewrite 后 URI。上游和配置是隔离替身，不是实际生产回调，不能代替完整系统的端到端验证。上线前仍需审计所有可能携带凭据的非回调路径及应用、代理、日志收集路径，并完成完整合成凭据测试。
