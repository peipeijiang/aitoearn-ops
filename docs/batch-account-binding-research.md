# AiToEarn 批量账号绑定研究

更新：2026-12-01。目标是让自建 AiToEarn 中的多个 TikTok 账号更容易完成绑定，并为后续发布保留明确的账号身份。

## 结论

可以批量编排多个独立授权任务、并行展示授权页面、跟踪结果并核对账号身份；目前没有证据表明 mdldm-maitian 或 AiToEarn Relay 支持导入账号密码后一次性绑定多个 TikTok 账号。TikTok 授权、登录或验证仍需按实际页面完成。浏览器登录态、云手机 App 登录态与 AiToEarn OAuth 凭据是不同的东西：拥有前两者不等于后者已经绑定。

mdldm-maitian 的可借鉴部分是隔离和身份核验，不是 TikTok 的批量绑定接口。此前静态分析发现 Bilibili 数据采集使用隔离的浏览器目标并核验 UID；本次直接核对的 README 说明它使用用户登录好的浏览器，且不保存平台密码，但未在 README 中找到同平台多账号发布限制的明确表述。具体并发能力仍需逐项实测。参考版本：[mdldm-maitian a279277](https://github.com/CzzzzzzJ/mdldm-maitian/tree/a2792773f12eaa4cc0e04560fb0b1e65cce46af4)。

## 已核实的 AiToEarn 授权链路

以下是本地上游源码快照 [AiToEarn 9305837](https://github.com/yikart/AiToEarn/tree/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4) 的静态分析，不等同于对线上运行容器的版本或行为完成验证。服务器部署目录中仅看到配置；已只读检查运行中的 `aitoearn-server` 容器 JavaScript，确认存在回调账号数组处理、回调 ticket 删除和随机 ticket 创建代码。尚未确认整个运行镜像与该快照完全一致，也未做真实授权请求。

1. `GET /api/v2/channels/accounts/auth/:platform` 创建授权入口；普通本地授权还提供 `GET /api/v2/channels/accounts/auth/:platform/status/:sessionId` 查询会话状态。[auth.controller.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/auth/auth.controller.ts)
2. 在 Relay 授权分支，异常过滤器生成随机一次性 ticket，将本地用户和可选分组保存在 Redis，并把带 ticket 的回调地址传给 Relay；Relay 路径中的授权状态查询也会转发。不要把普通本地会话行为直接套到 Relay。[relay-exception.filter.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/relay/relay-exception.filter.ts)、[auth.service.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/auth/auth.service.ts)
3. `POST /api/v2/channels/relay/callback` 消费 ticket，恢复本地用户并创建 Relay 账号映射。它接受 `accounts` JSON 数组并循环创建记录；DTO 仍要求顶层单账号字段。**这是回调消费多个结果的能力，不是已证实的 TikTok 多账号授权或批量绑定 API**。[relay-callback.controller.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/relay/relay-callback.controller.ts)、[relay-callback.dto.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/relay/relay-callback.dto.ts)
4. 本地记录保留平台 UID 和 `relayAccountRef`，发布等请求可映射到 Relay 对应账号。`GET /api/v2/channels/accounts` 和 `GET /api/v2/channels/accounts/:accountId/auth-status` 可用于核验，但返回字段和 Relay 实际可用性仍需针对部署实测。普通 `POST /api/v2/channels/accounts` 标明仅供插件授权平台，不应拿来假设可创建 TikTok OAuth 授权。[accounts.controller.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/accounts/accounts.controller.ts)、[account.service.ts](https://github.com/yikart/AiToEarn/blob/9305837aa4ebaec06bf6cd7f95d113bec9c89ae4/project/aitoearn-backend/apps/aitoearn-server/src/core/channels/accounts/account.service.ts)

## 方案比较

| 路径 | 可做什么 | 目前的限制 |
| --- | --- | --- |
| 自建 AiToEarn + Relay | 为多个账号分别创建授权任务，成功后留存本地映射，继续使用现有发布链路 | 未发现经验证的 Relay 批量开户 API；逐账号登录、确认和可能的验证仍需完成 |
| 自建 TikTok 开发者应用 | 直接通过自有 OAuth 应用获取用户授权 | 依赖开发者应用及相应权限；用户已表示不希望申请，故不作为当前首选 |
| mdldm 式浏览器隔离 | 每个账号独立 profile，减少登录态串号，适合并行人工操作 | 不会自动产生 AiToEarn 可使用的 OAuth 凭据，TikTok 相关支持未验证 |
| 云手机隔离 | 给每个账号独立设备环境，配合已有独立代理或 IP | App 登录不会自动形成 Relay 授权；每台不同公网出口需实际提供资源并验证 |

## 建议的第一阶段：授权任务协调器

在 `aitoearn-ops` 中增加独立模块，不改写现有发布链路：

- 创建待绑定清单，每项含用户指定的备注、预期平台 UID（已知时）和可选设备或浏览器 profile；对真实 TikTok 用户名和 UID 不能盲目视为相等。
- 每项从当前自建 AiToEarn 发起各自的授权；授权窗口使用独立浏览器 profile 或单独的云手机。不同任务避免共享可覆盖的会话 cookie；并发数可配置，先从 1 台验证，再小规模并发。
- 展示待授权、等待验证、回调中、已绑定、失败、过期等状态。回调以平台与 UID、回调对应任务和本地账号列表交叉核验；无法确定任务归属时保持待人工确认，不猜测。
- 记录 `task_id / local_user / platform / expected_uid / observed_uid / local_account_id / relay_account_ref / device_id / profile_id / egress_reference / status / last_verified_at`。出口记录引用而非代理密码；日志不记录密码、token、票据和完整授权链接。
- ticket 是单次使用；避免自动重放回调。任务失败可新建授权尝试，同一账号的并发授权需协调，重复回调和中断恢复要测试。
- 验证成功要求账号列表出现正确 UID、授权状态可用；仅显示任务成功或页面跳转不算完成。授权成功不等于已验证发布成功，后续应单独做用户授权的真实发布验收。

## 待实测与阻塞

1. 已在运行容器的 JavaScript 中核实 ticket 和账号数组处理代码存在；仍需核实部署镜像版本、实际路由和端到端行为。
2. 检查 Relay 返回的授权地址、session/status 响应是否允许并发且如何关联任务；测试两个独立 profile 的 cookie、回调与用户/账号归属。不得打印授权地址中的敏感参数。
3. 核对 Relay 是否公开或文档化批量开户接口；当前没有证据，不能以回调数组替代证明。
4. 在用户实际提供的出口配置下，从各设备内部测公网出口，不能把宿主机或容器内网地址当作独立公网 IP。
5. 手动验证至少两个不同账号真实绑定并分别查询授权状态；只有这些验证完成后，才能声称批量绑定流程可用。

以上为研究和最小实现设计，未改动生产部署，也未实际绑定新账号。
