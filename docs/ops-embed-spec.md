# ops 工作台内嵌方案（右侧主区，不跳转）

状态：**方案与规格，未实施**。本文只描述目标、依据、设计、验收与风险，不含代码改动。

## 1. 目标

点侧栏第一项「ops工作台」后，ops 界面在 AiToEarn 右侧主内容区打开，左侧导航与顶栏保持不动，浏览器不发生整页跳转；刷新、前进后退、深链接、返回工作台都成立。

非目标：

- 不合并两套代码库，不共用登录态数据库。
- 不重做 AiToEarn 前端（源码不在手，见 §3）。
- 不改 ops 现有数据模型与 API 语义。

## 2. 关键约束（已实测）

| 事实 | 证据 |
|---|---|
| 技术栈可嵌入：ops 页面 CSP 为 `frame-ancestors 'self'`，同源 iframe 允许 | 浏览器里挂 `/ops/cloud-space` iframe，读到 `title`/`h1`/5 张卡片 |
| 同源 cookie 在 iframe 内生效 | 先 `POST /ops/api/cloud-login {username}` → 204，下发 `ops_cloud_device`(30 天) 与 `ops_cloud_session`(12 小时)，路径 `/ops`；随后 iframe 直接渲染「云工作区」与 5 张卡片 |
| 侧栏几何：导航列 x=12、宽 211；面板区从 x≈236 开始 | `/zh-CN` 实测 `first nav box {x:12,y:116,w:211,h:40}`，1530 宽下 iframe 区域 1303×900 |
| 伪造路径不可用：`/zh-CN/ops` 是 Next 404；用 nginx 重写到 `/zh-CN` 后，前端会自行把地址改成 `/zh-CN/ops?planId=…` 并渲染自己的页面 | 两次实测：404 页 `nav 0`；重写后 `url …?planId=6acc…`、`nav 6`，说明客户端路由接管了路径 |
| 侧栏是 SSR 且会被水合重建，注入必须延后 | 既有结论：`load` + 1.5 s 后插入，否则计数为 0 或 React #418 |
| web 镜像无源码、提交不在公开仓库 | 既有结论：`aitoearn-web:main-cf3a044` 的 label 在 `yyb0813/AiToEarn` 查不到，无法加真实路由 |

## 3. 方案对比

| 方案 | 做法 | 结论 |
|---|---|---|
| A 现状：整页跳转 | 点导航去 `/ops/` | 用户明确否掉：像换了个网站 |
| B 右侧 iframe 面板 + hash 路由 | 注入脚本在侧栏右侧挂 `<iframe>`，`#ops` 记状态 | **采用**。零 web 改动，刷新/深链接可用，路径冲突不存在 |
| C nginx 合成路径 `/zh-CN/ops` | 重写到 shell 由脚本挂面板 | 否。实测客户端会把 URL 改回并渲染自己的页面，刷新会掉出面板 |
| D 重建 web 加真实路由 | 有源码后加 `app/zh-CN/ops/page.tsx` | 现在做不到；作为将来可选升级（§9 阶段 4） |
| E 复制一份侧栏做独立站 | 自建页面仿 AiToEarn 壳 | 否。侧栏/主题一改就漂移，长期维护成本高于收益 |

## 4. 设计

### 4.1 结构

```
<body>
  <aside>…AiToEarn 侧栏（含注入的「ops工作台」）…</aside>
  <main>…原页面内容…</main>
  <section id="ops-panel" data-state="closed|mounting|open|suspended|error">
    <iframe src="/ops/cloud-space?embed=1" title="ops工作台"></iframe>
  </section>
</body>
```

- 面板是 `position: fixed`，`left` 取侧栏列右缘（用 `ResizeObserver` 跟随折叠/展开），`top/right/bottom: 0`，`z-index` 高于主内容、低于全局弹窗。
- 面板打开时给 `<main>` 加 `data-ops-covered`（`visibility: hidden` 而非 `display:none`，保留滚动位置与表单状态），关闭即还原。
- iframe 只创建一次，切换时用 `suspended`（`display:none`）保活，不销毁，避免每次回来重新登录、重新拉列表。

### 4.2 状态

```ts
type PanelState =
  | { phase: "closed" }
  | { phase: "mounting"; path: string }
  | { phase: "open"; path: string; scroll: number }
  | { phase: "suspended"; path: string }   // 被应用内导航暂时盖住
  | { phase: "error"; reason: "blocked" | "offline" | "server" };
```

`path` 是 ops 内的相对路径（`cloud-space`、`cloud-space/ws_xxx`、`warmup`…），存在 `location.hash`：`#ops`、`#ops=cloud-space/ws_xxx`。hash 变化即路由，`popstate`/`hashchange` 双向同步，刷新后按 hash 复原。

### 4.3 交互规则

| 触发 | 行为 |
|---|---|
| 点「ops工作台」 | `history.pushState(null,"","#ops=<记忆路径>")` → 挂载面板；首次默认 `cloud-space` |
| 在面板内点 ops 自己的导航 | iframe 内路由变化，`postMessage({type:"ops:path"})` 回传，父页 `replaceState` 更新 hash，**不产生历史条目** |
| 浏览器后退 | `hashchange` → 若无 `#ops` 则关闭面板并还原原页面，若有则切换 iframe 路径 |
| 刷新 | 读到 hash 即恢复面板，不需要第二次点击 |
| 点侧栏其它项（内容管理…） | 面板转 `suspended` 并移除 hash，原页面恢复；再次点 ops 回到上次路径 |
| 面板内「打开工作区」 | 仍走新标签（实时画面与登录要独立窗口），父页不动 |
| `Esc` | 关闭面板回到工作台页面 |

### 4.4 消息协议（父页 ↔ ops）

```ts
// ops → 父页
{ type: "ops:ready"; path: string; height: number }
{ type: "ops:path"; path: string }
{ type: "ops:title"; title: string }
{ type: "ops:auth"; state: "logged_in" | "logged_out" }

// 父页 → ops
{ type: "shell:navigate"; path: string }
{ type: "shell:theme"; scheme: "light" | "dark" }
```

只接受 `event.origin === location.origin` 且 `event.source === iframe.contentWindow`，其余丢弃。

### 4.5 ops 侧改动（`embed=1`）

- 隐藏页头「← 工作台」，换成 24 px 高的内嵌标题条，避免与 AiToEarn 顶栏重复。
- 登录卡改为紧凑模式：用户名预填、只留一个「进入」按钮；`device_is_trusted` 时自动提交一次（现有 `/ops/api/cloud-login` 已支持免密账号），实测 204 后直接进入云工作区。
- 会话 12 小时到期时，页面顶部出现一条内联提示并可原地重新进入，不再整页跳登录。
- 所有 `target="_blank"` 的入口（打开工作区、API 文档）保持新标签。

## 5. 失败与边界

| 情况 | 表现 |
|---|---|
| iframe 加载失败 / ops 502 | 面板内显示错误卡：原因、重试、`在新标签打开` |
| ops 未登录且自动登录失败 | 面板内显示紧凑登录卡，登录后留在原路径 |
| 侧栏结构变化导致注入失效 | 面板与导航一起消失（与现有注入同一失效面），已有计数为 0 的检测口径可复用 |
| 窄屏（< 900 px） | 不启用面板，退化为整页打开 `/ops/`；侧栏本就折叠，右侧区域不足 |
| 双滚动条 | 面板容器 `overflow: hidden`，滚动交给 iframe 内部 |

## 6. 性能预算

- 首次点开才创建 iframe（懒加载），空闲时 `preconnect` 到同源即可，无需额外域名。
- iframe 复用，二次进入 < 100 ms（不发新请求）。
- 面板挂载不阻塞主线程：插入 DOM 后由 iframe 自行加载，父页只更新状态与 `left` 偏移。
- 不引入第三方库，脚本仍走现有注入通道，体积目标 < 6 KB（gzip 前）。

## 7. 安全

- 全部同源，不使用 token 传递；ops 的 `ops_cloud_device` / `ops_cloud_session` cookie 路径为 `/ops`，天然只发给 ops。
- `frame-ancestors 'self'` 已是现状，不需要放宽。
- 面板不接受 `postMessage` 里的任意 URL；`path` 必须在白名单前缀内（`cloud-space`、`warmup`、`data`、`api-doc`），防止被拼成外链。
- 不把用户名或密码写进 hash。

## 8. 验收（可执行）

1. `/zh-CN` 点「ops工作台」：`location.pathname` 保持 `/zh-CN`，`location.hash` 变 `#ops=cloud-space`，侧栏 7 项仍在，页面无整页刷新（`performance.getEntriesByType("navigation").length` 不增加）。
2. 面板矩形：`left` 等于侧栏列右缘 ±1 px，`height` 等于视口高。
3. 刷新页面：面板仍在，iframe 内停在 `#ops` 指定路径，不需要重新登录。
4. 后退一次：面板关闭，原页面滚动位置不变；再前进：面板回来且路径一致。
5. 点「内容管理」：面板隐藏，内容管理正常；再点「ops工作台」：回到上次路径。
6. 面板内登录一次后关闭浏览器重开：仍在登录态（device cookie 30 天）。
7. 断网/停 ops 容器：面板显示错误卡，重试可恢复，父页面不白屏。
8. 900 px 宽：不启用面板，点导航整页进 `/ops/`。
9. `pageerror` 为 0，React 水合无 #418。

## 9. 实施阶段

| 阶段 | 内容 | 可回滚点 |
|---|---|---|
| P1 | 注入脚本加面板宿主 + hash 路由 + 侧栏偏移跟随 | 删除注入块中的面板代码，导航 href 退回 `/ops/` |
| P2 | ops `embed=1`：标题条、紧凑登录、自动登录、消息上报 | 去掉 `embed` 分支即回现状 |
| P3 | 失败卡、`suspended` 保活、窄屏退化、`Esc` 关闭 | 同 P1 |
| P4（可选） | 若拿到 web 源码，改为真实路由 `/zh-CN/ops`，面板逻辑不变，仅路由来源从 hash 换成 pathname | 保留 hash 分支作兜底 |

## 10. 风险

- **注入了两套路由**：hash 与 Next 路由并存，若应用内链接使用 `history.pushState` 清理 hash，面板会被关掉。缓解：监听 `popstate` 与导航点击，面板打开期间拦截侧栏链接改为先关面板再跳转。
- **iframe 内登录页样式**：登录态在 12 小时会话到期时出现，必须做紧凑版，否则像嵌了个完整网站。
- **后续 web 升级**：镜像更新可能改侧栏 testid，注入与面板一起失效；已有 `sidebar-nav-item-ops` 计数检测可接入巡检。

## 11. 待定（需产品口径）

1. 首次点开默认落在「云工作区」还是「素材与发布」？（本文按云工作区）
2. 面板里是否需要隐藏 ops 自己的顶部导航，只留二级页签？
3. 窄屏是否接受退化为整页，还是希望面板全屏覆盖（侧栏也盖住）？

## 12. 已落地（2026-12-09，P1 的简化版）

不再是「整页跳转」：点侧栏第一项，右侧滑出一块常驻面板，里面用 iframe 载入 `/ops/`，页面本身不导航（`location.pathname` 仍是 `/zh-CN`）。

- 面板脚本 `app/static/ops-dock.js`（约 4.6 KB，无依赖）：宽 `min(1180px, 68vw)`、最窄 760px；`innerWidth < 900` 时整宽 100vw；`Esc` 关闭；面板头部有「新标签页」与「关闭」。
- 侧栏项仍是 `<a href="/ops/">`，只接管无修饰键的左键点击，`Cmd/Ctrl/Shift/中键` 保持浏览器原生行为（新标签页打开）。
- 注入方式：`nginx/nginx.conf:159` 的 `sub_filter` 现在只注入一行 `<script src="/ops/static/ops-dock.js?v=20261209a" defer></script>`。**注意**：直接把 4 KB 以上脚本内联进 `sub_filter` 会触发 `nginx: [emerg] too long parameter`，必须走外部文件。
- iframe 与父页同源（`http://152.136.42.128:8080`），`frame-ancestors 'self'` 因此放行，无需改 CSP。若以后 ops 换到独立域名，必须显式加白。
- 登录态复用同源 Cookie；未登录时面板内会显示 ops 的登录页，输入用户名即可（无需密码）。

实测（Playwright，`152.136.42.128:8080`）：1440×900 面板宽 979px、`src=/ops/`、`visibility=visible`、页面 `location.pathname=/zh-CN`；390×844 面板宽 390px；`Esc` 后 `visibility=hidden`。
