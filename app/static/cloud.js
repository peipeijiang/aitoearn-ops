/* Cloud workspace page: talks to /api/cloud-spaces only. */
const $ = (sel, root = document) => root.querySelector(sel);
const api = (path, init) =>
  fetch(`/api/cloud-spaces${path}`, {
    headers: { "content-type": "application/json" },
    ...init,
  }).then(async (res) => {
    const text = await res.text();
    const body = text ? JSON.parse(text) : null;
    if (!res.ok) throw new Error(body?.detail || `HTTP ${res.status}`);
    return body;
  });

const state = {
  spaces: [],
  spaceId: null,
  scripts: [],
  scriptId: null,
  shotTimer: null,
  recordsTimer: null,
};

/* ---------- workspaces ---------- */

async function loadSpaces({ createIfEmpty = false } = {}) {
  const { spaces } = await api("");
  state.spaces = spaces;
  if (!spaces.length && createIfEmpty) {
    const created = await api("", { method: "POST", body: JSON.stringify({ name: "默认工作区" }) });
    state.spaces = [created];
  }
  renderSpacePicker();
  const preferred = state.spaces.find((s) => s.id === state.spaceId) || state.spaces[0];
  if (preferred) await selectSpace(preferred.id);
}

function renderSpacePicker() {
  const select = $("#space-select");
  select.innerHTML = "";
  for (const space of state.spaces) {
    const option = document.createElement("option");
    option.value = space.id;
    option.textContent = `${space.name} · ${space.id.slice(3, 9)}`;
    select.append(option);
  }
  if (!state.spaces.length) {
    const option = document.createElement("option");
    option.textContent = "还没有工作区";
    select.append(option);
  }
  select.value = state.spaceId || state.spaces[0]?.id || "";
}

async function selectSpace(spaceId) {
  const space = state.spaces.find((s) => s.id === spaceId);
  if (!space) return;
  state.spaceId = spaceId;
  $("#space-select").value = spaceId;
  paintStatus(space);
  await Promise.all([loadRecords(), loadSchedules()]);
  if (space.status === "running") startLive();
  else stopShotPolling(true);
}

function paintStatus(space) {
  const badge = $("#ws-status");
  badge.textContent = space.status;
  badge.dataset.state = space.status;
  $("#start-stop").textContent = space.status === "running" ? "Stop" : "Start";
  const running = space.status === "running";
  $("#stage-empty").hidden = running;
  $("#stage-shot").hidden = !running;
  $("#stage-hint").textContent = space.last_error
    ? `上次失败：${space.last_error}`
    : running
      ? "截图每 4 秒刷新一次"
      : "没有在跑的工作区";
}

async function toggleSpace() {
  const space = state.spaces.find((s) => s.id === state.spaceId);
  if (!space) return;
  const button = $("#start-stop");
  button.disabled = true;
  button.textContent = space.status === "running" ? "Stopping…" : "Starting…";
  try {
    const updated = await api(`/${state.spaceId}/${space.status === "running" ? "stop" : "start"}`, {
      method: "POST",
    });
    const local = state.spaces.find((s) => s.id === state.spaceId);
    local.status = updated.status || "stopped";
    paintStatus(local);
    if (local.status === "running") startLive();
    else stopShotPolling(true);
  } catch (error) {
    $("#stage-hint").textContent = `起停失败：${error.message}`;
    await loadSpaces();
  } finally {
    button.disabled = false;
  }
}

/* ---------- screenshot ---------- */

async function refreshShot() {
  if (!state.spaceId) return;
  const res = await fetch(`/api/cloud-spaces/${state.spaceId}/screenshot?t=${Date.now()}`);
  if (!res.ok) return;
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const img = $("#stage-shot");
  const previous = img.dataset.url;
  img.src = url;
  img.dataset.url = url;
  if (previous) URL.revokeObjectURL(previous);
  $("#stage-time").textContent = new Date().toLocaleTimeString();
}

function startLive() {
  const img = $("#stage-shot");
  img.hidden = false;
  $("#stage-empty").hidden = true;
  img.onerror = () => {
    // A workspace can outlive its screencast (page reload, CDP hiccup): fall
    // back to stills rather than showing a frozen frame forever.
    img.onerror = null;
    $("#stage-hint").textContent = "实时画面不可用，改为每 4 秒截图";
    startShotPolling();
  };
  img.src = `/api/cloud-spaces/${state.spaceId}/stream?t=${Date.now()}`;
  $("#stage-hint").textContent = "实时画面（约 5 帧/秒）";
}

function startShotPolling() {
  stopShotPolling(false);
  refreshShot();
  state.shotTimer = setInterval(refreshShot, 4000);
}

function stopShotPolling(clear) {
  if (state.shotTimer) clearInterval(state.shotTimer);
  state.shotTimer = null;
  if (clear) {
    $("#stage-shot").hidden = true;
    $("#stage-empty").hidden = false;
  }
}

/* ---------- scripts ---------- */

async function loadScripts() {
  const { scripts } = await api("/rpa/scripts");
  state.scripts = scripts;
  renderScriptCards();
  const select = $("#schedule-script");
  select.innerHTML = "";
  for (const script of scripts) {
    const option = document.createElement("option");
    option.value = script.script_id;
    option.textContent = `${script.name}${script.runnable ? "" : "（本机还不能跑）"}`;
    select.append(option);
  }
  selectScript(scripts[0]?.script_id);
}

const ICONS = { tiktok: "♪", facebook: "f" };

function renderScriptCards() {
  const host = $("#script-cards");
  host.innerHTML = "";
  for (const script of state.scripts) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "script-card";
    card.dataset.script = script.script_id;
    card.innerHTML = `
      <span class="script-icon" aria-hidden="true">${ICONS[script.platform] || "▶"}</span>
      <span>
        <span class="script-name">${escapeHtml(script.name)}${
          script.runnable ? "" : '<span class="badge is-off">未接线</span>'
        }</span>
        <span class="script-desc">${escapeHtml(script.description)}</span>
      </span>`;
    card.addEventListener("click", () => selectScript(script.script_id));
    host.append(card);
  }
}

function selectScript(scriptId) {
  state.scriptId = scriptId;
  for (const card of document.querySelectorAll(".script-card")) {
    card.classList.toggle("is-active", card.dataset.script === scriptId);
  }
  const script = state.scripts.find((s) => s.script_id === scriptId);
  $("#run-form").hidden = !script;
  if (script) buildForm(script);
}

const TARGETING_KEYS = new Set(["targetRules", "excludedKeywords"]);

function buildForm(script) {
  const host = $("#run-fields");
  host.innerHTML = "";
  const properties = script.input_schema?.properties || {};
  for (const [name, prop] of Object.entries(properties)) {
    const value = script.defaults[name];
    if (prop.type === "object" && prop.properties) {
      const group = document.createElement("fieldset");
      group.className = "field-group";
      group.innerHTML = `<legend>${labelFor(name, prop)}</legend>`;
      for (const [inner, innerProp] of Object.entries(prop.properties)) {
        if (!isPrimitive(innerProp)) continue;
        group.append(inputFor(`${name}.${inner}`, labelFor(inner, innerProp), innerProp, value?.[inner]));
      }
      host.append(group);
      continue;
    }
    if (!isPrimitive(prop)) {
      const hint = document.createElement("p");
      hint.className = "field-hint";
      hint.textContent = `${labelFor(name, prop)}：${prop.type === "array" ? `${value?.length ?? 0} 条` : "复合结构"}${
        TARGETING_KEYS.has(name) ? "（已随执行保存，会话循环还没用它打分）" : ""
      }`;
      host.append(hint);
      continue;
    }
    host.append(inputFor(name, labelFor(name, prop), prop, value));
  }
}

function isPrimitive(prop) {
  return ["number", "integer", "string", "boolean"].includes(prop.type);
}

function labelFor(name, prop) {
  const spaced = name.replace(/([A-Z])/g, " $1").replace(/^./, (c) => c.toUpperCase());
  return prop.title || spaced;
}

function inputFor(path, label, prop, value) {
  const wrap = document.createElement("label");
  wrap.textContent = label;
  const input = document.createElement("input");
  input.name = path;
  if (prop.type === "number" || prop.type === "integer") {
    input.type = "number";
    if (prop.minimum !== undefined) input.min = prop.minimum;
    if (prop.maximum !== undefined) input.max = prop.maximum;
    input.step = prop.type === "integer" ? "1" : "any";
    input.value = value ?? "";
  } else if (prop.type === "boolean") {
    input.type = "checkbox";
    input.checked = Boolean(value);
  } else {
    input.type = "text";
    input.value = value ?? "";
  }
  wrap.append(input);
  return wrap;
}

function collectParams() {
  const params = {};
  for (const input of document.querySelectorAll("#run-fields input")) {
    const key = input.name;
    let value;
    if (input.type === "checkbox") value = input.checked;
    else if (input.type === "number") {
      if (input.value === "") continue;
      value = Number(input.value);
    } else value = input.value;
    if (!key.includes(".")) params[key] = value;
    else {
      const [outer, inner] = key.split(".");
      params[outer] = { ...(params[outer] || {}), [inner]: value };
    }
  }
  return params;
}

/* ---------- executions ---------- */

async function runScript(event) {
  event.preventDefault();
  if (!state.spaceId || !state.scriptId) return;
  const button = $("#run-now");
  const errorHost = $("#run-error");
  errorHost.textContent = "";
  button.disabled = true;
  try {
    await api(`/${state.spaceId}/rpa/executions`, {
      method: "POST",
      body: JSON.stringify({ script_id: state.scriptId, params: collectParams() }),
    });
    showTab("records");
    await loadRecords();
  } catch (error) {
    errorHost.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function loadRecords() {
  if (!state.spaceId) return;
  const { items } = await api(`/${state.spaceId}/rpa/executions?pageSize=20`);
  renderRecords(items);
  const busy = items.some((row) => ["queued", "running"].includes(row.status));
  if (busy && !state.recordsTimer) {
    state.recordsTimer = setInterval(async () => {
      await loadRecords();
      if (!$("#records").querySelector(".pill.running, .pill.queued")) {
        clearInterval(state.recordsTimer);
        state.recordsTimer = null;
      }
    }, 2500);
  }
}

function renderRecords(items) {
  const host = $("#records");
  host.innerHTML = "";
  if (!items.length) {
    host.innerHTML = '<p class="panel-note">还没有执行记录。</p>';
    return;
  }
  for (const row of items) {
    const record = document.createElement("article");
    record.className = "record";
    const script = state.scripts.find((s) => s.script_id === row.script_id);
    record.innerHTML = `
      <div class="record-top">
        <span class="record-name">${escapeHtml(script?.name || row.script_id)}</span>
        <span class="pill ${row.status}">${row.status}</span>
      </div>
      <div class="record-meta">${row.trigger} · 件 ${row.items_done} · 赞 ${row.likes_done} · ${
        row.finished_at || row.started_at || row.created_at
      }</div>
      ${row.error ? `<div class="record-error">${escapeHtml(row.error)}</div>` : ""}`;
    host.append(record);
  }
}

/* ---------- schedules ---------- */

async function loadSchedules() {
  if (!state.spaceId) return;
  const { schedules } = await api(`/${state.spaceId}/rpa/schedules`);
  const host = $("#schedules");
  host.innerHTML = "";
  if (!schedules.length) {
    host.innerHTML = '<p class="panel-note">没有排程。</p>';
    return;
  }
  for (const row of schedules) {
    const card = document.createElement("article");
    card.className = "record";
    const script = state.scripts.find((s) => s.script_id === row.script_id);
    card.innerHTML = `
      <div class="record-top">
        <span class="record-name">${escapeHtml(script?.name || row.script_id)}</span>
        <button class="icon-btn" aria-label="删除排程">✕</button>
      </div>
      <div class="record-meta">${row.kind === "cron" ? escapeHtml(row.cron) : "一次性"} · 下次 ${
        row.next_run_at || "—"
      }${row.enabled ? "" : " · 已停用"}</div>`;
    card.querySelector("button").addEventListener("click", async () => {
      await api(`/rpa/schedules/${row.id}`, { method: "DELETE" });
      await loadSchedules();
    });
    host.append(card);
  }
}

async function addSchedule(event) {
  event.preventDefault();
  const form = event.target;
  const errorHost = $("#schedule-error");
  errorHost.textContent = "";
  const kind = form.kind.value;
  const payload = {
    script_id: form.script_id.value,
    kind,
    at: kind === "one_time" ? new Date(form.at.value).toISOString() : "",
    cron: kind === "cron" ? form.cron.value.trim() : "",
  };
  if (kind === "one_time" && !form.at.value) {
    errorHost.textContent = "一次性排程需要一个时间";
    return;
  }
  try {
    await api(`/${state.spaceId}/rpa/schedules`, { method: "POST", body: JSON.stringify(payload) });
    form.reset();
    await loadSchedules();
  } catch (error) {
    errorHost.textContent = error.message;
  }
}

/* ---------- chrome ---------- */

function showTab(name) {
  for (const tab of document.querySelectorAll(".tab")) {
    const active = tab.dataset.tab === name;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", String(active));
  }
  for (const body of document.querySelectorAll(".panel-body")) {
    body.hidden = body.dataset.panel !== name;
  }
}

function setPanel(open) {
  const shell = $(".cloud-shell");
  shell.dataset.panel = open ? "open" : "closed";
  $("#toggle-panel").setAttribute("aria-pressed", String(open));
  if (!open) $(".cloud-shell").classList.remove("panel-open");
}

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
}

function wire() {
  $("#start-stop").addEventListener("click", toggleSpace);
  $("#stage-start").addEventListener("click", toggleSpace);
  $("#refresh-shot").addEventListener("click", () => {
    const img = $("#stage-shot");
    img.onerror = null;
    img.src = `/api/cloud-spaces/${state.spaceId}/stream?t=${Date.now()}`;
    $("#stage-hint").textContent = "实时画面（约 5 帧/秒）";
  });
  $("#toggle-panel").addEventListener("click", () => setPanel($(".cloud-shell").dataset.panel !== "open"));
  $("#panel-close").addEventListener("click", () => setPanel(false));
  $("#space-select").addEventListener("change", (event) => selectSpace(event.target.value));
  $("#new-workspace").addEventListener("click", async () => {
    const name = prompt("工作区名字", `工作区 ${state.spaces.length + 1}`);
    if (!name) return;
    const created = await api("", { method: "POST", body: JSON.stringify({ name }) });
    state.spaces.push(created);
    renderSpacePicker();
    await selectSpace(created.id);
  });
  $("#run-form").addEventListener("submit", runScript);
  $("#schedule-form").addEventListener("submit", addSchedule);
  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", () => showTab(tab.dataset.tab));
  }
}

async function boot() {
  wire();
  setPanel(true);
  try {
    await loadScripts();
    await loadSpaces({ createIfEmpty: true });
  } catch (error) {
    $("#stage-hint").textContent = `加载失败：${error.message}`;
  }
}

boot();
