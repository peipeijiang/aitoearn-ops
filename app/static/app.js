const state = {
  drafts: [],
  accounts: [],
  meta: null,
  selected: null,
  filter: "all",
  query: "",
  uploading: false,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

const elements = {
  grid: $("#draft-grid"),
  empty: $("#empty-state"),
  search: $("#search-input"),
  dropzone: $("#dropzone"),
  fileInput: $("#file-input"),
  uploadProgress: $("#upload-progress"),
  uploadBar: $("#upload-progress i"),
  dialog: $("#editor-dialog"),
  close: $("#editor-close"),
  preview: $("#editor-media"),
  facts: $("#file-facts"),
  status: $("#editor-status"),
  title: $("#draft-title"),
  body: $("#draft-body"),
  tags: $("#draft-tags"),
  notes: $("#creative-notes"),
  locale: $("#copy-locale"),
  tone: $("#copy-tone"),
  aiInsight: $("#ai-insight"),
  aiVisualSummary: $("#ai-visual-summary"),
  aiTitleOptions: $("#ai-title-options"),
  aiFrameLabel: $("#ai-frame-label"),
  accounts: $("#accounts-list"),
  accountCount: $("#account-count"),
  privacy: $("#privacy-select"),
  scheduleMode: $("#schedule-mode"),
  scheduleAt: $("#schedule-at"),
  save: $("#save-button"),
  publish: $("#publish-button"),
  generate: $("#generate-button"),
  refresh: $("#refresh-button"),
  remove: $("#delete-button"),
  error: $("#editor-error"),
  toastRegion: $("#toast-region"),
  aiModel: $("#ai-model-label"),
};

const statusLabels = {
  draft: "待发布",
  queued: "已入队",
  publishing: "发布中",
  published: "已发布",
  failed: "失败",
  canceled: "已取消",
};

function escapeHTML(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(options.headers || {}),
    },
  });
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const detail = payload?.detail;
    const message = typeof detail === "string" ? detail : detail?.message || `请求失败（${response.status}）`;
    throw new Error(message);
  }
  return payload;
}

function toast(message, kind = "success") {
  const item = document.createElement("div");
  item.className = `toast${kind === "error" ? " is-error" : ""}`;
  item.textContent = message;
  elements.toastRegion.append(item);
  window.setTimeout(() => item.remove(), 4200);
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return "—";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 10 || unit === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds)) return "";
  const total = Math.max(0, Math.round(seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function formatDate(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function statusPill(status) {
  return `<span class="status-pill" data-status="${escapeHTML(status)}">${escapeHTML(statusLabels[status] || status)}</span>`;
}

function parseTags(value) {
  return [...new Set(value.split(/[\s,，]+/).map((tag) => tag.trim()).filter(Boolean))];
}

function tagText(tags) {
  return (tags || []).map((tag) => (String(tag).startsWith("#") ? String(tag) : `#${tag}`)).join(" ");
}

function apiFilter() {
  if (state.filter === "video") return { type: "video" };
  if (state.filter === "draft") return { status: "draft" };
  if (state.filter === "published") return { status: "published" };
  return {};
}

async function loadDrafts() {
  const params = new URLSearchParams({ limit: "80" });
  if (state.query) params.set("q", state.query);
  Object.entries(apiFilter()).forEach(([key, value]) => params.set(key, value));
  try {
    const payload = await api(`api/drafts?${params}`);
    state.drafts = payload.items;
    renderDrafts();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function loadAccounts() {
  try {
    const payload = await api("api/accounts");
    state.accounts = payload.items || [];
    elements.accountCount.textContent = state.accounts.length
      ? `${state.accounts.length} 个 TikTok 账号可用`
      : "没有可用的 TikTok 账号";
  } catch (error) {
    elements.accountCount.textContent = "账号读取失败";
    toast(error.message, "error");
  }
  renderAccounts();
}

async function loadMeta() {
  try {
    state.meta = await api("api/meta");
    elements.aiModel.textContent = `${state.meta.ai_model} · 多帧视觉识别`;
    $("#max-size-label").textContent = `${state.meta.max_upload_mb} MB`;
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderDrafts() {
  elements.grid.innerHTML = state.drafts
    .map((draft, index) => {
      const thumb = draft.thumbnail_url
        ? `<img src="${escapeHTML(draft.thumbnail_url)}" alt="" loading="lazy" />`
        : `<div class="no-thumb">${draft.media_type === "video" ? "VIDEO" : "IMAGE"}</div>`;
      const duration = draft.media_type === "video" && draft.duration_seconds
        ? `<span class="duration">${escapeHTML(formatDuration(draft.duration_seconds))}</span>`
        : "";
      const tags = (draft.tags || []).slice(0, 3).map((tag) => `<span>${escapeHTML(tag)}</span>`).join("");
      return `
        <button class="draft-card" data-draft-id="${escapeHTML(draft.id)}" style="animation-delay:${Math.min(index * 28, 240)}ms">
          <div class="card-media">
            ${thumb}
            ${statusPill(draft.status)}
            ${duration}
          </div>
          <div class="card-body">
            <div class="card-copy">
              <div class="card-title">${escapeHTML(draft.title || draft.original_filename)}</div>
              <p class="card-subtitle">${escapeHTML(draft.body || draft.notes || "尚未生成发布文案")}</p>
            </div>
            <div class="card-tags">${tags}</div>
            <div class="card-meta"><span>${escapeHTML(draft.media_type === "video" ? "视频" : "图片")} · ${escapeHTML(formatBytes(draft.size_bytes))}</span><span>${escapeHTML(formatDate(draft.created_at))}</span></div>
          </div>
        </button>`;
    })
    .join("");
  elements.empty.hidden = state.drafts.length > 0;
  elements.grid.hidden = state.drafts.length === 0;
  renderSummary();
}

function renderSummary() {
  const counts = { total: state.drafts.length, draft: 0, active: 0, published: 0 };
  for (const draft of state.drafts) {
    if (draft.status === "draft") counts.draft += 1;
    if (draft.status === "queued" || draft.status === "publishing") counts.active += 1;
    if (draft.status === "published") counts.published += 1;
  }
  $("#metric-total").textContent = counts.total;
  $("#metric-ready").textContent = counts.draft;
  $("#metric-active").textContent = counts.active;
  $("#metric-published").textContent = counts.published;
}

function renderAccounts(selectedIds = []) {
  if (!state.accounts.length) {
    elements.accounts.innerHTML = `<p class="account-empty">请先在 AiToEarn 绑定 TikTok 账号。</p>`;
    return;
  }
  const selected = new Set(selectedIds.length ? selectedIds : [state.accounts[0].id]);
  elements.accounts.innerHTML = state.accounts
    .map((account) => `
      <label class="account-option">
        <input type="checkbox" value="${escapeHTML(account.id)}" ${selected.has(account.id) ? "checked" : ""} />
        <img class="account-avatar" src="${escapeHTML(account.avatar || "")}" alt="" />
        <span><strong>${escapeHTML(account.nickname || account.account || "TikTok")}</strong><small>@${escapeHTML(account.account || "—")} · ${escapeHTML(String(account.fansCount ?? 0))} 粉丝 · ID: ${escapeHTML(account.id)}</small></span>
      </label>`)
    .join("");
}

function findDraft(id) {
  return state.drafts.find((draft) => draft.id === id) || state.selected;
}

function setEditorError(message = "") {
  elements.error.hidden = !message;
  elements.error.textContent = message;
}

function setButtonBusy(button, label, busy) {
  if (!button.dataset.originalHtml) button.dataset.originalHtml = button.innerHTML;
  button.disabled = busy;
  button.innerHTML = busy ? label : button.dataset.originalHtml;
}

function renderAiInsight(draft) {
  const summary = draft.ai_visual_summary || "";
  const titles = draft.ai_title_options || [];
  elements.aiInsight.hidden = !summary && !titles.length;
  elements.aiVisualSummary.textContent = summary;
  elements.aiFrameLabel.textContent = draft.ai_frame_count
    ? `已分析 ${draft.ai_frame_count} 个关键画面`
    : "基于封面画面";
  elements.aiTitleOptions.innerHTML = titles
    .map((title) => `<button type="button" class="ai-title-option${title === elements.title.value ? " is-selected" : ""}" data-title-option="${escapeHTML(title)}">${escapeHTML(title)}</button>`)
    .join("");
}

async function openEditor(id) {
  const draft = findDraft(id);
  if (!draft) return;
  state.selected = draft;
  setEditorError();
  elements.title.value = draft.title || "";
  elements.body.value = draft.body || "";
  elements.tags.value = tagText(draft.tags);
  elements.notes.value = draft.notes || "";
  elements.locale.value = draft.locale || "es-MX";
  elements.tone.value = "auto";
  elements.status.outerHTML = statusPill(draft.status).replace("class=\"status-pill\"", "id=\"editor-status\" class=\"status-pill\"");
  elements.status = $("#editor-status");
  elements.refresh.hidden = !draft.publish_flow_id || draft.status === "published";
  elements.privacy.value = "PUBLIC_TO_EVERYONE";
  elements.scheduleMode.value = "now";
  elements.scheduleAt.value = "";
  elements.scheduleAt.hidden = true;

  const media = draft.media_type === "video"
    ? `<video src="${escapeHTML(draft.media_url)}" poster="${escapeHTML(draft.thumbnail_url || "")}" controls preload="metadata"></video>`
    : `<img src="${escapeHTML(draft.media_url)}" alt="${escapeHTML(draft.title || "素材预览")}" />`;
  elements.preview.innerHTML = media;
  elements.facts.innerHTML = `
    <div><dt>原文件</dt><dd title="${escapeHTML(draft.original_filename)}">${escapeHTML(draft.original_filename)}</dd></div>
    <div><dt>格式</dt><dd>${escapeHTML(draft.media_type === "video" ? "视频" : "图片")} · ${escapeHTML(formatBytes(draft.size_bytes))}</dd></div>
    <div><dt>尺寸</dt><dd>${draft.width && draft.height ? `${draft.width} × ${draft.height}` : "—"}</dd></div>
    <div><dt>时长</dt><dd>${draft.duration_seconds ? formatDuration(draft.duration_seconds) : "—"}</dd></div>`;
  renderAccounts(draft.publish_account_ids || []);
  if (draft.work_link) {
    elements.refresh.hidden = false;
    elements.refresh.dataset.workLink = draft.work_link;
  }
  renderAiInsight(draft);
  if (!elements.dialog.open) elements.dialog.showModal();
}

function currentFormPayload() {
  return {
    title: elements.title.value.trim(),
    body: elements.body.value.trim(),
    tags: parseTags(elements.tags.value),
    notes: elements.notes.value.trim(),
    locale: elements.locale.value,
  };
}

async function saveSelected(quiet = false) {
  if (!state.selected) return null;
  setButtonBusy(elements.save, "保存中…", true);
  try {
    const draft = await api(`api/drafts/${state.selected.id}`, {
      method: "PATCH",
      body: JSON.stringify(currentFormPayload()),
    });
    state.selected = draft;
    const index = state.drafts.findIndex((item) => item.id === draft.id);
    if (index >= 0) state.drafts[index] = draft;
    if (!quiet) toast("已保存");
    return draft;
  } catch (error) {
    setEditorError(error.message);
    toast(error.message, "error");
    return null;
  } finally {
    setButtonBusy(elements.save, "保存中…", false);
  }
}

async function generateCopy() {
  if (!state.selected) return;
  setButtonBusy(elements.generate, "正在生成…", true);
  setEditorError();
  try {
    const result = await api(`api/drafts/${state.selected.id}/ai`, {
      method: "POST",
      body: JSON.stringify({
        notes: elements.notes.value.trim(),
        locale: elements.locale.value,
        tone: elements.tone.value,
        model: state.meta?.ai_model || null,
        tag_count: 5,
        title: elements.title.value.trim(),
        body: elements.body.value.trim(),
        tags: parseTags(elements.tags.value),
      }),
    });
    elements.title.value = result.title || "";
    elements.body.value = result.body || "";
    elements.tags.value = tagText(result.tags);
    const saved = await saveSelected(true);
    if (saved) renderAiInsight(saved);
    const visualNote = result.vision_used
      ? `已识别 ${result.frame_count} 个关键画面`
      : "未取得画面，已按文本生成";
    toast(`${visualNote}，文案已由 ${result.model} 生成并保存`);
  } catch (error) {
    setEditorError(error.message);
  } finally {
    setButtonBusy(elements.generate, "正在生成…", false);
  }
}

async function publishSelected() {
  if (!state.selected) return;
  const accountIds = $$('#accounts-list input[type="checkbox"]:checked').map((input) => input.value);
  if (!accountIds.length) {
    setEditorError("请至少选择一个 TikTok 账号");
    return;
  }
  let publishAt = null;
  if (elements.scheduleMode.value === "later") {
    if (!elements.scheduleAt.value) {
      setEditorError("请选择定时发布时间");
      return;
    }
    publishAt = new Date(elements.scheduleAt.value).toISOString();
  }
  setEditorError();
  const saved = await saveSelected(true);
  if (!saved) return;
  setButtonBusy(elements.publish, "提交中…", true);
  try {
    const payload = await api(`api/drafts/${state.selected.id}/publish`, {
      method: "POST",
      body: JSON.stringify({
        account_ids: accountIds,
        publish_at: publishAt,
        privacy: elements.privacy.value,
        ...currentFormPayload(),
      }),
    });
    state.selected = payload.item;
    const index = state.drafts.findIndex((item) => item.id === payload.item.id);
    if (index >= 0) state.drafts[index] = payload.item;
    elements.status.outerHTML = statusPill(payload.item.status).replace("class=\"status-pill\"", "id=\"editor-status\" class=\"status-pill\"");
    elements.status = $("#editor-status");
    elements.refresh.hidden = false;
    toast(publishAt ? "已提交定时发布任务" : "已提交发布任务");
    renderDrafts();
  } catch (error) {
    setEditorError(error.message);
  } finally {
    setButtonBusy(elements.publish, "提交中…", false);
  }
}

async function refreshSelected() {
  if (!state.selected) return;
  setButtonBusy(elements.refresh, "查询中…", true);
  try {
    const payload = await api(`api/drafts/${state.selected.id}/refresh`, { method: "POST" });
    state.selected = payload.item;
    const index = state.drafts.findIndex((item) => item.id === payload.item.id);
    if (index >= 0) state.drafts[index] = payload.item;
    elements.status.outerHTML = statusPill(payload.item.status).replace("class=\"status-pill\"", "id=\"editor-status\" class=\"status-pill\"");
    elements.status = $("#editor-status");
    if (payload.item.work_link) {
      toast(`作品已发布：${payload.item.work_link}`);
    } else {
      toast(statusLabels[payload.item.status] || "状态已更新");
    }
    renderDrafts();
  } catch (error) {
    setEditorError(error.message);
  } finally {
    setButtonBusy(elements.refresh, "查询中…", false);
  }
}

async function removeSelected() {
  if (!state.selected) return;
  const title = state.selected.title || state.selected.original_filename;
  if (!window.confirm(`从素材库删除“${title}”？已发布作品不会受影响。`)) return;
  const originalLabel = elements.remove.textContent;
  elements.remove.disabled = true;
  elements.remove.textContent = "删除中…";
  try {
    await api(`api/drafts/${state.selected.id}`, { method: "DELETE" });
    state.drafts = state.drafts.filter((item) => item.id !== state.selected.id);
    state.selected = null;
    elements.dialog.close();
    renderDrafts();
    toast("素材已从素材库移除");
  } catch (error) {
    toast(error.message, "error");
    elements.remove.disabled = false;
    elements.remove.textContent = originalLabel;
  }
}

function uploadFile(file) {
  if (!file || state.uploading) return;
  state.uploading = true;
  elements.uploadProgress.hidden = false;
  elements.uploadBar.style.width = "0%";
  elements.dropzone.setAttribute("aria-busy", "true");
  const form = new FormData();
  form.append("file", file);
  form.append("locale", "es-MX");
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "api/drafts");
  xhr.upload.addEventListener("progress", (event) => {
    if (event.lengthComputable) elements.uploadBar.style.width = `${Math.round((event.loaded / event.total) * 100)}%`;
  });
  xhr.addEventListener("load", async () => {
    state.uploading = false;
    elements.dropzone.removeAttribute("aria-busy");
    window.setTimeout(() => { elements.uploadProgress.hidden = true; }, 500);
    let payload;
    try { payload = JSON.parse(xhr.responseText); } catch { payload = {}; }
    if (xhr.status < 200 || xhr.status >= 300) {
      const detail = payload?.detail;
      toast(typeof detail === "string" ? detail : detail?.message || "上传失败", "error");
      return;
    }
    if (payload.duplicate) {
      toast("文件已存在，已为你打开原素材");
    } else {
      toast("素材已上传");
    }
    await loadDrafts();
    openEditor(payload.item.id);
  });
  xhr.addEventListener("error", () => {
    state.uploading = false;
    elements.dropzone.removeAttribute("aria-busy");
    elements.uploadProgress.hidden = true;
    toast("上传连接中断", "error");
  });
  xhr.send(form);
}

let searchTimer;
elements.search.addEventListener("input", () => {
  state.query = elements.search.value.trim();
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(loadDrafts, 220);
});

$$(".filter").forEach((button) => {
  button.addEventListener("click", () => {
    $$(".filter").forEach((item) => item.classList.toggle("is-active", item === button));
    state.filter = button.dataset.filter;
    loadDrafts();
  });
});

elements.grid.addEventListener("click", (event) => {
  const card = event.target.closest("[data-draft-id]");
  if (card) openEditor(card.dataset.draftId);
});

elements.dropzone.addEventListener("click", () => elements.fileInput.click());
elements.dropzone.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    elements.fileInput.click();
  }
});
elements.fileInput.addEventListener("change", () => {
  uploadFile(elements.fileInput.files?.[0]);
  elements.fileInput.value = "";
});
["dragenter", "dragover"].forEach((type) => elements.dropzone.addEventListener(type, (event) => {
  event.preventDefault();
  elements.dropzone.classList.add("is-dragging");
}));
["dragleave", "drop"].forEach((type) => elements.dropzone.addEventListener(type, (event) => {
  event.preventDefault();
  elements.dropzone.classList.remove("is-dragging");
}));
elements.dropzone.addEventListener("drop", (event) => uploadFile(event.dataTransfer?.files?.[0]));

elements.close.addEventListener("click", () => elements.dialog.close());
elements.dialog.addEventListener("click", (event) => {
  if (event.target === elements.dialog) elements.dialog.close();
});
elements.save.addEventListener("click", () => saveSelected());
elements.generate.addEventListener("click", generateCopy);
elements.aiTitleOptions.addEventListener("click", (event) => {
  const button = event.target.closest("[data-title-option]");
  if (!button) return;
  elements.title.value = button.dataset.titleOption;
  $$(".ai-title-option").forEach((item) => item.classList.toggle("is-selected", item === button));
});
elements.publish.addEventListener("click", publishSelected);
elements.refresh.addEventListener("click", refreshSelected);
elements.remove.addEventListener("click", removeSelected);
elements.scheduleMode.addEventListener("change", () => {
  elements.scheduleAt.hidden = elements.scheduleMode.value !== "later";
  if (elements.scheduleMode.value === "later" && !elements.scheduleAt.value) {
    const next = new Date(Date.now() + 60 * 60 * 1000);
    next.setSeconds(0, 0);
    const offset = next.getTimezoneOffset();
    elements.scheduleAt.value = new Date(next.getTime() - offset * 60_000).toISOString().slice(0, 16);
  }
});

Promise.all([loadMeta(), loadDrafts(), loadAccounts()]);



const authStatus = {pending: "待开始", waiting: "等待授权", awaiting_review: "待核对", canceled: "已取消", expired: "已过期", failed: "失败"};
const authSecrets = new Map();
const authInputQueues = new Map();
let activeAuth = null;
let authTimer = null;
let frameUrl = null;
const authDialog = $("#auth-viewer");

async function ensureAuthorizationSession() {
  const establish = () => api("api/authorization-session", {method: "POST", body: "{}", cache: "no-store"});
  // Serialize initial cookie creation across same-origin tabs when available.
  if (navigator.locks) return navigator.locks.request("ops-authorization-session", establish);
  if (window.isSecureContext) throw new Error("浏览器不支持安全的多标签页会话，请更换浏览器");
  return establish(); // The server rejects insecure use outside its test-only configuration.
}

async function authRequest(id, suffix, capability, body = {}) {
  return api(`api/authorization-tasks/${encodeURIComponent(id)}/${suffix}`, {
    method: "POST", headers: {"X-Viewer-Capability": capability}, body: JSON.stringify(body), cache: "no-store",
  });
}
async function loadAuthorizationTasks() {
  const list = $("#authorization-tasks");
  try {
    const result = await api("api/authorization-tasks");
    list.replaceChildren();
    for (const item of result.items) {
      const row = document.createElement("p");
      row.textContent = `${item.note || "未命名任务"} · ${item.expected_username ? "@" + item.expected_username : "未指定用户名"} · 第 ${item.attempt_count} 次尝试 · ${authStatus[item.status] || item.status} `;
      const reasons = {failed: "授权环境启动或运行失败", expired: "授权环境超时或服务已重启", canceled: "操作者已取消", awaiting_review: "无法可靠确认账号归属或授权状态，请人工核对"};
      if (item.status === "awaiting_review" && item.review_reason) reasons.awaiting_review = item.review_reason;
      if (reasons[item.status]) row.append(document.createTextNode(`（${reasons[item.status]}） `));
      let secret = authSecrets.get(item.id);
      if (!secret) { try { secret = sessionStorage.getItem(`auth:${item.id}`); } catch {} }
      if (secret && ["pending", "waiting"].includes(item.status)) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = item.status === "pending" ? "开始授权" : "打开画面";
        button.onclick = () => openAuth(item.id, secret, item.status);
        row.append(button);
      }
      if (["failed", "expired", "canceled"].includes(item.status)) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "重试";
        button.onclick = async () => {
          button.disabled = true;
          try {
            await ensureAuthorizationSession();
            const result = await api(`api/authorization-tasks/${encodeURIComponent(item.id)}/retry`, {method: "POST", body: "{}", cache: "no-store"});
            authSecrets.set(item.id, result.viewer_capability);
            try { sessionStorage.setItem(`auth:${item.id}`, result.viewer_capability); } catch {}
            await loadAuthorizationTasks();
          } catch (error) { toast(error.message, "error"); button.disabled = false; }
        };
        row.append(button);
      }
      list.append(row);
    }
    if (!result.items.length) list.textContent = "暂无授权任务。";
  } catch (error) { list.textContent = `任务读取失败：${error.message}`; }
}
async function openAuth(id, secret, status) {
  try {
    if (status === "pending") await authRequest(id, "start", secret);
    if (authInputQueues.has(id)) await authInputQueues.get(id).catch(() => { authInputQueues.delete(id); });
    activeAuth = {id, secret};
    $("#auth-viewer-status").textContent = "";
    authDialog.showModal();
    await refreshFrame();
    await loadAuthorizationTasks();
  } catch (error) { toast(error.message, "error"); await loadAuthorizationTasks(); }
}
async function refreshFrame() {
  if (!activeAuth) return;
  try {
    const {id, secret} = activeAuth;
    const response = await fetch(`api/authorization-tasks/${encodeURIComponent(id)}/viewer/frame`, {method: "POST", headers: {"X-Viewer-Capability": secret}, cache: "no-store"});
    if (!response.ok) throw new Error("画面已关闭或不可访问");
    const blob = await response.blob();
    if (!activeAuth || activeAuth.id !== id) return;
    if (frameUrl) URL.revokeObjectURL(frameUrl);
    frameUrl = URL.createObjectURL(blob);
    $("#auth-frame").src = frameUrl;
    authTimer = setTimeout(refreshFrame, 1000);
  } catch (error) { $("#auth-viewer-status").textContent = error.message; }
}
function authInput(action) {
  if (!activeAuth || activeAuth.ending) return;
  const {id, secret} = activeAuth;
  const previous = authInputQueues.get(id) || Promise.resolve();
  const next = previous.then(() => authRequest(id, "viewer/input", secret, action));
  authInputQueues.set(id, next);
  next.catch(error => { $("#auth-viewer-status").textContent = error.message; });
}
const authFrame = $("#auth-frame");
let dragPoints = null;
function framePoint(event) {
  const rect = authFrame.getBoundingClientRect();
  return [Math.max(0, Math.min(1023, Math.floor((event.clientX - rect.left) * 1024 / rect.width))),
          Math.max(0, Math.min(767, Math.floor((event.clientY - rect.top) * 768 / rect.height)))];
}
authFrame.addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  event.preventDefault();
  authFrame.setPointerCapture(event.pointerId);
  dragPoints = [framePoint(event)];
});
authFrame.addEventListener("pointermove", event => {
  if (dragPoints && dragPoints.length < 199) dragPoints.push(framePoint(event));
});
authFrame.addEventListener("pointerup", event => {
  if (!dragPoints) return;
  const end = framePoint(event), start = dragPoints[0];
  dragPoints.push(end);
  if (Math.hypot(end[0] - start[0], end[1] - start[1]) < 4) authInput({type: "click", x: end[0], y: end[1]});
  else authInput({type: "drag", points: dragPoints});
  dragPoints = null;
});
authFrame.addEventListener("pointercancel", () => { dragPoints = null; });
$("#auth-frame").addEventListener("wheel", (event) => { event.preventDefault(); authInput({type: "scroll", delta: Math.max(-1000, Math.min(1000, event.deltaY))}); }, {passive: false});
$("#auth-send").onclick = () => { const input = $("#auth-text"); const text = input.value; input.value = ""; authInput({type: "text", text}); };
for (const [id, key] of [["auth-enter", "Enter"], ["auth-tab", "Tab"], ["auth-backspace", "Backspace"]]) $("#" + id).onclick = () => authInput({type: "key", key});
async function endAuth(action) {
  if (!activeAuth) return;
  const current = activeAuth;
  const {id, secret} = current;
  current.ending = true;
  try {
    const pending = authInputQueues.get(id) || Promise.resolve();
    if (action === "cancel") await pending.catch(() => {});
    else await pending;
    await authRequest(id, action, secret);
    authInputQueues.delete(id);
    authSecrets.delete(id); try { sessionStorage.removeItem(`auth:${id}`); } catch {}
    activeAuth = null; clearTimeout(authTimer); authDialog.close();
    if (frameUrl) URL.revokeObjectURL(frameUrl); frameUrl = null;
    $("#auth-frame").removeAttribute("src");
    await loadAuthorizationTasks();
  } catch (error) { current.ending = false; $("#auth-viewer-status").textContent = error.message; }
}
$("#auth-finish").onclick = () => endAuth("finish");
$("#auth-cancel").onclick = () => endAuth("cancel");
function leaveViewer() {
  activeAuth = null; clearTimeout(authTimer); authDialog.close();
  if (frameUrl) URL.revokeObjectURL(frameUrl); frameUrl = null;
  $("#auth-frame").removeAttribute("src");
}
$("#auth-return").onclick = leaveViewer;
authDialog.addEventListener("cancel", (event) => { event.preventDefault(); leaveViewer(); });
$("#authorization-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const entries = form.elements.batch_entries.value.split(/\r?\n/).filter(line => line.trim());
  const resultText = $("#batch-result");
  for (const [index, line] of entries.entries()) {
    const parts = line.split("\t");
    const note = parts[0].trim();
    const username = (parts[1] || "").trim();
    if (parts.length > 2 || !note || note.length > 200 || username.length > 24 || !/^@?[A-Za-z0-9._]*$/.test(username)) {
      resultText.textContent = `第 ${index + 1} 行格式无效，请填写备注并用 Tab 分隔可选用户名。`;
      return;
    }
  }
  if (!entries.length) return;
  const button = form.querySelector("button");
  button.disabled = true;
  let created = 0;
  let storageUnavailable = false;
  try {
    try { await ensureAuthorizationSession(); }
    catch (error) { resultText.textContent = `无法建立授权操作会话：${error.message}`; return; }
    for (const line of entries) {
      const [note, username = ""] = line.split("\t");
      // Remove the attempted line first: a lost response cannot safely be retried automatically.
      form.elements.batch_entries.value = entries.slice(created + 1).join("\n");
      let result;
      try {
        result = await api("api/authorization-tasks", {method: "POST", body: JSON.stringify({note: note.trim(), expected_username: username.trim()})});
      } catch (error) {
        resultText.textContent = `已创建 ${created} 项；第 ${created + 1} 项结果未知，请先查看任务列表，勿盲目重复创建。后续未提交的行已保留。` +
          (storageUnavailable ? " 浏览器无法保存凭据，关闭或刷新标签页后将无法打开已创建任务。" : "");
        return;
      }
      authSecrets.set(result.item.id, result.viewer_capability);
      try { sessionStorage.setItem(`auth:${result.item.id}`, result.viewer_capability); }
      catch { storageUnavailable = true; }
      created++;
    }
    resultText.textContent = `成功创建 ${created} 项，可分别启动，最多同时运行两个授权环境。` +
      (storageUnavailable ? " 浏览器无法保存凭据，关闭或刷新标签页后将无法打开已创建任务。" : "");
  } finally {
    button.disabled = false;
    await loadAuthorizationTasks();
  }
});
loadAuthorizationTasks();
