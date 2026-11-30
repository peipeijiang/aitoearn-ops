# AiToEarn MCP capability matrix

Verified against the self-hosted AiToEarn deployment and TikTok account
`tiktok_-000gyDTQMPuiJyyKEwoJS925BbxCbKmWYpP` on 2026-11-30.

Status legend:

- **Verified**: called successfully against the live deployment.
- **Safe validation**: the call reached the correct upstream and returned an
  expected validation/status error without creating an unintended post.
- **Not executed**: intentionally not run because it spends model credits or
  would create a real engagement side effect.
- **Schema verified**: MCP parameter validation/dispatch was exercised without
  creating paid media.
- **Unsupported**: the platform capability registry says TikTok does not support
  the operation.
- **N/A**: the deployment has no account for that platform.

## Publishing

| Tool | Status | Verification |
| --- | --- | --- |
| `createChannelPublishFlow` | Verified | Created official Relay flows for a 2099 `SELF_ONLY` smoke test and real public posts. |
| `publishChannelTaskNow` | Safe validation | RELAY routing accepted the request; a cancelled task returned `This task status cannot be published now`. No unintended post was created. |
| `cancelChannelPublishTask` | Verified | A scheduled 2099 task was cancelled; final task status was `9`. |
| `updateChannelPublishAt` | Verified | Changed a scheduled task from `2099-01-01` to `2099-02-01`. |
| `requestChannelPublishUpdate` | Safe validation | Relay returned the real TikTok constraint: `This platform does not support updating published posts`. |
| `listChannelPublishRecords` | Verified | Returned published TikTok records with work links and task IDs. |
| `getChannelPublishRecordByRecordId` | Verified | Returned the requested published record. |
| `getChannelPublishRecordByTaskId` | Verified | Returned scheduled and cancelled task records. |
| `getChannelPublishRecordByFlowId` | Verified | Returned the requested Relay flow record. |

## Drafts and media

| Tool | Status | Verification |
| --- | --- | --- |
| `createDraft` | Verified | Created a temporary video draft in the default draft group. |
| `getDraftDetail` | Verified | Returned the temporary draft and media metadata. |
| `listDrafts` | Verified | Found the temporary draft by title. |
| `deleteDraft` | Verified | Deleted the temporary draft. |
| `getDraftGroupInfoByName` | Verified | Returned the default draft group. |
| `listDraftGroups` | Verified | Returned the default group with pagination metadata. |
| `createMedia` | Verified | Created a temporary media item from an existing official asset URL. |
| `listMedia` | Verified | Returned the temporary media item in its group. |
| `getMediaGroupInfoByName` | Verified | Returned a temporary media group after group creation. |
| `listMediaGroups` | Verified | Returned paginated media groups. |

Temporary draft, media, and media-group records created during verification were
deleted afterwards.

## AI drafts

| Tool | Status | Verification |
| --- | --- | --- |
| `createVideoDraft` | Schema verified | MCP schema correctly validates quantity/model/duration before dispatch. A live run is pending because it spends video-model credits. |
| `createImageTextDraft` | Schema verified | MCP schema correctly validates quantity/imageCount/model before dispatch. A live run is pending because it spends image/text-model credits. |
| `getDraftTaskStatus` | Not fully executed | An invalid synthetic task ID produces an internal error; a real generated task is required for a valid end-to-end check. |

Local video visual generation through Ops was separately verified with five
extracted video frames and successful title/body/hashtag persistence.

## Platforms

| Tool | Status | Verification |
| --- | --- | --- |
| `listChannelPlatforms` | Verified | Returned platform metadata. |
| `getChannelPlatform` | Verified | Returned TikTok capabilities, limits, options, analytics and engagement support. |
| `listBilibiliChannelPlatformCategories` | N/A | Relay forwarding is implemented; no Bilibili account is bound for live verification. |
| `listYoutubeChannelPlatformCategories` | N/A | Relay forwarding is implemented; no YouTube account is bound for live verification. |

## Works and analytics

These methods initially failed with `This account requires relay`. The expanded
patch now forwards them with the mapped `relayAccountRef`.

| Tool | Status | Verification |
| --- | --- | --- |
| `listChannelWorks` | Verified | Returned TikTok works, metrics, cover images and cursor pagination. |
| `getChannelWorkDetail` | Verified | Returned the published TikTok work and its snapshot. |
| `getChannelWorkLinkInfo` | Verified | Resolved the published TikTok URL. |
| `verifyChannelWorkOwnership` | Verified | Returned `owned: true`. |
| `getChannelAccountAnalytics` | Verified | Returned profile and account metrics. |
| `getChannelWorkAnalytics` | Verified | Returned work metrics and snapshots. |

TikTok account/work analytics can take around one to two minutes because the
official backend invokes the platform's analytics crawler.

## Engagement

| Tool | Status | Verification |
| --- | --- | --- |
| `listChannelEngagementComments` | Unsupported | TikTok capability registry: comments/list are not supported. Actual call returned `tiktok does not support this operation`. |
| `submitChannelEngagementComment` | Unsupported | TikTok does not advertise comment creation capability; not executed. |
| `callChannelEngagementFunction` | Unsupported | TikTok returns an empty supported-function list; not executed. |

The MCP contains relay-forwarding code for these methods so other platforms with
engagement support can use the same path. TikTok itself remains unsupported.

## Relay error propagation

`relay-client.service.js` is also overlaid so official business errors retain
their original code and message. Previously every nonzero Relay response was
rewritten as `Relay server unavailable`. For example, a TikTok update request
now correctly returns:

```text
This platform does not support updating published posts
```

instead of a misleading server outage.
