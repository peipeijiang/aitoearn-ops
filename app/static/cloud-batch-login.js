const fields = {
  account: ["账号", "账号", 160],
  password: ["密码", "", 200],
  totp: ["2FA", "可选", 400],
  relay: ["中转代理", "留空不添加中转", 300],
  exit: ["出口代理", "host:port:用户名:密码", 320],
  protocol: ["协议", "", 0],
};
const keys = Object.keys(fields);
const secretFields = ["password", "totp", "relay", "exit"];
const maxRows = 50;
const endpoint = "/batch-login";
const activeStates = new Set(["pending", "waiting", "awaiting_review"]);

function exitValue(value) {
  return value.trim().replace(/^(?:https?|socks5h?):\/\//i, "");
}

function validTotp(value) {
  let secret = value;
  if (/^otpauth:\/\//i.test(value)) {
    let url;
    try { url = new URL(value); } catch { return false; }
    if (url.hostname !== "totp") return false;
    secret = url.searchParams.get("secret") || "";
    for (const [key, fallback, min, max] of [["digits", "6", 1, 10], ["period", "30", 15, 120]]) {
      const parameter = (url.searchParams.get(key) || fallback).trim();
      if (!/^[+-]?\d+$/.test(parameter) || +parameter < min || +parameter > max) return false;
    }
    if (!/^(SHA1|SHA256|SHA512)$/i.test(url.searchParams.get("algorithm") || "SHA1")) return false;
  }
  const normalized = secret.replace(/[\s-]+/g, "").replace(/=+$/, "");
  return /^[A-Z2-7]+$/i.test(normalized) && [0, 2, 4, 5, 7].includes(normalized.length % 8);
}

function validRelay(value) {
  if (!value.includes(":")) return true; // Configured node names are resolved by the server.
  if (value.includes("://")) {
    const match = value.match(/^(?:https?|socks5h?):\/\/(?:[^/\s@]+@)?(?:\[[\da-f:]+\]|[\w.-]+):(\d{1,5})\/?$/i);
    return Boolean(match && +match[1] >= 1 && +match[1] <= 65535);
  }
  const match = value.match(/^[\w.-]+:(\d{1,5})(?::[^:\s]+:[^\s]+)?$/);
  return Boolean(match && +match[1] >= 1 && +match[1] <= 65535);
}

function validate(row) {
  const values = row.values;
  const exit = exitValue(values.exit);
  const address = exit.match(/^([\w.-]+):(\d{1,5}):[^:\s]+:[^\s]+$/);
  const validExit = address && +address[2] >= 1 && +address[2] <= 65535;
  const errors = {};
  for (const key of keys) {
    const max = fields[key][2];
    if (max && values[key].length > max) errors[key] = "最多 " + max + " 个字符";
  }
  if (!values.account.trim()) errors.account ||= "请填写账号";
  if (!values.password) errors.password ||= "请填写密码";
  if (!validExit) errors.exit ||= "请输入有效的出口代理（主机:端口:用户名:密码）";
  if (!validRelay(values.relay.trim())) errors.relay ||= "请检查中转代理地址、端口及认证格式";
  if (values.totp.trim() && !validTotp(values.totp.trim())) errors.totp ||= "请输入有效的 Base32 或 otpauth 密钥";
  if (!["socks5", "http"].includes(values.protocol)) errors.protocol = "请选择 socks5 或 http";
  if (row.rejection?.field && keys.includes(row.rejection.field)) errors[row.rejection.field] ||= row.rejection.error;
  return { errors, duplicateKey: validExit ? exit.toLowerCase() : "" };
}

function parsePastedRows(text) {
  const input = String(text || "").trim() ? String(text).replace(/^\uFEFF/, "") : "";
  if (!input) return [];
  const delimiter = input.includes("\t") ? "\t" : ",";
  const records = [];
  let record = [], value = "", quoted = false;
  function endRecord() {
    record.push(value);
    if (record.some((cell) => cell.trim())) records.push(record);
    record = [];
    value = "";
  }
  for (let i = 0; i < input.length; i += 1) {
    const char = input[i];
    if (char === '"' && quoted && input[i + 1] === '"') { value += '"'; i += 1; }
    else if (char === '"' && (quoted || !value)) quoted = !quoted;
    else if (!quoted && char === delimiter) { record.push(value); value = ""; }
    else if (!quoted && (char === "\n" || char === "\r")) {
      endRecord();
      if (char === "\r" && input[i + 1] === "\n") i += 1;
    } else value += char;
  }
  if (quoted) throw new Error("粘贴内容有未闭合的引号，请检查 CSV 格式。");
  endRecord();
  return records;
}

function el(tag, className = "", text = "") {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

export function wireBatchLogin({ api, rootApi, refresh, newId }) {
  const $ = (id) => document.getElementById(id);
  const screen = $("batch-screen");
  const tbody = $("batch-table").tBodies[0];
  const note = $("batch-note");
  const error = $("batch-error");
  const submit = $("batch-submit");
  const retry = $("batch-retry");
  const check = $("batch-check");
  const pasteInput = $("batch-paste-input");
  const rows = [];
  let busy = false;
  let attempt = null;
  let pollTimer;
  let polling = false;

  function notice(host, message = "") {
    host.textContent = message;
    host.hidden = !message;
  }

  const locked = (row) => Boolean(row.taskId || row.pending);
  const blank = (row) => !locked(row) && !row.rejection && !keys.some((key) => key !== "protocol" && row.values[key].trim())
    && row.values.protocol === "socks5";
  const sync = (row) => {
    for (const key of keys) row.inputs[key].value = row.values[key];
  };

  function addRow() {
    const row = {
      id: newId(), values: { account: "", password: "", totp: "", relay: "", exit: "", protocol: "socks5" },
      tr: el("tr"), inputs: {}, index: el("td", "batch-index"), state: el("span", "row-state"),
      copy: el("div", "row-state-copy"), hints: el("div", "batch-hints"), delete: el("button", "quiet-button batch-delete", "删除"),
      link: el("a", "batch-task-link", "查看任务"),
    };
    row.tr.append(row.index);
    for (const [key, [, placeholder]] of Object.entries(fields)) {
      const cell = el("td");
      const input = el(key === "protocol" ? "select" : "input", key === "protocol" ? "batch-select" : "batch-input");
      if (key === "protocol") {
        for (const protocol of ["socks5", "http"]) input.add(new Option(protocol, protocol));
      } else {
        input.type = secretFields.includes(key) ? "password" : "text";
        input.autocomplete = input.type === "password" ? "new-password" : "off";
        input.spellcheck = false;
        input.placeholder = placeholder;
      }
      input.addEventListener(key === "protocol" ? "change" : "input", () => {
        row.values[key] = input.value;
        if (row.rejection?.field === key || !row.rejection?.field) {
          if (row.rejection) row.rejection.field = "";
        }
        notice(error);
        render();
      });
      if (secretFields.includes(key)) {
        const wrap = el("div", "secret-field");
        const reveal = el("button", "reveal-button", "显示");
        reveal.type = "button";
        reveal.setAttribute("aria-pressed", "false");
        reveal.addEventListener("click", () => {
          const shown = input.type === "password";
          input.type = shown ? "text" : "password";
          reveal.textContent = shown ? "隐藏" : "显示";
          reveal.setAttribute("aria-pressed", String(shown));
          render();
          input.focus({ preventScroll: true });
        });
        wrap.append(input, reveal);
        cell.append(wrap);
      } else cell.append(input);
      row.inputs[key] = input;
      if (key === "exit") cell.append(row.hints);
      row.tr.append(cell);
    }
    const status = el("td", "batch-state");
    row.copy.id = "batch-row-message-" + row.id;
    row.link.target = "_blank";
    row.link.rel = "noopener";
    row.link.hidden = true;
    status.append(row.state, row.copy, row.link);
    const action = el("td", "batch-actions");
    row.delete.type = "button";
    row.delete.addEventListener("click", () => {
      if (busy || row.pending) return;
      const index = rows.indexOf(row);
      rows.splice(index, 1);
      row.tr.remove();
      if (!rows.length) addRow();
      notice(error);
      render();
      const next = rows[Math.min(index, rows.length - 1)];
      (next.inputs.account.disabled ? next.delete : next.inputs.account).focus();
    });
    action.append(row.delete);
    row.tr.append(status, action);
    sync(row);
    rows.push(row);
    tbody.append(row.tr);
    return row;
  }

  function render() {
    const duplicates = new Map();
    const summary = { ready: [], invalid: [], empty: 0, queued: 0, pending: 0 };
    for (const row of rows) {
      row.validation = blank(row) || locked(row) ? null : validate(row);
      const key = row.validation?.duplicateKey;
      if (key) {
        if (!duplicates.has(key)) duplicates.set(key, []);
        duplicates.get(key).push(row);
      }
    }
    for (const [index, row] of rows.entries()) {
      const number = index + 1;
      const issue = row.validation?.errors || {};
      const firstIssue = keys.find((key) => issue[key]);
      let kind = "empty", label = "待填", copy = "";
      if (row.taskId) {
        summary.queued += 1;
        const labels = { completed: "登录成功", waiting: "登录中", awaiting_review: "待确认授权", failed: "登录失败", expired: "任务已过期", canceled: "任务已取消" };
        kind = ["failed", "expired", "canceled"].includes(row.taskStatus) ? "failed" : "done";
        label = labels[row.taskStatus] || "已入队";
        if (row.tunnelFailed) copy = "代理隧道未建立，浏览器尚未打开授权页。";
      } else if (row.pending) {
        summary.pending += 1;
        kind = busy ? "busy" : "pending";
        label = busy ? "正在核实…" : "待确认";
        copy = busy ? "" : "核实入队结果后再重试";
      } else if (firstIssue) {
        summary.invalid.push({ row, key: firstIssue });
        kind = "error";
        label = "校验错误";
        copy = fields[firstIssue][0] + " · " + issue[firstIssue];
      } else if (row.validation) {
        summary.ready.push(row);
        kind = row.rejection ? "failed" : "ready";
        label = row.rejection ? "未入队" : "就绪";
        copy = row.rejection?.error || "";
      } else summary.empty += 1;
      row.index.textContent = number;
      row.tr.dataset.state = kind;
      row.state.dataset.state = kind;
      row.state.textContent = label;
      row.copy.textContent = copy;
      row.link.hidden = !row.taskId;
      if (row.taskId) {
        const url = new URL("./", document.baseURI);
        url.searchParams.set("authorization_task", row.taskId);
        row.link.href = url.href;
      }
      row.delete.disabled = busy || Boolean(row.pending);
      row.delete.setAttribute("aria-label", "删除第 " + number + " 行");
      const hint = Object.entries(issue).map(([key, message]) => el("div", "row-hint error", fields[key][0] + " · " + message));
      const peer = duplicates.get(row.validation?.duplicateKey)?.find((candidate) => candidate !== row);
      if (peer) hint.push(el("div", "row-hint warn", "与第 " + (rows.indexOf(peer) + 1) + " 行使用同一出口（允许）"));
      row.hints.replaceChildren(...hint);
      for (const key of keys) {
        const input = row.inputs[key];
        const label = "第 " + number + " 行" + fields[key][0];
        input.setAttribute("aria-label", label);
        input.disabled = busy || locked(row);
        input.setAttribute("aria-invalid", String(Boolean(issue[key])));
        if (issue[key]) input.setAttribute("aria-describedby", row.copy.id);
        else input.removeAttribute("aria-describedby");
        const reveal = input.parentElement.querySelector(".reveal-button");
        if (reveal) {
          reveal.disabled = input.disabled;
          reveal.setAttribute("aria-label", reveal.textContent + label);
        }
      }
    }
    $("batch-legend").textContent = "已填 " + (rows.length - summary.empty) + " 行 · 就绪 " + summary.ready.length
      + " · 错误 " + summary.invalid.length + " · 已入队 " + summary.queued + " · 待确认 " + summary.pending + " · 空白 " + summary.empty;
    submit.textContent = "提交 " + summary.ready.length + " 行";
    submit.disabled = busy || Boolean(attempt) || !(summary.ready.length || summary.invalid.length);
    retry.hidden = !summary.ready.some((row) => row.rejection);
    retry.disabled = busy || Boolean(attempt);
    check.hidden = !attempt;
    check.disabled = busy;
    for (const id of ["batch-add", "batch-paste", "batch-paste-apply", "batch-paste-input", "batch-validate", "batch-close"]) $(id).disabled = busy;
    $("batch-add").disabled ||= rows.length >= maxRows;
    screen.setAttribute("aria-busy", String(busy));
    return summary;
  }

  function paste(text) {
    if (busy || screen.hidden) return false;
    let records;
    try { records = parsePastedRows(text); }
    catch (failure) { notice(error, failure.message); return false; }
    if (!records.length) { notice(note, "没有可填入的内容。"); return false; }
    if (records.some((cells) => cells.length > keys.length)) {
      notice(error, "表格列数超过 6 列，请检查粘贴格式。");
      return false;
    }
    const empty = rows.filter(blank);
    if (rows.length - empty.length + records.length > maxRows) {
      notice(error, "表格最多 50 行。请先删除多余行或分批提交。");
      return false;
    }
    for (const [index, cells] of records.entries()) {
      const row = empty[index] || addRow();
      keys.forEach((key, column) => {
        const value = cells[column] || "";
        row.values[key] = key === "password" ? value : key === "protocol" ? value.trim().toLowerCase() || "socks5" : value.trim();
      });
      sync(row);
    }
    notice(error);
    notice(note, "已填入 " + records.length + " 行。");
    render();
    return true;
  }

  function focusError(issue) {
    issue.row.inputs[issue.key].focus();
    notice(error, "第 " + (rows.indexOf(issue.row) + 1) + " 行有误，请检查" + fields[issue.key][0] + "。");
  }

  function rowPayload(row) {
    const { account, password, totp, relay, exit, protocol } = row.values;
    return { row_id: row.id, account: account.trim(), password, totp: totp.trim(), relay: relay.trim(), exit: exitValue(exit), protocol };
  }

  function applyReceipt(result) {
    const items = new Map();
    for (const item of Array.isArray(result?.items) ? result.items : []) {
      if (!item || typeof item.row_id !== "string") continue;
      items.set(item.row_id, items.has(item.row_id) ? null : item);
    }
    let queued = 0;
    for (const row of attempt.rows) {
      if (!row.pending) continue;
      const item = items.get(row.id);
      if (item?.status === "queued" && typeof item.task_id === "string" && item.task_id) {
        row.pending = false;
        row.taskId = item.task_id;
        for (const key of secretFields) {
          row.values[key] = "";
          row.inputs[key].type = "password";
          const reveal = row.inputs[key].parentElement.querySelector(".reveal-button");
          reveal.textContent = "显示";
          reveal.setAttribute("aria-pressed", "false");
        }
        sync(row);
        queued += 1;
      } else if (item?.status === "failed") {
        row.pending = false;
        row.rejection = { error: item.error || "服务端未受理该行", field: item.field };
      }
    }
    if (attempt.rows.some((row) => !row.pending)) attempt.payload = null;
    if (queued) {
      schedulePoll();
      void refresh().catch(() => {});
    }
    const pending = attempt.rows.filter((row) => row.pending).length;
    if (pending) notice(error, "还有 " + pending + " 行待确认。请核实原提交结果。");
    else {
      const failed = attempt.rows.filter((row) => row.rejection).length;
      notice(note, (attempt.rows.length - failed) + " 行已入队" + (failed ? "，" + failed + " 行未入队。" : "。"));
      attempt = null;
    }
  }

  function batchApi(path, method, payload) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    return api(path, method, payload, controller.signal).finally(() => clearTimeout(timeout));
  }

  function send() {
    return batchApi(endpoint, "POST", attempt.payload);
  }

  async function submitRows(onlyFailed = false) {
    if (busy || attempt) return;
    const summary = render();
    if (summary.invalid.length) return focusError(summary.invalid[0]);
    const selected = onlyFailed ? summary.ready.filter((row) => row.rejection) : summary.ready;
    if (!selected.length) return;
    const id = newId();
    const payload = { submission_id: id, rows: selected.map(rowPayload) };
    attempt = { id, rows: selected, payload };
    for (const row of selected) { row.pending = true; row.rejection = null; }
    busy = true;
    notice(note);
    notice(error);
    render();
    try { applyReceipt(await send()); }
    catch { notice(error, "提交结果待确认。请核实原提交结果。"); }
    finally {
      busy = false;
      const current = render();
      if (current.invalid.length) focusError(current.invalid[0]);
    }
  }

  async function checkReceipt() {
    if (busy || !attempt) return;
    busy = true;
    notice(error);
    render();
    try {
      let receipt;
      try { receipt = await batchApi(endpoint + "/submissions/" + attempt.id, "GET"); }
      catch (failure) {
        if (failure.status !== 404 || !attempt.payload) throw failure;
        receipt = await send();
      }
      applyReceipt(receipt);
    } catch { notice(error, "暂时无法核实，请稍后再试。"); }
    finally { busy = false; render(); }
  }

  function schedulePoll() {
    clearTimeout(pollTimer);
    if (screen.hidden || polling || !rows.some((row) => row.taskId && (!row.taskStatus || activeStates.has(row.taskStatus)))) return;
    pollTimer = setTimeout(async () => {
      polling = true;
      try {
        const { items } = await rootApi("authorization-tasks");
        const tasks = new Map(items.map((item) => [item.id, item]));
        for (const row of rows) {
          const task = tasks.get(row.taskId);
          if (!task) continue;
          row.taskStatus = task.status;
          row.tunnelFailed = task.status === "failed" && task.attention_reason?.includes("ERR_TUNNEL_CONNECTION_FAILED");
        }
        render();
      } catch { /* Keep the last confirmed state while the task list is unavailable. */ }
      finally { polling = false; schedulePoll(); }
    }, 3000);
  }

  $("batch-login").onclick = () => {
    $("cloud-tab-browsers").click();
    if (!rows.length) addRow();
    screen.hidden = false;
    render();
    schedulePoll();
    screen.scrollIntoView({ behavior: "smooth", block: "start" });
    rows.find((row) => !locked(row))?.inputs.account.focus({ preventScroll: true });
  };
  $("batch-close").onclick = () => {
    screen.hidden = true;
    clearTimeout(pollTimer);
    pasteInput.value = "";
    $("batch-paste-box").hidden = true;
    $("batch-login").focus();
  };
  $("batch-add").onclick = () => {
    if (busy || rows.length >= maxRows) return;
    const row = addRow();
    render();
    row.inputs.account.focus();
  };
  submit.onclick = () => submitRows();
  retry.onclick = () => submitRows(true);
  check.onclick = checkReceipt;
  $("batch-validate").onclick = () => {
    const summary = render();
    if (summary.invalid.length) focusError(summary.invalid[0]);
    else notice(note, summary.ready.length ? summary.ready.length + " 行可提交。" : "还没有可提交的行。");
  };
  $("batch-paste").onclick = async () => {
    try { paste(await navigator.clipboard.readText()); }
    catch {
      if (busy || screen.hidden) return;
      $("batch-paste-box").hidden = false;
      pasteInput.focus();
      notice(note, "请粘贴到输入框，再点「填入表格」。");
    }
  };
  $("batch-paste-apply").onclick = () => {
    if (!paste(pasteInput.value)) return;
    pasteInput.value = "";
    $("batch-paste-box").hidden = true;
  };
  screen.addEventListener("paste", (event) => {
    if (event.target === pasteInput) return;
    const text = event.clipboardData?.getData("text/plain") || "";
    if (!/[\t\r\n]/.test(text)) return;
    event.preventDefault();
    paste(text);
  });
}
