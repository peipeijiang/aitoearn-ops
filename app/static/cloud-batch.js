const labels = { queued: "待执行", running: "运行中", done: "已完成", failed: "失败", canceled: "已取消" };
const verificationLabels = { queued: labels.queued, running: labels.running, succeeded: "成功", failed: labels.failed, canceled: labels.canceled };
const verificationPath = "/browser-check-batches";
const maxVerificationSpaces = 10;

export function wireCloudBatch({ spaces, filterWorkspaces, escapeHtml, statusText, api, newRequestId, dateLabel }) {
  const byId = (id) => document.getElementById(id);
  const dialog = byId("cloud-batch-dialog");
  const form = byId("cloud-batch-form");
  const search = byId("cloud-batch-search");
  const status = byId("cloud-batch-status");
  const all = byId("cloud-batch-all");
  const options = byId("cloud-batch-options");
  const submit = byId("cloud-batch-submit");
  const history = byId("cloud-batch-list");
  const simulation = byId("cloud-batch-simulation");
  const verification = byId("browser-check-batches");
  const verificationHistory = byId("browser-check-batch-list");
  const newSimulation = byId("new-cloud-batch");
  const newVerification = byId("new-browser-check-batch");
  const refresh = byId("refresh-browser-check-batches");
  const retryList = byId("retry-browser-check-list");
  const resolveRequest = byId("resolve-browser-check-request");
  const listError = byId("browser-check-list-error");
  const actionError = byId("browser-check-action-error");
  const formError = byId("browser-check-form-error");
  const inputs = form.querySelectorAll("[data-batch-inputs]");
  const selected = new Set();
  const batches = [];
  let timer;
  const activeBatches = new Set();
  let enabled = false;
  let verifiedBatches = [];
  let listRequest;
  let sending = false;
  let pending;
  const pendingKey = "cloud:browser-check-request:" + document.baseURI;
  try { pending = JSON.parse(sessionStorage.getItem(pendingKey)); } catch {}

  const visible = () => filterWorkspaces(spaces(), search.value, status.value);
  const chosen = () => spaces().filter((space) => selected.has(space.id));
  const duration = () => ({
    minutes: form.elements.minutes.valueAsNumber,
    seconds: form.elements.seconds.valueAsNumber,
  });
  const parameters = () => ({
    ...duration(),
    template: form.elements.template.value,
    templateName: form.elements.template.selectedOptions[0].textContent,
  });
  const configLabel = ({ minutes, seconds, templateName }) => templateName + " · 会话 " + minutes + " 分钟 · 模拟 " + seconds + " 秒";
  const verificationDuration = ({ minutes, seconds }) => "会话 " + minutes + " 分钟 · 观察 " + seconds + " 秒";

  function notice(host, message = "") {
    host.textContent = message;
    host.hidden = !message;
  }

  function updatePreview() {
    const matches = visible();
    const count = matches.filter((space) => selected.has(space.id)).length;
    const selection = chosen();
    all.disabled = !matches.length;
    all.checked = count > 0 && count === matches.length;
    all.indeterminate = count > 0 && count < matches.length;
    const unavailable = selection.filter((space) => ["starting", "stopping"].includes(space.status)).length;
    byId("cloud-batch-selected").textContent = "已选 " + selection.length + " 个 · 会话状态切换中 " + unavailable + " 个";
    const recoveringCreate = enabled && pending?.action === "create";
    for (const fieldset of inputs) fieldset.disabled = recoveringCreate;
    const valid = !form.querySelector(":invalid");
    const tooMany = enabled && selection.length > maxVerificationSpaces;
    const config = recoveringCreate ? pending.body : duration();
    byId("cloud-batch-preview").textContent = tooMany ? "每批最多可验证 " + maxVerificationSpaces + " 个工作区。" : valid
      ? (recoveringCreate ? config.space_ids.length : selection.length) + " 个工作区 · "
        + (enabled ? verificationDuration(config) : configLabel(parameters()))
      : (enabled ? "请填写有效的会话时长和观察时长。" : "请填写有效的运行时长和模拟耗时。");
    submit.textContent = recoveringCreate ? "核实请求结果" : enabled ? "开始浏览器验证" : "运行本地模拟";
    submit.disabled = enabled && (sending || (pending && !recoveringCreate))
      || (!recoveringCreate && (!selection.length || !valid || tooMany));
  }

  function renderOptions() {
    const matches = visible();
    options.replaceChildren(...matches.map((space) => {
      const row = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = selected.has(space.id);
      checkbox.onchange = () => {
        if (checkbox.checked) selected.add(space.id);
        else selected.delete(space.id);
        updatePreview();
      };
      const handle = String(space.account_handle || space.handle || "").replace(/^@+/, "");
      row.append(checkbox, " " + space.name + (handle ? " · @" + handle : "") + " · " + (statusText[space.status] || "待验证"));
      return row;
    }));
    if (!matches.length) options.textContent = "没有匹配的工作区。";
    updatePreview();
  }

  function renderHistory() {
    history.replaceChildren(...batches.map((batch) => batch.view));
    if (!batches.length) history.textContent = "当前页面还没有模拟批次。";
  }

  function syncText(element, text) {
    if (element.textContent !== text) element.textContent = text;
  }

  function renderVerification() {
    const signature = JSON.stringify(verifiedBatches);
    if (verificationHistory.dataset.signature !== signature) {
      const focused = verificationHistory.contains(document.activeElement) ? document.activeElement : null;
      const openRows = new Set([...verificationHistory.querySelectorAll("details[open]")]
        .map((item) => item.closest("article").dataset.batchId + ":" + item.dataset.spaceId));
      const articles = verifiedBatches.map((batch) => {
        const record = document.createElement("article");
        record.className = "cloud-batch-record";
        record.dataset.batchId = batch.id;
        record.innerHTML = '<div class="cloud-task-head"><h3>浏览器验证批次</h3><div></div></div>'
          + '<p class="muted"></p><p class="cloud-batch-summary" role="status"></p><div class="cloud-batch-results"></div>';
        record.querySelector(".muted").textContent = dateLabel(batch.created_at) + " · " + verificationDuration(batch);
        const counts = Object.fromEntries(Object.keys(verificationLabels).map((key) => [key, 0]));
        for (const row of batch.rows) {
          if (Object.hasOwn(counts, row.status)) counts[row.status]++;
          const detail = document.createElement("details");
          detail.dataset.spaceId = row.space_id;
          detail.dataset.status = row.status;
          detail.dataset.attempt = row.attempt;
          detail.open = Boolean(row.error) || openRows.has(batch.id + ":" + row.space_id);
          const title = document.createElement("summary");
          title.textContent = (row.name || row.space_id) + " · " + (verificationLabels[row.status] || row.status)
            + " · 尝试 " + row.attempt;
          const times = document.createElement("p");
          times.textContent = "开始 " + dateLabel(row.started_at) + " · 结束 " + dateLabel(row.finished_at);
          detail.append(title, times);
          if (row.error) {
            const error = document.createElement("p");
            error.className = "form-error";
            error.textContent = row.error;
            detail.append(error);
          }
          record.querySelector(".cloud-batch-results").append(detail);
        }
        record.querySelector(".cloud-batch-summary").textContent = Object.entries(counts)
          .map(([key, count]) => verificationLabels[key] + " " + count).join(" · ");
        const active = counts.queued || counts.running;
        const action = active ? "cancel" : counts.failed ? "retry" : null;
        if (action) {
          const control = document.createElement("button");
          control.type = "button";
          control.className = "btn ghost";
          control.dataset.batchAction = action;
          control.textContent = action === "cancel" ? "取消批次" : "重试批次";
          control.onclick = () => send({ action, batchId: batch.id,
            ...(action === "retry" ? { body: { request_id: newRequestId() } } : {}) });
          record.querySelector(".cloud-task-head > div").append(control);
        }
        return record;
      });
      verificationHistory.replaceChildren(...articles);
      if (!articles.length) verificationHistory.textContent = "还没有浏览器验证批次。";
      verificationHistory.dataset.signature = signature;
      if (focused) {
        const record = articles.find((item) => item.dataset.batchId === focused.closest("article")?.dataset.batchId);
        const spaceId = focused.closest("details")?.dataset.spaceId;
        const nextFocus = spaceId ? [...(record?.querySelectorAll("details") || [])]
          .find((item) => item.dataset.spaceId === spaceId)?.querySelector("summary") : record?.querySelector("button");
        (nextFocus || refresh).focus({ preventScroll: true });
      }
    }
    updateControls();
  }

  function updateControls() {
    newSimulation.disabled = !spaces().length;
    newVerification.disabled = !spaces().length || sending || Boolean(pending);
    resolveRequest.hidden = !enabled || !pending;
    resolveRequest.disabled = sending;
    refresh.disabled = retryList.disabled = Boolean(listRequest) || sending;
    for (const control of verificationHistory.querySelectorAll("[data-batch-action]")) {
      control.disabled = sending || Boolean(pending);
    }
    if (dialog.open) updatePreview();
  }

  function loadVerification() {
    if (listRequest || sending) return;
    listRequest = api(verificationPath, "GET", undefined, AbortSignal.timeout(10000)).then((payload) => {
      if (typeof payload?.enabled !== "boolean" || (payload.enabled && !Array.isArray(payload.batches))) {
        throw new Error("服务器返回了无效的验证批次列表。");
      }
      if (dialog.open && enabled !== payload.enabled) dialog.close();
      enabled = payload.enabled;
      verification.hidden = !enabled;
      simulation.hidden = enabled;
      byId("cloud-batch-title").textContent = enabled ? "新建浏览器验证" : "新建批量模拟";
      byId("cloud-batch-template").hidden = form.elements.template.disabled = enabled;
      byId("cloud-batch-simulation-note").hidden = enabled;
      byId("cloud-batch-seconds-label").textContent = enabled ? "观察时长（秒）" : "模拟耗时（秒）";
      notice(listError);
      retryList.hidden = true;
      if (enabled) {
        verifiedBatches = payload.batches;
        renderVerification();
        if (pending && !sending) notice(actionError, "请求结果待确认。请点击「核实请求结果」。");
      } else notice(actionError);
    }).catch((error) => {
      if (!enabled && error.status === 404) return;
      notice(listError, "读取浏览器验证批次失败：" + error.message);
      retryList.hidden = enabled;
    }).finally(() => {
      listRequest = undefined;
      updateControls();
    });
    updateControls();
  }

  function rememberRequest(request) {
    pending = request;
    try {
      if (request) sessionStorage.setItem(pendingKey, JSON.stringify(request));
      else sessionStorage.removeItem(pendingKey);
    } catch {}
  }

  async function send(request) {
    if (!enabled || sending || (pending && pending !== request)) return;
    const { action, batchId, body } = request;
    const creating = action === "create";
    const errorHost = creating && dialog.open ? formError : actionError;
    const trigger = document.activeElement;
    rememberRequest(request);
    sending = true;
    if (creating && dialog.open) form.inert = true;
    notice(actionError);
    notice(formError);
    updateControls();
    try {
      await listRequest;
      if (!enabled) {
        rememberRequest(null);
        return;
      }
      const path = creating ? verificationPath : verificationPath + "/" + encodeURIComponent(batchId) + "/" + action;
      const result = await api(path, "POST", body, AbortSignal.timeout(15000));
      const batch = result?.batch;
      if (batch?.id == null || !Array.isArray(batch.rows)) throw new Error("服务器返回了无效的验证批次。");
      rememberRequest(null);
      if (verifiedBatches.some((item) => item.id === batch.id)) {
        verifiedBatches = verifiedBatches.map((item) => item.id === batch.id ? batch : item);
      } else verifiedBatches = [batch, ...verifiedBatches];
      if (creating && dialog.open) dialog.close();
      renderVerification();
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        rememberRequest(null);
        notice(errorHost, error.message);
      } else {
        const message = "请求结果待确认。请点击「核实请求结果」。";
        notice(errorHost, message);
        notice(actionError, message);
      }
    } finally {
      sending = false;
      form.inert = false;
      updateControls();
      if (creating && dialog.open) submit.focus();
      else if (enabled) {
        const record = [...verificationHistory.children].find((item) => item.dataset.batchId === String(batchId));
        const next = (pending && resolveRequest) || (creating ? newVerification : record?.querySelector("button")) || refresh;
        if (document.activeElement === document.body || document.activeElement === trigger) next.focus({ preventScroll: true });
      }
    }
  }

  function updateBatch(batch, now = Date.now()) {
    const elapsed = now - batch.started;
    const counts = Object.fromEntries(Object.keys(labels).map((key) => [key, 0]));
    for (const [index, row] of batch.rows.entries()) {
      if (row.state !== "canceled") {
        if (elapsed >= batch.config.seconds * 1000) {
          row.state = batch.config.template === "partial" && index === 0 ? "failed" : "done";
        } else row.state = elapsed < 1000 ? "queued" : "running";
      }
      counts[row.state]++;
      syncText(row.result, labels[row.state] + ({
        failed: " · 模拟状态检查失败", done: " · 模拟状态检查通过", canceled: " · 操作者已取消",
      }[row.state] || ""));
    }
    syncText(batch.summary, Object.entries(counts).map(([key, count]) => labels[key] + " " + count).join(" · "));
    batch.cancel.disabled = !(counts.queued || counts.running);
    return !batch.cancel.disabled;
  }

  function tick() {
    const now = Date.now();
    for (const batch of activeBatches) {
      if (!updateBatch(batch, now)) activeBatches.delete(batch);
    }
    if (!activeBatches.size) {
      clearInterval(timer);
      timer = undefined;
    }
  }

  newSimulation.onclick = newVerification.onclick = () => {
    form.reset();
    search.value = "";
    status.value = "";
    selected.clear();
    notice(formError);
    renderOptions();
    dialog.showModal();
  };
  refresh.onclick = retryList.onclick = loadVerification;
  resolveRequest.onclick = () => { if (pending) send(pending); };
  dialog.addEventListener("cancel", (event) => {
    if (form.inert) event.preventDefault();
  });
  search.oninput = renderOptions;
  status.onchange = renderOptions;
  all.onchange = () => {
    for (const space of visible()) {
      if (all.checked) selected.add(space.id);
      else selected.delete(space.id);
    }
    renderOptions();
  };
  form.elements.minutes.oninput = updatePreview;
  form.elements.seconds.oninput = updatePreview;
  form.elements.template.onchange = updatePreview;
  form.onsubmit = (event) => {
    event.preventDefault();
    if (!dialog.open || submit.disabled) return;
    if (enabled && pending) {
      if (pending.action === "create") send(pending);
      return;
    }
    const selection = chosen();
    if (!selection.length || !form.reportValidity()) return;
    if (enabled) {
      send({ action: "create", body: { request_id: newRequestId(), space_ids: selection.map((space) => space.id), ...duration() } });
      return;
    }
    const config = parameters();
    const view = document.createElement("article");
    view.className = "cloud-batch-record";
    view.innerHTML = '<div class="cloud-task-head"><h3>模拟批次 ' + (batches.length + 1) + '</h3>'
      + '<button type="button" class="btn ghost">取消批次</button></div><p class="muted">' + escapeHtml(configLabel(config))
      + '</p><p class="cloud-batch-summary" role="status"></p><div class="cloud-batch-results"></div>';
    const batch = {
      view, config, started: Date.now(), summary: view.querySelector("[role=status]"), cancel: view.querySelector("button"),
      rows: selection.map((space) => {
        const row = document.createElement("details");
        const title = document.createElement("summary");
        const result = document.createElement("p");
        title.textContent = space.name;
        row.append(title, result);
        view.querySelector(".cloud-batch-results").append(row);
        return { state: "queued", result };
      }),
    };
    batch.cancel.onclick = () => {
      updateBatch(batch);
      for (const row of batch.rows) if (["queued", "running"].includes(row.state)) row.state = "canceled";
      tick();
    };
    batches.unshift(batch);
    activeBatches.add(batch);
    dialog.close();
    renderHistory();
    tick();
    timer ??= setInterval(tick, 250);
  };
  renderHistory();
  loadVerification();
  setInterval(() => {
    if (enabled && !document.hidden && !verification.closest("[role=tabpanel]").hidden) loadVerification();
  }, 2000);
  return { updateWorkspaces: updateControls };
}
