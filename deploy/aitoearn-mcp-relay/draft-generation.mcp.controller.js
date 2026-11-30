"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.DraftGenerationMcpController = void 0;
const tslib_1 = require("tslib");
const common_1 = require("@nestjs/common");
const aitoearn_ai_client_1 = require("@yikart/aitoearn-ai-client");
const aitoearn_ai_shared_1 = require("@yikart/aitoearn-ai-shared");
const common_2 = require("@yikart/common");
const nest_mcp_1 = require("@yikart/nest-mcp");
const zod_1 = require("zod");
let DraftGenerationMcpController = class DraftGenerationMcpController {
    constructor(aiClientService) {
        this.aiClientService = aiClientService;
    }
    async createVideoDraft(params) {
        const user = (0, common_2.getUser)();
        const result = await this.aiClientService.ai.createDraftV2({
            userId: user.id,
            userType: common_2.UserType.User,
            ...params,
        });
        return (0, common_2.toTextResult)(`Video draft generation started. Task IDs: ${result.taskIds.join(', ')}\nUse getDraftTaskStatus to check progress.`);
    }
    async createImageTextDraft(params) {
        const user = (0, common_2.getUser)();
        const result = await this.aiClientService.ai.createImageTextDraft({
            userId: user.id,
            userType: common_2.UserType.User,
            ...params,
        });
        return (0, common_2.toTextResult)(`Image-text draft generation started. Task IDs: ${result.taskIds.join(', ')}\nUse getDraftTaskStatus to check progress.`);
    }
    async getDraftTaskStatus(params) {
        if (!/^[0-9a-f]{24}$/i.test(params.taskId)) {
            return (0, common_2.toTextResult)('Draft task not found', true);
        }
        const user = (0, common_2.getUser)();
        const task = await this.aiClientService.ai.getDraftTask({
            userId: user.id,
            userType: common_2.UserType.User,
            taskId: params.taskId,
        });
        return (0, common_2.toYamlTextResult)(task);
    }
};
exports.DraftGenerationMcpController = DraftGenerationMcpController;
tslib_1.__decorate([
    (0, nest_mcp_1.Tool)({
        name: 'createVideoDraft',
        description: 'Generate video content drafts using AI. For draftType=draft, prompt provides the video subject/content and captionPrompt provides social title, description, topic, tone, CTA, and length requirements. When draftType=video, only media is generated and prompt is the pure video prompt. Returns task IDs, use getDraftTaskStatus to check progress.',
        parameters: aitoearn_ai_shared_1.CreateDraftGenerationV2DtoSchema,
    }),
    tslib_1.__metadata("design:type", Function),
    tslib_1.__metadata("design:paramtypes", [Object]),
    tslib_1.__metadata("design:returntype", Promise)
], DraftGenerationMcpController.prototype, "createVideoDraft", null);
tslib_1.__decorate([
    (0, nest_mcp_1.Tool)({
        name: 'createImageTextDraft',
        description: 'Generate image-text content drafts using AI. For draftType=draft, prompt provides the image subject/content and captionPrompt provides social title, description, topic, tone, CTA, and length requirements. When draftType=image, only media is generated and prompt is the pure image prompt. Returns task IDs, use getDraftTaskStatus to check progress.',
        parameters: aitoearn_ai_shared_1.CreateImageTextDraftDtoSchema,
    }),
    tslib_1.__metadata("design:type", Function),
    tslib_1.__metadata("design:paramtypes", [Object]),
    tslib_1.__metadata("design:returntype", Promise)
], DraftGenerationMcpController.prototype, "createImageTextDraft", null);
tslib_1.__decorate([
    (0, nest_mcp_1.Tool)({
        name: 'getDraftTaskStatus',
        description: 'Get the status and result of a draft generation task. Status: generating, success, or failed. Returns generated content details on success.',
        parameters: zod_1.z.object({ taskId: zod_1.z.string().describe('Draft generation task ID') }),
    }),
    tslib_1.__metadata("design:type", Function),
    tslib_1.__metadata("design:paramtypes", [Object]),
    tslib_1.__metadata("design:returntype", Promise)
], DraftGenerationMcpController.prototype, "getDraftTaskStatus", null);
exports.DraftGenerationMcpController = DraftGenerationMcpController = tslib_1.__decorate([
    (0, common_1.Injectable)(),
    tslib_1.__metadata("design:paramtypes", [aitoearn_ai_client_1.AitoearnAiClientService])
], DraftGenerationMcpController);
//# sourceMappingURL=draft-generation.mcp.controller.js.map
