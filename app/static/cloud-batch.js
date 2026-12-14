const labels = { queued: "待执行", running: "运行中", done: "已完成", failed: "失败", canceled: "已取消" };

export function wireCloudBatch({ spaces, filterWorkspaces, escapeHtml, statusText }) {
  const byId = (id) => document.getElementById(id);
  const dialog = byId("cloud-batch-dialog");
  const form = byId("cloud-batch-form");
  const search = byId("cloud-batch-search");
  const status = byId("cloud-batch-status");
  const all = byId("cloud-batch-all");
  const options = byId("cloud-batch-options");
  const submit = byId("cloud-batch-submit");
  const history = byId("cloud-batch-list");
  const selected = new Set();
  const batches = [];
  let timer;
  const activeBatches = new Set();

  const visible = () => filterWorkspaces(spaces(), search.value, status.value);
  const chosen = () => spaces().filter((space) => selected.has(space.id));
  const parameters = () => ({
    minutes: form.elements.minutes.valueAsNumber,
    seconds: form.elements.seconds.valueAsNumber,
    template: form.elements.template.value,
    templateName: form.elements.template.selectedOptions[0].textContent,
  });
  const configLabel = ({ minutes, seconds, templateName }) => templateName + " · 会话 " + minutes + " 分钟 · 模拟 " + seconds + " 秒";

  function updatePreview() {
    const matches = visible();
    const count = matches.filter((space) => selected.has(space.id)).length;
    const selection = chosen();
    all.disabled = !matches.length;
    all.checked = count > 0 && count === matches.length;
    all.indeterminate = count > 0 && count < matches.length;
    const unavailable = selection.filter((space) => ["starting", "stopping"].includes(space.status)).length;
    byId("cloud-batch-selected").textContent = "已选 " + selection.length + " 个 · 会话状态切换中 " + unavailable + " 个";
    const valid = !form.querySelector(":invalid");
    byId("cloud-batch-preview").textContent = valid
      ? selection.length + " 个工作区 · " + configLabel(parameters())
      : "请填写有效的运行时长和模拟耗时。";
    submit.disabled = !selection.length || !valid;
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

  byId("new-cloud-batch").onclick = () => {
    form.reset();
    search.value = "";
    status.value = "";
    selected.clear();
    renderOptions();
    dialog.showModal();
  };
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
    const selection = chosen();
    if (!dialog.open || !selection.length || !form.reportValidity()) return;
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
}
