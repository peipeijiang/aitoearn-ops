"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.ChannelsMcpService = void 0;
const tslib_1 = require("tslib");
const common_1 = require("@nestjs/common");
const common_2 = require("@yikart/common");
const mongodb_1 = require("@yikart/mongodb");
const config_1 = require("../../../config");
const analytics_service_1 = require("../analytics/analytics.service");
const engagement_service_1 = require("../engagement/engagement.service");
const platforms_registry_1 = require("../platforms/platforms.registry");
const platforms_service_1 = require("../platforms/platforms.service");
const publish_flow_service_1 = require("../publish/flows/publish-flow.service");
const publish_record_read_service_1 = require("../publish/records/publish-record-read.service");
const publish_task_service_1 = require("../publish/tasks/publish-task.service");
const relay_account_exception_1 = require("../relay/relay-account.exception");
const relay_client_service_1 = require("../relay/relay-client.service");
const work_service_1 = require("../works/work.service");
let ChannelsMcpService = class ChannelsMcpService {
    constructor(publishFlowService, publishTaskService, recordReadService, analyticsService, engagementService, workService, registry, platformsService, relayClientService) {
        this.publishFlowService = publishFlowService;
        this.publishTaskService = publishTaskService;
        this.recordReadService = recordReadService;
        this.analyticsService = analyticsService;
        this.engagementService = engagementService;
        this.workService = workService;
        this.registry = registry;
        this.platformsService = platformsService;
        this.relayClientService = relayClientService;
    }
    async createChannelPublishFlow(userId, params) {
        try {
            return await this.publishFlowService.createFlow(userId, {
                ...params,
                context: {
                    ...params.context,
                    source: mongodb_1.PublishRecordSource.Mcp,
                },
            });
        }
        catch (error) {
            if (!(error instanceof relay_account_exception_1.RelayAccountException) || !this.relayClientService?.enabled) {
                throw error;
            }
            const targetBody = await this.prepareRelayPublishBody(error, params);
            return this.relayClientService.post('/v2/channels/publish/flows', targetBody);
        }
    }
    async prepareRelayPublishBody(exception, params) {
        let targetBodyText = JSON.stringify(params);
        for (const [originalAccountId, relayAccountRef] of exception.accountIdMap) {
            targetBodyText = targetBodyText.replaceAll(originalAccountId, relayAccountRef);
        }
        return this.replaceRelayMediaUrls(JSON.parse(targetBodyText));
    }
    async replaceRelayMediaUrls(body) {
        const assets = config_1.config.assets;
        const localUrlPrefixes = [assets?.endpoint, assets?.cdnEndpoint]
            .filter(Boolean)
            .map(prefix => prefix.replace(/\/+$/, ''));
        if (!body || localUrlPrefixes.length === 0) {
            return body;
        }
        let bodyText = JSON.stringify(body);
        const escapedPrefixes = localUrlPrefixes.map(prefix => prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
        const urlPattern = new RegExp(`(${escapedPrefixes.join('|')})/[^"\\s]+`, 'g');
        const localUrls = [...new Set(bodyText.match(urlPattern) || [])];
        for (const localUrl of localUrls) {
            let downloadUrl = localUrl;
            const cdnPrefix = assets?.cdnEndpoint?.replace(/\/+$/, '');
            const endpointPrefix = assets?.endpoint?.replace(/\/+$/, '');
            if (cdnPrefix && endpointPrefix && localUrl.startsWith(cdnPrefix)) {
                const bucket = assets?.bucketName || '';
                const internalBase = `${endpointPrefix}${bucket ? `/${bucket}` : ''}`;
                downloadUrl = localUrl.replace(cdnPrefix, internalBase);
            }
            const relayUrl = await this.relayClientService.uploadFileFromLocalUrl(downloadUrl);
            bodyText = bodyText.replaceAll(localUrl, relayUrl);
        }
        return JSON.parse(bodyText);
    }
    relayAccountRef(error, localAccountId) {
        if (!(error instanceof relay_account_exception_1.RelayAccountException) || !this.relayClientService?.enabled) {
            return null;
        }
        return error.accountIdMap.get(localAccountId) || error.relayAccountRef || null;
    }
    shouldForwardTaskOperation(error) {
        return this.relayClientService?.enabled && ((error instanceof relay_account_exception_1.RelayAccountException) || (error instanceof common_2.AppException && error.code === common_2.ResponseCode.PublishTaskNotFound));
    }
    async listChannelPublishRecords(userId, params) {
        return this.recordReadService.listByUserId(userId, params);
    }
    async getChannelPublishRecordByRecordId(userId, params) {
        const record = await this.recordReadService.getDetail(params.recordId, userId);
        if (!record) {
            throw new common_2.AppException(common_2.ResponseCode.PublishRecordNotFound);
        }
        return record;
    }
    async getChannelPublishRecordByTaskId(userId, params) {
        return this.recordReadService.getByTaskId(userId, params.taskId);
    }
    async getChannelPublishRecordByFlowId(userId, params) {
        return this.recordReadService.getByFlowId(userId, params.flowId);
    }
    async publishChannelTaskNow(userId, params) {
        try {
            await this.publishTaskService.publishNow(userId, params.taskId);
        }
        catch (error) {
            if (!this.shouldForwardTaskOperation(error)) {
                throw error;
            }
            return this.relayClientService.post(`/v2/channels/publish/tasks/${encodeURIComponent(params.taskId)}/publish-now`, {});
        }
        return { taskId: params.taskId };
    }
    async cancelChannelPublishTask(userId, params) {
        try {
            await this.publishTaskService.cancelTask(userId, params.taskId);
        }
        catch (error) {
            if (!this.shouldForwardTaskOperation(error)) {
                throw error;
            }
            return this.relayClientService.delete(`/v2/channels/publish/tasks/${encodeURIComponent(params.taskId)}`);
        }
        return { taskId: params.taskId };
    }
    async updateChannelPublishAt(userId, params) {
        try {
            await this.publishTaskService.updatePublishAt(userId, params.taskId, params.publishAt);
        }
        catch (error) {
            if (!this.shouldForwardTaskOperation(error)) {
                throw error;
            }
            return this.relayClientService.patch(`/v2/channels/publish/tasks/${encodeURIComponent(params.taskId)}/publish-at`, { publishAt: params.publishAt });
        }
        return { taskId: params.taskId, publishAt: params.publishAt };
    }
    async requestChannelPublishUpdate(userId, params) {
        try {
            await this.publishTaskService.requestUpdate(userId, params.taskId, params.data);
        }
        catch (error) {
            if (!this.shouldForwardTaskOperation(error)) {
                throw error;
            }
            return this.relayClientService.post(`/v2/channels/publish/tasks/${encodeURIComponent(params.taskId)}/update`, params.data);
        }
        return { taskId: params.taskId };
    }
    async listChannelPlatforms() {
        return this.registry.listMetadata();
    }
    async getChannelPlatform(params) {
        const platform = this.registry.listMetadata()
            .find(item => item.platform === params.platform);
        if (!platform) {
            throw new common_2.AppException(common_2.ResponseCode.PlatformNotSupported, { platform: params.platform });
        }
        return platform;
    }
    async listBilibiliChannelPlatformCategories(userId, params) {
        try {
            return await this.platformsService.getAccountValues(userId, params.accountId, 'tid');
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get(`/v2/channels/accounts/${encodeURIComponent(relayAccountRef)}/publish-options/tid/values`);
        }
    }
    async listYoutubeChannelPlatformCategories(userId, params) {
        try {
            return await this.platformsService.getAccountValues(userId, params.accountId, 'categoryId', {
                id: params.id,
                regionCode: params.regionCode,
            });
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get(`/v2/channels/accounts/${encodeURIComponent(relayAccountRef)}/publish-options/categoryId/values`, {
                id: params.id,
                regionCode: params.regionCode,
            });
        }
    }
    async getChannelWorkLinkInfo(userId, params) {
        try {
            return await this.workService.getLinkInfo(userId, params.platform, params.link, params.accountId);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get('/v2/channels/works/link-info', {
                platform: params.platform,
                link: params.link,
                accountId: relayAccountRef,
            });
        }
    }
    async listChannelWorks(userId, params) {
        try {
            return await this.workService.listWorks(userId, params.platform, params.accountId, params.pagination);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get(`/v2/channels/works/${encodeURIComponent(params.platform)}`, {
                accountId: relayAccountRef,
                ...(params.pagination ? { pagination: params.pagination } : {}),
            });
        }
    }
    async getChannelWorkDetail(userId, params) {
        try {
            return await this.workService.getDetail(userId, params.platform, params.platformWorkId, params.accountId);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get(`/v2/channels/works/${encodeURIComponent(params.platform)}/${encodeURIComponent(params.platformWorkId)}`, { accountId: relayAccountRef });
        }
    }
    async verifyChannelWorkOwnership(userId, params) {
        try {
            return await this.workService.verifyOwnership(userId, params.platform, params.platformWorkId, params.candidateAccountId);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.candidateAccountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.post(`/v2/channels/works/${encodeURIComponent(params.platform)}/${encodeURIComponent(params.platformWorkId)}/ownership/verify`, { candidateAccountId: relayAccountRef });
        }
    }
    async getChannelAccountAnalytics(userId, params) {
        try {
            return await this.analyticsService.fetchAccountAnalytics(userId, params.accountId, {
                since: params.since,
                until: params.until,
            });
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get(`/v2/channels/accounts/${encodeURIComponent(relayAccountRef)}/analytics`, {
                since: params.since,
                until: params.until,
            });
        }
    }
    async getChannelWorkAnalytics(userId, params) {
        try {
            return await this.analyticsService.fetchWorkAnalytics(userId, params.platform, params.platformWorkId, params.accountId);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get(`/v2/channels/works/${encodeURIComponent(params.platform)}/${encodeURIComponent(params.platformWorkId)}/analytics`, { accountId: relayAccountRef });
        }
    }
    async listChannelEngagementComments(userId, params) {
        try {
            return await this.engagementService.listComments(userId, params.platform, params.platformWorkId, params.accountId, params.pagination);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.get('/v2/channels/engagement/comments', {
                platform: params.platform,
                platformWorkId: params.platformWorkId,
                accountId: relayAccountRef,
                ...(params.pagination ? { pagination: params.pagination } : {}),
            });
        }
    }
    async submitChannelEngagementComment(userId, params) {
        try {
            return await this.engagementService.createComment(userId, params.accountId, params.platform, params.platformWorkId, params.content, params.parentCommentId);
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.post(`/v2/channels/engagement/comments?accountId=${encodeURIComponent(relayAccountRef)}`, {
                platform: params.platform,
                platformWorkId: params.platformWorkId,
                content: params.content,
                parentCommentId: params.parentCommentId,
            });
        }
    }
    async callChannelEngagementFunction(userId, params) {
        try {
            return await this.engagementService.callFunction(userId, params.accountId, {
                platform: params.platform,
                name: params.name,
                data: params.data,
            });
        }
        catch (error) {
            const relayAccountRef = this.relayAccountRef(error, params.accountId);
            if (!relayAccountRef) {
                throw error;
            }
            return this.relayClientService.post(`/v2/channels/engagement/function?accountId=${encodeURIComponent(relayAccountRef)}`, {
                platform: params.platform,
                name: params.name,
                data: params.data,
            });
        }
    }
};
exports.ChannelsMcpService = ChannelsMcpService;
exports.ChannelsMcpService = ChannelsMcpService = tslib_1.__decorate([
    (0, common_1.Injectable)(),
    tslib_1.__metadata("design:paramtypes", [publish_flow_service_1.PublishFlowService,
        publish_task_service_1.PublishTaskService,
        publish_record_read_service_1.PublishRecordReadService,
        analytics_service_1.AnalyticsService,
        engagement_service_1.EngagementService,
        work_service_1.WorkService,
        platforms_registry_1.PlatformIntegrationRegistry,
        platforms_service_1.PlatformsService,
        relay_client_service_1.RelayClientService])
], ChannelsMcpService);
//# sourceMappingURL=channels.mcp.service.js.map
