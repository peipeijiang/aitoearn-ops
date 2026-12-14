const state = {
  drafts: [],
  accounts: [],
  meta: null,
  selected: null,
  filter: "all",
  query: "",
  view: "cards",
  pane: "library",
  paneScroll: { library: 0, authorization: 0 },
  uploading: false,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

const elements = {
  panes: {
    library: $("#library-panel"),
    authorization: $("#authorization-panel"),
  },
  tabs: $$("#workspace-tabs [role=tab]"),
  views: $$("#draft-views [data-view]"),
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

let draftLoadSeq = 0;
let draftPollTimer = null;

function scheduleDraftPoll() {
  if (draftPollTimer) window.clearTimeout(draftPollTimer);
  const hasInFlight = state.drafts.some((item) => item.status === "queued" || item.status === "publishing");
  const delay = hasInFlight ? 5000 : 15000;
  draftPollTimer = window.setTimeout(() => {
    if (!document.hidden) {
      loadDrafts({ silent: true });
    } else {
      scheduleDraftPoll();
    }
  }, delay);
}

async function loadDrafts({ silent = false } = {}) {
  const seq = ++draftLoadSeq;
  const params = new URLSearchParams({ limit: "80" });
  if (state.query) params.set("q", state.query);
  Object.entries(apiFilter()).forEach(([key, value]) => params.set(key, value));
  try {
    const payload = await api(`api/drafts?${params}`);
    if (seq !== draftLoadSeq) return;
    state.drafts = payload.items;
    renderDrafts();
    if (elements.dialog.open && state.selected) {
      const updated = payload.items.find((item) => item.id === state.selected.id);
      if (updated) {
        const prevStatus = state.selected.status;
        state.selected = updated;
        elements.status.dataset.status = updated.status;
        elements.status.textContent = statusLabels[updated.status] || updated.status;
        elements.refresh.hidden = !updated.publish_flow_id && !updated.work_link;
        if (updated.work_link) {
          elements.refresh.dataset.workLink = updated.work_link;
        }
        if (prevStatus !== "published" && updated.status === "published") {
          toast(updated.work_link ? `作品已发布：${updated.work_link}` : "作品已发布");
        }
      }
    }
  } catch (error) {
    if (!silent) toast(error.message, "error");
  } finally {
    if (seq === draftLoadSeq) scheduleDraftPoll();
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
  elements.grid.innerHTML =
    '<div class="draft-list-heading" aria-hidden="true"><span></span><span>标题</span><span>类型</span><span>状态</span><span>入库时间</span></div>' + state.drafts
    .map((draft, index) => {
      const thumb = draft.thumbnail_url
        ? `<img src="${escapeHTML(draft.thumbnail_url)}" alt="" loading="lazy" />`
        : `<div class="no-thumb">${draft.media_type === "video" ? "VIDEO" : "IMAGE"}</div>`;
      const duration = draft.media_type === "video" && draft.duration_seconds
        ? `<span class="duration">${escapeHTML(formatDuration(draft.duration_seconds))}</span>`
        : "";
      const tags = (draft.tags || []).slice(0, 3).map((tag) => `<span>${escapeHTML(tag)}</span>`).join("");
      return `
        <button type="button" class="draft-card" data-draft-id="${escapeHTML(draft.id)}" style="animation-delay:${Math.min(index * 28, 240)}ms">
          <div class="card-media">
            ${thumb}
            ${duration}
          </div>
          <div class="card-body">
            <div class="card-copy">
              <div class="card-title">${escapeHTML(draft.title || draft.original_filename)}</div>
              <p class="card-subtitle">${escapeHTML(draft.body || draft.notes || "尚未生成发布文案")}</p>
            </div>
            <div class="card-tags">${tags}</div>
            <div class="card-meta"><span class="card-type">${escapeHTML(draft.media_type === "video" ? "视频" : "图片")}<span class="card-size"> · ${escapeHTML(formatBytes(draft.size_bytes))}</span></span><span class="card-time">${escapeHTML(formatDate(draft.created_at))}</span></div>
          </div>
          ${statusPill(draft.status)}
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

function selectPane(pane, focus = false) {
  if (pane !== state.pane) {
    const previous = elements.panes[state.pane];
    state.paneScroll[state.pane] = previous.scrollTop;
    previous.hidden = true;
    state.pane = pane;
    const current = elements.panes[pane];
    current.hidden = false;
    current.scrollTop = state.paneScroll[pane];
  }
  elements.tabs.forEach((tab) => {
    const active = tab.dataset.pane === state.pane;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    if (active && focus) tab.focus({ preventScroll: true });
  });
}

elements.tabs.forEach((tab) => {
  tab.addEventListener("click", () => selectPane(tab.dataset.pane));
});
$("#workspace-tabs").addEventListener("keydown", (event) => {
  const index = elements.tabs.findIndex((tab) => tab.dataset.pane === state.pane);
  let next;
  if (event.key === "Home") next = 0;
  else if (event.key === "End") next = elements.tabs.length - 1;
  else if (event.key === "ArrowLeft") next = (index + elements.tabs.length - 1) % elements.tabs.length;
  else if (event.key === "ArrowRight") next = (index + 1) % elements.tabs.length;
  else return;
  event.preventDefault();
  selectPane(elements.tabs[next].dataset.pane, true);
});

elements.views.forEach((button) => {
  button.addEventListener("click", () => {
    if (state.view === button.dataset.view) return;
    const panel = elements.panes.library;
    const toolbarBottom = $(".toolbar").getBoundingClientRect().bottom;
    const anchor = [...elements.grid.querySelectorAll("[data-draft-id]")]
      .find((card) => card.getBoundingClientRect().bottom > toolbarBottom);
    const anchorOffset = anchor?.getBoundingClientRect().top - toolbarBottom;
    const wasScrolled = panel.scrollTop > 0;
    state.view = button.dataset.view;
    elements.grid.dataset.view = state.view;
    elements.views.forEach((view) => view.setAttribute("aria-pressed", String(view.dataset.view === state.view)));
    if (wasScrolled && anchor) {
      panel.scrollTop += anchor.getBoundingClientRect().top - toolbarBottom - Math.max(anchorOffset, 0);
    }
  });
});

let searchTimer;
elements.search.addEventListener("input", () => {
  state.query = elements.search.value.trim();
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(loadDrafts, 220);
});

$$(".filter").forEach((button) => {
  button.addEventListener("click", () => {
    $$(".filter").forEach((item) => {
      item.classList.toggle("is-active", item === button);
      item.setAttribute("aria-pressed", String(item === button));
    });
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
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) loadDrafts({ silent: true });
});



const authStatus = {pending: "待开始", waiting: "等待授权", awaiting_review: "待核对", completed: "绑定成功", canceled: "已取消", expired: "已过期", failed: "失败"};
const autoStageLabels = {
  queued: "排队中",
  starting_browser: "启动浏览器",
  loading_login: "加载登录页",
  opening_login_form: "打开登录表单",
  filling_credentials: "填入账号",
  submitting: "提交登录",
  two_factor: "填写 2FA",
  waiting_verification: "等待验证/授权",
  authorize: "点继续 / 授权",
  syncing: "同步账号",
  binding: "绑定账号",
  logging_in: "自动登录中",
  needs_human: "需人工",
  done: "已结束",
};
const authSecrets = new Map();
const authInputQueues = new Map();
const authStartRequests = new Map();
const selectedAuthTasks = new Set();
let latestAuthItems = [];
let activeAuth = null;
let authTimer = null;
let authPollTimer = null;
let authLoadSeq = 0;
let lastReviewCount = null;
let lastAttentionIds = null;
let lastAuthStatuses = new Map();
let frameUrl = null;
const authDialog = $("#auth-viewer");
const authSheetDialog = $("#auth-sheet-dialog");
const authConfirmDialog = $("#auth-confirm-dialog");
const authAddDialog = $("#auth-add-dialog");
let pendingConfirmResolver = null;
let sheetShowPasswords = false;
let defaultProxyInfo = null;
let defaultProxyUiMode = "subscription";
const authInteractiveControls = ["#auth-text", "#auth-send", "#auth-enter", "#auth-tab", "#auth-backspace", "#auth-clear", "#auth-scroll-up", "#auth-scroll-down", "#auth-reload", "#auth-auto-login", "#auth-authorize", "#auth-cancel"];

function setAuthViewerLoading(loading, message = "") {
  const loadingBox = $("#auth-loading");
  const loadingText = $("#auth-loading-text");
  const frame = $("#auth-frame");
  if (loadingBox) loadingBox.hidden = !loading;
  if (loading && message && loadingText) loadingText.textContent = message;
  if (loading && frame && !frame.getAttribute("src")) frame.hidden = true;
  for (const selector of authInteractiveControls) {
    const node = $(selector);
    if (node) node.disabled = loading;
  }
}

async function ensureAuthorizationSession() {
  const establish = () => api("api/authorization-session", {method: "POST", body: "{}", cache: "no-store"});
  // Serialize initial cookie creation across same-origin tabs when available.
  if (navigator.locks) return navigator.locks.request("ops-authorization-session", establish);
  if (window.isSecureContext) throw new Error("浏览器不支持安全的多标签页会话，请更换浏览器");
  return establish(); // The server rejects insecure use outside its test-only configuration.
}

async function restoreOwnedCapabilities() {
  try {
    const res = await fetch("api/authorization-session/capabilities", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: "{}",
      cache: "no-store",
    });
    if (!res.ok) return;
    const data = await res.json();
    const caps = data?.capabilities || {};
    for (const [taskId, cap] of Object.entries(caps)) {
      if (typeof cap === "string" && cap) {
        authSecrets.set(taskId, cap);
        try { sessionStorage.setItem(`auth:${taskId}`, cap); } catch {}
      }
    }
  } catch {}
}

async function authRequest(id, suffix, capability, body = {}) {
  return api(`api/authorization-tasks/${encodeURIComponent(id)}/${suffix}`, {
    method: "POST", headers: {"X-Viewer-Capability": capability}, body: JSON.stringify(body), cache: "no-store",
  });
}

function taskNeedsDestroy(item) {
  return ["pending", "waiting"].includes(item.status) || authStartRequests.has(item.id);
}

function resolveAuthConfirm(choice) {
  if (authConfirmDialog && authConfirmDialog.open) authConfirmDialog.close();
  const resolver = pendingConfirmResolver;
  pendingConfirmResolver = null;
  if (resolver) resolver(choice);
}

function askDestroyConfirmation(title, message) {
  if (!authConfirmDialog) return Promise.resolve("delete");
  $("#auth-confirm-title").textContent = title;
  $("#auth-confirm-message").textContent = message;
  return new Promise((resolve) => {
    pendingConfirmResolver = resolve;
    if (!authConfirmDialog.open) authConfirmDialog.showModal();
  });
}

function getTaskSecret(taskId) {
  let secret = authSecrets.get(taskId);
  if (!secret) { try { secret = sessionStorage.getItem(`auth:${taskId}`); } catch {} }
  return secret || "";
}

function cleanupLocalTaskState(taskId) {
  authInputQueues.delete(taskId);
  authSecrets.delete(taskId);
  authStartRequests.delete(taskId);
  selectedAuthTasks.delete(taskId);
  try { sessionStorage.removeItem(`auth:${taskId}`); } catch {}
  if (activeAuth && activeAuth.id === taskId) leaveViewer();
}

async function cancelAuthTask(taskId) {
  const secret = getTaskSecret(taskId);
  const headers = secret ? {"X-Viewer-Capability": secret} : {};
  await api(`api/authorization-tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: "POST",
    headers,
    body: "{}",
    cache: "no-store",
  });
  cleanupLocalTaskState(taskId);
}

async function deleteAuthTask(taskId) {
  await api(`api/authorization-tasks/${encodeURIComponent(taskId)}`, {
    method: "DELETE",
    cache: "no-store",
  });
  cleanupLocalTaskState(taskId);
}

function updateBulkControls() {
  const bar = $("#auth-bulk-bar");
  if (!bar) return;
  bar.hidden = latestAuthItems.length === 0;
  if (!latestAuthItems.length) return;
  const selectAll = $("#auth-select-all");
  const countEl = $("#auth-selected-count");
  const destroyBtn = $("#auth-bulk-destroy");
  const deleteBtn = $("#auth-bulk-delete");
  const selectedItems = latestAuthItems.filter(item => selectedAuthTasks.has(item.id));
  const activeSelected = selectedItems.filter(taskNeedsDestroy);
  if (selectAll) {
    selectAll.checked = selectedItems.length > 0 && selectedItems.length === latestAuthItems.length;
    selectAll.indeterminate = selectedItems.length > 0 && selectedItems.length < latestAuthItems.length;
  }
  if (countEl) {
    countEl.textContent = selectedItems.length ? `已选 ${selectedItems.length} 项` : `共 ${latestAuthItems.length} 项`;
  }
  if (destroyBtn) {
    destroyBtn.disabled = activeSelected.length === 0;
    destroyBtn.textContent = activeSelected.length ? `批量销毁 (${activeSelected.length})` : "批量销毁";
  }
  if (deleteBtn) {
    deleteBtn.disabled = selectedItems.length === 0;
    deleteBtn.textContent = selectedItems.length ? `批量删除 (${selectedItems.length})` : "批量删除";
  }
}

async function loadAuthorizationTasks() {
  const list = $("#authorization-tasks");
  clearTimeout(authPollTimer);
  authPollTimer = null;
  const seq = ++authLoadSeq;
  try {
    const result = await api("api/authorization-tasks");
    if (seq !== authLoadSeq) return;
    const items = result.items || [];
    const scheduler = result.scheduler || null;
    latestAuthItems = items;
    const existingIds = new Set(items.map(item => item.id));
    for (const id of [...selectedAuthTasks]) {
      if (!existingIds.has(id)) selectedAuthTasks.delete(id);
    }
    const activePendingIds = new Set(items.filter(item => item.status === "pending").map(item => item.id));
    for (const id of [...authStartRequests.keys()]) {
      if (!activePendingIds.has(id)) authStartRequests.delete(id);
    }
    const reviewCount = items.filter(item => item.status === "awaiting_review").length;
    if (lastReviewCount !== null && reviewCount > lastReviewCount) {
      loadAccounts();
    }
    lastReviewCount = reviewCount;
    const completedNow = items.filter(item => item.status === "completed" && lastAuthStatuses.has(item.id) && lastAuthStatuses.get(item.id) !== "completed");
    for (const item of items) lastAuthStatuses.set(item.id, item.status);
    if (completedNow.length) void loadAccounts();
    for (const item of completedNow) {
      authSecrets.delete(item.id);
      try { sessionStorage.removeItem(`auth:${item.id}`); } catch {}
      if (activeAuth?.id === item.id) leaveViewer();
      toast(`「${item.note || "TikTok 授权"}」绑定成功`);
    }
    const attentionIds = new Set(items.filter(item => item.attention_required).map(item => item.id));
    if (lastAttentionIds) {
      for (const item of items) {
        if (!item.attention_required || lastAttentionIds.has(item.id)) continue;
        const message = `「${item.note || "TikTok 授权"}」需要人工处理：${item.attention_reason || "验证码、2FA 或授权确认"}`;
        toast(message, "error");
        if (activeAuth && activeAuth.id === item.id) $("#auth-viewer-status").textContent = message;
      }
    }
    lastAttentionIds = attentionIds;
    const pinnedCount = items.filter(item => item.attention_required && item.status === "waiting").length;
    const bar = $("#auth-scheduler-bar");
    if (bar && scheduler) {
      const hasActivity = pinnedCount > 0 || scheduler.active_browsers > 0 || scheduler.queued_auto_tasks > 0 || items.length > 0;
      bar.hidden = !hasActivity;
      if (hasActivity) {
        bar.replaceChildren();
        const kpis = [
          {label: "运行 / 智能并发", value: `${scheduler.active_browsers} / ${scheduler.recommended}`, cls: ""},
          {label: "需人工置顶", value: String(pinnedCount), cls: pinnedCount > 0 ? "is-alert" : ""},
          {
            label: scheduler.queued_auto_tasks > 0 ? "队列等待" : "可用内存",
            value: scheduler.queued_auto_tasks > 0
              ? `${scheduler.queued_auto_tasks} 条`
              : `${((scheduler.memory_available_mb || 0) / 1024).toFixed(1)} GB`,
            cls: scheduler.queued_auto_tasks > 0 ? "is-queue" : "",
          },
        ];
        for (const kpi of kpis) {
          const cell = document.createElement("div");
          cell.className = `auth-kpi ${kpi.cls}`.trim();
          const label = document.createElement("span");
          label.textContent = kpi.label;
          const val = document.createElement("strong");
          val.textContent = kpi.value;
          cell.append(label, val);
          bar.append(cell);
        }
      }
    }
    list.replaceChildren();
    for (const item of items) {
      const isPinned = Boolean(item.attention_required) && item.status === "waiting";
      const isAutoTask = Boolean(item.auto_stage) && item.auto_stage !== "manual";
      const autoStageLabel = isAutoTask ? autoStageLabels[item.auto_stage] : "";
      const isAutoRunning = ["pending", "waiting"].includes(item.status)
        && Boolean(autoStageLabel)
        && !["queued", "needs_human", "done"].includes(item.auto_stage);
      const isQueued = item.status === "pending" && item.auto_stage === "queued";
      const isStarting = item.status === "pending" && !isAutoTask && authStartRequests.has(item.id);
      const isSelected = selectedAuthTasks.has(item.id);
      const row = document.createElement("p");
      row.className = `auth-task-row${isPinned ? " is-pinned" : ""}${isAutoRunning || isStarting ? " is-running" : ""}${isSelected ? " is-selected" : ""}`;
      const info = document.createElement("span");
      info.className = "auth-task-info";
      const head = document.createElement("span");
      head.className = "auth-task-head";
      const headLeft = document.createElement("label");
      headLeft.className = "auth-task-head-left";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "auth-task-check";
      checkbox.checked = isSelected;
      checkbox.setAttribute("aria-label", `选择任务 ${item.note || "TikTok 授权"}`);
      checkbox.onchange = () => {
        if (checkbox.checked) selectedAuthTasks.add(item.id);
        else selectedAuthTasks.delete(item.id);
        row.classList.toggle("is-selected", checkbox.checked);
        updateBulkControls();
      };
      const titleEl = document.createElement("strong");
      titleEl.className = "auth-task-title";
      const titleParts = [item.note || "TikTok 授权"];
      if (item.expected_username) titleParts.push(`@${item.expected_username}`);
      if (item.attempt_count > 1) titleParts.push(`第 ${item.attempt_count} 次尝试`);
      titleEl.textContent = titleParts.join(" · ");
      headLeft.append(checkbox, titleEl);
      head.append(headLeft);
      if (isPinned) {
        const badge = document.createElement("span");
        badge.className = "auth-pin-badge";
        badge.textContent = "需人工处理 · 已置顶";
        head.append(badge);
      } else if (isAutoRunning) {
        const badge = document.createElement("span");
        badge.className = `auth-stage-badge${item.auto_stage === "syncing" ? " is-syncing" : ""}${item.auto_stage === "binding" ? " is-binding" : ""}`;
        badge.textContent = autoStageLabel;
        head.append(badge);
      } else if (isQueued) {
        const badge = document.createElement("span");
        badge.className = "auth-stage-badge is-queued";
        badge.textContent = item.queue_position ? `排队第 ${item.queue_position} 位` : "队列中";
        head.append(badge);
      } else if (isStarting) {
        const badge = document.createElement("span");
        badge.className = "auth-stage-badge";
        badge.textContent = "启动中";
        head.append(badge);
      } else {
        const badge = document.createElement("span");
        badge.className = `auth-status-tag is-${item.status}`;
        badge.textContent = authStatus[item.status] || item.status;
        head.append(badge);
      }
      info.append(head);
      if (item.outcome?.sentence) {
        const line = document.createElement("span");
        line.className = "auth-task-desc";
        line.textContent = item.outcome.sentence;
        info.append(line);
        if (item.outcome.action) {
          const next = document.createElement("span");
          next.className = "auth-task-desc is-next";
          next.textContent = item.outcome.action;
          info.append(next);
        }
      }
      const reasons = {failed: "授权环境启动或运行失败", expired: "授权环境超时或服务已重启", canceled: "操作者已取消", awaiting_review: "无法可靠确认账号归属或授权状态，请人工核对"};
      if (item.status === "expired" && item.attention_reason) reasons.expired = item.attention_reason;
      if (item.status === "awaiting_review" && item.review_reason) reasons.awaiting_review = item.review_reason;
      if (item.status === "completed" && item.review_reason) reasons.completed = item.review_reason;
      if (item.status === "failed" && item.attention_reason) reasons.failed = item.attention_reason;
      const detailParts = [];
      if (isPinned) detailParts.push(authStatus[item.status] || item.status);
      if (item.proxy_label) detailParts.push(`代理 ${item.proxy_label}`);
      if (reasons[item.status]) detailParts.push(reasons[item.status]);
      else if (item.attention_reason && ["pending", "waiting"].includes(item.status)) detailParts.push(item.attention_reason);
      let secret = authSecrets.get(item.id);
      if (!secret) { try { secret = sessionStorage.getItem(`auth:${item.id}`); } catch {} }
      if (!secret && ["pending", "waiting"].includes(item.status)) {
        detailParts.push("其他标签页创建，当前页无画面凭据");
      }
      if (detailParts.length) {
        const sub = document.createElement("span");
        sub.className = "auth-task-desc";
        sub.textContent = detailParts.join(" · ");
        info.append(sub);
      }
      row.append(info);
      const actions = document.createElement("span");
      actions.className = "auth-task-actions";
      if (secret && ((item.status === "waiting") || (item.status === "pending" && !isAutoTask))) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = isPinned ? "primary-button" : "secondary-button";
        button.textContent = isStarting
          ? "启动中…"
          : item.status === "pending"
            ? "开始授权"
            : isPinned
              ? "打开画面处理"
              : "打开画面";
        button.onclick = () => openAuth(item.id, secret, item.status);
        actions.append(button);
      }
      if (["pending", "waiting"].includes(item.status)) {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "ghost-button";
        cancelBtn.textContent = "结束并销毁";
        cancelBtn.onclick = async () => {
          cancelBtn.disabled = true;
          try {
            await ensureAuthorizationSession();
            await cancelAuthTask(item.id);
            await loadAuthorizationTasks();
          } catch (error) { toast(error.message, "error"); cancelBtn.disabled = false; }
        };
        actions.append(cancelBtn);
      }
      if (["failed", "expired", "canceled"].includes(item.status)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary-button";
        button.textContent = "重试";
        button.onclick = async () => {
          button.disabled = true;
          try {
            await ensureAuthorizationSession();
            const result = await api(`api/authorization-tasks/${encodeURIComponent(item.id)}/retry`, {method: "POST", body: "{}", cache: "no-store"});
            authSecrets.set(item.id, result.viewer_capability);
            try { sessionStorage.setItem(`auth:${item.id}`, result.viewer_capability); } catch {}
            const refreshed = result.item || item;
            if (result.auto_restarted) {
              toast(`「${item.note || "TikTok 授权"}」已按当前代理重新开始自动登录`);
              await loadAuthorizationTasks();
            } else {
              // Retried after a restart, so the in-memory password is gone.
              // Open the viewer immediately instead of asking for a second click.
              await loadAuthorizationTasks();
              await openAuth(refreshed.id, result.viewer_capability, refreshed.status);
            }
          } catch (error) { toast(error.message, "error"); button.disabled = false; }
        };
        actions.append(button);
      }
      const deleteBtn = document.createElement("button");
      deleteBtn.type = "button";
      deleteBtn.className = "ghost-button auth-delete-button";
      deleteBtn.textContent = "删除";
      deleteBtn.onclick = async () => {
        let action = "delete";
        if (taskNeedsDestroy(item)) {
          action = await askDestroyConfirmation(
            "该任务尚未销毁独立空间",
            `“${item.note || "TikTok 授权"}” 仍有未销毁的后台授权环境，是否先销毁该独立空间？`
          );
          if (!action || action === "cancel") return;
        }
        deleteBtn.disabled = true;
        try {
          await ensureAuthorizationSession();
          if (action === "destroy") await cancelAuthTask(item.id);
          else await deleteAuthTask(item.id);
          await loadAuthorizationTasks();
        } catch (error) { toast(error.message, "error"); deleteBtn.disabled = false; }
      };
      actions.append(deleteBtn);
      row.append(actions);
      row.id = "authorization-task-" + item.id;
      list.append(row);
    }
    updateBulkControls();
    if (!items.length) list.textContent = "暂无授权任务。";
    const hasActiveAuto = items.some(item =>
      ["pending", "waiting"].includes(item.status)
      && Boolean(item.auto_stage)
      && !["manual", "queued", "needs_human", "done"].includes(item.auto_stage)
    );
    if (linkedAuthTask && !linkedAuthTaskShown) {
      const target = document.getElementById("authorization-task-" + linkedAuthTask);
      if (target) {
        target.tabIndex = -1;
        target.focus();
        target.scrollIntoView({ block: "center" });
        linkedAuthTaskShown = true;
      }
    }
    const shouldPoll =
      authStartRequests.size > 0 ||
      items.some(item => item.status === "waiting" || item.status === "pending" || item.status === "awaiting_review") ||
      (scheduler && (scheduler.active_browsers > 0 || scheduler.queued_auto_tasks > 0));
    if (shouldPoll) {
      authPollTimer = setTimeout(
        loadAuthorizationTasks,
        hasActiveAuto ? 1000 : authStartRequests.size > 0 ? 1500 : 3000,
      );
    }
  } catch (error) {
    if (seq !== authLoadSeq) return;
    list.textContent = `任务读取失败：${error.message}`;
    if (authStartRequests.size > 0) {
      authPollTimer = setTimeout(loadAuthorizationTasks, 2000);
    }
  }
}
async function quickCreateAuthorization(count, autoOpen = false, proxyConfig = null) {
  const resultText = $("#batch-result");
  const buttons = [$("#auth-quick-add")].filter(Boolean);
  buttons.forEach(btn => { btn.disabled = true; });
  const created = [];
  try {
    await ensureAuthorizationSession();
    for (let i = 0; i < count; i++) {
      const label = count > 1 ? `TikTok 授权 #${i + 1}` : "TikTok 授权";
      const payload = {note: label, expected_username: ""};
      if (proxyConfig && proxyConfig.proxy_server) {
        payload.proxy_server = proxyConfig.proxy_server;
        payload.proxy_username = proxyConfig.proxy_username || "";
        payload.proxy_password = proxyConfig.proxy_password || "";
        payload.proxy_domain = proxyConfig.proxy_domain || "";
      }
      const result = await api("api/authorization-tasks", {method: "POST", body: JSON.stringify(payload)});
      authSecrets.set(result.item.id, result.viewer_capability);
      try { sessionStorage.setItem(`auth:${result.item.id}`, result.viewer_capability); } catch {}
      created.push(result);
    }
    await loadAuthorizationTasks();
    if (autoOpen && created.length === 1) {
      resultText.textContent = "已新建授权任务，正在打开登录画面…";
    } else {
      resultText.textContent = `已创建 ${created.length} 个授权任务，直接点击“开始授权”即可登录。`;
    }
  } catch (error) {
    resultText.textContent = `创建授权任务失败：${error.message}`;
    return false;
  } finally {
    buttons.forEach(btn => { btn.disabled = false; });
  }
  if (autoOpen && created.length === 1) {
    void openAuth(created[0].item.id, created[0].viewer_capability, created[0].item.status);
  }
  return true;
}

function setAddProxyMode(mode) {
  const fields = $("#auth-add-proxy-fields");
  const errEl = $("#auth-add-error");
  if (fields) fields.hidden = mode !== "external";
  if (errEl) { errEl.hidden = true; errEl.textContent = ""; }
  for (const card of $$(".proxy-mode-card")) {
    const active = card.dataset.proxyMode === mode;
    card.classList.toggle("is-active", active);
    const radio = card.querySelector('input[type="radio"]');
    if (radio) radio.checked = active;
  }
}

function resetAddAuthDialog() {
  setAddProxyMode("default");
  for (const id of ["#auth-add-proxy-server", "#auth-add-proxy-domain", "#auth-add-proxy-user", "#auth-add-proxy-pass"]) {
    const el = $(id);
    if (el) el.value = "";
  }
}

function openAddAuthDialog() {
  if (!authAddDialog) {
    void quickCreateAuthorization(1, true);
    return;
  }
  resetAddAuthDialog();
  if (!authAddDialog.open) authAddDialog.showModal();
}

$("#auth-quick-add").onclick = openAddAuthDialog;

if (authAddDialog) {
  for (const card of $$(".proxy-mode-card")) {
    const radio = card.querySelector('input[type="radio"]');
    if (radio) radio.onchange = () => setAddProxyMode(radio.value);
  }
  const closeAdd = () => {
    resetAddAuthDialog();
    if (authAddDialog.open) authAddDialog.close();
  };
  $("#auth-add-close").onclick = closeAdd;
  $("#auth-add-cancel").onclick = closeAdd;
  authAddDialog.addEventListener("cancel", (event) => { event.preventDefault(); closeAdd(); });
  $("#auth-add-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const mode = $("#auth-add-form").querySelector('input[name="proxy_mode"]:checked')?.value || "default";
    const errEl = $("#auth-add-error");
    let proxyConfig = null;
    if (mode === "external") {
      const server = ($("#auth-add-proxy-server").value || "").trim();
      if (!server) {
        errEl.textContent = "请填写代理地址（如 http://host:port 或 socks5://user:pass@host:port）";
        errEl.hidden = false;
        $("#auth-add-proxy-server").focus();
        return;
      }
      proxyConfig = {
        proxy_server: server,
        proxy_domain: ($("#auth-add-proxy-domain").value || "").trim(),
        proxy_username: ($("#auth-add-proxy-user").value || "").trim(),
        proxy_password: $("#auth-add-proxy-pass").value || "",
      };
    }
    const submitBtn = $("#auth-add-submit");
    submitBtn.disabled = true;
    errEl.hidden = true;
    try {
      const ok = await quickCreateAuthorization(1, true, proxyConfig);
      if (!ok) {
        errEl.textContent = $("#batch-result").textContent || "创建授权任务失败，请检查代理格式";
        errEl.hidden = false;
        return;
      }
      closeAdd();
    } finally {
      submitBtn.disabled = false;
    }
  });
}

if (authConfirmDialog) {
  $("#auth-confirm-close").onclick = () => resolveAuthConfirm("cancel");
  $("#auth-confirm-cancel").onclick = () => resolveAuthConfirm("cancel");
  $("#auth-confirm-destroy-only").onclick = () => resolveAuthConfirm("destroy");
  $("#auth-confirm-delete").onclick = () => resolveAuthConfirm("delete");
  authConfirmDialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    resolveAuthConfirm("cancel");
  });
}

const authSelectAll = $("#auth-select-all");
if (authSelectAll) {
  authSelectAll.onchange = () => {
    if (authSelectAll.checked) {
      latestAuthItems.forEach(item => selectedAuthTasks.add(item.id));
    } else {
      selectedAuthTasks.clear();
    }
    for (const row of $$("#authorization-tasks .auth-task-row")) {
      const box = row.querySelector(".auth-task-check");
      if (box) box.checked = authSelectAll.checked;
      row.classList.toggle("is-selected", authSelectAll.checked);
    }
    updateBulkControls();
  };
}

const authBulkDestroy = $("#auth-bulk-destroy");
if (authBulkDestroy) {
  authBulkDestroy.onclick = async () => {
    const targets = latestAuthItems.filter(item => selectedAuthTasks.has(item.id) && taskNeedsDestroy(item));
    if (!targets.length) return;
    authBulkDestroy.disabled = true;
    try {
      await ensureAuthorizationSession();
      const results = await Promise.allSettled(targets.map(item => cancelAuthTask(item.id)));
      const failed = results.filter(r => r.status === "rejected");
      const okCount = results.length - failed.length;
      if (okCount) toast(`已销毁 ${okCount} 个独立空间`);
      if (failed.length) toast(`${failed.length} 项销毁失败：${failed[0].reason?.message || "请重试"}`, "error");
      await loadAuthorizationTasks();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      updateBulkControls();
    }
  };
}

const authBulkDelete = $("#auth-bulk-delete");
if (authBulkDelete) {
  authBulkDelete.onclick = async () => {
    const targets = latestAuthItems.filter(item => selectedAuthTasks.has(item.id));
    if (!targets.length) return;
    const undestroyed = targets.filter(taskNeedsDestroy);
    let action = "delete";
    if (undestroyed.length > 0) {
      action = await askDestroyConfirmation(
        "所选任务包含未销毁空间",
        `已选 ${targets.length} 项中有 ${undestroyed.length} 项尚未销毁后台独立空间，是否一并销毁并删除？`
      );
      if (!action || action === "cancel") return;
    }
    authBulkDelete.disabled = true;
    try {
      await ensureAuthorizationSession();
      const execTargets = action === "destroy" ? undestroyed : targets;
      const results = await Promise.allSettled(
        execTargets.map(item => (action === "destroy" ? cancelAuthTask(item.id) : deleteAuthTask(item.id)))
      );
      const failed = results.filter(r => r.status === "rejected");
      const okCount = results.length - failed.length;
      if (okCount) toast(action === "destroy" ? `已销毁 ${okCount} 个独立空间` : `已删除 ${okCount} 条任务`);
      if (failed.length) toast(`${failed.length} 项操作失败：${failed[0].reason?.message || "请重试"}`, "error");
      await loadAuthorizationTasks();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      updateBulkControls();
    }
  };
}

function updateSheetSummary() {
  const rows = collectSheetRows(false);
  const validCount = rows.filter(row => row.login && row.password).length;
  const countEl = $("#auth-sheet-count");
  if (countEl) countEl.textContent = `已填 ${validCount} 条完整账号`;
  Array.from($("#auth-sheet-body").children).forEach((tr, idx) => {
    const cell = tr.querySelector(".col-idx");
    if (cell) cell.textContent = String(idx + 1);
  });
}

function createSheetRow(data = {}) {
  const tr = document.createElement("tr");
  const idxTd = document.createElement("td");
  idxTd.className = "col-idx";
  tr.append(idxTd);

  const fields = [
    {key: "login", type: "text", placeholder: "邮箱或用户名", autocomplete: "off"},
    {key: "password", type: sheetShowPasswords ? "text" : "password", placeholder: "登录密码", autocomplete: "new-password"},
    {key: "two_factor_secret", type: "text", placeholder: "Base32 或 otpauth://（可选）", autocomplete: "off"},
    {key: "proxy", type: "text", placeholder: "留空走默认，或填 socks5://user:pass@ip:port", autocomplete: "off"},
    {key: "expected_username", type: "text", placeholder: "@handle（可选）", autocomplete: "off"},
  ];
  for (const field of fields) {
    const td = document.createElement("td");
    const input = document.createElement("input");
    input.type = field.type;
    input.dataset.field = field.key;
    input.placeholder = field.placeholder;
    input.autocomplete = field.autocomplete;
    input.value = data[field.key] || "";
    input.addEventListener("input", updateSheetSummary);
    input.addEventListener("paste", handleSheetPaste);
    td.append(input);
    tr.append(td);
  }
  const actTd = document.createElement("td");
  actTd.className = "col-act";
  const delBtn = document.createElement("button");
  delBtn.type = "button";
  delBtn.className = "ghost-button auth-delete-button";
  delBtn.textContent = "删";
  delBtn.onclick = () => {
    tr.remove();
    if (!$("#auth-sheet-body").children.length) addSheetRows([{}]);
    updateSheetSummary();
  };
  actTd.append(delBtn);
  tr.append(actTd);
  return tr;
}

function addSheetRows(rows, replace = false) {
  const tbody = $("#auth-sheet-body");
  if (replace) tbody.replaceChildren();
  for (const row of rows) {
    if (tbody.children.length >= 100) break;
    tbody.append(createSheetRow(row));
  }
  updateSheetSummary();
}

function collectSheetRows(onlyNonEmpty = true) {
  const rows = [];
  for (const tr of $("#auth-sheet-body").children) {
    const login = (tr.querySelector('[data-field="login"]')?.value || "").trim();
    const password = tr.querySelector('[data-field="password"]')?.value || "";
    const proxy = (tr.querySelector('[data-field="proxy"]')?.value || "").trim();
    const two_factor_secret = (tr.querySelector('[data-field="two_factor_secret"]')?.value || "").trim();
    const expected_username = (tr.querySelector('[data-field="expected_username"]')?.value || "").trim();
    if (!onlyNonEmpty || login || password || proxy || two_factor_secret || expected_username) {
      rows.push({login, password, note: "", proxy, two_factor_secret, expected_username});
    }
  }
  return rows;
}

function looksLikeTotpSecret(value) {
  const text = (value || "").trim();
  if (!text) return false;
  if (text.toLowerCase().startsWith("otpauth://")) return true;
  const compact = text.replace(/[\s-]+/g, "").toUpperCase().replace(/=+$/, "");
  return compact.length >= 16 && /^[A-Z2-7]+$/.test(compact);
}

function looksLikeProxyString(value) {
  const text = (value || "").trim().toLowerCase();
  if (!text) return false;
  if (text.startsWith("http://") || text.startsWith("https://") || text.startsWith("socks5://") || text.startsWith("socks5h://")) return true;
  const parts = text.split(":");
  return (parts.length === 2 || parts.length === 4) && Boolean(parts[0]) && /^\d+$/.test(parts[1]);
}

function handleSheetPaste(event) {
  const text = event.clipboardData?.getData("text/plain") || "";
  if (!text.includes("\n") && !text.includes("\t")) return;
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  if (lines.length <= 1 && !text.includes("\t")) return;
  event.preventDefault();
  const parsed = lines.map(line => {
    const parts = line.includes("\t") ? line.split("\t") : line.split(",");
    const cols = parts.slice(2).map(value => (value || "").trim()).filter(Boolean);
    const two_factor_secret = cols.find(looksLikeTotpSecret) || "";
    const withoutSecret = cols.filter(value => value !== two_factor_secret);
    const proxy = withoutSecret.find(looksLikeProxyString) || "";
    const remaining = withoutSecret.filter(value => value !== proxy);
    const handle = remaining.find(value => value.startsWith("@")) || "";
    const expected_username = handle || (remaining.length > 1 ? remaining[remaining.length - 1] : (remaining[0] || ""));
    return {
      login: (parts[0] || "").trim(),
      password: (parts[1] || "").trim(),
      two_factor_secret,
      proxy,
      expected_username,
    };
  });
  const currentNonEmpty = collectSheetRows(true);
  addSheetRows(parsed, currentNonEmpty.length === 0);
  $("#auth-sheet-status").textContent = `已从剪贴板导入 ${parsed.length} 行，请核对后提交。`;
}

function resetSheetRows() {
  addSheetRows([{}, {}, {}], true);
  $("#auth-sheet-status").textContent = "";
}

function openAuthSheet() {
  if (!$("#auth-sheet-body").children.length) resetSheetRows();
  $("#auth-sheet-status").textContent = "";
  if (!authSheetDialog.open) authSheetDialog.showModal();
}

function closeAuthSheet() {
  authSheetDialog.close();
}

$("#auth-open-sheet").onclick = openAuthSheet;
$("#auth-sheet-close").onclick = closeAuthSheet;
$("#auth-sheet-cancel").onclick = closeAuthSheet;
$("#auth-sheet-add-row").onclick = () => addSheetRows([{}]);
$("#auth-sheet-clear").onclick = () => resetSheetRows();
$("#auth-sheet-toggle-pwd").onclick = () => {
  sheetShowPasswords = !sheetShowPasswords;
  $("#auth-sheet-toggle-pwd").textContent = sheetShowPasswords ? "隐藏密码" : "显示密码";
  for (const input of $("#auth-sheet-body").querySelectorAll('[data-field="password"]')) {
    input.type = sheetShowPasswords ? "text" : "password";
  }
};
$("#auth-doc-template").onclick = () => {
  const csv = [
    "账号,密码,2FA密钥,代理,预期用户名",
    "example1@mail.com,YourPassword1,,http://user:pass@1.2.3.4:8080,@handle1",
    "example2@mail.com,YourPassword2,GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ,socks5://user:pass@5.6.7.8:1080,@handle2",
    "example3@mail.com,YourPassword3,,9.10.11.12:8080:user:pass,@handle3",
    "example4@mail.com,YourPassword4,,,@handle4",
  ].join("\n") + "\n";
  const blob = new Blob(["\ufeff" + csv], {type: "text/csv;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "tiktok-batch-accounts-template.csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$("#auth-doc-upload").onclick = () => $("#auth-doc-input").click();
$("#auth-doc-input").addEventListener("change", async (event) => {
  const file = event.target.files?.[0];
  event.target.value = "";
  if (!file) return;
  const statusEl = $("#auth-sheet-status");
  statusEl.textContent = `正在解析文档 ${file.name}…`;
  try {
    await ensureAuthorizationSession();
    const formData = new FormData();
    formData.append("file", file);
    const response = await fetch("api/authorization-tasks/parse-document", {method: "POST", body: formData, cache: "no-store"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "文档解析失败");
    const rows = (data.rows || []).map(row => {
      let proxy = (row.proxy || "").trim();
      if (proxy && (row.proxy_username || row.proxy_password) && !proxy.includes("@") && proxy.includes("://")) {
        const [scheme, rest] = proxy.split("://", 2);
        const auth = `${encodeURIComponent(row.proxy_username || "")}:${encodeURIComponent(row.proxy_password || "")}`;
        proxy = `${scheme}://${auth}@${rest}`;
      }
      return {...row, proxy};
    });
    addSheetRows(rows, true);
    statusEl.textContent = `已解析 ${rows.length} 条记录，可在表格中继续微调后提交。`;
  } catch (error) {
    statusEl.textContent = `文档解析失败：${error.message}`;
  }
});
$("#auth-sheet-submit").onclick = async () => {
  const statusEl = $("#auth-sheet-status");
  const rows = collectSheetRows(true);
  if (!rows.length) {
    statusEl.textContent = "请先填写至少一条账号和密码，或上传文档。";
    return;
  }
  for (const [idx, row] of rows.entries()) {
    if (!row.login || !row.password) {
      statusEl.textContent = `第 ${idx + 1} 行缺少账号或密码，请补全或删除该行。`;
      return;
    }
    if (row.expected_username && !/^@?[A-Za-z0-9._]{1,24}$/.test(row.expected_username)) {
      statusEl.textContent = `第 ${idx + 1} 行预期用户名格式无效。`;
      return;
    }
  }
  const submitBtn = $("#auth-sheet-submit");
  submitBtn.disabled = true;
  statusEl.textContent = `正在提交 ${rows.length} 条账号并启动智能并发队列…`;
  try {
    await ensureAuthorizationSession();
    const result = await api("api/authorization-tasks/batch-auto", {
      method: "POST",
      body: JSON.stringify({entries: rows}),
      cache: "no-store",
    });
    let storageUnavailable = false;
    for (const created of result.items || []) {
      authSecrets.set(created.item.id, created.viewer_capability);
      try { sessionStorage.setItem(`auth:${created.item.id}`, created.viewer_capability); }
      catch { storageUnavailable = true; }
    }
    // Immediately wipe all password inputs from DOM after submission.
    resetSheetRows();
    closeAuthSheet();
    const rec = result.scheduler?.recommended || 1;
    $("#batch-result").textContent =
      `已提交 ${(result.items || []).length} 条自动登录任务（当前智能并发 ${rec} 个），系统将自动同步状态并将需要验证码/人工处理的任务置顶。` +
      (storageUnavailable ? " 浏览器无法保存凭据，请勿刷新当前标签页。" : "");
    await loadAuthorizationTasks();
  } catch (error) {
    statusEl.textContent = `提交失败：${error.message}`;
  } finally {
    submitBtn.disabled = false;
  }
};
async function openAuth(id, secret, status) {
  clearTimeout(authTimer);
  const needsStart = status === "pending" || authStartRequests.has(id);
  const current = {id, secret, starting: needsStart};
  activeAuth = current;
  $("#auth-viewer-status").textContent = "";
  if (frameUrl) { URL.revokeObjectURL(frameUrl); frameUrl = null; }
  const frame = $("#auth-frame");
  frame.removeAttribute("src");
  frame.hidden = true;
  setAuthViewerLoading(true, needsStart ? "正在连接代理并启动 TikTok 授权浏览器，通常需要 10–20 秒…" : "正在加载远程授权画面…");
  if (!authDialog.open) authDialog.showModal();
  try {
    if (needsStart) {
      let startPromise = authStartRequests.get(id);
      if (!startPromise) {
        startPromise = authRequest(id, "start", secret).finally(() => {
          authStartRequests.delete(id);
          void loadAuthorizationTasks();
        });
        authStartRequests.set(id, startPromise);
        void loadAuthorizationTasks();
      }
      await startPromise;
    }
    if (activeAuth !== current) {
      await loadAuthorizationTasks();
      return;
    }
    if (authInputQueues.has(id)) await authInputQueues.get(id).catch(() => { authInputQueues.delete(id); });
    if (activeAuth !== current) return;
    current.starting = false;
    setAuthViewerLoading(false);
    await refreshFrame();
    await loadAuthorizationTasks();
  } catch (error) {
    toast(error.message, "error");
    if (activeAuth === current) {
      current.starting = false;
      setAuthViewerLoading(false);
      for (const selector of authInteractiveControls) {
        const node = $(selector);
        if (node) node.disabled = true;
      }
      $("#auth-viewer-status").textContent = error.message;
    }
    await loadAuthorizationTasks();
  }
}
async function refreshFrame() {
  if (!activeAuth || activeAuth.starting) return;
  try {
    const {id, secret} = activeAuth;
    const response = await fetch(`api/authorization-tasks/${encodeURIComponent(id)}/viewer/frame`, {method: "POST", headers: {"X-Viewer-Capability": secret}, cache: "no-store"});
    if (!response.ok) throw new Error("画面已关闭或不可访问");
    const blob = await response.blob();
    if (!activeAuth || activeAuth.id !== id) return;
    if (frameUrl) URL.revokeObjectURL(frameUrl);
    frameUrl = URL.createObjectURL(blob);
    const frame = $("#auth-frame");
    frame.src = frameUrl;
    frame.hidden = false;
    setAuthViewerLoading(false);
    authTimer = setTimeout(refreshFrame, 1000);
  } catch (error) {
    if (await reattachAuthViewer()) return;
    $("#auth-viewer-status").textContent = error.message;
  }
}
async function reattachAuthViewer() {
  // A retry replaces the browser and its capability.  Rebind once so the
  // window the operator already has open follows the new session instead of
  // sitting on "画面已关闭" until they close and reopen it.
  if (!activeAuth || activeAuth.ending || activeAuth.reattaching || activeAuth.reattached) return false;
  const current = activeAuth;
  current.reattaching = true;
  try {
    const result = await authRequest(current.id, "viewer/attach", "");
    if (activeAuth !== current || !result || !result.viewer_capability) return false;
    current.secret = result.viewer_capability;
    current.reattached = true;
    authSecrets.set(current.id, result.viewer_capability);
    try { sessionStorage.setItem(`auth:${current.id}`, result.viewer_capability); } catch {}
    setAuthViewerLoading(false);
    $("#auth-viewer-status").textContent = "已重新连接授权画面";
    setTimeout(refreshFrame, 800);
    return true;
  } catch (error) {
    return false;
  } finally {
    current.reattaching = false;
  }
}
function authInput(action) {
  if (!activeAuth || activeAuth.ending || activeAuth.starting) return;
  const {id, secret} = activeAuth;
  const previous = authInputQueues.get(id) || Promise.resolve();
  const next = previous.then(() => authRequest(id, "viewer/input", secret, action))
    .then(result => {
      // Say what the click actually hit; a silent "sent" makes a click that
      // landed on an overlay look identical to one that did nothing.
      if (action.type === "click" && result && result.hit) {
        $("#auth-viewer-status").textContent = `已点击 ${result.hit}`;
      } else if (action.type === "authorize") {
        $("#auth-viewer-status").textContent = "已点击页面上的继续 / 授权按钮";
      }
      if (["click", "authorize", "key", "text", "reload"].includes(action.type)) refreshFrame();
    })
    .catch(error => { $("#auth-viewer-status").textContent = error.message; });
  authInputQueues.set(id, next);
}
const authFrame = $("#auth-frame");
let dragPoints = null;
let dragScrolls = false;
function framePoint(event) {
  const rect = authFrame.getBoundingClientRect();
  return [Math.max(0, Math.min(1023, Math.floor((event.clientX - rect.left) * 1024 / rect.width))),
          Math.max(0, Math.min(767, Math.floor((event.clientY - rect.top) * 768 / rect.height)))];
}
authFrame.addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  event.preventDefault();
  authFrame.setPointerCapture(event.pointerId);
  dragScrolls = event.pointerType !== "mouse";
  dragPoints = [framePoint(event)];
});
authFrame.addEventListener("pointermove", event => {
  if (dragPoints && dragPoints.length < 199) dragPoints.push(framePoint(event));
});
authFrame.addEventListener("pointerup", event => {
  if (!dragPoints) return;
  const end = framePoint(event), start = dragPoints[0];
  dragPoints.push(end);
  const distance = Math.hypot(end[0] - start[0], end[1] - start[1]);
  // A mouse click often drifts a few pixels; only treat a deliberate drag as
  // a drag. Touch/pen uses the smaller threshold so swipe-to-scroll works.
  if (distance < (dragScrolls ? 4 : 10)) {
    authInput({type: "click", x: end[0], y: end[1]});
  } else if (dragScrolls) {
    const delta = Math.max(-1200, Math.min(1200, (start[1] - end[1]) * 4));
    if (Math.abs(delta) > 2) authInput({type: "scroll", delta});
  } else {
    authInput({type: "drag", points: dragPoints});
  }
  dragPoints = null;
  dragScrolls = false;
});
authFrame.addEventListener("pointercancel", () => { dragPoints = null; dragScrolls = false; });
$("#auth-frame").addEventListener("wheel", (event) => {
  event.preventDefault();
  const raw = Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX;
  if (Math.abs(raw) < 1) return;
  authInput({type: "scroll", delta: Math.max(-1200, Math.min(1200, raw))});
}, {passive: false});
$("#auth-send").onclick = () => { const input = $("#auth-text"); const text = input.value; input.value = ""; authInput({type: "text", text}); };
$("#auth-clear").onclick = () => {
  const input = $("#auth-text");
  input.value = "";
  input.focus();
};
$("#auth-scroll-up").onclick = () => authInput({type: "scroll", delta: -600});
$("#auth-scroll-down").onclick = () => authInput({type: "scroll", delta: 600});
$("#auth-authorize").onclick = () => {
  if (!activeAuth || activeAuth.ending || activeAuth.starting) return;
  $("#auth-viewer-status").textContent = "正在点击页面上的 继续 / 授权 按钮…";
  authInput({type: "authorize"});
};
$("#auth-reload").onclick = () => {
  if (!activeAuth || activeAuth.ending || activeAuth.starting) return;
  $("#auth-viewer-status").textContent = "正在刷新远程浏览器页面…";
  authInput({type: "reload"});
};
$("#auth-auto-login").onclick = async () => {
  if (!activeAuth || activeAuth.ending || activeAuth.starting) return;
  const current = activeAuth;
  const button = $("#auth-auto-login");
  button.disabled = true;
  $("#auth-viewer-status").textContent = "正在检测当前页面并自动登录…";
  try {
    const result = await api(`api/authorization-tasks/${encodeURIComponent(current.id)}/auto-login`, {method: "POST", body: "{}", cache: "no-store"});
    if (activeAuth !== current) return;
    const outcome = result.outcome || {};
    const message = outcome.reason || (outcome.state === "syncing" ? "已提交登录，正在自动同步…" : "自动登录已执行");
    $("#auth-viewer-status").textContent = message;
    if (["needs_human", "login_form"].includes(outcome.state)) toast(message, "error");
    await loadAuthorizationTasks();
    if (activeAuth === current && !current.ending) await refreshFrame().catch(() => {});
  } catch (error) {
    $("#auth-viewer-status").textContent = error.message;
    toast(error.message, "error");
  } finally {
    button.disabled = false;
  }
};
for (const [id, key] of [["auth-enter", "Enter"], ["auth-tab", "Tab"], ["auth-backspace", "Backspace"]]) $("#" + id).onclick = () => authInput({type: "key", key});
async function cancelActiveAuth() {
  if (!activeAuth) return;
  const current = activeAuth;
  const {id, secret} = current;
  current.ending = true;
  try {
    if (current.starting && authStartRequests.has(id)) {
      $("#auth-viewer-status").textContent = "正在等待浏览器初始化完成并销毁…";
      await authStartRequests.get(id).catch(() => {});
    }
    await authInputQueues.get(id)?.catch(() => {});
    await authRequest(id, "cancel", secret);
    authInputQueues.delete(id);
    authSecrets.delete(id); try { sessionStorage.removeItem(`auth:${id}`); } catch {}
    activeAuth = null; clearTimeout(authTimer); authDialog.close();
    if (frameUrl) URL.revokeObjectURL(frameUrl); frameUrl = null;
    $("#auth-frame").removeAttribute("src");
    $("#auth-frame").hidden = true;
    setAuthViewerLoading(false);
    await Promise.all([loadAuthorizationTasks(), loadAccounts()]);
  } catch (error) { current.ending = false; $("#auth-viewer-status").textContent = error.message; }
}
$("#auth-cancel").onclick = cancelActiveAuth;
function leaveViewer() {
  activeAuth = null; clearTimeout(authTimer); authDialog.close();
  if (frameUrl) URL.revokeObjectURL(frameUrl); frameUrl = null;
  $("#auth-frame").removeAttribute("src");
  $("#auth-frame").hidden = true;
  setAuthViewerLoading(false);
}
$("#auth-return").onclick = leaveViewer;
$("#auth-close").onclick = leaveViewer;
authDialog.addEventListener("cancel", (event) => { event.preventDefault(); leaveViewer(); });
function renderDefaultProxyMode(tabMode) {
  defaultProxyUiMode = tabMode;
  for (const tab of $$(".auth-proxy-tab")) {
    tab.classList.toggle("is-active", tab.dataset.unifiedProxyTab === tabMode);
  }
  const subBox = $("#auth-default-proxy-sub");
  const customBox = $("#auth-default-proxy-custom");
  const profileTabs = $("#auth-proxy-profile-tabs");
  const isCustom = tabMode === "custom";
  const isDirect = tabMode === "direct";
  if (subBox) subBox.hidden = isCustom || isDirect;
  if (customBox) customBox.hidden = !isCustom;
  if (profileTabs) {
    const hasTabs = profileTabs.children.length > 0;
    profileTabs.hidden = isCustom || isDirect || !hasTabs;
  }
}

function renderDefaultProxyState(data) {
  defaultProxyInfo = data;
  const delays = data.delays || {};
  const hasTestedDelays = Object.keys(delays).length > 0;
  const delayClass = (ms) => {
    if (!Number.isFinite(ms)) return "";
    if (ms <= 500) return "is-fast";
    if (ms <= 1200) return "is-mid";
    return "is-slow";
  };
  const activeEl = $("#auth-default-proxy-active");
  if (activeEl) {
    const d = data.selected_delay_ms;
    const text = (data.active_label || "默认规则代理") + (Number.isFinite(d) ? ` · ${d}ms` : "");
    activeEl.className = `auth-proxy-pill ${delayClass(d)}`.trim();
    const b = activeEl.querySelector("b");
    if (b) b.textContent = text;
    else activeEl.textContent = text;
  }
  const descEl = $("#auth-add-default-proxy-desc");
  if (descEl) {
    const d = data.selected_delay_ms;
    descEl.textContent = `当前：${data.active_label || "默认规则代理"}${Number.isFinite(d) ? `（${d}ms）` : ""}（留空直接走此代理）`;
  }
  const profileLabelEl = $("#auth-default-proxy-profile-label");
  if (profileLabelEl) {
    if (data.mode === "custom" && data.custom_proxy_label) {
      profileLabelEl.textContent = `未单配代理的账号统一走自定义出口：${data.custom_proxy_label}`;
    } else if (data.clash_mode === "direct") {
      profileLabelEl.textContent = "直连模式 · 所有流量直接连接，不经过代理节点";
    } else if (data.active_profile_name) {
      const modeTag = data.clash_mode === "global" ? "全局代理" : "规则分流";
      profileLabelEl.textContent = `当前配置：${data.active_profile_name}（${modeTag}）· 留空统一走此出口`;
    } else {
      profileLabelEl.textContent = "在线表格或单独添加若填写了代理，以填写的为准；留空则统一走这里的代理。";
    }
  }
  const manageBtn = $("#auth-proxy-manage");
  if (manageBtn && data.profiles_available === false) {
    manageBtn.hidden = true;
  } else if (manageBtn) {
    manageBtn.hidden = false;
  }
  const profileTabs = $("#auth-proxy-profile-tabs");
  if (profileTabs) {
    const profiles = data.profiles || [];
    profileTabs.replaceChildren();
    for (const prof of profiles) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `auth-profile-chip${prof.active ? " is-active" : ""}`;
      const nameSpan = document.createElement("span");
      nameSpan.textContent = prof.name;
      const countSpan = document.createElement("small");
      countSpan.textContent = `${prof.node_count || 0}`;
      btn.append(nameSpan, countSpan);
      btn.onclick = async () => {
        if (prof.active && data.mode === "subscription") return;
        const allBtns = [...profileTabs.querySelectorAll("button")];
        allBtns.forEach(b => { b.disabled = true; });
        try {
          await ensureAuthorizationSession();
          const res = await api(`api/proxy-profiles/${encodeURIComponent(prof.id)}/activate`, {
            method: "POST",
            body: "{}",
            cache: "no-store",
          });
          if (res.proxy) renderDefaultProxyState(res.proxy);
          toast(`已切换到「${prof.name}」（${res.proxy?.nodes?.length || 0} 个节点）`);
        } catch (error) {
          toast(error.message, "error");
          allBtns.forEach(b => { b.disabled = false; });
        }
      };
      profileTabs.append(btn);
    }
    profileTabs.hidden = data.mode === "custom" || profiles.length === 0;
  }
  const nodes = data.nodes || [];
  const select = $("#auth-default-proxy-node");
  if (select) {
    select.replaceChildren();
    if (!nodes.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = data.controller_available ? "暂无可选节点" : "未检测到订阅控制器（可切自定义代理）";
      select.append(opt);
      select.disabled = true;
      if ($("#auth-default-proxy-test")) $("#auth-default-proxy-test").disabled = true;
    } else {
      select.disabled = false;
      if ($("#auth-default-proxy-test")) $("#auth-default-proxy-test").disabled = false;
      for (const name of nodes) {
        const opt = document.createElement("option");
        opt.value = name;
        const d = delays[name];
        if (Number.isFinite(d)) opt.textContent = `${name}  (${d}ms)`;
        else if (hasTestedDelays && !name.endsWith("-自动")) opt.textContent = `${name}  (超时)`;
        else opt.textContent = name;
        if (name === data.selected_node) opt.selected = true;
        select.append(opt);
      }
    }
  }
  if (data.custom_proxy_server && $("#auth-default-proxy-server") && !$("#auth-default-proxy-server").value) {
    $("#auth-default-proxy-server").value = data.custom_proxy_server;
  }
  if (data.custom_proxy_domain && $("#auth-default-proxy-domain") && !$("#auth-default-proxy-domain").value) {
    $("#auth-default-proxy-domain").value = data.custom_proxy_domain;
  }
  const activeTab = data.mode === "custom" ? "custom" : (data.clash_mode || "rule");
  renderDefaultProxyMode(activeTab);
}

async function loadDefaultProxy() {
  try {
    const data = await api("api/authorization-proxy");
    renderDefaultProxyState(data);
  } catch {
    const activeEl = $("#auth-default-proxy-active");
    const b = activeEl?.querySelector("b");
    if (b) b.textContent = "默认规则代理";
    else if (activeEl) activeEl.textContent = "默认规则代理";
  }
}

async function switchSubscriptionNode(node, triggerBtn = null) {
  if (!node) return;
  const nodeSelect = $("#auth-default-proxy-node");
  const btns = [nodeSelect, triggerBtn].filter(Boolean);
  btns.forEach(b => { b.disabled = true; });
  try {
    await ensureAuthorizationSession();
    const data = await api("api/authorization-proxy", {
      method: "PUT",
      body: JSON.stringify({mode: "subscription", node}),
      cache: "no-store",
    });
    renderDefaultProxyState(data);
    toast(`统一默认代理已切换为：${data.selected_node || node}`);
  } catch (error) {
    toast(error.message, "error");
    if (nodeSelect && defaultProxyInfo?.selected_node) {
      nodeSelect.value = defaultProxyInfo.selected_node;
    }
  } finally {
    btns.forEach(b => { b.disabled = false; });
  }
}

for (const tab of $$(".auth-proxy-tab")) {
  tab.onclick = async () => {
    const target = tab.dataset.unifiedProxyTab;
    if (!target) return;
    if (target === "custom") {
      renderDefaultProxyMode("custom");
      return;
    }
    const allTabs = $$(".auth-proxy-tab");
    allTabs.forEach(b => { b.disabled = true; });
    try {
      await ensureAuthorizationSession();
      const data = await api("api/authorization-proxy", {
        method: "PUT",
        body: JSON.stringify({mode: "subscription", clash_mode: target}),
        cache: "no-store",
      });
      renderDefaultProxyState(data);
      const names = {rule: "规则", global: "全局", direct: "直连"};
      toast(`代理模式已切换为：${names[target] || target}`);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      allTabs.forEach(b => { b.disabled = false; });
    }
  };
}

const defaultProxyNodeSelect = $("#auth-default-proxy-node");
if (defaultProxyNodeSelect) {
  defaultProxyNodeSelect.onchange = () => {
    const node = defaultProxyNodeSelect.value || "";
    if (!node || (defaultProxyInfo?.mode === "subscription" && node === defaultProxyInfo?.selected_node)) return;
    void switchSubscriptionNode(node);
  };
}

const testProxyBtn = $("#auth-default-proxy-test");
if (testProxyBtn) {
  testProxyBtn.onclick = async () => {
    testProxyBtn.disabled = true;
    const prevText = testProxyBtn.textContent;
    testProxyBtn.textContent = "测速中…";
    try {
      await ensureAuthorizationSession();
      const data = await api("api/authorization-proxy/test", {
        method: "POST",
        body: "{}",
        cache: "no-store",
      });
      renderDefaultProxyState(data);
      toast(`测速完成：${data.tested_count || 0} 个节点可用（已按 TikTok 实测延迟更新）`);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      testProxyBtn.textContent = prevText;
      testProxyBtn.disabled = false;
    }
  };
}

const applyCustomProxyBtn = $("#auth-default-proxy-apply-custom");
if (applyCustomProxyBtn) {
  applyCustomProxyBtn.onclick = async () => {
    const server = ($("#auth-default-proxy-server")?.value || "").trim();
    if (!server) {
      toast("请先填写自定义代理地址", "error");
      $("#auth-default-proxy-server")?.focus();
      return;
    }
    applyCustomProxyBtn.disabled = true;
    try {
      await ensureAuthorizationSession();
      const data = await api("api/authorization-proxy", {
        method: "PUT",
        body: JSON.stringify({
          mode: "custom",
          proxy_server: server,
          proxy_domain: ($("#auth-default-proxy-domain")?.value || "").trim(),
          proxy_username: ($("#auth-default-proxy-user")?.value || "").trim(),
          proxy_password: $("#auth-default-proxy-pass")?.value || "",
        }),
        cache: "no-store",
      });
      if ($("#auth-default-proxy-pass")) $("#auth-default-proxy-pass").value = "";
      renderDefaultProxyState(data);
      toast(`已设为统一默认代理：${data.custom_proxy_label}`);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      applyCustomProxyBtn.disabled = false;
    }
  };
}

const linkedAuthTask = new URLSearchParams(location.search).get("authorization_task");
let linkedAuthTaskShown = false;
if (linkedAuthTask) selectPane("authorization");

restoreOwnedCapabilities().finally(() => {
  void loadAuthorizationTasks();
});
loadDefaultProxy();

// Proxy YAML Profiles & Subscriptions Manager
const proxyProfilesDialog = $("#proxy-profiles-dialog");

function setProxyEditorTab(tab) {
  for (const btn of $$(".proxy-editor-tab")) {
    btn.classList.toggle("is-active", btn.dataset.proxyEditorTab === tab);
  }
  const subForm = $("#proxy-sub-form");
  const yamlForm = $("#proxy-yaml-form");
  if (subForm) subForm.hidden = tab !== "sub";
  if (yamlForm) yamlForm.hidden = tab !== "yaml";
}

function resetYamlEditor() {
  if ($("#proxy-yaml-edit-id")) $("#proxy-yaml-edit-id").value = "";
  if ($("#proxy-yaml-name")) $("#proxy-yaml-name").value = "";
  if ($("#proxy-yaml-content")) $("#proxy-yaml-content").value = "";
  if ($("#proxy-yaml-submit")) $("#proxy-yaml-submit").textContent = "保存 YAML 配置";
  if ($("#proxy-yaml-reset-btn")) $("#proxy-yaml-reset-btn").hidden = true;
}

function renderProxyProfilesList(data) {
  const container = $("#proxy-profiles-list");
  if (!container) return;
  if (!data || !data.available) {
    container.textContent = "当前部署未挂载代理配置目录，暂不可在线切换 YAML。";
    return;
  }
  const items = data.items || [];
  container.replaceChildren();
  if (!items.length) {
    container.textContent = "暂无配置档案，请在下方添加订阅链接或上传 YAML 文件。";
    return;
  }
  for (const item of items) {
    const card = document.createElement("div");
    card.className = `proxy-profile-card${item.active ? " is-active" : ""}`;

    const info = document.createElement("div");
    info.className = "proxy-profile-info";
    const head = document.createElement("div");
    head.className = "proxy-profile-head";
    const title = document.createElement("strong");
    title.textContent = item.name;
    head.append(title);
    if (item.active) {
      const activeBadge = document.createElement("span");
      activeBadge.className = "proxy-badge is-active";
      activeBadge.textContent = "当前生效";
      head.append(activeBadge);
    }
    const kindBadge = document.createElement("span");
    kindBadge.className = "proxy-badge";
    kindBadge.textContent = item.kind === "subscription" ? "订阅" : "YAML";
    head.append(kindBadge);
    info.append(head);

    const meta = document.createElement("div");
    meta.className = "proxy-profile-meta";
    const metaParts = [`${item.node_count || 0} 节点`, `${item.rule_count || 0} 规则`];
    if (item.source_url_masked) metaParts.push(item.source_url_masked);
    if (item.updated_at) metaParts.push(`更新于 ${formatDate(item.updated_at)}`);
    meta.textContent = metaParts.join(" · ");
    info.append(meta);
    card.append(info);

    const actions = document.createElement("div");
    actions.className = "proxy-profile-actions";
    if (!item.active) {
      const useBtn = document.createElement("button");
      useBtn.type = "button";
      useBtn.className = "primary-button";
      useBtn.textContent = "启用";
      useBtn.onclick = async () => {
        useBtn.disabled = true;
        $("#proxy-profiles-status").textContent = `正在切换到「${item.name}」并热重载代理…`;
        try {
          await ensureAuthorizationSession();
          const res = await api(`api/proxy-profiles/${encodeURIComponent(item.id)}/activate`, {
            method: "POST",
            body: "{}",
            cache: "no-store",
          });
          renderProxyProfilesList(res.profiles);
          if (res.proxy) renderDefaultProxyState(res.proxy);
          $("#proxy-profiles-status").textContent = `已启用「${item.name}」，节点列表已同步更新。`;
          toast(`已切换代理配置：${item.name}`);
        } catch (error) {
          $("#proxy-profiles-status").textContent = `切换失败：${error.message}`;
          toast(error.message, "error");
          useBtn.disabled = false;
        }
      };
      actions.append(useBtn);
    }
    if (item.has_subscription_url) {
      const syncBtn = document.createElement("button");
      syncBtn.type = "button";
      syncBtn.className = "secondary-button";
      syncBtn.textContent = "同步订阅";
      syncBtn.onclick = async () => {
        syncBtn.disabled = true;
        const prev = syncBtn.textContent;
        syncBtn.textContent = "同步中…";
        $("#proxy-profiles-status").textContent = `正在拉取「${item.name}」最新订阅…`;
        try {
          await ensureAuthorizationSession();
          const res = await api(`api/proxy-profiles/${encodeURIComponent(item.id)}/sync`, {
            method: "POST",
            body: "{}",
            cache: "no-store",
          });
          renderProxyProfilesList(res.profiles);
          if (res.proxy) renderDefaultProxyState(res.proxy);
          $("#proxy-profiles-status").textContent = `订阅「${item.name}」同步完成（${res.item.node_count} 节点）。`;
          toast(`订阅同步成功：${item.name}`);
        } catch (error) {
          $("#proxy-profiles-status").textContent = `同步失败：${error.message}`;
          toast(error.message, "error");
        } finally {
          syncBtn.textContent = prev;
          syncBtn.disabled = false;
        }
      };
      actions.append(syncBtn);
    }
    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "ghost-button";
    editBtn.textContent = "编辑 YAML";
    editBtn.onclick = async () => {
      editBtn.disabled = true;
      try {
        await ensureAuthorizationSession();
        const res = await api(`api/proxy-profiles/${encodeURIComponent(item.id)}/raw`, {
          method: "POST",
          body: "{}",
          cache: "no-store",
        });
        setProxyEditorTab("yaml");
        $("#proxy-yaml-edit-id").value = item.id;
        $("#proxy-yaml-name").value = item.name;
        $("#proxy-yaml-content").value = res.yaml || "";
        $("#proxy-yaml-submit").textContent = "更新 YAML 配置";
        $("#proxy-yaml-reset-btn").hidden = false;
        $("#proxy-profiles-status").textContent = `正在编辑「${item.name}」。`;
      } catch (error) {
        toast(error.message, "error");
      } finally {
        editBtn.disabled = false;
      }
    };
    actions.append(editBtn);

    if (!item.active) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "ghost-button auth-delete-button";
      delBtn.textContent = "删除";
      delBtn.onclick = async () => {
        delBtn.disabled = true;
        try {
          await ensureAuthorizationSession();
          const res = await api(`api/proxy-profiles/${encodeURIComponent(item.id)}`, {
            method: "DELETE",
            cache: "no-store",
          });
          renderProxyProfilesList(res.profiles);
          toast(`已删除配置：${item.name}`);
        } catch (error) {
          toast(error.message, "error");
          delBtn.disabled = false;
        }
      };
      actions.append(delBtn);
    }
    card.append(actions);
    container.append(card);
  }
}

async function openProxyProfilesDialog() {
  if (!proxyProfilesDialog) return;
  $("#proxy-profiles-status").textContent = "";
  resetYamlEditor();
  setProxyEditorTab("sub");
  if (!proxyProfilesDialog.open) proxyProfilesDialog.showModal();
  try {
    const data = await api("api/proxy-profiles");
    renderProxyProfilesList(data);
  } catch (error) {
    $("#proxy-profiles-list").textContent = `读取配置失败：${error.message}`;
  }
}

if ($("#auth-proxy-manage")) $("#auth-proxy-manage").onclick = openProxyProfilesDialog;
if (proxyProfilesDialog) {
  $("#proxy-profiles-close").onclick = () => proxyProfilesDialog.close();
  for (const btn of $$(".proxy-editor-tab")) {
    btn.onclick = () => setProxyEditorTab(btn.dataset.proxyEditorTab);
  }
  $("#proxy-yaml-reset-btn").onclick = resetYamlEditor;
  $("#proxy-yaml-upload-btn").onclick = () => $("#proxy-yaml-file").click();
  $("#proxy-yaml-file").addEventListener("change", async (event) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    try {
      const text = await file.text();
      $("#proxy-yaml-content").value = text;
      if (!$("#proxy-yaml-name").value.trim()) {
        $("#proxy-yaml-name").value = file.name.replace(/\.(ya?ml|txt)$/i, "");
      }
      $("#proxy-profiles-status").textContent = `已载入文件 ${file.name}，点击保存即可添加。`;
    } catch (error) {
      toast(`读取文件失败：${error.message}`, "error");
    }
  });
  $("#proxy-sub-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const url = ($("#proxy-sub-url").value || "").trim();
    const name = ($("#proxy-sub-name").value || "").trim();
    const routeMode = $("#proxy-sub-route").value || "all_proxy";
    const activate = Boolean($("#proxy-sub-activate").checked);
    const btn = $("#proxy-sub-submit");
    btn.disabled = true;
    $("#proxy-profiles-status").textContent = "正在拉取订阅并解析节点…";
    try {
      await ensureAuthorizationSession();
      const res = await api("api/proxy-profiles/subscription", {
        method: "POST",
        body: JSON.stringify({name, url, route_mode: routeMode, activate}),
        cache: "no-store",
      });
      $("#proxy-sub-name").value = "";
      $("#proxy-sub-url").value = "";
      renderProxyProfilesList(res.profiles);
      if (res.proxy) renderDefaultProxyState(res.proxy);
      $("#proxy-profiles-status").textContent = `订阅「${res.item.name}」已保存（${res.item.node_count} 节点）。`;
      toast(`已添加订阅：${res.item.name}`);
    } catch (error) {
      $("#proxy-profiles-status").textContent = `拉取订阅失败：${error.message}`;
      toast(error.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
  $("#proxy-yaml-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const editId = ($("#proxy-yaml-edit-id").value || "").trim();
    const name = ($("#proxy-yaml-name").value || "").trim();
    const yamlText = $("#proxy-yaml-content").value || "";
    const activate = Boolean($("#proxy-yaml-activate").checked);
    const btn = $("#proxy-yaml-submit");
    btn.disabled = true;
    $("#proxy-profiles-status").textContent = "正在校验并保存 YAML 配置…";
    try {
      await ensureAuthorizationSession();
      const res = editId
        ? await api(`api/proxy-profiles/${encodeURIComponent(editId)}`, {
            method: "PUT",
            body: JSON.stringify({name, yaml: yamlText, activate}),
            cache: "no-store",
          })
        : await api("api/proxy-profiles/yaml", {
            method: "POST",
            body: JSON.stringify({name, yaml: yamlText, activate}),
            cache: "no-store",
          });
      resetYamlEditor();
      renderProxyProfilesList(res.profiles);
      if (res.proxy) renderDefaultProxyState(res.proxy);
      $("#proxy-profiles-status").textContent = `YAML 配置「${res.item.name}」已保存。`;
      toast(`已保存配置：${res.item.name}`);
    } catch (error) {
      $("#proxy-profiles-status").textContent = `保存失败：${error.message}`;
      toast(error.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
}
