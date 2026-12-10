# Feature map — AiToEarn Ops console

Index of the user-facing journeys this repo is verified through. One file per
feature; each names the surface, how to reach it, how to drive it, and the end
state that counts as proof.

| Feature | File | Primary surface |
|---|---|---|
| Cloud workspace lifecycle | [cloud-workspace-lifecycle.md](cloud-workspace-lifecycle.md) | `/ops/cloud` cards + `POST /api/cloud-spaces/{id}/start|stop` |
| TikTok warmup (browse / watch / like) | [tiktok-warmup.md](tiktok-warmup.md) | `POST /api/cloud-spaces/{id}/rpa/executions` |
| Workspace proxy selection | [proxy-selection.md](proxy-selection.md) | `#workspace-dialog` in `/ops/cloud` |
| Batch account authorization | [batch-login.md](batch-login.md) | `/api/batch-login*` + `在线文档批量登录` |

Not mapped yet (present in the UI, no journey written): 素材与发布 upload and
push queue (`/ops`), 排程 (`/rpa/schedules`), Ops 系统代理订阅刷新, GitHub issue
sync in 任务记录.
