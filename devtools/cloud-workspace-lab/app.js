'use strict';

const $ = id => document.getElementById(id);
const pad = n => String(n).padStart(2, '0');
const storageKey = 'cloud-workspace-lab:v1:' + location.pathname;
const workspaceIds = [1, 2, 3, 4, 5, 6];
const workspaceStates = ['running', 'stopped', 'starting', 'failed'];
const statusLabels = {
  running: '运行中',
  stopped: '已停止',
  starting: '启动中',
  failed: '失败',
  pending: '待执行',
  done: '已完成',
  cancelled: '已取消',
};
const templates = ['本地页面健康检查', '本地界面回归测试'];
const outcomes = {
  passed: { status: 'done', result: '本地示例检查通过' },
  timeout: { status: 'failed', result: '模拟连接超时' },
  insufficient: { status: 'failed', result: '模拟资源不足' },
  cancelled: { status: 'cancelled', result: '操作员取消' },
};
const phaseResults = {
  pending: { status: 'pending', result: '等待本地示例事件' },
  running: { status: 'running', result: '正在读取本地示例事件' },
};

const workspaceName = id => '示例工作区 ' + pad(id);
const accountName = id => 'demo-user-' + pad(id);
const badge = status =>   '<span class="badge ' + status + '"><i></i>' + statusLabels[status] + '</span>';

// The stored model contains only synthetic IDs, local display states and timestamps.
// Names and the read-only network labels are regenerated from the fixed fixture.
let state;
let draft = null;
let openDetail = null;
let toastUntil = 0;

function initialState(now) {
  return {
    workspaces: workspaceIds.map((id, index) => {
      const status = ['running', 'running', 'stopped', 'starting', 'failed', 'stopped'][index];
      const readyAt = status === 'starting' ? now + 3500 : null;
      const expiry = status === 'running'
        ? now + (id === 2 ? 28 : 46) * 60000
        : readyAt === null ? null : readyAt + 60 * 60000;
      return { id, status, minutes: 60, readyAt, expiry };
    }),
    batches: [{
      number: 1,
      template: 0,
      minutes: 20,
      taskMinutes: 3,
      createdAt: now - 60 * 60000,
      phase: 'settled',
      rows: [
        { id: 1, outcome: 'passed', session: 'running', remaining: 1200 },
        { id: 2, outcome: 'timeout', session: 'running', remaining: 1200 },
        { id: 3, outcome: 'cancelled', session: 'stopped', remaining: 0 },
      ],
    }],
    activeBatch: 1,
    selected: [],
    view: 'card',
    tab: 'browser',
    query: '',
    filter: '',
  };
}

function integer(value, min, max) {
  return Number.isSafeInteger(value) && value >= min && value <= max;
}

function timestamp(value) {
  return integer(value, 0, 8640000000000000);
}

function validWorkspace(w, index) {
  if (!w || w.id !== workspaceIds[index] || !workspaceStates.includes(w.status)
      || !integer(w.minutes, 5, 360)) return false;
  if (w.status === 'starting') {
    return timestamp(w.readyAt) && timestamp(w.expiry) && w.expiry > w.readyAt;
  }
  if (w.status === 'running') return w.readyAt === null && timestamp(w.expiry);
  return w.readyAt === null && w.expiry === null;
}

function validBatch(b) {
  return b && integer(b.number, 1, Number.MAX_SAFE_INTEGER - 1)
    && integer(b.template, 0, templates.length - 1)
    && integer(b.minutes, 5, 360) && integer(b.taskMinutes, 1, b.minutes)
    && timestamp(b.createdAt) && ['pending', 'running', 'settled'].includes(b.phase)
    && Array.isArray(b.rows) && b.rows.length > 0
    && new Set(b.rows.map(r => r?.id)).size === b.rows.length
    && b.rows.every(r => r && workspaceIds.includes(r.id)
      && Object.hasOwn(outcomes, r.outcome) && workspaceStates.includes(r.session)
      && integer(r.remaining, 0, 360 * 60));
}

function validState(value) {
  return value && Array.isArray(value.workspaces) && value.workspaces.length === workspaceIds.length
    && value.workspaces.every(validWorkspace)
    && Array.isArray(value.batches) && value.batches.length > 0 && value.batches.every(validBatch)
    && new Set(value.batches.map(b => b.number)).size === value.batches.length
    && value.batches.some(b => b.number === value.activeBatch)
    && Array.isArray(value.selected) && value.selected.every(id => workspaceIds.includes(id))
    && new Set(value.selected).size === value.selected.length
    && ['card', 'list'].includes(value.view) && ['browser', 'tasks'].includes(value.tab)
    && typeof value.query === 'string' && ['', ...workspaceStates].includes(value.filter);
}

function load() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (validState(saved)) return saved;
  } catch {
    // Some browsers disable storage for local files. The fixture still works in memory.
  }
  return initialState(Date.now());
}

function save() {
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(state));
  } catch {
    // Storage is optional for this standalone test page.
  }
}

const find = id => state.workspaces.find(w => w.id === id);
const batchId = batch => 'T-' + String(batch.number).padStart(3, '0');
const selected = id => state.selected.includes(id);
const secondsLeft = (w, now = Date.now()) => Math.max(0, Math.ceil((w.expiry - now) / 1000));

function time(seconds) {
  return pad(Math.floor(seconds / 60)) + ':' + pad(seconds % 60);
}

function duration(w, now = Date.now()) {
  if (w.status === 'running') return time(secondsLeft(w, now));
  if (w.status === 'starting') return '计划 ' + ((w.expiry - w.readyAt) / 60000) + ' 分钟';
  return '—';
}

function stop(w, status = 'stopped') {
  w.status = status;
  w.readyAt = null;
  w.expiry = null;
}

function reconcile(now = Date.now()) {
  let workspacesChanged = false;
  let batchesChanged = false;
  for (const w of state.workspaces) {
    if (w.status === 'starting' && w.readyAt <= now) {
      if (w.id === 5) {
        stop(w, 'failed');
      } else {
        w.status = 'running';
        w.readyAt = null;
      }
      workspacesChanged = true;
    }
    if (w.status === 'running' && w.expiry <= now) {
      stop(w);
      workspacesChanged = true;
    }
  }
  for (const b of state.batches) {
    if (b.phase === 'settled') continue;
    const elapsed = now - b.createdAt;
    const next = elapsed >= 2100 ? 'settled' : elapsed >= 600 ? 'running' : b.phase;
    if (next !== b.phase) {
      b.phase = next;
      batchesChanged = true;
    }
  }
  return { workspacesChanged, batchesChanged };
}

function reset() {
  closeDialog();
  toastUntil = 0;
  $('toast').hidden = true;
  state = initialState(Date.now());
  restoreControls();
  save();
  render();
}

function tick() {
  const now = Date.now();
  const { workspacesChanged, batchesChanged } = reconcile(now);
  if (workspacesChanged || batchesChanged) {
    save();
    render();
    if (draft?.step === 1) wizardChoices();
    if (openDetail && batchesChanged) renderDetail();
  }
  document.querySelectorAll('[data-time]').forEach(el => {
    el.textContent = duration(find(Number(el.dataset.time)), now);
  });
  if (toastUntil && now >= toastUntil) {
    $('toast').hidden = true;
    toastUntil = 0;
  }
}

function update() {
  reconcile();
  save();
  render();
}

function filtered(query = state.query, filter = state.filter) {
  const q = query.trim().toLowerCase();
  return state.workspaces.filter(w => {
    const label = (workspaceName(w.id) + ' ' + accountName(w.id)).toLowerCase();
    return (!q || label.includes(q)) && (!filter || w.status === filter);
  });
}

function renderMetrics() {
  const count = status => state.workspaces.filter(w => w.status === status).length;
  const metrics = [
    ['工作区总数', state.workspaces.length, '全部合成数据'],
    ['运行中', count('running'), '模拟会话'],
    ['启动中', count('starting'), '等待模拟就绪'],
    ['待处理', count('failed'), '模拟异常'],
  ];
  $('metrics').innerHTML = metrics.map(([label, value, tip]) =>     '<div class="metric"><small>' + label + '</small><b>' + value + '</b><em>' + tip + '</em></div>'
  ).join('');
}

function networkLabels(id) {
  return {
    endpoint: 'HTTP · proxy-' + pad(id) + '.example.invalid:443',
    relay: id % 2 ? 'HTTP · relay.example.invalid:8080' : null,
  };
}

function currentTask(id) {
  const batch = state.batches.find(b => b.phase !== 'settled' && b.rows.some(r => r.id === id));
  return batch ? templates[batch.template] : '—';
}

function renderWorkspace(w) {
  const id = w.id;
  const n = networkLabels(id);
  const running = w.status === 'running';
  const starting = w.status === 'starting';
  return `
    <article class="space ${selected(id) ? 'selected' : ''}">
      <div class="space-head">
        <input type="checkbox" data-select="${id}" aria-label="选择 ${workspaceName(id)}" ${selected(id) ? 'checked' : ''}>
        <div class="avatar">${pad(id)}</div>
        <div class="space-title"><h3>${workspaceName(id)}</h3><p>${accountName(id)}</p></div>
        ${badge(w.status)}
      </div>
      <dl class="fields">
        <div class="field"><dt>授权状态</dt><dd>${id === 5 ? '待授权 · 示例' : '已授权 · 示例'}</dd></div>
        <div class="field"><dt>剩余时间</dt><dd class="time" data-time="${id}">${duration(w)}</dd></div>
        <div class="field"><dt>当前任务</dt><dd>${currentTask(id)}</dd></div>
        <div class="field"><dt>资源占用</dt><dd>${running ? '模拟 CPU ' + (id === 2 ? 17 : 12) + '%' : '—'}</dd></div>
      </dl>
      <div class="network">
        <div class="line"><span class="label">外部代理</span><span>${n.endpoint}</span></div>
        <div class="line"><span class="label">中转代理</span><span>${n.relay || '未配置中转'}</span></div>
      </div>
      <div class="card-foot">
        <button data-setting="${id}">设置</button>
        <button data-preview="${id}">画面预览</button>
        <button class="quiet" data-single="${id}">${running || starting ? '模拟停止' : '模拟启动'}</button>
      </div>
    </article>`;
}

function renderSpaces() {
  const ws = filtered();
  const count = ws.filter(w => selected(w.id)).length;
  $('space-count').textContent = ws.length + ' 个';
  $('selected-count').textContent = '已选 ' + state.selected.length + ' 项';
  $('select-all').checked = ws.length > 0 && count === ws.length;
  $('select-all').indeterminate = count > 0 && count < ws.length;
  $('select-all').disabled = ws.length === 0;
  document.querySelectorAll('[data-action], #clear').forEach(b => b.disabled = !state.selected.length);
  document.querySelectorAll('[data-view]').forEach(b => {
    b.setAttribute('aria-pressed', String(state.view === b.dataset.view));
  });
  $('spaces').className = state.view === 'card' ? 'cards' : 'list';
  $('spaces').innerHTML = ws.map(renderWorkspace).join('')
    || '<div class="empty">没有符合筛选条件的工作区</div>';
}

function render() {
  renderMetrics();
  renderSpaces();
  renderBatches();
}

function restoreControls() {
  $('search').value = state.query;
  $('state-filter').value = state.filter;
  showTab(state.tab);
}

function showTab(next) {
  state.tab = next;
  document.querySelectorAll('[data-tab]').forEach(b => {
    b.setAttribute('aria-selected', String(b.dataset.tab === next));
  });
  $('browser').hidden = next !== 'browser';
  $('tasks').hidden = next !== 'tasks';
}

function toast(message) {
  $('toast').textContent = message;
  $('toast').hidden = false;
  toastUntil = Date.now() + 2500;
}

function dialog(title, body, foot) {
  $('modal-content').innerHTML = `
    <header class="dialog-head">
      <div><h2>${title}</h2><p class="mini">仅使用合成工作区与本地测试数据</p></div>
      <button class="quiet" data-close>关闭 ×</button>
    </header>
    <div class="dialog-body">${body}</div>
    <footer class="dialog-foot">${foot}</footer>`;
  if (!$('modal').open) $('modal').showModal();
}

function closeDialog() {
  draft = null;
  openDetail = null;
  if ($('modal').open) $('modal').close();
  $('modal-content').replaceChildren();
}

function settings(id) {
  const w = find(id);
  const n = networkLabels(id);
  dialog('工作区设置 · ' + workspaceName(id), `
    <div class="form-grid">
      <div class="form-panel">
        <h3>外部代理</h3>
        <p>合成标签（只读）<br><strong>${n.endpoint}</strong><br>认证状态：示例</p>
        <p>来源：本地合成数据</p>
      </div>
      <div class="form-panel">
        <h3>中转代理</h3>
        <p>${n.relay || '未配置中转'}</p><p>认证状态：${n.relay ? '示例' : '—'}</p>
      </div>
    </div>
    <div class="form-panel">
      <h3>会话设置</h3>
      <label>运行时长（分钟）<input id="minutes" type="number" min="5" max="360" value="${w.minutes}"></label>
      <p>时长用于下次模拟启动。当前倒计时保持不变。</p>
      <p>示例地址：${n.endpoint}<br>实测出口：未核验（模拟）<br>连接状态：未核验</p>
      <p id="input-error" class="error" role="alert"></p>
    </div>`,
  '<button data-close>取消</button><button class="primary" data-save-setting="' + id + '">保存时长</button>');
}

function minutesValue(id, min = 5, max = 360) {
  const n = Number($(id).value);
  if (!integer(n, min, max)) {
    $('input-error').textContent = '请输入 ' + min + '–' + max + ' 之间的整数分钟。';
    return null;
  }
  $('input-error').textContent = '';
  return n;
}

function workspaceChoices(ids) {
  return ids.map(id => `
    <div class="choice"><strong>${workspaceName(id)}</strong><span class="grow"></span>${badge(find(id).status)}</div>
  `).join('');
}

function simulate(action, ids) {
  if (!ids.length) return;
  const labels = { start: '模拟启动', stop: '模拟停止', restart: '模拟重启', duration: '设置时长' };
  const durationInput = action === 'stop' ? '' : `
    <div class="form-panel">
      <label>运行时长（分钟）<input id="minutes" type="number" value="${find(ids[0]).minutes}" min="5" max="360"></label>
      ${action === 'duration' ? '<p>下次模拟启动使用此时长。</p>' : ''}
    </div>`;
  dialog(labels[action] + ' · ' + ids.length + ' 个工作区', `
    <div class="notice">该操作只改变本地合成示例状态。</div>
    ${durationInput}${workspaceChoices(ids)}
    <p id="input-error" class="error" role="alert"></p>`,
  '<button data-close>取消</button><button class="primary" id="confirm-lifecycle">确认' + labels[action] + '</button>');
  $('confirm-lifecycle').onclick = () => {
    const n = action === 'stop' ? null : minutesValue('minutes');
    if (action !== 'stop' && n === null) return;
    const now = Date.now();
    reconcile(now);
    for (const id of ids) {
      const w = find(id);
      if (action === 'duration') {
        w.minutes = n;
      } else if (action === 'stop') {
        stop(w);
      } else if (action === 'restart' || !['running', 'starting'].includes(w.status)) {
        w.minutes = n;
        w.status = 'starting';
        w.readyAt = now + 900;
        w.expiry = w.readyAt + n * 60000;
      }
    }
    closeDialog();
    update();
    toast(action === 'start' || action === 'restart' ? '已更新模拟状态' : '示例配置已更新');
  };
}

function preview(id) {
  dialog('画面预览 · ' + workspaceName(id), `
    <div class="preview">
      <div><strong>Local test page</strong><p>本地页面占位预览</p><p>${badge(find(id).status)}</p></div>
    </div>
    <p class="mini">示例画面无真实远程连接。</p>`, '<button data-close>关闭</button>');
}

function rowResult(batch, row) {
  return batch.phase === 'settled' ? outcomes[row.outcome] : phaseResults[batch.phase];
}

function renderBatches() {
  $('batch-count').textContent = state.batches.length;
  const b = state.batches.find(x => x.number === state.activeBatch);
  const counts = { pending: 0, running: 0, done: 0, failed: 0, cancelled: 0 };
  for (const r of b.rows) counts[rowResult(b, r).status]++;
  const settled = counts.done + counts.failed + counts.cancelled;
  const pct = Math.round(settled / b.rows.length * 100);
  const history = state.batches.map(x => `
    <button class="batch-item" data-batch="${x.number}" aria-current="${x.number === b.number}">
      <strong>${batchId(x)} · ${templates[x.template]}</strong>
      <small>${new Date(x.createdAt).toLocaleString('zh-CN')} · ${x.rows.length} 个工作区</small>
    </button>`).join('');
  const overview = Object.entries(counts).map(([status, count]) => `
    <div><span class="muted">${statusLabels[status]}</span><strong>${count}</strong></div>`).join('');
  const rows = b.rows.map(r => {
    const { status, result } = rowResult(b, r);
    return `
      <div class="result-row">
        <div><strong>${workspaceName(r.id)}</strong><p>${accountName(r.id)}</p></div>
        ${badge(status)}<span>${result}</span><button data-result="${r.id}">详情</button>
      </div>`;
  }).join('');
  $('batches').innerHTML = `
    <aside class="batch-list"><h3>历史批次 <span class="muted">${state.batches.length} 条</span></h3>${history}</aside>
    <article class="panel">
      <div class="section-head">
        <div><h2>${templates[b.template]}</h2><p>${batchId(b)} · 模拟批次 · 会话 ${b.minutes} 分钟 / 测试 ${b.taskMinutes} 分钟</p></div>
        <span class="environment">本地模拟</span>
      </div>
      <div class="overview">${overview}</div>
      <progress class="progress" value="${pct}" max="100" aria-label="总体进度"></progress>
      <p class="mini">总体进度 ${settled} / ${b.rows.length} · ${pct}%</p>
      <h3 class="result-heading">工作区结果</h3>${rows}
    </article>`;
}

function newBatch(fromBrowser) {
  draft = {
    step: 1,
    ids: new Set(fromBrowser ? state.selected : []),
    minutes: 60,
    taskMinutes: 5,
    template: 0,
    query: '',
    filter: '',
  };
  wizard();
}

function wizard() {
  const d = draft;
  const steps = ['选择工作区', '会话设置', '测试设置', '确认'];
  let body = '<div class="steps">' + steps.map((s, i) => `
    <span class="${d.step === i + 1 ? 'active' : ''}">${i + 1} · ${s}</span>`).join('') + '</div>';
  if (d.step === 1) {
    body += `
      <div class="toolbar">
        <label class="search"><input id="wizard-search" placeholder="搜索示例工作区" aria-label="搜索测试工作区"></label>
        <select id="wizard-state" aria-label="筛选测试工作区">
          <option value="">全部状态</option>
          ${workspaceStates.map(s => '<option value="' + s + '">' + statusLabels[s] + '</option>').join('')}
        </select>
      </div>
      <div id="wizard-choices"></div>`;
  } else if (d.step === 2) {
    body += `
      <div class="form-grid">
        <div class="form-panel"><h3>会话时长</h3>
          <label>运行时长（分钟）<input type="number" id="session-minutes" min="5" max="360"></label>
        </div>
        <div class="form-panel"><h3>配置预览</h3><p>已选 ${d.ids.size} 个合成工作区<br>资源状态：本地模拟<br>当前配置仅供预览</p></div>
      </div>${workspaceChoices([...d.ids])}`;
  } else if (d.step === 3) {
    body += `
      <div class="form-grid">
        <div class="form-panel"><h3>测试模板</h3>
          <label>本地测试类型<select id="test-template">
            ${templates.map((t, index) => '<option value="' + index + '">' + t + '</option>').join('')}
          </select></label>
          <label>测试时长（分钟）<input id="task-minutes" type="number" min="1" max="${d.minutes}"></label>
        </div>
        <div class="form-panel"><h3>执行环境</h3><p>本地合成页面<br>模拟成功与失败响应<br>无外部平台连接</p></div>
      </div>`;
  } else {
    body += `
      <div class="notice">确认后生成本地模拟批次。</div>
      <dl class="summary">
        <dt>工作区</dt><dd>${[...d.ids].map(workspaceName).join('、')}</dd>
        <dt>会话时长</dt><dd>${d.minutes} 分钟</dd>
        <dt>测试时长</dt><dd>${d.taskMinutes} 分钟</dd>
        <dt>模板</dt><dd>${templates[d.template]}</dd>
        <dt>执行环境</dt><dd>本地模拟</dd>
      </dl>`;
  }
  body += '<p id="input-error" class="error" role="alert"></p>';
  dialog('新建批量维护测试', body, `
    <button data-close>取消</button>${d.step > 1 ? '<button id="prev-step">上一步</button>' : ''}
    <span class="grow"></span><button class="primary" id="next-step">${d.step === 4 ? '运行模拟测试' : '下一步'}</button>`);
  if (d.step === 1) {
    $('wizard-search').value = d.query;
    $('wizard-state').value = d.filter;
    $('wizard-search').oninput = e => { d.query = e.target.value; wizardChoices(); };
    $('wizard-state').onchange = e => { d.filter = e.target.value; wizardChoices(); };
    wizardChoices();
  } else if (d.step === 2) {
    $('session-minutes').value = d.minutes;
  } else if (d.step === 3) {
    $('test-template').value = d.template;
    $('task-minutes').value = d.taskMinutes;
  }
  if (d.step > 1) $('prev-step').onclick = () => {
    if (d.step === 2) d.minutes = $('session-minutes').value;
    if (d.step === 3) {
      d.template = Number($('test-template').value);
      d.taskMinutes = $('task-minutes').value;
    }
    d.step--;
    wizard();
  };
  $('next-step').onclick = () => {
    if (d.step === 1 && !d.ids.size) {
      $('input-error').textContent = '请选择至少一个工作区。';
      return;
    }
    if (d.step === 2) {
      const n = minutesValue('session-minutes');
      if (n === null) return;
      d.minutes = n;
    }
    if (d.step === 3) {
      const n = minutesValue('task-minutes', 1, d.minutes);
      if (n === null) return;
      d.taskMinutes = n;
      d.template = Number($('test-template').value);
    }
    if (d.step === 4) {
      runFixture(d);
      return;
    }
    d.step++;
    wizard();
  };
}

function wizardChoices() {
  const d = draft;
  const ws = filtered(d.query, d.filter);
  const count = ws.filter(w => d.ids.has(w.id)).length;
  $('wizard-choices').innerHTML = `
    <div class="choice">
      <label><input id="wizard-all" type="checkbox"> 全选当前结果</label><strong>${d.ids.size} 项已选</strong>
    </div>${ws.map(w => `
      <div class="choice">
        <label><input type="checkbox" data-wizard-select="${w.id}" ${d.ids.has(w.id) ? 'checked' : ''}>
          ${workspaceName(w.id)} <small> · ${accountName(w.id)}</small></label>${badge(w.status)}
      </div>`).join('') || '<div class="empty">没有符合筛选条件的工作区</div>'}`;
  $('wizard-all').checked = ws.length > 0 && count === ws.length;
  $('wizard-all').indeterminate = count > 0 && count < ws.length;
  $('wizard-all').disabled = ws.length === 0;
  $('wizard-all').onchange = e => {
    for (const w of ws) {
      if (e.target.checked) d.ids.add(w.id);
      else d.ids.delete(w.id);
    }
    wizardChoices();
  };
}

function runFixture(d) {
  const now = Date.now();
  reconcile(now);
  const batch = {
    number: Math.max(...state.batches.map(b => b.number)) + 1,
    template: d.template,
    minutes: d.minutes,
    taskMinutes: d.taskMinutes,
    createdAt: now,
    phase: 'pending',
    rows: [...d.ids].map(id => {
      const w = find(id);
      return {
        id,
        outcome: id === 5 ? 'insufficient' : 'passed',
        session: w.status,
        remaining: w.status === 'running' ? secondsLeft(w, now) : 0,
      };
    }),
  };
  state.batches.unshift(batch);
  state.activeBatch = batch.number;
  closeDialog();
  showTab('tasks');
  update();
}

function renderDetail() {
  const b = state.batches.find(x => x.number === openDetail.batch);
  const r = b.rows.find(x => x.id === openDetail.id);
  const { status, result } = rowResult(b, r);
  dialog('执行详情 · ' + workspaceName(r.id), `
    <div class="notice">记录来源：本地合成事件 · 会话数据为提交时快照</div>
    <dl class="summary">
      <dt>批次编号</dt><dd>${batchId(b)}</dd>
      <dt>测试状态</dt><dd>${badge(status)}</dd>
      <dt>提交时会话状态</dt><dd>${badge(r.session)}</dd>
      <dt>提交时剩余会话时间</dt><dd>${r.session === 'running' ? time(r.remaining) : '—'}</dd>
      <dt>结果</dt><dd>${result}</dd>
      <dt>记录时间</dt><dd>${new Date(b.createdAt).toLocaleString('zh-CN')}</dd>
    </dl>`, '<button data-close>返回</button>');
}

function setSelection(ids, checked) {
  const next = new Set(state.selected);
  for (const id of ids) {
    if (checked) next.add(id);
    else next.delete(id);
  }
  state.selected = [...next];
  save();
  renderSpaces();
}

document.addEventListener('click', e => {
  const button = e.target.closest('button');
  if (!button) return;
  const d = button.dataset;
  if (d.tab) {
    showTab(d.tab);
    update();
  } else if (d.view) {
    state.view = d.view;
    save();
    renderSpaces();
  } else if (d.action) {
    simulate(d.action, [...state.selected]);
  } else if (d.setting) {
    settings(Number(d.setting));
  } else if (d.preview) {
    preview(Number(d.preview));
  } else if (d.single) {
    const w = find(Number(d.single));
    simulate(['running', 'starting'].includes(w.status) ? 'stop' : 'start', [w.id]);
  } else if ('close' in d) {
    closeDialog();
  } else if (d.saveSetting) {
    const n = minutesValue('minutes');
    if (n !== null) {
      find(Number(d.saveSetting)).minutes = n;
      closeDialog();
      update();
      toast('时长已保存，原有配置已保留');
    }
  } else if (d.batch) {
    state.activeBatch = Number(d.batch);
    save();
    renderBatches();
  } else if (d.result) {
    openDetail = { batch: state.activeBatch, id: Number(d.result) };
    renderDetail();
  }
});

document.addEventListener('change', e => {
  const d = e.target.dataset;
  if (d.select) {
    setSelection([Number(d.select)], e.target.checked);
  } else if (d.wizardSelect && draft) {
    const id = Number(d.wizardSelect);
    if (e.target.checked) draft.ids.add(id);
    else draft.ids.delete(id);
    wizardChoices();
  }
});

$('modal').addEventListener('cancel', e => {
  e.preventDefault();
  closeDialog();
});
$('select-all').onchange = e => setSelection(filtered().map(w => w.id), e.target.checked);
$('search').oninput = e => {
  state.query = e.target.value;
  save();
  renderSpaces();
};
$('state-filter').onchange = e => {
  state.filter = e.target.value;
  save();
  renderSpaces();
};
$('clear').onclick = () => setSelection(state.selected, false);
$('start-from-browser').onclick = () => newBatch(true);
$('new-batch').onclick = () => newBatch(false);
$('reset').onclick = reset;

state = load();
restoreControls();
update();
setInterval(tick, 200);
