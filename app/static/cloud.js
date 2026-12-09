window.__cloudBuild = "20261209d";
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const API = new URL("api/cloud-spaces", document.baseURI).href;
const route = location.pathname.replace(/\/+$/, "").match(/^(.*)\/(?:cloud-space|cloud)(?:\/([^/]+))?$/);
const root = route?.[1] || "";
const listPath = root + "/cloud-space";
const modes = [
  { key: "tiktok-web", script: "tiktok-web-warmup", name: "TikTok Web", platform: "tiktok", icon: "♪", description: "浏览 For You 或 Following 信息流。" },
  { key: "facebook-home", script: "facebook-web-home-warmup", name: "Facebook 首页", platform: "facebook", icon: "f", description: "浏览首页动态，可按内容类型筛选。" },
  { key: "facebook-reels", script: "facebook-web-reels-warmup", name: "Facebook Reels", platform: "facebook", icon: "▶", description: "浏览短视频，可按题材筛选。" },
];
const query = new URLSearchParams(location.search);
const embedded = query.get("embed") === "1";
const locale = query.get("web_locale");
const webListPath = embedded && window.parent !== window && /^(?:en|zh-CN|ja|de|fr|ko)$/.test(locale)
  ? "/" + locale + "/cloud-space" : null;
const overviewPath = webListPath || listPath;
const initialMode = query.get("intent") === "automation" && modes.find((mode) => mode.key === query.get("mode"));
const spacePath = route?.[2] ? "/" + route[2] : "";
const rpaPath = spacePath + "/rpa";
const statusText = {
  stopped: "已停止", starting: "启动中", running: "运行中", stopping: "停止中", failed: "失败",
  queued: "排队中", succeeded: "成功", needs_login: "需要登录",
  enabled: "已启用", paused: "已暂停", completed: "已完成",
};
const state = {
  spaces: null, space: null, session: null, scripts: [], mode: null, pane: "run",
  history: { page: 1, items: [], total: 0 }, busyExecution: null,
  stream: null, workspaceDialog: null, schedule: null, confirm: null,
};
const workspaceForm = $("#workspace-form");
const scheduleForm = $("#schedule-form");
const address = $("#address-form").elements.address;
const image = $("#stage-shot");
const keyboard = $("#remote-keyboard");

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

async function api(path = "", method = "GET", body) {
  const response = await fetch(API + path, {
    method, credentials: "same-origin", cache: "no-store",
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const known = { 401: "云工作区登录已过期，请刷新页面后重新登录。", 403: "无权执行此操作。" };
    const detail = payload?.detail;
    const routeMessages = {
      proxy_unavailable: "原节点已不可用，请刷新列表并重新选择。",
      proxy_runtime_unavailable: "服务器缺少系统代理组件，请联系管理员。",
      proxy_start_failed: "无法启动该代理，请选择其他节点。",
      proxy_test_failed: "通过该节点未能连接 TikTok，请重试或选择其他节点。",
      proxy_browser_failed: "浏览器未能通过该节点启动，请先测试节点。",
    };
    const message = typeof detail === "string" ? detail : Array.isArray(detail)
      ? detail.map((item) => item.msg).join("；") : routeMessages[detail?.code] || detail?.message;
    throw new Error(known[response.status] || message || "请求失败（HTTP " + response.status + "）");
  }
  return payload;
}

function notice(host, message = "") {
  host.textContent = message;
  host.hidden = !message;
}

function button(label, action, className = "quiet-button") {
  const result = document.createElement("button");
  result.type = "button";
  result.className = className;
  result.textContent = label;
  result.addEventListener("click", () => action(result));
  return result;
}

async function withButton(control, errorHost, action, safeMessage) {
  if (control.disabled) return;
  control.disabled = true;
  notice(errorHost);
  try { await action(); }
  catch (error) { notice(errorHost, safeMessage || error.message); }
  finally { control.disabled = false; }
}

function options(select, rows, value) {
  select.replaceChildren(...rows.map(([key, label]) => new Option(label, key)));
  if (value != null) select.value = value;
}

function pill(status, label = statusText[status] || status || "未知") {
  return '<span class="pill" data-status="' + escapeHtml(status) + '">' + escapeHtml(label) + '</span>';
}

function cloudHref(path, params = {}) {
  const url = new URL(path, location.origin);
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  if (embedded && !webListPath) url.searchParams.set("embed", "1");
  return url.pathname + url.search;
}

const overviewHref = (automation = false) => cloudHref(overviewPath, automation ? { view: "automation" } : {});
const spaceHref = (id, mode) => cloudHref(overviewPath + "/" + encodeURIComponent(id), mode ? { intent: "automation", mode: mode.key } : {});

function setCloudLink(link, href) {
  link.href = href;
  if (webListPath) link.target = "_top";
}

function networkLabel(proxy) {
  if (proxy?.type === "proxy") return proxy.name || "系统代理";
  if (proxy?.type === "external" || proxy?.server) {
    return proxy?.relay?.server ? "外部代理 · 已启用中转" : "外部代理";
  }
  return "默认网络";
}

function platformLabel(platform) {
  return ({ facebook: "Facebook", tiktok: "TikTok" })[platform] || platform || "平台未设置";
}

function minutes(space) {
  return (space.timeout_seconds || 3600) / 60 + " 分钟";
}

function dateLabel(value) {
  const date = value && new Date(value);
  return date && Number.isFinite(date.valueOf()) ? date.toLocaleString() : "—";
}

const lifecycleAction = (space) => ({ running: "stop", stopped: "start", failed: "start" })[space?.status];
const editable = (space) => ["stopped", "failed"].includes(space?.status);

function renderList() {
  const host = $("#space-list");
  const signature = JSON.stringify(state.spaces);
  if (host.dataset.signature === signature) return;
  const focusKey = host.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
  host.dataset.signature = signature;
  $("#space-count").textContent = state.spaces.length + " 个工作区";
  if (!state.spaces.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.innerHTML = "<strong>还没有工作区</strong>创建后即可启动云浏览器。<br>";
    empty.append(button("创建工作区", () => openWorkspace(), "primary-button"));
    host.replaceChildren(empty);
    return;
  }
  host.innerHTML = '<div class="table-scroll"><table class="space-table"><thead><tr><th scope="col">名称</th><th scope="col">状态</th><th scope="col">会话时长</th><th scope="col">网络</th><th scope="col">操作</th></tr></thead><tbody></tbody></table></div>';
  const rows = $("tbody", host);
  for (const space of state.spaces) {
    const row = rows.insertRow();
    row.innerHTML = '<td><a class="space-name"></a><span class="muted"></span></td><td>' + pill(space.status, space.status === "failed" ? "启动失败" : undefined) + '</td><td></td><td></td><td><div class="actions"></div></td>';
    const link = $("a", row);
    setCloudLink(link, spaceHref(space.id));
    link.textContent = space.name;
    link.dataset.focusKey = space.id + ":enter";
    $(".muted", row).textContent = platformLabel(space.platform);
    row.cells[2].textContent = minutes(space);
    row.cells[3].textContent = networkLabel(space.proxy);
    const controls = $(".actions", row);
    const action = lifecycleAction(space);
    if (action) {
      const control = button(action === "start" ? "启动" : "停止", (control) => withButton(control, $("#app-error"), async () => {
        await api("/" + encodeURIComponent(space.id) + "/" + action, "POST");
        await loadList();
      }, action === "start" ? "启动失败。请检查工作区所选网络后重试。" : undefined), "ghost-button");
      control.dataset.focusKey = space.id + ":lifecycle";
      controls.append(control);
    }
    if (space.status === "running") {
      const enter = document.createElement("a");
      setCloudLink(enter, link.href);
      enter.textContent = "进入";
      enter.className = "primary-button";
      enter.dataset.focusKey = space.id + ":open";
      controls.prepend(enter);
    }
    if (editable(space)) {
      const edit = button("编辑", () => openWorkspace(space));
      const remove = button("删除", () => confirmAction("删除工作区", "删除「" + space.name + "」后，工作区及其保存的登录状态将无法从列表使用，关联排程会停止。", async () => {
        await api("/" + encodeURIComponent(space.id), "DELETE");
        await loadList();
      }));
      edit.dataset.focusKey = space.id + ":edit";
      remove.dataset.focusKey = space.id + ":delete";
      controls.append(edit, remove);
    }
  }
  if (focusKey) $$('[data-focus-key]', host).find((el) => el.dataset.focusKey === focusKey)?.focus({ preventScroll: true });
}

let listLoading;
function loadList() {
  if (listLoading) return listLoading;
  listLoading = api().then(({ spaces }) => {
    state.spaces = spaces;
    renderList();
  }).catch((error) => {
    const host = $("#space-list");
    delete host.dataset.signature;
    $("#space-count").textContent = "";
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "工作区列表加载失败。" + error.message;
    empty.append(document.createElement("br"), button("重试", () => loadList().catch(() => {}), "ghost-button"));
    host.replaceChildren(empty);
    throw error;
  }).finally(() => { listLoading = null; });
  return listLoading;
}

function displayOverview() {
  const automation = query.get("view") === "automation";
  $("#overview").hidden = false;
  $("#browser-overview").hidden = automation;
  $("#automation-overview").hidden = !automation;
  setCloudLink($("#browser-view"), overviewHref());
  setCloudLink($("#automation-view"), overviewHref(true));
  $(automation ? "#automation-view" : "#browser-view").setAttribute("aria-current", "page");
  try { $("#guide").hidden = localStorage.getItem("ops-cloud-guide-hidden") === "1"; }
  catch { $("#guide").hidden = false; }
  $("#dismiss-guide").onclick = () => {
    $("#guide").hidden = true;
    $("#new-workspace").focus();
    try { localStorage.setItem("ops-cloud-guide-hidden", "1"); } catch {}
  };
  for (const mode of modes) {
    const card = button("", (control) => withButton(control, $("#app-error"), () => chooseMode(mode)), "surface mode-card");
    card.innerHTML = '<span class="mode-icon" aria-hidden="true">' + mode.icon + '</span><strong>' + mode.name + '</strong><span class="muted">' + mode.description + '</span><span class="mode-cta">选择工作区 →</span>';
    $("#mode-cards").append(card);
  }
  loadList().catch(() => {});
  setInterval(() => {
    if (!automation && !document.hidden && state.spaces?.some((space) => !editable(space))) loadList().catch(() => {});
  }, 6000);
}

async function chooseMode(mode) {
  if (!state.spaces) await loadList();
  state.mode = mode;
  const eligible = state.spaces.filter((space) => space.platform === mode.platform);
  if (!eligible.length) return openWorkspace(null, mode);
  $("#mode-dialog-title").textContent = mode.name + " · 选择工作区";
  $("#mode-spaces").replaceChildren(...eligible.map((space) => {
    const link = document.createElement("a");
    link.className = "choice-row";
    setCloudLink(link, spaceHref(space.id, mode));
    link.innerHTML = '<strong>' + escapeHtml(space.name) + '</strong>' + pill(space.status);
    return link;
  }));
  $("#mode-dialog").showModal();
}

function proxySource(proxy) {
  return proxy.profile_id || "configured";
}

function proxyLatency(proxy) {
  const delay = proxy?.delay_ms;
  const latency = Number.isFinite(delay) && delay > 0;
  return { label: latency ? delay + " ms" : "暂无延迟数据", status: !latency ? "" : delay <= 500 ? "fast" : delay <= 1200 ? "mid" : "slow" };
}

function proxyGroups({ proxies, profiles }) {
  const groups = new Map(profiles.map((profile) => [profile.id, { ...profile, nodes: [] }]));
  for (const proxy of proxies) {
    groups.get(proxySource(proxy))?.nodes.push(proxy);
  }
  return [...groups.values()].filter((group) => group.nodes.length);
}

function proxyGroupLabel(group) {
  return (group.id === "legacy" ? "管理员配置" : group.name === "Batch login" ? "批量登录默认订阅" : group.name) + (group.active ? " · 批量登录当前订阅" : "");
}

function renderProxySummary() {
  const fields = workspaceForm.elements;
  const draft = state.workspaceDialog;
  const selected = draft?.proxies?.find((item) => item.id === fields.proxy_id.value);
  const test = $("#test-system-proxy");
  const pending = selected && draft.pendingTests?.has(selected.id);
  test.disabled = !selected?.testable || pending;
  test.textContent = pending ? "测试中…" : "测试节点";
  const result = selected && draft.testResults?.get(selected.id);
  const feedback = $("#workspace-proxy-test-result");
  feedback.dataset.failed = Boolean(result?.failed);
  notice(feedback, result?.message || "");
  const host = $("#system-proxy-summary");
  host.hidden = !selected;
  if (!selected) return;
  $("#system-proxy-chosen").textContent = selected.name;
  const latency = proxyLatency(selected);
  const pill = $("#system-proxy-latency");
  pill.textContent = latency.label;
  pill.dataset.status = latency.status;
}

function renderProxyNodes(selectedId = "") {
  const fields = workspaceForm.elements;
  const nodes = (state.workspaceDialog.proxies || []).filter((item) => proxySource(item) === fields.proxy_source.value);
  options(fields.proxy_id, [["", "请选择节点"], ...nodes.map((item) => {
    const { label, status } = proxyLatency(item);
    return [item.id, status ? item.name + " · " + label : item.name];
  })], selectedId);
  if (fields.proxy_id.selectedIndex < 0) fields.proxy_id.selectedIndex = 0;
  fields.proxy_id.disabled = !nodes.length;
  renderProxySummary();
}

async function updateProxyFields() {
  const fields = workspaceForm.elements;
  const draft = state.workspaceDialog;
  const type = fields.proxy_type.value;
  $("#system-proxy-fields").hidden = type !== "proxy";
  $("#external-proxy-fields").hidden = type !== "external";
  fields.server.required = type === "external" && !draft.keepExternal;
  fields.proxy_id.required = type === "proxy";
  fields.proxy_id.disabled = type !== "proxy";
  if (type !== "proxy") return;
  const revision = (draft.proxyRevision || 0) + 1;
  draft.proxyRevision = revision;
  const stillOpen = () => draft === state.workspaceDialog && fields.proxy_type.value === "proxy"
    && draft.proxyRevision === revision && $("#workspace-dialog").open;
  const nodeId = fields.proxy_id.value || draft.selectedProxyId;
  const previousSource = fields.proxy_source.value;
  const note = $("#workspace-proxy-note");
  $("#system-proxy-options").hidden = true;
  $("#system-proxy-summary").hidden = true;
  notice($("#workspace-proxy-test-result"));
  fields.proxy_id.disabled = true;
  options(fields.proxy_id, []);
  notice(note, "正在读取 Ops 节点…");
  try {
    const catalog = await api("/proxies");
    if (!stillOpen()) return;
    const { proxies, warning } = catalog;
    draft.proxies = proxies;
    for (const proxy of proxies) {
      const measured = draft.testResults.get(proxy.id)?.delay;
      if (measured) proxy.delay_ms = measured;
    }
    const sources = proxyGroups(catalog);
    const node = proxies.find((proxy) => proxy.id === nodeId);
    const initial = node ? proxySource(node) : sources.find((group) => group.id === previousSource)?.id || sources[0]?.id;
    options(fields.proxy_source, sources.map((group) => [group.id, proxyGroupLabel(group) + "（" + group.nodes.length + "）"]), initial);
    $("#system-proxy-options").hidden = !proxies.length;
    renderProxyNodes(node?.id);
    notice(note, nodeId && !node ? "原代理节点已不可用。请选择其他节点或更换网络类型。"
      : !proxies.length ? "暂无可用节点。请检查 Ops 账号批量登录的订阅，或配置外部代理。"
      : warning ? "部分管理员配置的代理无法读取，请检查配置。" : "");
  } catch {
    if (!stillOpen()) return;
    draft.proxies = [];
    notice(note, "读取节点失败。请刷新重试。");
  }
}

async function testSelectedProxy() {
  const draft = state.workspaceDialog;
  const fields = workspaceForm.elements;
  const id = fields.proxy_id.value;
  const selected = draft.proxies.find((proxy) => proxy.id === id);
  if (!selected?.testable || draft.pendingTests.has(id)) return;
  draft.pendingTests.add(id);
  draft.testResults.delete(id);
  renderProxySummary();
  try {
    const { delay_ms } = await api("/proxies/" + encodeURIComponent(id) + "/test", "POST");
    const current = draft.proxies.find((proxy) => proxy.id === id);
    if (current) current.delay_ms = delay_ms;
    draft.testResults.set(id, { delay: delay_ms, message: "已连通 TikTok，耗时 " + delay_ms + " ms。" });
  } catch (error) {
    draft.testResults.set(id, { failed: true, message: error.message });
  } finally {
    draft.pendingTests.delete(id);
    if (draft === state.workspaceDialog && $("#workspace-dialog").open
      && fields.proxy_type.value === "proxy" && !fields.proxy_id.disabled) {
      renderProxyNodes(fields.proxy_id.value);
    }
  }
}

function openWorkspace(space = null, mode = null) {
  workspaceForm.reset();
  const fields = workspaceForm.elements;
  const existing = space?.proxy;
  const type = existing?.type || (existing?.server ? "external" : "none");
  state.workspaceDialog = {
    space, mode, keepExternal: type === "external", hadRelay: type === "external" && Boolean(existing?.relay?.server),
    selectedProxyId: existing?.id,
    testResults: new Map(), pendingTests: new Set(),
  };
  fields.name.value = space?.name || "";
  fields.platform.value = space?.platform || mode?.platform || "tiktok";
  fields.platform.disabled = Boolean(mode);
  const duration = (space?.timeout_seconds ?? 3600) / 60;
  fields.timeout_minutes.value = Number.isInteger(duration) && duration >= 5 && duration <= 360 ? String(duration) : "";
  // Leave a pre-existing duration untouched until the operator chooses a new one.
  fields.timeout_minutes.required = Boolean(fields.timeout_minutes.value) || !space;
  fields.timeout_minutes.placeholder = fields.timeout_minutes.required ? "" : "当前 " + minutes(space);
  updateDurationPresets();
  fields.proxy_type.value = type;
  // Show the saved proxy instead of an empty box: an operator editing a
  // workspace must see the address it actually dials.
  fields.server.value = type === "external" ? existing?.server || "" : "";
  fields.username.value = type === "external" ? existing?.username || "" : "";
  fields.password.value = "";
  fields.password.placeholder = type === "external" && existing?.has_password ? "已保存，留空表示不修改" : "";
  fields.relay_server.value = type === "external" ? existing?.relay?.server || "" : "";
  fields.relay_username.value = type === "external" ? existing?.relay?.username || "" : "";
  fields.relay_password.value = "";
  fields.relay_password.placeholder = type === "external" && existing?.relay?.has_password ? "已保存，留空表示不修改" : "";
  fields.proxy_id.replaceChildren();
  fields.proxy_source.replaceChildren();
  $("#workspace-dialog-copy").textContent = space ? "停止后可修改工作区配置。" : "选择会话时长和网络出口。";
  $("#external-proxy-note").textContent = type === "external"
    ? "留空保留当前外部代理；填写中转代理后，流量将按「本机 → 中转代理 → 外部代理」串联。"
    : "";
  $("#workspace-dialog-title").textContent = space ? "编辑工作区" : mode ? "为 " + mode.name + " 创建工作区" : "创建工作区";
  notice($(".form-error", workspaceForm));
  $("#workspace-dialog").showModal();
  fields.name.focus();
  updateProxyFields();
}

function workspacePayload() {
  const fields = workspaceForm.elements;
  const draft = state.workspaceDialog;
  const payload = { name: fields.name.value.trim(), platform: fields.platform.value };
  if (fields.timeout_minutes.value !== "") payload.timeout_seconds = Number(fields.timeout_minutes.value) * 60;
  if (!payload.name) throw new Error("请输入工作区名称。");
  const type = fields.proxy_type.value;
  if (type === "none") payload.proxy = { type };
  if (type === "proxy") {
    if (fields.proxy_id.disabled || !fields.proxy_id.value) throw new Error("请选择可用的代理节点。");
    payload.proxy = { type, id: fields.proxy_id.value };
  }
  const server = fields.server.value.trim();
  const relayServer = fields.relay_server.value.trim();
  const relayUsername = fields.relay_username.value;
  const relayPassword = fields.relay_password.value;
  const relayTouched = Boolean(relayServer || relayUsername || relayPassword || (draft.hadRelay && !relayServer));
  if (type === "external" && (server || !draft.keepExternal || fields.username.value || fields.password.value || relayTouched)) {
    const port = server.match(/^http:\/\/(?:\[[0-9a-f:.]+\]|[^/?#@:\s]+):(\d{1,5})\/?$/i)?.[1];
    let hostname;
    try { hostname = new URL(server).hostname; } catch {}
    if (!port || Number(port) < 1 || Number(port) > 65535 || !hostname || server.includes("\\")) {
      throw new Error("请输入 http:// 开头并带端口的代理地址，例如 http://proxy.example:8080。代理认证请填写在下方。");
    }
    payload.proxy = { type, server };
    if (fields.username.value) payload.proxy.username = fields.username.value;
    if (fields.password.value) payload.proxy.password = fields.password.value;
    if (relayServer) {
      const relayPort = relayServer.match(/^(?:https?|socks5h?):\/\/(?:\[[0-9a-f:.]+\]|[^/?#@:\s]+):(\d{1,5})\/?$/i)?.[1];
      let relayHost;
      try { relayHost = new URL(relayServer).hostname; } catch {}
      if (!relayPort || Number(relayPort) < 1 || Number(relayPort) > 65535 || !relayHost || relayServer.includes("\\")) {
        throw new Error("中转代理地址无效，请输入 http:// 或 socks5:// 开头并带端口的地址。");
      }
      payload.proxy.relay = { server: relayServer };
      if (relayUsername) payload.proxy.relay.username = relayUsername;
      if (relayPassword) payload.proxy.relay.password = relayPassword;
    } else {
      if (relayUsername || relayPassword) {
        throw new Error("填写中转认证前请先填写中转代理地址。");
      }
      payload.proxy.relay = null;
    }
  }
  return payload;
}

workspaceForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const { space, mode } = state.workspaceDialog;
  withButton(event.submitter, $(".form-error", workspaceForm), async () => {
    const payload = workspacePayload();
    let saved;
    try { saved = await api(space ? "/" + encodeURIComponent(space.id) : "", space ? "PATCH" : "POST", payload); }
    catch (error) {
      if (payload.proxy?.type === "external") throw new Error("无法保存外部代理。请检查地址及认证设置后重试。");
      throw error;
    }
    $("#workspace-dialog").close();
    if (mode) (webListPath ? window.top.location : location).assign(spaceHref(saved.id, mode));
    else if (spacePath) await refreshDetail();
    else await loadList();
  });
});

async function showProxies() {
  const host = $("#available-proxies");
  host.textContent = "正在加载…";
  const dialog = $("#proxy-dialog");
  if (!dialog.open) dialog.showModal();
  try {
    const catalog = await api("/proxies");
    host.replaceChildren(...proxyGroups(catalog).map((group) => {
      const section = document.createElement("section");
      section.className = "proxy-group";
      const heading = document.createElement("h3");
      heading.textContent = proxyGroupLabel(group);
      section.append(heading);
      for (const proxy of group.nodes) {
        const row = document.createElement("div");
        row.className = "choice-row";
        const title = document.createElement("strong");
        title.textContent = proxy.name;
        const latency = document.createElement("span");
        latency.className = "latency-pill";
        const { label, status } = proxyLatency(proxy);
        latency.textContent = label;
        latency.dataset.status = status;
        row.append(title, latency);
        section.append(row);
      }
      return section;
    }));
    if (!catalog.proxies.length) host.textContent = "暂无可用节点，请检查 Ops 账号批量登录的订阅。";
  } catch {
    host.replaceChildren("无法读取系统代理。", button("重试", showProxies));
  }
}

function confirmAction(title, copy, action) {
  const dialog = $("#confirm-dialog");
  $("#confirm-title").textContent = title;
  $("#confirm-copy").textContent = copy;
  notice($(".form-error", dialog));
  state.confirm = action;
  dialog.showModal();
}

$("#confirm-form").addEventListener("submit", (event) => {
  event.preventDefault();
  withButton(event.submitter, $(".form-error", event.currentTarget), async () => {
    await state.confirm();
    $("#confirm-dialog").close();
  });
});

let detailRefresh;
let detailsPlatform;
let lifecyclePending = false;
let tabPending = false;
let sessionRevision = 0;
const detailError = $("#detail-error");

async function readSession() {
  const revision = sessionRevision;
  try {
    const session = await api(spacePath + "/session");
    if (revision === sessionRevision && !tabPending && !lifecyclePending) {
      setSession(session);
      notice($("#session-error"));
    }
  } catch (error) {
    if (revision === sessionRevision && !tabPending && !lifecyclePending) {
      setSession(null);
      notice($("#session-error"), "无法读取浏览器会话。" + error.message);
    }
  }
}

function refreshDetail() {
  if (detailRefresh) return detailRefresh;
  detailRefresh = (async () => {
    try {
      state.space = await api(spacePath);
    } catch (error) {
      state.space = null;
      setSession(null);
      notice($("#app-error"), "无法读取工作区。" + error.message);
      renderDetail();
      return;
    }
    notice($("#app-error"));
    renderDetail();
    if (detailsPlatform !== state.space.platform) {
      detailsPlatform = state.space.platform;
      loadScripts();
    }
    if (!tabPending && !lifecyclePending) await readSession();
  })().finally(() => { detailRefresh = null; });
  return detailRefresh;
}

function renderDetail() {
  const space = state.space;
  const status = $("#space-status");
  $("#space-title").textContent = space?.name || "工作区不可用";
  status.hidden = !space;
  status.dataset.status = space?.status || "";
  status.textContent = statusText[space?.status] || space?.status || "";
  $("#space-meta").textContent = space ? [platformLabel(space.platform), minutes(space), networkLabel(space.proxy)].join(" · ") : "";
  const lifecycle = $("#lifecycle");
  const action = lifecycleAction(space);
  lifecycle.disabled = lifecyclePending || !action;
  const lifecycleLabels = { starting: "正在启动…", stopping: "正在停止…", failed: "重新启动" };
  lifecycle.textContent = lifecycleLabels[space?.status] || (action === "stop" ? "停止工作区" : "启动工作区");
  $("#open-settings").disabled = lifecyclePending || !editable(space);
  renderBrowserControls();
}

async function changeLifecycle() {
  const action = lifecycleAction(state.space);
  if (!action || lifecyclePending) return;
  lifecyclePending = true;
  sessionRevision++;
  state.space = { ...state.space, status: action === "stop" ? "stopping" : "starting" };
  notice(detailError);
  if (action === "stop") setSession(null);
  renderDetail();
  try { await api(spacePath + "/" + action, "POST"); }
  catch {
    notice(detailError, action === "start" ? "启动失败。请检查所选网络后重试。" : "停止失败。请刷新状态后重试。");
  } finally {
    lifecyclePending = false;
    if (detailRefresh) await detailRefresh;
    await refreshDetail();
  }
}

const activeTab = () => state.session?.tabs.find((tab) => tab.id === state.session.active_tab_id);
const targetIds = () => ({ session_id: state.session?.session_id, page_id: activeTab()?.id });
const sameTarget = (a, b) => a?.session_id === b.session_id && a?.page_id === b.page_id;
const browserReady = () => Boolean(state.session?.session_id && !state.busyExecution && !lifecyclePending && !tabPending);
const inputReady = () => browserReady() && Boolean(activeTab() && state.stream?.ready);

function setSession(session) {
  const previous = targetIds();
  state.session = session?.session_id ? session : null;
  const target = targetIds();
  if (!sameTarget(previous, target)) {
    sessionRevision++;
    keyboard.value = "";
    address.value = activeTab()?.url === "about:blank" ? "" : activeTab()?.url || "";
    delete address.dataset.dirty;
    startStream();
  }
  renderBrowserControls();
  updateCountdown();
}

function renderBrowserControls() {
  const tab = activeTab();
  const list = $("#browser-tabs");
  const tabs = state.session?.tabs || [];
  const signature = JSON.stringify([tabs.map(({ id, title }) => [id, title]), tab?.id]);
  if (list.dataset.signature !== signature) {
    list.dataset.signature = signature;
    const focusKey = list.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
    list.replaceChildren(...tabs.map((item) => {
      const slot = document.createElement("div");
      slot.className = "remote-tab";
      const label = item.title || "新标签页";
      const select = button(label, () => changeTab("select", item.id), "browser-button tab-label");
      select.title = label;
      select.dataset.focusKey = item.id + ":select";
      select.setAttribute("aria-pressed", String(tab?.id === item.id));
      const close = button("×", () => changeTab("close", item.id), "browser-button");
      close.dataset.focusKey = item.id + ":close";
      close.setAttribute("aria-label", "关闭标签页：" + label);
      slot.append(select, close);
      return slot;
    }));
    if (focusKey) $$("button", list).find((control) => control.dataset.focusKey === focusKey)?.focus({ preventScroll: true });
  }
  const ready = browserReady();
  for (const control of $("#address-form").elements) control.disabled = !ready || !tab;
  for (const control of $$("button", list)) control.disabled = !ready;
  $("#new-tab").disabled = !ready;
  $("#open-channels").disabled = !ready;
  $("#reconnect").disabled = !tab;
  keyboard.disabled = !inputReady();
  $("#send-tab").disabled = !inputReady();
  image.dataset.interactive = String(inputReady());
  if (!address.dataset.dirty && !tabPending) address.value = tab?.url === "about:blank" ? "" : tab?.url || "";
  if (!state.stream?.ready) {
    const status = state.space?.status;
    const stageTitle = tab ? "正在连接浏览器画面" : state.session ? "没有打开的标签页" : ({ starting: "正在启动云浏览器", running: "正在等待浏览器会话", stopping: "正在停止云浏览器", failed: "云浏览器启动失败", stopped: "云浏览器已停止" })[status] || "正在查询会话";
    $("#stage-title").textContent = state.stream?.failed ? "画面暂不可用" : stageTitle;
    $("#stage-copy").textContent = state.stream?.failed ? "请选择「重连画面」重试。" : state.session && !tab ? "用工具栏的加号打开一个标签页。" : "在工作区内完成登录。停止后会保留浏览器配置。";
  }
  const label = state.busyExecution ? "脚本控制浏览器 · 可在执行记录中停止" : state.stream?.screenshot && state.stream.ready ? "截图模式 · 仍可点击、输入和滚动" : state.stream?.ready ? "实时画面 · 点击后输入，滚轮可滚动" : state.stream?.failed ? "画面连接失败" : tab ? "连接中" : "等待会话";
  const streamLabel = $("#stream-label");
  if (streamLabel.textContent !== label) streamLabel.textContent = label;
}

function updateCountdown() {
  const expires = Date.parse(state.session?.expires_at);
  const seconds = Math.max(0, Math.ceil((expires - Date.now()) / 1000));
  const duration = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
  $("#session-countdown").textContent = Number.isFinite(seconds) ? "剩余 " + duration : "";
}

function clearStream() {
  if (state.stream) clearTimeout(state.stream.timer);
  state.stream = null;
  image.onerror = image.onload = null;
  image.removeAttribute("src");
  image.hidden = true;
  $("#stage-empty").hidden = false;
}

function startStream() {
  clearStream();
  const target = targetIds();
  if (!target.session_id || !target.page_id || document.hidden) return;
  const stream = { target, ready: false, screenshot: false, failed: false };
  state.stream = stream;
  const params = new URLSearchParams(target);
  const showFrame = () => {
    if (state.stream !== stream) return;
    clearTimeout(stream.timer);
    stream.ready = true;
    stream.failed = false;
    image.hidden = false;
    $("#stage-empty").hidden = true;
    renderBrowserControls();
    if (stream.screenshot) stream.timer = setTimeout(takeScreenshot, 1000);
  };
  const takeScreenshot = () => {
    if (state.stream !== stream) return;
    stream.screenshot = true;
    renderBrowserControls();
    clearTimeout(stream.timer);
    stream.timer = setTimeout(showFailure, 12000);
    image.onerror = showFailure;
    image.src = API + spacePath + "/screenshot?" + params + "&t=" + Date.now();
  };
  const showFailure = () => {
    if (state.stream !== stream) return;
    clearTimeout(stream.timer);
    stream.ready = false;
    stream.failed = true;
    stream.screenshot = false;
    image.hidden = true;
    $("#stage-empty").hidden = false;
    renderBrowserControls();
  };
  image.onload = showFrame;
  image.onerror = takeScreenshot;
  image.src = API + spacePath + "/stream?" + params + "&t=" + Date.now();
  stream.timer = setTimeout(takeScreenshot, 12000);
}

async function changeTab(action, pageId = activeTab()?.id, url) {
  if (!browserReady()) return;
  sessionRevision++;
  tabPending = true;
  renderBrowserControls();
  notice(detailError);
  try {
    const result = await api(spacePath + "/tabs", "POST", {
      session_id: state.session.session_id, action,
      ...(pageId && !["new", "channels"].includes(action) ? { page_id: pageId } : {}), ...(url ? { url } : {}),
    });
    delete address.dataset.dirty;
    if (result?.session_id) setSession(result);
  } catch (error) { notice(detailError, error.message); }
  finally {
    tabPending = false;
    renderBrowserControls();
    await readSession();
  }
}

let inputQueue = Promise.resolve();
let pendingWheel = null;
function sendInput(payload) {
  if (!inputReady()) return;
  const target = targetIds();
  const revision = sessionRevision;
  if (payload.type === "scroll" && pendingWheel?.revision === revision && sameTarget(pendingWheel.target, target)) {
    const last = pendingWheel.payload;
    if (Math.hypot(last.x - payload.x, last.y - payload.y) <= 12
        && last.delta * payload.delta >= 0 && last.deltaX * payload.deltaX >= 0
        && Math.abs(last.delta + payload.delta) <= 1200 && Math.abs(last.deltaX + payload.deltaX) <= 1200) {
      last.delta += payload.delta;
      last.deltaX += payload.deltaX;
      return;
    }
  }
  const queued = { payload, target, revision };
  pendingWheel = payload.type === "scroll" ? queued : null;
  inputQueue = inputQueue.then(async () => {
    if (pendingWheel === queued) pendingWheel = null;
    if (!inputReady() || revision !== sessionRevision || !sameTarget(target, targetIds())) return;
    try { await api(spacePath + "/input", "POST", { ...target, ...payload }); }
    catch (error) {
      if (revision !== sessionRevision) return;
      notice(detailError, error.message);
      await readSession();
      await refreshHistory();
    }
  });
}

function framePoint(event) {
  const rect = image.getBoundingClientRect();
  const nativeWidth = image.naturalWidth;
  const nativeHeight = image.naturalHeight;
  const fit = Math.min(rect.width / nativeWidth, rect.height / nativeHeight);
  if (!fit || !Number.isFinite(fit)) return null;
  const width = nativeWidth * fit;
  const height = nativeHeight * fit;
  const x = (event.clientX - rect.left - (rect.width - width) / 2) / width;
  const y = (event.clientY - rect.top - (rect.height - height) / 2) / height;
  if (x < 0 || x >= 1 || y < 0 || y >= 1) return null;
  return [Math.floor(x * (state.space?.viewport?.width || nativeWidth)), Math.floor(y * (state.space?.viewport?.height || nativeHeight))];
}

function wireRemoteInput() {
  let gesture = null;
  image.addEventListener("pointerdown", (event) => {
    if (!inputReady() || !event.isPrimary) return;
    const start = framePoint(event);
    if (!start) return;
    event.preventDefault();
    image.setPointerCapture(event.pointerId);
    keyboard.focus({ preventScroll: true });
    gesture = { pointer: event.pointerId, button: event.button, target: targetIds(), revision: sessionRevision, points: [start] };
  });
  image.addEventListener("pointermove", (event) => {
    if (gesture?.pointer !== event.pointerId || gesture.points.length >= 199) return;
    const point = framePoint(event);
    const last = gesture.points.at(-1);
    if (point && Math.hypot(point[0] - last[0], point[1] - last[1]) >= 5) gesture.points.push(point);
  });
  image.addEventListener("pointercancel", () => { gesture = null; });
  image.addEventListener("pointerup", (event) => {
    const drag = gesture;
    gesture = null;
    if (drag?.pointer !== event.pointerId || drag.revision !== sessionRevision || !sameTarget(drag.target, targetIds())) return;
    const point = framePoint(event);
    if (drag.points.length > 1 && drag.button === 0) sendInput({ type: "drag", points: point ? [...drag.points, point] : drag.points });
    else if (point) sendInput({ type: "click", x: point[0], y: point[1], button: ["left", "middle", "right"][drag.button] || "left" });
  });
  image.addEventListener("contextmenu", (event) => { if (inputReady()) event.preventDefault(); });
  image.addEventListener("wheel", (event) => {
    if (!inputReady()) return;
    const point = framePoint(event);
    if (!point) return;
    event.preventDefault();
    const scale = [1, 16, image.clientHeight][event.deltaMode] || 1;
    const clamp = (value) => Math.max(-1200, Math.min(1200, value * scale));
    sendInput({ type: "scroll", x: point[0], y: point[1], deltaX: clamp(event.deltaX), delta: clamp(event.deltaY) });
  }, { passive: false });
  const remoteKeys = new Set(["Enter", "Backspace", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Delete", "Home", "End", "PageUp", "PageDown"]);
  let pointerFocused = false;
  image.addEventListener("pointerdown", () => { pointerFocused = document.activeElement === keyboard; });
  keyboard.addEventListener("blur", () => { pointerFocused = false; });
  keyboard.addEventListener("keydown", (event) => {
    if (!inputReady() || event.isComposing || event.keyCode === 229) return;
    if (event.key === "Tab" && pointerFocused && !(event.metaKey || event.ctrlKey || event.altKey)) {
      event.preventDefault();
      sendInput({ type: "key", key: event.shiftKey ? "Shift+Tab" : "Tab" });
      return;
    }
    if (event.key === "Escape" && pointerFocused) $("#send-tab").focus({ preventScroll: true });
    if (remoteKeys.has(event.key) && !(event.metaKey || event.ctrlKey || event.altKey)) {
      event.preventDefault();
      sendInput({ type: "key", key: event.key });
    } else if ((event.metaKey || event.ctrlKey) && ["a", "z"].includes(event.key.toLowerCase()) && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      sendInput({ type: "key", key: "ControlOrMeta+" + event.key.toUpperCase() });
    }
  });
  const forwardText = (text) => {
    const characters = Array.from(text);
    for (let index = 0; index < characters.length; index += 1000) {
      sendInput({ type: "text", text: characters.slice(index, index + 1000).join("") });
    }
  };
  const sendText = () => {
    const text = keyboard.value;
    keyboard.value = "";
    forwardText(text);
  };
  keyboard.addEventListener("paste", (event) => {
    if (!inputReady() || !event.clipboardData) return;
    event.preventDefault();
    forwardText(event.clipboardData.getData("text/plain"));
  });
  keyboard.addEventListener("input", (event) => { if (!event.isComposing) sendText(); });
  keyboard.addEventListener("compositionend", () => queueMicrotask(sendText));
}

const fieldNames = {
  feed: "信息流", maxDurationSeconds: "执行上限（秒）", maxVideos: "最多浏览视频", maxItems: "最多浏览内容", maxLikes: "最多点赞",
  watchDurationSeconds: "视频停留时间", dwellDurationSeconds: "内容停留时间", min: "最短（秒）", max: "最长（秒）",
  targetRules: "目标内容规则", excludedKeywords: "排除关键词", name: "规则名称", matchMode: "匹配方式", keywords: "关键词",
  hashtags: "话题标签", authorHandles: "作者用户名", authorDisplayNames: "作者显示名", publisherNames: "发布者",
  targetLikeProbabilityPercent: "目标内容点赞概率（%）", nonTargetLikeProbabilityPercent: "其他内容点赞概率（%）",
  transitionTimeoutSeconds: "内容加载超时（秒）", maxConsecutiveLoadFailures: "连续失败上限", likeContentTypes: "点赞内容类型",
};
const fieldGroups = ["运行范围", "内容筛选", "高级设置"];
const filterFields = new Set(["targetRules", "excludedKeywords", "targetLikeProbabilityPercent", "nonTargetLikeProbabilityPercent", "likeContentTypes"]);
const advancedFields = new Set(["transitionTimeoutSeconds", "maxConsecutiveLoadFailures"]);
const fieldGroup = (key) => advancedFields.has(key) ? 2 : filterFields.has(key) ? 1 : 0;
const fieldLabel = (key, schema) => schema.title || fieldNames[key] || key;
const enumNames = { any: "任一条件", all: "全部条件", "for-you": "For You", following: "Following", reel: "Reels", video: "视频", photo: "图片", text: "文字", link: "链接" };

function fieldset(label) {
  const node = document.createElement("fieldset");
  node.className = "schema-object";
  const legend = document.createElement("legend");
  legend.textContent = label;
  node.append(legend);
  return node;
}

function schemaField(key, schema, current, required = false) {
  const value = current ?? schema.default;
  const title = fieldLabel(key, schema);
  if (schema.type === "object") {
    const node = fieldset(title);
    const fields = Object.entries(schema.properties).map(([key, property]) => [key, schemaField(key, property, value?.[key], schema.required?.includes(key))]);
    node.append(...fields.map(([, field]) => field.node));
    return { node, read: () => Object.fromEntries(fields.map(([key, field]) => [key, field.read()]).filter(([, value]) => value !== undefined)) };
  }
  if (schema.type === "array" && schema.items.type === "object") {
    const node = fieldset(title);
    const rows = document.createElement("div");
    const fields = [];
    const add = button("＋ 添加规则", () => addRule({}, true));
    const sync = () => { add.disabled = fields.length >= (schema.maxItems ?? Infinity); };
    function addRule(rule, focus) {
      const field = schemaField("rule", { ...schema.items, title: "匹配规则" }, rule);
      const remove = button("移除规则", () => {
        const index = fields.indexOf(field);
        fields.splice(index, 1);
        field.node.remove();
        sync();
        (fields[index]?.node.querySelector("input") || add).focus();
      });
      field.node.append(remove);
      rows.append(field.node);
      fields.push(field);
      sync();
      if (focus) $("input", field.node)?.focus();
    }
    for (const rule of value || []) addRule(rule, false);
    node.append(rows, add);
    return { node, read: () => fields.map((field) => field.read()) };
  }
  if (schema.type === "array" && schema.items.enum) {
    const node = fieldset(title);
    const choices = schema.items.enum.map((item) => {
      const label = document.createElement("label");
      label.className = "field check-field";
      const control = document.createElement("input");
      control.type = "checkbox";
      control.checked = (value || []).includes(item);
      label.append(control, enumNames[item] || item);
      node.append(label);
      return [item, control];
    });
    return { node, read: () => choices.filter(([, control]) => control.checked).map(([item]) => item) };
  }
  const node = document.createElement("label");
  node.className = "field";
  node.append(title);
  let control;
  let read;
  if (schema.type === "array") {
    control = document.createElement("textarea");
    control.rows = 2;
    control.placeholder = "每行一项";
    control.value = (value || []).join("\n");
    const entries = () => control.value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
    control.addEventListener("input", () => {
      const items = entries();
      const maxItems = schema.maxItems ?? Infinity;
      const maxLength = schema.items.maxLength ?? Infinity;
      control.setCustomValidity(items.length > maxItems ? "最多 " + maxItems + " 项。" : items.some((item) => item.length > maxLength) ? "每项最多 " + maxLength + " 个字符。" : "");
    });
    read = entries;
  } else if (schema.enum) {
    control = document.createElement("select");
    options(control, schema.enum.map((item) => [item, enumNames[item] || item]), value);
    read = () => schema.enum[control.selectedIndex];
  } else {
    control = document.createElement("input");
    const numeric = ["integer", "number"].includes(schema.type);
    control.type = numeric ? "number" : schema.type === "boolean" ? "checkbox" : "text";
    if (numeric) {
      control.step = schema.type === "integer" ? "1" : "any";
      if (schema.minimum != null) control.min = schema.minimum;
      if (schema.maximum != null) control.max = schema.maximum;
    } else if (schema.type === "boolean") {
      node.classList.add("check-field");
      control.checked = Boolean(value);
    } else {
      if (schema.minLength != null) control.minLength = schema.minLength;
      if (schema.maxLength != null) control.maxLength = schema.maxLength;
    }
    control.value = value ?? "";
    if (required && schema.type === "string") {
      control.addEventListener("input", () => control.setCustomValidity(control.value.trim() ? "" : "请输入" + title + "。"));
    }
    read = () => schema.type === "boolean" ? control.checked : control.value === "" ? undefined : numeric ? control.valueAsNumber : control.value.trim();
  }
  control.required = required;
  node.append(control);
  if (schema.description) {
    const hint = document.createElement("small");
    hint.textContent = schema.description;
    node.append(hint);
  }
  return { node, read };
}

function scriptFields(host, script, params = {}) {
  host.replaceChildren();
  const schema = script?.input_schema || script?.inputSchema;
  const groups = fieldGroups.map((label, index) => {
    const node = document.createElement("details");
    node.className = "schema-group";
    node.open = index === 0 || Object.keys(params).some((key) => fieldGroup(key) === index);
    const title = document.createElement("summary");
    title.textContent = label;
    node.append(title);
    return node;
  });
  const fields = Object.entries(schema?.properties || {}).map(([key, prop]) => {
    const field = schemaField(key, prop, params[key] ?? script.defaults?.[key], schema.required?.includes(key));
    groups[fieldGroup(key)].append(field.node);
    return [key, field];
  });
  host.append(...groups.filter((group) => group.children.length > 1));
  return () => Object.fromEntries(fields.map(([key, field]) => [key, field.read()]).filter(([, value]) => value !== undefined));
}

const compatibleScripts = () => state.scripts.filter((script) => !state.space || script.platform === state.space.platform);
const scriptFor = (id) => state.scripts.find((script) => script.script_id === id);
const scriptName = (id) => scriptFor(id)?.name || id || "脚本";
const activeExecution = (row) => ["queued", "running"].includes(row?.status);
const executionPath = (id) => rpaPath + "/executions/" + encodeURIComponent(id);
const schedulesPath = rpaPath + "/schedules";
let runParams;
let scheduleParams;

function renderRunScript() {
  const script = scriptFor($("#run-script").value);
  $("#script-description").textContent = script ? (script.description || "") + (script.runnable === false ? "（当前部署未启用）" : "") : "";
  runParams = scriptFields($("#run-fields"), script);
  $("#run-now").disabled = !script || script.runnable === false;
}

async function loadScripts() {
  const host = $("#scripts-state");
  const control = $("#run-script");
  try {
    const { scripts } = await api("/rpa/scripts");
    state.scripts = scripts;
    const available = compatibleScripts();
    const selection = available.find((script) => script.script_id === initialMode?.script) || available[0];
    options(control, available.map((script) => [script.script_id, script.name]), selection?.script_id);
    $("#run-form").hidden = !selection;
    $("#add-schedule").disabled = !available.some((script) => script.runnable !== false);
    host.textContent = "脚本使用当前工作区的浏览器。请先在平台完成登录。";
    if (!selection) host.textContent = "当前没有可用的脚本。";
    renderRunScript();
  } catch {
    host.replaceChildren("无法读取脚本目录。", button("重试", loadScripts));
  }
}

async function runScript(event) {
  event.preventDefault();
  await withButton(event.submitter, detailError, async () => {
    const result = await api(rpaPath + "/executions", "POST", { scriptKey: $("#run-script").value, input: runParams() });
    busyRequest++;
    state.busyExecution = result?.execution_id || true;
    renderBrowserControls();
    state.history.page = 1;
    $("#history-filter").value = "";
    await showPane("records", true);
  });
}

let historyRequest = 0;
let busyRequest = 0;
let executionDialogId = null;

async function refreshHistory() {
  const request = ++busyRequest;
  try {
    const { items } = await api(rpaPath + "/executions?page=1&pageSize=20");
    if (request !== busyRequest) return;
    state.busyExecution = items.find(activeExecution)?.id || null;
    renderBrowserControls();
  } catch {}
}

async function loadHistory() {
  const request = ++historyRequest;
  const { page } = state.history;
  const status = $("#history-filter").value;
  const params = new URLSearchParams({ page, pageSize: 20 });
  if (status) params.set("status", status);
  const busy = page === 1 && !status ? ++busyRequest : null;
  const host = $("#records");
  try {
    const { items, total } = await api(rpaPath + "/executions?" + params);
    if (request !== historyRequest) return;
    state.history = { page, items, total };
    if (busy === busyRequest) {
      state.busyExecution = items.find(activeExecution)?.id || null;
      renderBrowserControls();
    }
    renderHistory();
  } catch (error) {
    if (request !== historyRequest) return;
    delete host.dataset.signature;
    host.replaceChildren("无法读取执行记录。" + error.message, button("重试", loadHistory));
  }
}

function renderHistory() {
  const { items, page, total } = state.history;
  const status = $("#history-filter").value;
  const visible = items.filter((row) => !status || row.status === status);
  const host = $("#records");
  const signature = JSON.stringify([status, page, visible, visible.map((row) => scriptName(row.script_id))]);
  if (host.dataset.signature !== signature) {
    host.dataset.signature = signature;
    const focusKey = document.activeElement?.dataset.execution;
    host.replaceChildren(...visible.map((row) => {
      const card = document.createElement("article");
      card.className = "record";
      card.innerHTML = '<div class="record-top"><strong>' + escapeHtml(scriptName(row.script_id)) + '</strong>' + pill(row.status) + '</div><p class="muted">' + escapeHtml([row.trigger === "schedule" ? "排程" : "手动", dateLabel(row.started_at || row.scheduled_at || row.created_at)].join(" · ")) + '</p>';
      const open = button("查看详情", () => showExecution(row.id));
      open.dataset.execution = row.id;
      card.append(open);
      return card;
    }));
    if (!visible.length) host.textContent = status ? "没有符合该状态的记录。" : "还没有执行记录。";
    if (focusKey) $$('[data-execution]', host).find((control) => control.dataset.execution === focusKey)?.focus({ preventScroll: true });
  }
  $("#history-pages").hidden = total <= 20 && page === 1;
  $("#history-page").textContent = "第 " + page + " 页";
  $("#previous-page").disabled = page <= 1;
  $("#next-page").disabled = page * 20 >= total;
}

async function showExecution(id) {
  const dialog = $("#execution-dialog");
  const host = $("#execution-detail");
  executionDialogId = id;
  if (!dialog.open) dialog.showModal();
  host.textContent = "正在读取执行详情…";
  try {
    const row = await api(executionPath(id));
    if (!dialog.open || id !== executionDialogId) return;
    const data = [
      ["脚本", scriptName(row.script_id)], ["状态", statusText[row.status] || row.status], ["触发方式", row.trigger === "schedule" ? "排程" : "手动"],
      ["执行 ID", row.id ?? id], ["开始时间", dateLabel(row.started_at)], ["完成时间", dateLabel(row.finished_at)],
      ["浏览数量", row.items_done], ["点赞数量", row.likes_done], ["错误", row.error],
    ];
    host.innerHTML = '<dl class="execution-summary">' + data.filter(([, value]) => value !== undefined && value !== "").map(([label, value]) => "<dt>" + label + "</dt><dd>" + escapeHtml(value) + "</dd>").join("") + '</dl>';
    for (const [label, value] of [["运行参数", row.params ?? row.input], ["结果", row.result]]) {
      if (value == null) continue;
      const heading = document.createElement("h3");
      heading.textContent = label;
      const json = document.createElement("pre");
      json.textContent = JSON.stringify(value, null, 2);
      host.append(heading, json);
    }
    if (activeExecution(row)) {
      const stopError = document.createElement("p");
      stopError.className = "form-error";
      stopError.hidden = true;
      stopError.setAttribute("role", "alert");
      const stop = button("停止执行", (control) => withButton(control, stopError, async () => {
        await api(executionPath(id) + "/stop", "POST");
        await Promise.all([showExecution(id), refreshPanelStatus()]);
      }), "danger-button");
      host.append(stop, stopError);
    }
  } catch (error) {
    if (dialog.open && id === executionDialogId) host.replaceChildren("无法读取执行详情。" + error.message, button("重试", () => showExecution(id)));
  }
}

function localDateTime(value) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.valueOf())) return "";
  return new Date(date.valueOf() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function updateScheduleKind() {
  const isCron = scheduleForm.elements.kind.value === "cron";
  $("#schedule-once").hidden = isCron;
  $("#schedule-cron").hidden = !isCron;
  scheduleForm.elements.at.required = !isCron;
  scheduleForm.elements.cron.required = scheduleForm.elements.timezone.required = isCron;
}

function openSchedule(row = null) {
  state.schedule = row;
  scheduleForm.reset();
  const fields = scheduleForm.elements;
  const scripts = compatibleScripts().filter((script) => script.runnable !== false || script.script_id === row?.script_id);
  fields.name.value = row ? row.name || scriptName(row.script_id) : "";
  const choices = scripts.map((script) => [script.script_id, script.name]);
  if (row && !scriptFor(row.script_id)) choices.push([row.script_id, row.script_id]);
  options(fields.script_id, choices, row?.script_id || $("#run-script").value);
  if (!fields.script_id.value && choices.length) fields.script_id.selectedIndex = 0;
  fields.kind.value = row?.kind || "one_time";
  fields.at.value = localDateTime(row?.at);
  fields.cron.value = row?.cron || "";
  fields.timezone.value = row?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  $("#schedule-title").textContent = row ? "编辑排程" : "新建排程";
  updateScheduleKind();
  updateScheduleScript();
  notice($(".form-error", scheduleForm));
  $("#schedule-dialog").showModal();
}

function updateScheduleScript() {
  const id = scheduleForm.elements.script_id.value;
  const row = state.schedule;
  const params = row?.script_id === id ? row.params || {} : {};
  const script = scriptFor(id);
  const properties = (script?.input_schema || script?.inputSchema)?.properties || {};
  const legacyParams = Object.fromEntries(Object.entries(params).filter(([key]) => !Object.hasOwn(properties, key)));
  const read = scriptFields($("#schedule-fields"), script, params);
  scheduleParams = () => ({ ...legacyParams, ...read() });
}

async function saveSchedule(event) {
  event.preventDefault();
  const row = state.schedule;
  const fields = scheduleForm.elements;
  const kind = fields.kind.value;
  await withButton(event.submitter, $(".form-error", scheduleForm), async () => {
    const cron = fields.cron.value.trim();
    const timezone = fields.timezone.value.trim();
    if (kind === "cron") {
      if (!cron || !timezone) throw new Error("请输入 Cron 表达式和 IANA 时区。");
      try { new Intl.DateTimeFormat(undefined, { timeZone: timezone }); }
      catch { throw new Error("请输入有效的 IANA 时区，例如 Asia/Shanghai。"); }
    }
    const at = kind === "one_time" ? new Date(fields.at.value) : null;
    const original = row?.kind === kind && localDateTime(row.at) === fields.at.value ? row.at : null;
    if (kind === "one_time" && !original && !(at?.valueOf() > Date.now())) throw new Error("请选择未来的运行时间。");
    await api(schedulesPath + (row ? "/" + encodeURIComponent(row.id) : ""), row ? "PUT" : "POST", {
      name: fields.name.value.trim(), script_id: fields.script_id.value, params: scheduleParams(), kind,
      at: at ? original || at.toISOString() : "", cron: kind === "cron" ? cron : "", timezone: kind === "cron" ? timezone : "UTC",
    });
    $("#schedule-dialog").close();
    await loadSchedules();
  });
}

async function loadSchedules() {
  const host = $("#schedules");
  try {
    const { schedules } = await api(schedulesPath);
    host.replaceChildren(...schedules.map((row) => {
      const path = schedulesPath + "/" + encodeURIComponent(row.id);
      const card = document.createElement("article");
      const completed = row.status === "completed" || (row.kind === "one_time" && !row.enabled && !row.next_run_at && new Date(row.at) <= new Date());
      card.className = "record";
      const timing = row.kind === "cron" ? row.cron + " · " + (row.timezone || "UTC") : "一次性 · " + dateLabel(row.at);
      const summary = row.name ? scriptName(row.script_id) + " · " + timing : timing;
      card.innerHTML = '<div class="record-top"><strong>' + escapeHtml(row.name || scriptName(row.script_id)) + '</strong>' + pill(completed ? "completed" : row.enabled ? "enabled" : "paused") + '</div><p class="muted">' + escapeHtml(summary) + '</p><p class="muted">下次运行：' + escapeHtml(dateLabel(row.next_run_at)) + '</p>';
      const actions = document.createElement("div");
      actions.className = "actions";
      const mutate = (label, action) => button(label, (control) => withButton(control, detailError, async () => {
        await api(path + "/" + action, "POST");
        if (action === "run") {
          state.history.page = 1;
          $("#history-filter").value = "";
          await showPane("records", true);
        } else await loadSchedules();
      }));
      actions.append(button("编辑", () => openSchedule(row)));
      if (!completed) actions.append(mutate(row.enabled ? "暂停" : "恢复", row.enabled ? "pause" : "resume"));
      actions.append(mutate("立即运行", "run"), button("删除", () => confirmAction("删除排程", "删除后，此排程将停止后续触发。", async () => {
        await api(path, "DELETE");
        await loadSchedules();
      })));
      card.append(actions);
      return card;
    }));
    if (!schedules.length) host.textContent = "还没有排程。";
  } catch (error) {
    host.replaceChildren("无法读取排程。" + error.message, button("重试", loadSchedules));
  }
}

async function showPane(pane, focus = false) {
  state.pane = pane;
  for (const tab of $$(".panel-tabs [role=tab]")) {
    const selected = tab.dataset.tab === pane;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !selected;
    if (selected && focus) tab.focus();
  }
  if (pane === "records") await loadHistory();
  if (pane === "schedules") await loadSchedules();
}

function refreshPanelStatus() {
  if (state.pane !== "records") return refreshHistory();
  if (state.history.page === 1 && !$("#history-filter").value) return loadHistory();
  return Promise.all([loadHistory(), refreshHistory()]);
}

function displayDetail() {
  $("#detail").hidden = false;
  setCloudLink($("#back-to-list"), overviewHref(Boolean(initialMode)));
  $("#open-channels").onclick = () => changeTab("channels");
  $("#open-settings").onclick = () => { if (editable(state.space)) openWorkspace(state.space); };
  $("#lifecycle").onclick = changeLifecycle;
  $("#new-tab").onclick = () => changeTab("new");
  $("#page-back").onclick = () => changeTab("back");
  $("#page-reload").onclick = () => changeTab("reload");
  $("#send-tab").onclick = () => {
    keyboard.focus({ preventScroll: true });
    sendInput({ type: "key", key: "Tab" });
  };
  $("#reconnect").onclick = () => { startStream(); renderBrowserControls(); };
  address.addEventListener("input", () => { address.dataset.dirty = "1"; });
  address.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      delete address.dataset.dirty;
      renderBrowserControls();
    }
  });
  $("#address-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const url = address.value.trim();
    if (url) changeTab("navigate", activeTab()?.id, url);
  });
  wireRemoteInput();
  $("#run-script").onchange = renderRunScript;
  $("#run-form").addEventListener("submit", runScript);
  $("#refresh-history").onclick = loadHistory;
  $("#history-filter").onchange = () => { state.history.page = 1; loadHistory(); };
  $("#previous-page").onclick = () => { state.history.page--; loadHistory(); };
  $("#next-page").onclick = () => { state.history.page++; loadHistory(); };
  $("#add-schedule").onclick = () => openSchedule();
  $("#refresh-schedules").onclick = loadSchedules;
  scheduleForm.elements.kind.onchange = updateScheduleKind;
  scheduleForm.elements.script_id.onchange = updateScheduleScript;
  scheduleForm.addEventListener("submit", saveSchedule);
  for (const tab of $$(".panel-tabs [role=tab]")) tab.onclick = () => showPane(tab.dataset.tab);
  $(".panel-tabs").addEventListener("keydown", (event) => {
    const tabs = $$("[role=tab]", event.currentTarget);
    const index = tabs.indexOf(event.target);
    const destination = { Home: 0, End: tabs.length - 1, ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length }[event.key];
    if (destination == null || index < 0) return;
    event.preventDefault();
    showPane(tabs[destination].dataset.tab, true);
  });
  refreshDetail();
  refreshHistory();
  setInterval(() => {
    if (!document.hidden) {
      refreshDetail();
      if (state.session || state.busyExecution || state.pane === "records") refreshPanelStatus();
    }
  }, 2500);
  setInterval(updateCountdown, 1000);
  window.addEventListener("pagehide", clearStream);
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) { refreshDetail(); startStream(); }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearStream();
    else refreshDetail().then(() => { if (!state.stream) startStream(); });
  });
}

for (const control of $$("[data-dismiss]")) control.onclick = () => control.closest("dialog").close();
$(".cloud-header").hidden = embedded;
setCloudLink($("#cloud-home"), overviewHref());
$("#new-workspace").onclick = () => openWorkspace();
$("#proxy-list").onclick = showProxies;
$("#mode-create").onclick = () => { $("#mode-dialog").close(); openWorkspace(null, state.mode); };
for (const radio of $$('input[name="proxy_type"]', workspaceForm)) radio.onchange = updateProxyFields;
$("#refresh-system-proxies").onclick = updateProxyFields;
$("#test-system-proxy").onclick = testSelectedProxy;
workspaceForm.elements.proxy_source.onchange = () => {
  state.workspaceDialog.selectedProxyId = "";
  renderProxyNodes();
};
workspaceForm.elements.proxy_id.onchange = () => {
  state.workspaceDialog.selectedProxyId = workspaceForm.elements.proxy_id.value;
  renderProxySummary();
};
function updateDurationPresets() {
  for (const preset of $$("[data-minutes]", workspaceForm)) {
    preset.setAttribute("aria-pressed", String(preset.dataset.minutes === workspaceForm.elements.timeout_minutes.value));
  }
}
workspaceForm.elements.timeout_minutes.oninput = updateDurationPresets;
for (const preset of $$("[data-minutes]", workspaceForm)) {
  preset.onclick = () => {
    workspaceForm.elements.timeout_minutes.value = preset.dataset.minutes;
    updateDurationPresets();
  };
}
$("#workspace-dialog").addEventListener("close", () => {
  workspaceForm.elements.password.value = "";
  workspaceForm.elements.relay_password.value = "";
});
for (const form of [$("#run-form"), scheduleForm]) {
  form.addEventListener("invalid", (event) => {
    let details = event.target.closest("details");
    while (details) {
      details.open = true;
      details = details.parentElement.closest("details");
    }
  }, true);
}
if (spacePath) displayDetail();
else displayOverview();
