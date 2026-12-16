# Feature map — AiToEarn Ops console

Index of the user-facing journeys this repo is verified through. One file per feature; each names how to reach it, how to drive it, and the end state that counts as proof.

| Feature | File | Primary surface |
|---|---|---|
| Cloud workspace cards, lifecycle and screen | [cloud-workspace-lifecycle.md](cloud-workspace-lifecycle.md) | `/ops/cloud-space` cards → detail `#lifecycle`, `POST /api/cloud-spaces/{id}/start|stop` |
| Proxy configuration (system node / external + relay) | [proxy-selection.md](proxy-selection.md) | Workspace settings dialog `#workspace-dialog`, `POST /api/cloud-spaces`, batch-login `exit`/`relay` columns |
| Batch login / batch workspace creation | [batch-login.md](batch-login.md) | `#batch-login` → `#batch-screen`, `POST /api/cloud-spaces/batch-login`, `POST /api/cloud-spaces/batch-create` |
| TikTok warmup (browse / watch / like) and execution report | [tiktok-warmup.md](tiktok-warmup.md) | detail → 自动化 → 运行脚本, `POST /api/cloud-spaces/{id}/rpa/executions` |

Not mapped yet: 素材与发布 upload/push queue, Ops proxy profile subscription refresh, 任务管理 浏览器验证 batches, GitHub issue sync in 任务记录.
