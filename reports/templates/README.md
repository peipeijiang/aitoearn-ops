# AiToEarn 一图报表模板

- [TikTok 矩阵与工程周报](weekly-report.html)汇总账号实发、满 24 小时作品表现、工程提交、里程碑、风险与下周行动。
- [TikTok 视频效果统计](video-performance.html)汇总实发、播放与互动、逐日节奏、账号覆盖和逐条作品台账。

## 生成一份新报告

1. 通过 Codex 的 [`aitoearn` MCP](../../README.md#在-codex-发布视频) 按本期日期和时区取数。用 `listChannelPublishRecords` 核对任务状态和实发时间，用 `listChannelWorks` 核对作品 ID。再用 `getChannelAccountAnalytics` 和 `getChannelWorkAnalytics` 读取账号与单条作品指标。
2. 将对应的 HTML、`report.css` 和 `report.js` 放在同一目录。编辑 HTML 中的 `report-data` JSON，填写统计周期、采集时点、账号和视频记录，再替换结论及备注。使用真实数据时将 `sample` 设为 `false`。保留 JSON 的双引号，正文里的 `<` 写成 `\u003c`。
3. 在浏览器中直接打开本地 HTML。页面离线计算汇总和图表。用浏览器的全文截图功能导出一张 PNG，例如在 Chrome 开发者工具命令菜单选择 “Capture full size screenshot”。建议先把浏览器视口调到约 1,680 像素宽。

## 填写数据

| 字段 | 取值 |
| --- | --- |
| `period` | `start` 和 `end` 是含首尾的本地日期，跨度 1 至 7 天。使用 `YYYY-MM-DD`。用 `timezone` 指定日期划分时区，例如 `Asia/Shanghai` |
| `snapshot` | 采集时点。使用含偏移的时间，例如 `2026-04-13T10:00:00+08:00` |
| `accounts` | 每个账号填写唯一 `id`、`name`、`handle` 和 `state`。周报还可填快照粉丝 `followers` 和累计作品 `totalWorks` |
| `videos` | 每行是一条作品或任务。用 `account` 对应账号 ID，用作品或任务 ID 作为唯一 `id`。已实发用平台发布时间，其他状态用任务时间。时间字段 `date` 必须带时区 |
| `videos[].stage` | `published` 已实发，`queued` 已入队，`publishing` 发布中，`failed` 失败，`canceled` 已取消，`unknown` 待核对 |
| 作品指标 | `views`、`likes`、`comments`、`shares` 使用非负整数。真实零填 `0`，缺失填 `null`。可用 `note` 说明缺失原因 |
| 说明项 | `insights`、`risks`、`actions`、`notes` 各项填写 `title` 和 `body`，可选 `tag`。`engineering` 在周报中填写每日提交 `commitsByDay`、`milestones` 和 `tools` |

## 统计口径

- 日期按 `period.timezone` 划分。统计周期之外的记录不进入本期报告。
- 实发成功率的分母为已实发和失败。处理中、待核对和已取消另列。
- 实发与效果分别统计。作品没有返回播放数据时，实发仍计数，播放总量和均量只计算有值作品。真实零播放计入均播分母，但不会进入有播放排行榜。
- 点赞率为同时有播放和点赞数据、且播放大于零的作品的总点赞除以总播放，不对每条作品的百分比求平均。满 24 小时按实发和采集时点之差计算。
- 作品数据取平台在采集时点返回的累计值。周报的工程提交按采集到的日期求和，缺失日显示为 “—”。

模板只含演示数据。根据仓库的公开范围，脱敏后再提交具体周次的报表。
