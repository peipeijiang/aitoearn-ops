import { wireCloudBatch } from "./cloud-batch.js?v=20261211-tabs";
window.__cloudBuild = "20261211-tabs";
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
  browserSearch: "",
  stats: { window: "7d", platform: "", search: "", payload: null, error: "" },
};
const workspaceForm = $("#workspace-form");
const scheduleForm = $("#schedule-form");
const address = $("#address-form").elements.address;
const image = $("#stage-shot");
const keyboard = $("#remote-keyboard");

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

const API_ROOT = API.replace(/cloud-spaces\/?$/, "");

async function rootApi(path = "", method = "GET", body) {
  const response = await fetch(API_ROOT + path, {
    method, credentials: "same-origin", cache: "no-store",
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw new Error(payload?.detail ? String(payload.detail) : response.status + " " + response.statusText);
  return payload;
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
    const error = new Error(known[response.status] || message || "请求失败（HTTP " + response.status + "）");
    error.status = response.status;
    throw error;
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

function shortId(id) {
  const text = String(id || "");
  return text.length > 14 ? text.slice(0, 7) + "…" + text.slice(-4) : text;
}

function exitLabel(value) {
  const text = String(value || "").trim().replace(/^[a-z][a-z0-9+.-]*:\/\//i, "").replace(/^[^/@\s]+@/, "");
  const parts = text.split(":");
  return parts.length > 2 ? parts.slice(0, 2).join(":") : text;
}

function countryOf(net, key) {
  const name = String(net?.[key + "_name"] || "").trim();
  if (name) return name;
  return String(net?.[key] || "").trim().toUpperCase();
}

function withCountry(text, country) {
  return country ? country + " · " + text : text;
}

function configuredEndpoints(space) {
  const net = space.network || {};
  const exitTitle = { external: "外部代理", system: "系统代理", direct: "未配置出口代理" }[net.exit_kind];
  const describe = (name, server, hasAuth) => [
    name, safeAddress(server), typeof hasAuth === "boolean" ? (hasAuth ? "已配置认证" : "未配置认证") : "",
  ].filter(Boolean).join(" · ");
  return {
    exitKind: net.exit_kind,
    exitTitle,
    exit: net.exit_server
      ? describe(net.exit_label === net.exit ? "" : net.exit_label, net.exit_server, net.exit_has_auth)
      : net.exit_label || "出口配置未知",
    relay: net.relay_server ? describe(net.relay, net.relay_server, net.relay_has_auth) : net.relay || "中转配置未知",
  };
}

function configuredNetwork(space) {
  const { exitTitle, exit, relay } = configuredEndpoints(space);
  return [
    ["配置出口", exitTitle && exitTitle !== exit ? exitTitle + " · " + exit : exit],
    ["配置中转", relay],
    ...(space.pin?.relay?.name ? [["历史绑定来源", space.pin.relay.name]] : []),
    ["上次实测出口", space.network?.measured_egress?.ip || "待核验"],
  ];
}

function safeAddress(value) {
  if (!value) return "";
  try {
    const url = new URL(value.includes("://") ? value : "http://" + value);
    // URL.port drops the default port for HTTP/HTTPS.
    const port = value.match(/:(\d+)\/?$/)?.[1];
    return port ? url.protocol + "//" + url.hostname + ":" + port : "";
  } catch { return ""; }
}

function networkChips(space) {
  return configuredNetwork(space).map(([label, value], index) =>
    '<span class="net-chip' + (index === 0 ? " exit" : "") + '">' + escapeHtml(label)
      + ' <b>' + escapeHtml(value) + '</b></span>').join("");
}

const lifecycleAction = (space) => ({ running: "stop", stopped: "start", failed: "start" })[space?.status];
const editable = (space) => ["stopped", "failed"].includes(space?.status);
const canOpenSettings = (space) => editable(space) || ["starting", "running"].includes(space?.status);

function runtimeView(space, now = Date.now()) {
  if (!space) return { label: "" };
  if (space.status === "starting") return { label: "启动中 · 计划 " + minutes(space) };
  if (space.status !== "running") return { label: minutes(space) + " · 卷保留" };
  const expiry = Date.parse(space.expires_at);
  if (!Number.isFinite(expiry)) return { label: "剩余时间待同步" };
  const seconds = Math.ceil((expiry - now) / 1000);
  if (seconds <= 0) return { label: "剩余时间待同步", expired: true };
  return { label: "剩余 " + String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0") };
}

function loginChip(space) {
  const login = space?.login;
  const state = login?.state || "unknown";
  if (state === "logged_in") {
    const expires = login.expires_at ? "，会话有效期至 " + dateLabel(login.expires_at) : "";
    return '<span class="login-chip on" title="' + escapeHtml("已读取到有效登录会话" + expires) + '">已登录</span>';
  }
  if (state === "logged_out") {
    return '<span class="login-chip off" title="' + escapeHtml("工作区里没有有效的登录会话，请打开工作区登录") + '">未登录</span>';
  }
  return '<span class="login-chip" title="' + escapeHtml("这个工作区还没打开过浏览器，无法判断登录状态") + '">未检测</span>';
}

function statFor(space) {
  const handle = String(space.account_handle || space.handle || "").trim().replace(/^@+/, "");
  const rows = Array.isArray(state.stats.payload?.rows) ? state.stats.payload.rows : [];
  if (!handle) return null;
  return rows.find((row) => String(row.account_handle || "").replace(/^@+/, "") === handle) || null;
}

function sparkBars(stat) {
  const daily = Array.isArray(stat?.daily) ? stat.daily.slice(-7) : [];
  if (!daily.length) return '<div class="spark" aria-hidden="true">' + '<i style="height:2px"></i>'.repeat(7) + "</div>";
  const top = Math.max(1, ...daily.map((n) => Number(n) || 0));
  return '<div class="spark" aria-hidden="true">' + daily.map((n) => {
    const value = Number(n) || 0;
    const height = value ? Math.max(3, Math.round((value / top) * 20)) : 2;
    return '<i' + (value === top && value > 0 ? ' class="hot"' : "") + ' style="height:' + height + 'px"></i>';
  }).join("") + "</div>";
}

function statusPill(space) {
  const map = { starting: ["warn", "启动中"], stopping: ["warn", "停止中"], running: ["run", "运行中"], failed: ["bad", "启动失败"], stopped: ["", "已停止"] };
  const [tone, label] = map[space?.status] || ["warn", "待验证"];
  return '<span class="pill ' + tone + '"><i></i>' + escapeHtml(label) + "</span>";
}

function renderSpaceCard(space) {
  const card = document.createElement("article");
  card.className = "card";
  card.dataset.workspace = space.id;
  const handle = String(space.account_handle || space.handle || "").trim();
  const login = space.logged_in_at || space.last_login_at;
  const stat = statFor(space);
  const account = handle ? (handle.startsWith("@") ? handle : "@" + handle) : "未关联账号";
  const tags = [loginChip(space), '<span class="tag">' + escapeHtml(platformLabel(space.platform)) + "</span>"];
  if (stat) tags.push('<span class="tag">今日 ' + (Number(stat.today?.runs) || 0) + " 次 · "
    + escapeHtml(secondsLabel(stat.today?.seconds)) + "</span>");
  card.innerHTML = '<div class="card-head"><div><div class="name"></div><div class="id"></div></div>'
    + statusPill(space) + "</div>"
    + '<div class="account-cell"><div class="account' + (handle ? "" : " none") + '"></div>'
    + '<div class="tags">' + tags.join("") + "</div></div>"
    + '<div class="meta"><span>登录</span><span class="login-at"></span>'
    + '<span>容器</span><span class="mono container"></span></div>'
    + '<div class="net-chips">' + networkChips(space) + '</div>'
    + sparkBars(stat)
    + '<div class="card-foot"><span class="grow"></span><div class="actions"></div></div>';
  $(".name", card).textContent = space.name;
  $(".id", card).textContent = shortId(space.id);
  $(".account", card).textContent = account;
  $(".login-at", card).textContent = login ? dateLabel(login) : "—";
  const runtime = $(".container", card);
  runtime.dataset.runtime = space.id;
  runtime.textContent = runtimeView(space).label;
  const controls = $(".actions", card);
  const enter = document.createElement("a");
  setCloudLink(enter, spaceHref(space.id));
  enter.textContent = "打开工作区";
  enter.className = "btn primary card-cta";
  enter.dataset.focusKey = space.id + ":enter";
  const stage = document.createElement("a");
  setCloudLink(stage, spaceHref(space.id) + "#stage");
  stage.textContent = "画面";
  stage.className = "link card-link";
  stage.dataset.focusKey = space.id + ":stage";
  controls.append(enter, stage);
  const action = lifecycleAction(space);
  if (action) {
    const control = button(action === "start" ? "启动" : "停止", (control) => {
      if (action === "start") return openWorkspace(space, null, "start");
      return withButton(control, $("#app-error"), async () => {
        await api("/" + encodeURIComponent(space.id) + "/stop", "POST");
        await loadList();
      });
    }, "link");
    control.dataset.focusKey = space.id + ":lifecycle";
    controls.append(control);
  }
  if (canOpenSettings(space)) {
    const edit = button("设置", () => openWorkspace(space), "link");
    edit.dataset.focusKey = space.id + ":edit";
    controls.append(edit);
  }
  if (editable(space)) {
    const remove = button("删除", () => confirmAction("删除工作区", "删除「" + space.name + "」后，工作区及其保存的登录状态将无法从列表使用，关联排程会停止。", async () => {
      await api("/" + encodeURIComponent(space.id), "DELETE");
      await loadList();
    }), "link");
    remove.dataset.focusKey = space.id + ":delete";
    controls.append(remove);
  }
  return card;
}

function renderList() {
  const host = $("#space-list");
  const signature = JSON.stringify([state.spaces, state.browserSearch]);
  if (host.dataset.signature === signature) return;
  const focusKey = host.contains(document.activeElement) ? document.activeElement.dataset.focusKey : null;
  host.dataset.signature = signature;
  const count = $("#space-count");
  if (count) count.textContent = state.spaces.length + " 个工作区";
  if (!state.spaces.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.innerHTML = "<strong>还没有工作区</strong>创建后即可启动云浏览器。<br>";
    empty.append(button("创建工作区", () => openWorkspace(), "primary-button"));
    host.replaceChildren(empty);
    return;
  }
  host.replaceChildren();
  host.classList.add("grid");
  const grid = host;
  // Stable reading order: by platform, then name, so a new workspace never
  // jumps ahead of the ones an operator already recognises.
  const ordered = [...state.spaces].sort((a, b) =>
    String(a.platform).localeCompare(String(b.platform)) || String(a.name).localeCompare(String(b.name), "zh"));
  for (const space of filterWorkspaces(ordered, state.browserSearch)) grid.append(renderSpaceCard(space));
  if (!grid.children.length) grid.textContent = "没有匹配的工作区。";
  if (focusKey) $$('[data-focus-key]', host).find((el) => el.dataset.focusKey === focusKey)?.focus({ preventScroll: true });
}

let listLoading;
function loadList() {
  if (listLoading) return listLoading;
  listLoading = api().then(({ spaces }) => {
    state.spaces = spaces;
    renderList();
    $("#new-cloud-batch").disabled = !spaces.length;
    syncWorkspaceSettings(spaces.find((space) => space.id === state.workspaceDialog?.space?.id));
  }).catch((error) => {
    const host = $("#space-list");
    delete host.dataset.signature;
    const countNode = $("#space-count");
    if (countNode) countNode.textContent = "";
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "工作区列表加载失败。" + error.message;
    empty.append(document.createElement("br"), button("重试", () => loadList().catch(() => {}), "ghost-button"));
    host.replaceChildren(empty);
    throw error;
  }).finally(() => { listLoading = null; });
  return listLoading;
}

const statWindows = { today: "今日", "7d": "7 日", "30d": "30 日" };
let statsRequest = 0;

function secondsLabel(value) {
  const minutes = Math.round(Math.max(0, Number(value) || 0) / 60);
  if (minutes < 60) return minutes + "m";
  return Math.floor(minutes / 60) + "h " + String(minutes % 60).padStart(2, "0") + "m";
}

function timeLabel(value) {
  const date = value ? new Date(value) : null;
  if (!date || !Number.isFinite(date.valueOf())) return "—";
  const clock = date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  const today = new Date();
  return date.toDateString() === today.toDateString() ? clock
    : date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" }) + " " + clock;
}

function sparkline(daily) {
  const values = (Array.isArray(daily) ? daily : []).slice(-7).map((value) => Number(value) || 0);
  const max = Math.max(0, ...values);
  const bars = values.map((value) => {
    const height = max ? Math.round((value / max) * 20) : 0;
    return '<i class="' + (max && value === max ? "hot" : "") + '" style="height:' + height + 'px"></i>';
  }).join("");
  return '<span class="spark" role="img" aria-label="近 7 天次数：' + escapeHtml(values.join("、") || "0") + '">' + bars + "</span>";
}

function statTiles(payload) {
  const totals = payload?.totals;
  const rows = Array.isArray(payload?.rows) ? payload.rows : [];
  const todayAccounts = rows.filter((row) => (Number(row?.today?.runs) || 0) > 0).length;
  const todayRuns = rows.reduce((sum, row) => sum + (Number(row?.today?.runs) || 0), 0);
  const todaySeconds = rows.reduce((sum, row) => sum + (Number(row?.today?.seconds) || 0), 0);
  const weekSeconds = rows.reduce((sum, row) => sum + (Number(row?.window?.seconds) || 0), 0);
  const weekAccounts = new Set(rows.filter((row) => (Number(row?.window?.runs) || 0) > 0)
    .map((row) => String(row.account_handle || row.name || ""))).size;
  const specs = payload ? [
    ["今日养号", todayAccounts, "个号"],
    ["今日次数", todayRuns, "次"],
    ["今日时长", secondsLabel(todaySeconds), ""],
    ["7 日时长", secondsLabel(totals ? totals.seconds : weekSeconds), weekAccounts + " 个号"],
  ] : [["今日养号", "—", ""], ["今日次数", "—", ""], ["今日时长", "—", ""], ["7 日时长", "—", ""]];
  $("#stat-tiles").innerHTML = specs.map(([label, value, unit]) =>
    '<div class="tile"><div class="k">' + escapeHtml(label) + '</div><div class="v">' + escapeHtml(String(value))
    + (unit ? ' <small>' + escapeHtml(unit) + "</small>" : "") + "</div></div>").join("");
}

function exitText(row) {
  const label = String(row?.exit_label || "").trim();
  const exit = String(row?.exit || "").trim();
  const country = countryOf(row, "exit_country");
  const relay = String(row?.relay || "").trim();
  const relayMode = String(row?.relay_mode || "").trim();
  const head = exit && (exit.includes(".") || exit.includes("[")) ? withCountry(exitLabel(exit), country) : (label || "直连");
  const text = label && exit && head !== label ? label + " · " + head : head;
  const via = relay && (relayMode === "custom" || relayMode === "delegated") ? "经 " + relay : "";
  return via ? text + "（" + via + "）" : text;
}

function statsTable(rows) {
  const stats = state.stats;
  const showWindow = stats.window !== "today";
  const windowName = statWindows[stats.window] || stats.window;
  const head = ["账号", "平台", "出口", "今日次数", "今日时长",
    ...(showWindow ? [windowName + "次数", windowName + "时长"] : []), "最近一次", "近 7 天"];
  const header = '<div class="tr">' + head.map((label, index) =>
    "<span" + (index > 2 && index < head.length - 2 ? ' class="num"' : "") + ">" + escapeHtml(label) + "</span>").join("") + "</div>";
  const body = rows.map((row) => {
    const handle = String(row.account_handle || "").trim().replace(/^@+/, "");
    const name = String(row.name || "").trim();
    const account = handle ? "@" + handle : name || "—";
    const empty = !(Number(row.today?.runs) || 0) && !(Number(row.window?.runs) || 0);
    const cells = [
      "<span><b>" + escapeHtml(account) + "</b></span>",
      "<span>" + escapeHtml(platformLabel(row.platform)) + "</span>",
      '<span class="mono">' + escapeHtml(exitText(row) || "直连") + "</span>",
      '<span class="num">' + (Number(row.today?.runs) || 0) + "</span>",
      '<span class="num">' + escapeHtml(secondsLabel(row.today?.seconds)) + "</span>",
      ...(showWindow ? [
        '<span class="num">' + (Number(row.window?.runs) || 0) + "</span>",
        '<span class="num">' + escapeHtml(secondsLabel(row.window?.seconds)) + "</span>",
      ] : []),
      "<span>" + escapeHtml(row.last_run_at ? timeLabel(row.last_run_at) : "—") + "</span>",
      "<span>" + sparkline(row.daily) + "</span>",
    ];
    return '<div class="tr' + (empty ? " dim" : "") + '">' + cells.join("") + "</div>";
  }).join("");
  return header + body;
}

function renderStats() {
  const stats = state.stats;
  const payload = stats.payload;
  const needle = String(stats.search || "").toLowerCase();
  const rows = (Array.isArray(payload?.rows) ? payload.rows : []).filter((row) => !needle
    || String(row.account_handle || "").toLowerCase().includes(needle)
    || String(row.name || "").toLowerCase().includes(needle));
  statTiles(payload);
  const count = $("#stats-count");
  if (count) count.textContent = payload ? rows.length + " 行" : "";
  const updated = $("#stats-updated");
  if (updated) updated.textContent = payload?.generated_at ? "更新于 " + timeLabel(payload.generated_at) : "";
  const host = $("#stats-table");
  const note = $("#stats-note");
  if (stats.error) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "统计数据加载失败。" + stats.error;
    empty.append(document.createElement("br"), button("重试", () => loadStats(), "ghost-button"));
    host.replaceChildren(empty);
    notice(note);
    return;
  }
  if (!payload) {
    host.innerHTML = '<p class="empty">正在加载统计数据…</p>';
    notice(note);
    return;
  }
  host.innerHTML = rows.length ? statsTable(rows)
    : '<div class="empty"><strong>还没有养号数据</strong>窗口内没有已完成的养号运行。</div>';
  const abnormal = Number(payload?.totals?.abnormal) || 0;
  notice(note, abnormal > 0 ? "含 " + abnormal + " 条异常结束，时长未计入" : "");
  note.dataset.tone = abnormal > 0 ? "warn" : "";
}

async function loadStats() {
  const stats = state.stats;
  const request = ++statsRequest;
  stats.error = "";
  if (!stats.payload) renderStats();
  const params = new URLSearchParams({ window: stats.window });
  if (stats.platform) params.set("platform", stats.platform);
  try {
    const payload = await api("/stats?" + params.toString());
    if (request !== statsRequest) return;
    stats.payload = payload;
  } catch (error) {
    if (request !== statsRequest) return;
    stats.error = error.message;
  }
  if (request === statsRequest) renderStats();
}

function filterWorkspaces(spaces, search, status = "") {
  const query = search.trim().toLowerCase();
  return spaces.filter((space) => (!status || space.status === status)
    && [space.name, space.account_handle, space.handle].some((value) => String(value || "").toLowerCase().includes(query)));
}

function displayOverview() {
  $("#overview").hidden = false;
  const tabs = $$(".cloud-overview-tabs [role=tab]");
  function select(tab, focus = false) {
    for (const item of tabs) {
      item.setAttribute("aria-selected", String(item === tab));
      item.tabIndex = item === tab ? 0 : -1;
      document.getElementById(item.getAttribute("aria-controls")).hidden = item !== tab;
    }
    if (focus) tab.focus();
  }
  for (const tab of tabs) tab.onclick = () => select(tab);
  $(".cloud-overview-tabs").onkeydown = (event) => {
    const active = tabs.indexOf(event.target);
    if (active < 0) return;
    const next = { Home: 0, End: 1, ArrowLeft: 1 - active, ArrowRight: 1 - active }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    select(tabs[next], true);
  };
  if (query.get("view") === "automation") select(tabs[1]);
  const tools = $$("[data-cloud-view]");
  for (const control of tools) control.onclick = () => {
    $("#space-list").dataset.view = control.dataset.cloudView;
    for (const item of tools) item.setAttribute("aria-pressed", String(item === control));
  };
  $("#cloud-browser-search").oninput = (event) => {
    state.browserSearch = event.target.value;
    if (state.spaces) renderList();
  };
  wireCloudBatch({ spaces: () => state.spaces || [], filterWorkspaces, escapeHtml, statusText });
  const windows = $$("#overview [data-window]");
  for (const control of windows) {
    control.classList.toggle("on", control.dataset.window === state.stats.window);
    control.onclick = () => {
      if (control.dataset.window === state.stats.window) return;
      state.stats.window = control.dataset.window;
      state.stats.payload = null;
      loadStats();
    };
  }
  for (const chip of $$("#overview [data-platform]")) {
    chip.classList.toggle("on", (chip.dataset.platform || "") === state.stats.platform);
    chip.onclick = () => {
      if (chip.dataset.platform === state.stats.platform) return;
      state.stats.platform = chip.dataset.platform;
      state.stats.payload = null;
      loadStats();
    };
  }
  const search = $("#stats-search");
  if (search) {
    search.value = state.stats.search || "";
    search.oninput = () => {
      state.stats.search = search.value.trim();
      renderStats();
    };
  }
  loadStats();
  loadList().catch(() => {});
  setInterval(updateCountdown, 1000);
  setInterval(() => { if (!document.hidden) loadList().catch(() => {}); }, 10000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) loadList().catch(() => {});
  });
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
  test.textContent = pending ? "测速中…" : "测速";
  const result = selected && draft.testResults?.get(selected.id);
  const feedback = $("#workspace-proxy-test-result");
  feedback.dataset.failed = Boolean(result?.failed);
  notice(feedback, result?.message || "");
  const host = $("#system-proxy-summary");
  host.hidden = !selected;
  if (!selected) return;
  const latency = proxyLatency(selected);
  $("#system-proxy-chosen").textContent = selected.name + (latency.status ? " · " + latency.label : "");
  const pill = $("#system-proxy-latency");
  pill.textContent = latency.label;
  pill.dataset.status = latency.status;
  pill.hidden = !latency.status;
}

function renderProxyNodes(selectedId = "") {
  const fields = workspaceForm.elements;
  const draft = state.workspaceDialog;
  const nodes = (draft.proxies || []).filter((item) => proxySource(item) === fields.proxy_source.value);
  const rows = nodes.map((item) => {
    const { label, status } = proxyLatency(item);
    return [item.id, status ? item.name + " · " + label : item.name];
  });
  options(fields.proxy_id, [["", "请选择节点"], ...rows], selectedId);
  if (fields.proxy_id.selectedIndex < 0) fields.proxy_id.selectedIndex = 0;
  fields.proxy_id.disabled = !nodes.length;
  renderProxySummary();
}

function renderSubscriptionList(profiles = []) {
  const host = $("#subscription-list");
  const list = Array.isArray(profiles) ? profiles : (profiles?.items || []);
  const items = list.filter((profile) => profile && profile.id && profile.kind !== "batch");
  host.replaceChildren(...items.map((profile) => {
    const row = document.createElement("li");
    const name = document.createElement("span");
    name.className = "sub-name";
    name.textContent = profile.name || profile.id;
    const count = document.createElement("span");
    count.className = "sub-count";
    count.textContent = Number.isFinite(profile.node_count) ? profile.node_count + " 个节点" : "";
    const sync = document.createElement("button");
    sync.type = "button";
    sync.className = "quiet-button";
    sync.textContent = "同步";
    sync.onclick = () => refreshSubscription(profile.id, sync);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "quiet-button";
    remove.textContent = "删除";
    remove.onclick = () => deleteSubscription(profile.id, remove);
    row.append(name, count, sync, remove);
    return row;
  }));
}

async function reloadProxies() {
  const catalog = await api("/proxies");
  const draft = state.workspaceDialog;
  draft.proxies = catalog.proxies || [];
  renderSubscriptionList(catalog.profiles || []);
  return catalog;
}

async function refreshSubscription(profileId, button) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const result = await rootApi("/proxy-profiles/" + encodeURIComponent(profileId) + "/sync", "POST");
    renderSubscriptionList(result.profiles || result.items || []);
    await updateProxyFields();
  } catch (error) {
    notice($("#workspace-proxy-note"), error.message || "同步失败。");
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

async function deleteSubscription(profileId, button) {
  if (!window.confirm("删除这份订阅？使用它的工作区会失去这个出口。")) return;
  button.disabled = true;
  try {
    const result = await rootApi("/proxy-profiles/" + encodeURIComponent(profileId), "DELETE");
    renderSubscriptionList(result.profiles || result.items || []);
    await updateProxyFields();
  } catch (error) {
    notice($("#workspace-proxy-note"), error.message || "删除失败。");
  } finally {
    button.disabled = false;
  }
}

function sourceKind() {
  const active = $("#source-kind [aria-pressed=true]");
  return active?.dataset.kind === "yaml" ? "yaml" : "url";
}

async function saveSubscription() {
  const box = $("#subscription-form");
  const error = $("#subscription-error");
  const submit = $("#subscription-save");
  const kind = sourceKind();
  const name = box.querySelector('[name="sub_name"]').value.trim();
  const url = box.querySelector('[name="sub_url"]').value.trim();
  const yaml = box.querySelector('[name="sub_yaml"]').value.trim();
  notice(error);
  if (kind === "url" && !url) { notice(error, "请填写订阅链接。"); return; }
  if (kind === "yaml" && !yaml) { notice(error, "请粘贴 clash 配置。"); return; }
  submit.disabled = true;
  submit.textContent = "保存中…";
  try {
    const path = kind === "yaml" ? "/proxy-profiles/yaml" : "/proxy-profiles/subscription";
    const body = kind === "yaml" ? { name: name || "手动节点", yaml } : { name, url, route_mode: "all_proxy" };
    const result = await rootApi(path, "POST", body);
    renderSubscriptionList(result.profiles || result.items || []);
    box.querySelector('[name="sub_name"]').value = "";
    box.querySelector('[name="sub_url"]').value = "";
    box.querySelector('[name="sub_yaml"]').value = "";
    box.hidden = true;
    await updateProxyFields();
  } catch (failure) {
    notice(error, failure.message || (kind === "yaml" ? "YAML 解析失败，请检查格式。" : "订阅保存失败，请检查链接是否可访问。"));
  } finally {
    submit.disabled = false;
    submit.textContent = "保存来源";
  }
}

async function updateProxyFields() {
  const fields = workspaceForm.elements;
  const draft = state.workspaceDialog;
  const type = fields.proxy_type.value;
  $("#system-proxy-fields").hidden = type !== "proxy";
  $("#external-proxy-fields").hidden = type !== "external";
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
    renderSubscriptionList(catalog.profiles || []);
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
    notice(note, nodeId && !node ? "原代理节点已不可用。请选择其他节点或更换代理类型。"
      : !proxies.length ? "暂无可用节点。先在上面添加一份订阅，或改用外部代理。"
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

const workspaceDialog = $("#workspace-dialog");
const workspaceSubmit = $("#save-workspace");
const restartNotice = "重启会结束当前浏览器会话，停止进行中和排队的执行。已保存的浏览器配置和数据卷会保留。";

function workspaceAction(draft) {
  if (!draft.space) return "create";
  if (["starting", "running"].includes(draft.space.status) || draft.attempt?.action === "restart") return "restart";
  return draft.intent === "start" || draft.attempt ? "start" : "save";
}

function renderWorkspaceSettings(draft) {
  const { space, mode } = draft;
  const action = workspaceAction(draft);
  $("#workspace-dialog-title").textContent = action === "start" ? "启动工作区" : space ? "工作区设置"
    : mode ? "为 " + mode.name + " 创建工作区" : "创建工作区";
  $("#workspace-duration-label").textContent = ["start", "restart"].includes(action) ? "本次运行时长（分钟）" : "会话时长（分钟）";
  $("#workspace-dialog-copy").textContent = space?.name || "选择会话时长和代理出口。";
  $("#workspace-save-note").textContent = action === "restart" ? restartNotice
    : action === "save" ? "配置将在下次启动时生效。" : "";
  workspaceSubmit.textContent = ({ start: "确认启动", restart: "保存并重启", save: "保存工作区", create: "创建工作区" })[action];
  workspaceSubmit.disabled = draft.pending || space?.status === "stopping";
  const summary = $("#workspace-network-summary");
  summary.hidden = !space;
  summary.innerHTML = space ? networkChips(space) : "";
  const current = $("#external-proxy-current");
  const { exitKind, exit, relay } = configuredEndpoints(space || {});
  current.hidden = exitKind !== "external";
  current.innerHTML = current.hidden ? "" : [["当前外部代理", exit], ["当前中转代理", relay]]
    .map(([label, value]) => "<dt>" + label + "</dt><dd>" + escapeHtml(value) + "</dd>").join("");
  $("#workspace-egress-check").hidden = space?.status !== "running";
}

function syncWorkspaceSettings(space) {
  const draft = state.workspaceDialog;
  if (!workspaceDialog.open || !space || draft.space?.id !== space.id) return;
  draft.space = space;
  if (!draft.pending) renderWorkspaceSettings(draft);
}

function openWorkspace(space = null, mode = null, intent = "settings") {
  if (workspaceDialog.open) return;
  workspaceForm.reset();
  const fields = workspaceForm.elements;
  const proxy = space?.proxy;
  const managed = proxy?.managed || proxy?.type === "pinned";
  const type = managed ? "external" : proxy?.type || (proxy?.server ? "external" : "none");
  const draft = state.workspaceDialog = {
    original: space, space, mode, intent, type, managed, selectedProxyId: proxy?.id,
    testResults: new Map(), pendingTests: new Set(),
  };
  fields.name.value = space?.name || "";
  fields.platform.value = space?.platform || mode?.platform || "tiktok";
  fields.platform.disabled = Boolean(mode);
  const duration = (space?.timeout_seconds ?? 3600) / 60;
  fields.timeout_minutes.value = Number.isInteger(duration) && duration >= 5 && duration <= 360 ? String(duration) : "60";
  updateDurationPresets();
  fields.proxy_type.value = type;
  fields.server.value = type === "external" && !managed ? safeAddress(proxy?.server) : "";
  fields.relay_server.value = type === "external" && !managed ? safeAddress(proxy?.relay?.server) : "";
  for (const [prefix, endpoint] of [["", proxy], ["relay_", proxy?.relay]]) {
    fields[prefix + "username"].placeholder = !managed && endpoint?.has_auth ? "有已存认证，留空保留" : "";
    fields[prefix + "password"].placeholder = !managed && endpoint?.has_password ? "已保存，留空保留" : "";
  }
  fields.proxy_id.replaceChildren();
  fields.proxy_source.replaceChildren();
  $("#external-proxy-note").textContent = managed ? "下方填写的是替换配置。留空保留当前线路及认证。"
    : "地址不变时，空白认证字段会保留已有设置。";
  $("#egress-result").textContent = "通过当前浏览器核验实际出口。";
  delete $("#egress-result").dataset.failed;
  renderWorkspaceSettings(draft);
  notice($("#workspace-error"));
  workspaceDialog.showModal();
  (intent === "start" ? fields.timeout_minutes : fields.name).focus();
  updateProxyFields();
}

async function checkEgress() {
  const control = $("#check-egress");
  const out = $("#egress-result");
  const draft = state.workspaceDialog;
  control.disabled = true;
  out.textContent = "正在核验实际出口…";
  try {
    const result = await api("/" + encodeURIComponent(draft.space.id) + "/egress");
    if (draft !== state.workspaceDialog) return;
    out.dataset.failed = String(!result.ip);
    out.textContent = result.ip ? "实测出口 IP " + result.ip : "核验失败：" + result.error;
    if (result.ip) await refreshWorkspaceView();
  } catch (error) {
    if (draft === state.workspaceDialog) {
      out.dataset.failed = "true";
      out.textContent = error.message;
    }
  } finally { control.disabled = false; }
}

function workspacePayload(draft) {
  const fields = workspaceForm.elements;
  const previous = draft.original;
  const name = fields.name.value.trim();
  const timeout = Number(fields.timeout_minutes.value);
  if (!name) throw new Error("请输入工作区名称。");
  if (!Number.isInteger(timeout) || timeout < 5 || timeout > 360) throw new Error("请输入 5–360 分钟的整数。");
  const payload = {};
  if (name !== previous?.name) payload.name = name;
  if (fields.platform.value !== previous?.platform) payload.platform = fields.platform.value;
  if (timeout * 60 !== previous?.timeout_seconds) payload.timeout_seconds = timeout * 60;
  const type = fields.proxy_type.value;
  if (type === "none" && type !== draft.type) payload.proxy = { type };
  if (type === "proxy") {
    const id = fields.proxy_id.value;
    if (draft.type === "proxy" && (!id || id === previous?.proxy?.id)) return payload;
    if (!id) throw new Error("请选择可用的代理节点。");
    payload.proxy = { type, id };
  }
  if (type !== "external") return payload;
  const server = fields.server.value.trim();
  const relayServer = fields.relay_server.value.trim();
  const oldServer = draft.type === "external" && !draft.managed ? safeAddress(previous?.proxy?.server) : "";
  const oldRelay = draft.type === "external" && !draft.managed ? safeAddress(previous?.proxy?.relay?.server) : "";
  const exitAuth = proxyAuth(fields, "");
  const relayAuth = proxyAuth(fields, "relay_");
  const relayChanged = relayServer !== oldRelay || Object.keys(relayAuth).length > 0;
  if (type === draft.type && server === oldServer && !relayChanged && !Object.keys(exitAuth).length) return payload;
  validateProxyAddress(server, "出口");
  payload.proxy = { type, server, ...exitAuth };
  if (relayChanged) {
    if (relayServer) {
      validateProxyAddress(relayServer, "中转");
      payload.proxy.relay = { server: relayServer, ...relayAuth };
    } else {
      if (Object.keys(relayAuth).length) throw new Error("填写中转认证前请先填写中转代理地址。");
      payload.proxy.relay = null;
    }
  }
  return payload;
}

function proxyAuth(fields, prefix) {
  return Object.fromEntries(["username", "password"].flatMap((key) => {
    const value = fields[prefix + key].value;
    return value ? [[key, value]] : [];
  }));
}

function validateProxyAddress(server, label) {
  const port = server.match(/^(?:https?|socks5h?):\/\/(?:\[[0-9a-f:.]+\]|[^/?#@:\s]+):(\d{1,5})\/?$/i)?.[1];
  if (!port || Number(port) < 1 || Number(port) > 65535 || !safeAddress(server) || server.includes("\\")) {
    throw new Error(label + "代理地址无效，请输入 http:// 或 socks5:// 开头并带端口的地址。");
  }
}

async function refreshWorkspaceView() {
  if (spacePath) {
    if (detailRefresh) await detailRefresh;
    await refreshDetail();
  } else {
    if (listLoading) await listLoading.catch(() => {});
    await loadList().catch(() => {});
  }
}

$("#source-kind").addEventListener("click", (event) => {
  const button = event.target.closest("[data-kind]");
  if (!button) return;
  for (const item of $("#source-kind").children) item.setAttribute("aria-pressed", String(item === button));
  for (const field of document.querySelectorAll("[data-kind-field]")) field.hidden = field.dataset.kindField !== sourceKind();
});

$("#subscription-toggle").addEventListener("click", () => {
  const box = $("#subscription-form");
  box.hidden = !box.hidden;
  if (!box.hidden) box.querySelector('[name="sub_name"]').focus();
});
$("#subscription-save").addEventListener("click", saveSubscription);

workspaceForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const draft = state.workspaceDialog;
  if (draft.pending || workspaceSubmit.disabled) return;
  const errors = $("#workspace-error");
  notice(errors);
  let payload;
  try { payload = workspacePayload(draft); }
  catch (error) { notice(errors, error.message); return; }
  const action = workspaceAction(draft);
  if (action === "restart") {
    const title = draft.space.status === "starting" ? "当前启动结束后重启" : "重启工作区";
    confirmAction(title, restartNotice, () => submitWorkspace(draft, action, payload), "确认重启");
  } else {
    submitWorkspace(draft, action, payload);
  }
});

async function submitWorkspace(draft, action, payload) {
  if (draft.pending) return;
  const errors = $("#workspace-error");
  const launch = action === "start" || action === "restart";
  const path = draft.space ? "/" + encodeURIComponent(draft.space.id) : "";
  const signature = JSON.stringify(payload);
  const attempt = draft.attempt;
  const repeat = attempt?.signature === signature && (attempt.action === action || attempt.uncertain);
  const requestId = repeat ? attempt.id : newRequestId();
  if (repeat) action = attempt.action;
  draft.pending = true;
  workspaceForm.inert = true;
  workspaceForm.setAttribute("aria-busy", "true");
  workspaceSubmit.disabled = true;
  workspaceSubmit.textContent = action === "restart" ? "正在重启…" : action === "start" ? "正在启动…" : "正在保存…";
  if (launch) draft.attempt = { signature, action, id: requestId };
  try {
    const saved = launch ? await api(path + "/launch", "POST", { action, request_id: requestId, changes: payload })
      : await api(path, draft.space ? "PATCH" : "POST", payload);
    workspaceDialog.close();
    if (draft.mode) (webListPath ? window.top.location : location).assign(spaceHref(saved.id, draft.mode));
    else await refreshWorkspaceView();
  } catch (error) {
    if (launch) draft.attempt.uncertain = !error.status;
    await refreshWorkspaceView();
    notice(errors, error.message + (launch ? "。已保留输入，可以重试。" : ""));
  } finally {
    draft.pending = false;
    workspaceForm.inert = false;
    workspaceForm.removeAttribute("aria-busy");
    if (workspaceDialog.open) renderWorkspaceSettings(draft);
  }
}

function newRequestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

workspaceDialog.addEventListener("cancel", (event) => {
  if (state.workspaceDialog?.pending) event.preventDefault();
});

const BATCH_ROWS = 5;
const EXIT_PATTERN = /^([\w.\-]+):(\d{2,5}):([^:\s]+):([^:\s]+)$/;
const batchFields = ["account", "password", "totp", "relay", "exit", "protocol"];
const batchStatusText = { ok: "已提交", created: "已创建", queued: "排队中", running: "登录中", succeeded: "成功", success: "成功", done: "成功" };
const batch = { rows: [], busy: false };

function parseExit(raw) {
  const value = String(raw || "").trim().replace(/^(?:https?|socks5h?):\/\//i, "");
  const match = value.match(EXIT_PATTERN);
  if (!match) {
    return { error: value.split(":").length !== 4
      ? "缺一段：需要 host:port:用户名:密码（4 段，用 : 分隔）"
      : "端口或主机不合法" };
  }
  const port = Number(match[2]);
  if (port < 1 || port > 65535) return { error: "端口或主机不合法" };
  return { value, host: match[1], port, label: match[1] + ":" + match[2] };
}

const batchRowFilled = (row) => Boolean(row.account.trim() || row.password || row.totp.trim() || row.relay.trim() || row.exit.trim());

function batchRowState(row) {
  const account = row.account.trim();
  const exit = row.exit.trim();
  if (!batchRowFilled(row)) return { key: "empty", label: "待填" };
  if (!exit) return { key: "incomplete", label: "待填", hint: account ? "缺少出口代理" : "" };
  const parsed = parseExit(exit);
  if (parsed.error) return { key: "error", label: "格式错误", hint: parsed.error, tone: "error" };
  if (!account) return { key: "incomplete", label: "待填", hint: "缺少账号" };
  if (!row.password) return { key: "incomplete", label: "待填", hint: "缺少密码" };
  return { key: "ready", label: "就绪", hint: "可解析 · " + parsed.label, tone: "ok", parsed };
}

function batchTextInput(row, field, label, placeholder) {
  const input = document.createElement("input");
  input.type = "text";
  input.className = "batch-input";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.placeholder = placeholder || "";
  input.setAttribute("aria-label", label);
  input.value = row[field];
  input.addEventListener("input", () => {
    row[field] = input.value;
    row.status = ""; row.statusText = ""; row.error = ""; row.workspace = "";
    updateBatchCounts();
  });
  return input;
}

function batchSecretInput(row, field, number, label) {
  const wrap = document.createElement("div");
  wrap.className = "secret-field";
  const input = document.createElement("input");
  input.type = "password";
  input.className = "batch-input";
  input.autocomplete = "new-password";
  input.spellcheck = false;
  input.placeholder = field === "totp" ? "可选" : "";
  input.setAttribute("aria-label", "第 " + number + " 行" + label);
  input.value = row[field];
  input.addEventListener("input", () => {
    row[field] = input.value;
    row.status = ""; row.statusText = ""; row.error = ""; row.workspace = "";
    updateBatchCounts();
  });
  const reveal = document.createElement("button");
  reveal.type = "button";
  reveal.className = "reveal-button";
  reveal.textContent = "显示";
  reveal.setAttribute("aria-pressed", "false");
  reveal.setAttribute("aria-label", "显示第 " + number + " 行" + label);
  reveal.addEventListener("click", () => {
    const shown = input.type === "text";
    input.type = shown ? "password" : "text";
    reveal.textContent = shown ? "显示" : "隐藏";
    reveal.setAttribute("aria-pressed", String(!shown));
    reveal.setAttribute("aria-label", (shown ? "显示第 " : "隐藏第 ") + number + " 行" + label);
    input.focus({ preventScroll: true });
  });
  wrap.append(input, reveal);
  return { input, wrap };
}

function addBatchRow() {
  const number = batch.rows.length + 1;
  const row = { account: "", password: "", totp: "", relay: "", exit: "", protocol: "socks5", status: "", statusText: "", error: "", workspace: "" };
  const tr = document.createElement("tr");
  const index = document.createElement("td");
  index.className = "batch-index";
  index.textContent = number;
  const accountCell = document.createElement("td");
  const passwordCell = document.createElement("td");
  const totpCell = document.createElement("td");
  const relayCell = document.createElement("td");
  const exitCell = document.createElement("td");
  exitCell.className = "batch-exit";
  const protocolCell = document.createElement("td");
  const stateCell = document.createElement("td");
  stateCell.className = "batch-state";
  const stateTag = document.createElement("span");
  stateTag.className = "row-state";
  stateTag.dataset.state = "empty";
  stateTag.textContent = "待填";
  const stateCopy = document.createElement("div");
  stateCopy.className = "row-state-copy";
  stateCell.append(stateTag, stateCopy);
  const hints = document.createElement("div");
  hints.className = "batch-hints";
  const account = batchTextInput(row, "account", "第 " + number + " 行账号", "账号");
  accountCell.append(account);
  const password = batchSecretInput(row, "password", number, "密码");
  passwordCell.append(password.wrap);
  const totp = batchSecretInput(row, "totp", number, "2FA");
  totpCell.append(totp.wrap);
  const relay = batchTextInput(row, "relay", "第 " + number + " 行中转代理（选填）", "留空 = 默认中转");
  relayCell.append(relay);
  const exit = batchTextInput(row, "exit", "第 " + number + " 行出口代理（必填）", "host:port:用户名:密码");
  exitCell.append(exit, hints);
  const protocol = document.createElement("select");
  protocol.className = "batch-select";
  protocol.setAttribute("aria-label", "第 " + number + " 行协议");
  options(protocol, [["socks5", "socks5"], ["http", "http"]], row.protocol);
  protocol.addEventListener("change", () => {
    row.protocol = protocol.value;
    updateBatchCounts();
  });
  protocolCell.append(protocol);
  tr.append(index, accountCell, passwordCell, totpCell, relayCell, exitCell, protocolCell, stateCell);
  row.el = tr;
  row.hints = hints;
  row.stateEl = stateTag;
  row.copyEl = stateCopy;
  row.fields = { account, password: password.input, totp: totp.input, relay, exit, protocol };
  $("#batch-table tbody").append(tr);
  batch.rows.push(row);
  return row;
}

function ensureBatchRows() {
  if (batch.rows.length) return;
  for (let index = 0; index < BATCH_ROWS; index += 1) addBatchRow();
  updateBatchCounts();
}

function syncBatchRow(row) {
  for (const field of batchFields) {
    if (row.fields[field].value !== row[field]) row.fields[field].value = row[field];
  }
}

function renderBatchRow(row, duplicates) {
  const current = row.state || { key: "empty", label: "待填" };
  let kind = current.key;
  let label = current.label;
  if (row.status === "submitting") { kind = "busy"; label = "登录中…"; }
  else if (row.status === "failed") { kind = "failed"; label = "失败"; }
  else if (row.status === "done") { kind = "done"; label = row.statusText || "已提交"; }
  row.el.dataset.state = kind;
  row.stateEl.dataset.state = kind;
  row.stateEl.textContent = label;
  row.copyEl.textContent = row.status === "failed" ? row.error : row.status === "done" ? row.workspace : "";
  row.fields.exit.setAttribute("aria-invalid", String(current.key === "error"));
  const parts = [];
  if (current.hint) parts.push('<div class="row-hint ' + (current.tone || "") + '">' + escapeHtml(current.hint) + "</div>");
  const peers = current.parsed ? duplicates.get(current.parsed.value.toLowerCase()) : null;
  const peer = peers?.find((item) => item !== row);
  if (peer) parts.push('<div class="row-hint warn">与第 ' + (batch.rows.indexOf(peer) + 1) + " 行使用同一出口（允许）</div>");
  row.hints.innerHTML = parts.join("");
}

function updateBatchCounts() {
  const duplicates = new Map();
  for (const row of batch.rows) {
    row.state = batchRowState(row);
    if (row.state.parsed) {
      const key = row.state.parsed.value.toLowerCase();
      if (!duplicates.has(key)) duplicates.set(key, []);
      duplicates.get(key).push(row);
    }
  }
  let filled = 0, ready = 0, errors = 0, empty = 0;
  for (const row of batch.rows) {
    if (row.state.key === "empty") empty += 1; else filled += 1;
    if (row.state.key === "ready") ready += 1;
    if (row.state.key === "error") errors += 1;
    renderBatchRow(row, duplicates);
  }
  $("#batch-legend").innerHTML = "已填 <b>" + filled + "</b> 行 · 就绪 <b>" + ready + "</b> · 错误 <b>" + errors + "</b> · 空白 <b>" + empty + "</b>";
  const submit = $("#batch-submit");
  submit.textContent = "开始登录（" + ready + "）";
  submit.disabled = batch.busy || !ready;
  return { filled, ready, errors, empty };
}

function applyPaste(text) {
  const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n").filter((line) => line.trim());
  if (!lines.length) return 0;
  let index = batch.rows.findIndex((row) => !batchRowFilled(row));
  if (index < 0) index = batch.rows.length;
  for (const line of lines) {
    const cells = line.includes("\t") ? line.split("\t") : line.split(",");
    while (batch.rows.length <= index) addBatchRow();
    const row = batch.rows[index];
    batchFields.forEach((field, column) => {
      if (cells[column] === undefined) return;
      const value = cells[column].trim();
      if (field === "protocol") row.protocol = /^http$/i.test(value) ? "http" : "socks5";
      else row[field] = value;
    });
    row.status = ""; row.statusText = ""; row.error = ""; row.workspace = "";
    syncBatchRow(row);
    index += 1;
  }
  updateBatchCounts();
  notice($("#batch-note"), "已填入 " + lines.length + " 行。");
  return lines.length;
}

function openBatch() {
  $("#cloud-tab-browsers").click();
  ensureBatchRows();
  notice($("#batch-error"));
  notice($("#batch-note"));
  $("#batch-paste-box").hidden = true;
  updateBatchCounts();
  const screen = $("#batch-screen");
  screen.hidden = false;
  screen.scrollIntoView({ behavior: "smooth", block: "start" });
  const first = batch.rows.find((row) => !batchRowFilled(row)) || batch.rows[0];
  first?.fields.account.focus({ preventScroll: true });
}

$("#batch-close").onclick = () => {
  $("#batch-screen").hidden = true;
};

async function submitBatch() {
  const summary = updateBatchCounts();
  if (batch.busy || !summary.ready) return;
  batch.busy = true;
  notice($("#batch-error"));
  const submitted = batch.rows
    .filter((row) => row.state.key === "ready")
    .map((row) => ({ row, parsed: row.state.parsed }));
  for (const { row } of submitted) { row.status = "submitting"; row.error = ""; row.workspace = ""; }
  updateBatchCounts();
  try {
    const result = await api("/batch-login", "POST", {
      rows: submitted.map(({ row, parsed }) => ({
        account: row.account.trim(),
        password: row.password,
        totp: row.totp.trim(),
        relay: row.relay.trim(),
        exit: parsed.value,
        protocol: row.protocol,
      })),
    });
    const results = Array.isArray(result?.rows) ? result.rows : [];
    submitted.forEach(({ row }, index) => {
      const item = results.find((entry) => Number(entry?.index) === index)
        || results.find((entry) => Number(entry?.index) === index + 1) || results[index] || {};
      const status = String(item.status || "").toLowerCase();
      const failed = Boolean(item.error) || status === "failed" || status === "error";
      row.status = failed ? "failed" : "done";
      row.statusText = failed ? "失败" : batchStatusText[status] || "已提交";
      row.error = failed ? String(item.error || "登录失败") : "";
      row.workspace = item.workspace_id ? String(item.workspace_id) : "";
      row.password = "";
      row.totp = "";
      syncBatchRow(row);
    });
    await loadList().catch(() => {});
  } catch (error) {
    for (const { row } of submitted) { row.status = ""; row.statusText = ""; }
    notice($("#batch-error"), "批量登录提交失败。" + error.message);
  } finally {
    batch.busy = false;
    updateBatchCounts();
  }
}

$("#batch-submit").addEventListener("click", submitBatch);
$("#batch-validate").addEventListener("click", () => {
  const summary = updateBatchCounts();
  const firstError = batch.rows.find((row) => row.state.key === "error");
  if (firstError) {
    firstError.fields.exit.focus();
    notice($("#batch-note"), "第 " + (batch.rows.indexOf(firstError) + 1) + " 行出口格式不正确。");
  } else if (summary.ready) {
    notice($("#batch-note"), summary.ready + " 行可提交。");
  } else {
    notice($("#batch-note"), "还没有可提交的行。");
  }
});
$("#batch-paste").addEventListener("click", async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (!text.trim()) return notice($("#batch-note"), "剪贴板是空的。");
    applyPaste(text);
  } catch {
    $("#batch-paste-box").hidden = false;
    const input = $("#batch-paste-input");
    input.value = "";
    input.focus();
    notice($("#batch-note"), "无法读取剪贴板，请粘贴到下面的输入框，再点「填入表格」。");
  }
});
$("#batch-paste-apply").addEventListener("click", () => {
  const input = $("#batch-paste-input");
  if (!applyPaste(input.value)) return notice($("#batch-note"), "没有可填入的内容。");
  input.value = "";
  $("#batch-paste-box").hidden = true;
});
$("#batch-screen").addEventListener("paste", (event) => {
  const text = event.clipboardData?.getData("text/plain") || "";
  if (!/[\t\n]/.test(text)) return;
  event.preventDefault();
  applyPaste(text);
});

function confirmAction(title, copy, action, label = "删除") {
  const dialog = $("#confirm-dialog");
  $("#confirm-title").textContent = title;
  $("#confirm-copy").textContent = copy;
  notice($(".form-error", dialog));
  state.confirm = action;
  $("#confirm-submit").textContent = label;
  dialog.showModal();
}

$("#confirm-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  withButton(event.submitter, $(".form-error", form), async () => {
    form.inert = true;
    try {
      await state.confirm();
      $("#confirm-dialog").close();
    } finally { form.inert = false; }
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
    syncWorkspaceSettings(state.space);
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
  const meta = $("#space-meta");
  meta.textContent = space ? platformLabel(space.platform) : "";
  if (space) meta.insertAdjacentHTML("beforeend", '<span class="net-chips">' + networkChips(space) + "</span>");
  updateCountdown(false);
  const lifecycle = $("#lifecycle");
  const action = lifecycleAction(space);
  lifecycle.disabled = lifecyclePending || !action;
  const lifecycleLabels = { starting: "正在启动…", stopping: "正在停止…", failed: "重新启动" };
  lifecycle.textContent = lifecycleLabels[space?.status] || (action === "stop" ? "停止工作区" : "启动工作区");
  $("#open-settings").disabled = lifecyclePending || !canOpenSettings(space);
  renderBrowserControls();
}

async function changeLifecycle() {
  const action = lifecycleAction(state.space);
  if (!action || lifecyclePending) return;
  if (action === "start") return openWorkspace(state.space, null, "start");
  lifecyclePending = true;
  sessionRevision++;
  state.space = { ...state.space, status: "stopping", expires_at: null };
  notice(detailError);
  setSession(null);
  renderDetail();
  try { await api(spacePath + "/stop", "POST"); }
  catch {
    notice(detailError, "停止失败。请刷新状态后重试。");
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

function updateCountdown(refresh = true) {
  if (document.hidden) return;
  let expired = false;
  if (spacePath) {
    const view = runtimeView(state.space);
    $("#session-countdown").textContent = view.label;
    expired = view.expired;
  } else {
    const spaces = new Map((state.spaces || []).map((space) => [space.id, space]));
    for (const node of $("#space-list").querySelectorAll("[data-runtime]")) {
      const view = runtimeView(spaces.get(node.dataset.runtime));
      node.textContent = view.label;
      expired ||= view.expired;
    }
  }
  if (refresh && expired) {
    if (spacePath) refreshDetail();
    else loadList().catch(() => {});
  }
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
  $("#restore-defaults").disabled = !script?.input_schema && !script?.inputSchema;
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
let executionDialog = null;
let executionDetailRequest = null;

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

function dwellLabel(value) {
  return Number.isFinite(value) && value >= 0 ? (value / 1000).toFixed(1) + " s" : "—";
}

function elapsedLabel(row) {
  const start = Date.parse(row.started_at);
  const end = row.finished_at ? Date.parse(row.finished_at) : row.status === "running" ? Date.now() : NaN;
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return "—";
  const seconds = Math.floor((end - start) / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return (hours ? hours + " 小时 " : "") + (minutes ? minutes + " 分 " : "") + seconds % 60 + " 秒";
}

function executionStats(row) {
  const stats = row.stats;
  const source = stats?.source;
  const legacy = source === "legacy";
  const recorded = source === "items" || source === "empty";
  const prefix = legacy ? "历史" : "已记录";
  const counts = [
    prefix + "浏览 " + (recorded || legacy ? stats.watched + " 条" : "—"),
    prefix + "点赞 " + (recorded || legacy ? stats.liked + " 个" : "—"),
  ];
  const note = source === "items" ? "来源：存储记录 · 平台未独立核验"
    : legacy ? "来源：历史汇总 · 未核验，无逐条明细"
    : source === "empty" ? "无记录 · 尚无已存储事件，平台未核验" : "待同步 · 暂无统计";
  const last = dateLabel(stats?.updated_at);
  const lastLabel = last !== "—" ? last : activeExecution(row) ? "待同步" : "无记录";
  return '<div class="execution-report"><p class="chips record-counts">' + counts.map((count) => '<span class="chip">' + escapeHtml(count) + '</span>').join("") + '</p>' +
    '<p class="execution-source">' + note + '</p>' +
    '<dl class="execution-metrics"><dt>平均停留</dt><dd>' + dwellLabel(stats?.avg_dwell_ms) + '</dd>' +
    '<dt>可点赞未命中</dt><dd>' + (recorded && stats.missed != null ? escapeHtml(stats.missed) : "—") + '</dd>' +
    '<dt>执行耗时</dt><dd data-execution-elapsed>' + elapsedLabel(row) + '</dd>' +
    '<dt>最后记录</dt><dd>' + escapeHtml(lastLabel) + '</dd></dl></div>';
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
      card.innerHTML = '<div class="record-top"><strong>' + escapeHtml(scriptName(row.script_id)) + '</strong>' + pill(row.status) + '</div><p class="muted">' + escapeHtml([row.trigger === "schedule" ? "排程" : "手动", dateLabel(row.started_at || row.scheduled_at || row.created_at)].join(" · ")) + '</p>' + executionStats(row);
      if (row.error) {
        const error = document.createElement("p");
        error.className = "execution-error";
        error.textContent = "错误：" + row.error;
        card.append(error);
      }
      const open = button("查看详情", () => showExecution(row.id));
      open.dataset.execution = row.id;
      card.append(open);
      return card;
    }));
    if (!visible.length) host.textContent = status ? "没有符合该状态的记录。" : "还没有执行记录。";
    if (focusKey) $$('[data-execution]', host).find((control) => control.dataset.execution === focusKey)?.focus({ preventScroll: true });
  }
  $$('[data-execution-elapsed]', host).forEach((field, index) => {
    const elapsed = elapsedLabel(visible[index]);
    if (field.textContent !== elapsed) field.textContent = elapsed;
  });
  $("#history-pages").hidden = total <= 20 && page === 1;
  $("#history-page").textContent = "第 " + page + " 页";
  $("#previous-page").disabled = page <= 1;
  $("#next-page").disabled = page * 20 >= total;
}

// One label per stored skip reason; 未命中 covers both the allowlist gate and a
// like-probability miss, which read the same to whoever is watching the run.
const itemResults = {
  not_likeable: "动作栏未就绪",
  max_likes_reached: "已达上限",
  already_liked: "已赞过",
  excluded: "被排除",
  not_allowlisted: "未命中",
  dice_miss: "未命中",
  not_confirmed: "未确认",
};

function appendExecutionItems(host, row) {
  const items = Array.isArray(row.items) ? row.items : [];
  if (!items.length) return;
  const wrap = document.createElement("div");
  wrap.className = "execution-table-wrap";
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", "逐条执行记录");
  const table = document.createElement("table");
  table.className = "execution-items";
  const head = document.createElement("tr");
  for (const label of ["序号", "作者 · 文案", "停留", "记录结果", "记录时间 · 来源"]) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    head.append(cell);
  }
  table.append(head);
  for (const item of items) {
    const tr = document.createElement("tr");
    const seq = document.createElement("td");
    seq.className = "seq";
    seq.textContent = String(item.seq ?? "");
    const subject = document.createElement("td");
    const author = document.createElement("span");
    author.className = "author";
    author.textContent = item.author || "（作者未知）";
    subject.append(author);
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = item.text || "（无文案）";
    subject.append(text);
    const dwell = document.createElement("td");
    dwell.className = "dwell";
    dwell.textContent = dwellLabel(item.dwell_ms);
    const result = document.createElement("td");
    const reason = item.liked ? "liked" : Object.hasOwn(itemResults, item.skipped_reason) ? item.skipped_reason : "not_confirmed";
    result.className = "result";
    result.dataset.result = reason;
    result.textContent = item.liked ? "已记录点赞" : itemResults[reason];
    const recorded = document.createElement("td");
    recorded.className = "recorded";
    const time = dateLabel(item.recorded_at);
    recorded.textContent = time === "—" ? "时间无记录" : time;
    const source = document.createElement("small");
    source.textContent = "存储记录";
    recorded.append(source);
    tr.append(seq, subject, dwell, result, recorded);
    table.append(tr);
  }
  wrap.append(table);
  host.append(wrap);
}

function renderExecution(view, row) {
  const { report, stop, refreshError, retry } = view;
  notice(refreshError);
  retry.hidden = true;
  const signature = JSON.stringify([row, scriptName(row.script_id)]);
  if (view.signature !== signature) {
    const dialog = $("#execution-dialog");
    const scrollTop = dialog.scrollTop;
    const previous = $(".execution-table-wrap", report);
    const tableScroll = previous && [previous.scrollTop, previous.scrollLeft];
    const tableFocused = previous && document.activeElement === previous;
    const data = [
      ["脚本", scriptName(row.script_id)], ["状态", statusText[row.status] || row.status], ["触发方式", row.trigger === "schedule" ? "排程" : "手动"],
      ["执行 ID", row.id ?? view.id], ["开始时间", dateLabel(row.started_at)], ["完成时间", dateLabel(row.finished_at)],
      ["错误", row.error],
    ];
    report.innerHTML = '<dl class="execution-summary">' + data.filter(([, value]) => value != null && value !== "").map(([label, value]) => "<dt>" + label + "</dt><dd>" + escapeHtml(value) + "</dd>").join("") + '</dl>' + executionStats(row);
    appendExecutionItems(report, row);
    for (const [label, value] of [["运行参数", row.params ?? row.input], ["原始结果", row.result]]) {
      if (value == null) continue;
      const heading = document.createElement("h3");
      heading.textContent = label;
      const json = document.createElement("pre");
      json.textContent = JSON.stringify(value, null, 2);
      report.append(heading, json);
    }
    stop.hidden = !activeExecution(row);
    const table = $(".execution-table-wrap", report);
    if (table && tableScroll) {
      [table.scrollTop, table.scrollLeft] = tableScroll;
      if (tableFocused) table.focus({ preventScroll: true });
    }
    dialog.scrollTop = scrollTop;
    view.signature = signature;
  } else {
    const elapsed = $("[data-execution-elapsed]", report);
    const label = elapsedLabel(row);
    if (elapsed.textContent !== label) elapsed.textContent = label;
  }
}

function refreshExecutionDetail(force = false) {
  const view = executionDialog;
  const dialog = $("#execution-dialog");
  if (!dialog.open || !view) return;
  if (executionDetailRequest) {
    const pending = executionDetailRequest;
    if (pending.view === view && !force) return pending.promise;
    if (force && pending.view === view) pending.superseded = true;
    return pending.promise.then(() => {
      if (dialog.open && executionDialog === view) return refreshExecutionDetail();
    });
  }
  const request = { view, superseded: false, promise: null };
  request.promise = (async () => {
    try {
      const row = await api(executionPath(view.id));
      if (dialog.open && executionDialog === view && !request.superseded) renderExecution(view, row);
    } catch (error) {
      if (dialog.open && executionDialog === view && !request.superseded) {
        if (!view.signature) view.report.textContent = "无法读取执行详情。";
        notice(view.refreshError, "读取详情失败：" + error.message);
        view.retry.hidden = false;
      }
    } finally {
      executionDetailRequest = null;
    }
  })();
  executionDetailRequest = request;
  return request.promise;
}

function showExecution(id) {
  const dialog = $("#execution-dialog");
  const host = $("#execution-detail");
  if (dialog.open && executionDialog?.id === id) return refreshExecutionDetail();
  const report = document.createElement("div");
  report.textContent = "正在读取执行详情…";
  const refreshError = document.createElement("p");
  refreshError.className = "form-error";
  refreshError.hidden = true;
  const retry = button("重试", () => refreshExecutionDetail());
  retry.hidden = true;
  const stopError = document.createElement("p");
  stopError.className = "form-error";
  stopError.hidden = true;
  stopError.setAttribute("role", "alert");
  const stop = button("停止执行", (control) => withButton(control, stopError, async () => {
    await api(executionPath(id) + "/stop", "POST");
    await Promise.all([executionDialog === view ? refreshExecutionDetail(true) : undefined, refreshPanelStatus()]);
  }), "danger-button");
  stop.hidden = true;
  const view = { id, report, stop, refreshError, retry, signature: null };
  executionDialog = view;
  host.replaceChildren(report, refreshError, retry, stop, stopError);
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  return refreshExecutionDetail();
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
  const tasks = [refreshExecutionDetail()];
  if (state.pane !== "records") tasks.push(refreshHistory());
  else {
    tasks.push(loadHistory());
    if (state.history.page !== 1 || $("#history-filter").value) tasks.push(refreshHistory());
  }
  return Promise.all(tasks);
}

function displayDetail() {
  $("#detail").hidden = false;
  setCloudLink($("#back-to-list"), overviewHref(Boolean(initialMode)));
  $("#open-channels").onclick = () => changeTab("channels");
  $("#open-settings").onclick = () => { if (canOpenSettings(state.space)) openWorkspace(state.space); };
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
$("#restore-defaults").onclick = () => {
  const script = scriptFor($("#run-script").value);
  if (!script) return;
  runParams = scriptFields($("#run-fields"), script);
};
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

$("#confirm-dialog").addEventListener("cancel", (event) => {
  if ($("#confirm-form").inert) event.preventDefault();
});
for (const control of $$("[data-dismiss]")) control.onclick = () => {
  if (!control.closest("form")?.inert) control.closest("dialog").close();
};
$(".cloud-header").hidden = embedded;
setCloudLink($("#cloud-home"), overviewHref());
$("#new-workspace").onclick = () => openWorkspace();
$("#batch-login").onclick = openBatch;
$("#mode-create").onclick = () => { $("#mode-dialog").close(); openWorkspace(null, state.mode); };
for (const radio of $$('input[name="proxy_type"]', workspaceForm)) radio.onchange = updateProxyFields;
$("#refresh-system-proxies").onclick = updateProxyFields;
$("#test-system-proxy").onclick = testSelectedProxy;
$("#check-egress").onclick = checkEgress;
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
  state.workspaceDialog = null;
  for (const field of ["username", "password", "relay_username", "relay_password"]) workspaceForm.elements[field].value = "";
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
