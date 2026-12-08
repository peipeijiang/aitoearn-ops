"""One vocabulary for authorization outcomes, shared by API and UI.

The status column says where a task is; ``reason_code`` says why it is there.
Humans read the sentence and the action, not the code.
"""

from __future__ import annotations

from typing import Any

# code -> (short label, one sentence for a human, what to do next)
REASONS: dict[str, tuple[str, str, str]] = {
    "waiting": ("等待授权", "", ""),
    "awaiting_review": ("待核对", "授权结果需要核对。", ""),
    "queued": ("排队中", "前面还有任务在跑，轮到它会自动开始。", "等一会儿，不用操作。"),
    "starting": ("正在打开", "正在连代理并启动浏览器，通常 10 到 20 秒。", "等画面出来。"),
    "awaiting_human": (
        "待你处理",
        "浏览器停在一个需要人看的页面，会话保留着，等你处理。",
        "打开画面，完成验证码或点继续授权。",
    ),
    "human_timeout": (
        "已关闭",
        "保留时间内没有人处理，浏览器已经关闭。",
        "点重试重新发起一次。",
    ),
    "bound": ("绑定成功", "账号已绑定，本地授权状态正常。", "不需要操作。"),
    "login_rejected": (
        "登录未通过",
        "TikTok 没有接受这次登录，页面还停在登录表单。",
        "检查页面提示再决定是否重试。",
    ),
    "captcha": (
        "需要验证",
        "TikTok 要求验证码或二次验证。",
        "打开画面手动完成，或点重试。",
    ),
    "relay_unavailable": (
        "服务未响应",
        "官方 Relay 服务这次没有返回授权链接。",
        "点重试。",
    ),
    "browser_start_failed": (
        "浏览器没起来",
        "授权浏览器初始化失败，通常是出口代理连不上。",
        "换一个节点再点重试。",
    ),
    "proxy_unreachable": (
        "代理不通",
        "浏览器拿不到网络，检查这个账号配的出口。",
        "换节点或改用统一代理。",
    ),
    "sync_timeout": (
        "没等到回调",
        "提交后没有收到授权回调，可能卡在 TikTok 的某个确认页。",
        "打开画面看一眼，还没过就点重试。",
    ),
    "canceled": ("已取消", "这个任务被取消了。", "需要的话重新提交。"),
    "unknown": ("失败", "这次没有成功，原因见下面这句。", "看句子里的提示再决定重试。"),
}

STATUS_LABELS = {
    "pending": "等待中",
    "waiting": "待核对",
    "completed": "已绑定",
    "expired": "已过期",
    "failed": "失败",
    "canceled": "已取消",
}

TONE = {
    "awaiting_human": "attention",
    "bound": "ok",
    "human_timeout": "muted",
    "canceled": "muted",
}


def describe(task: dict[str, Any], human_seconds_left: int | None = None) -> dict[str, Any]:
    """Return the label, sentence, action and tone for one task row."""
    code = (task.get("reason_code") or "").strip()
    status = (task.get("status") or "").strip()
    if not code:
        code = _code_from_status(status, task)
    label, sentence, action = REASONS.get(code, REASONS["unknown"])
    if code == "awaiting_human" and human_seconds_left is not None:
        minutes = max(1, round(human_seconds_left / 60))
        sentence = f"等你处理，浏览器还会保留约 {minutes} 分钟。"
    return {
        "reason_code": code,
        "label": label,
        "sentence": sentence,
        "action": action,
        "tone": TONE.get(code, "attention" if status == "waiting" else "plain"),
    }


def _code_from_status(status: str, task: dict[str, Any]) -> str:
    if status == "completed":
        return "bound"
    if status == "canceled":
        return "canceled"
    if status == "pending":
        return "queued"
    if status == "waiting":
        return "awaiting_human" if task.get("attention_required") else "waiting"
    if status == "awaiting_review":
        return "awaiting_review"
    if status == "expired":
        return "human_timeout" if task.get("attention_required") else "unknown"
    return "unknown"
