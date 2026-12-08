(() => {
  "use strict";

  const root = document.getElementById("report");
  const weekly = document.body.dataset.report === "weekly";
  const number = new Intl.NumberFormat("zh-CN");
  const decimal = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
  const fields = ["views", "likes", "comments", "shares"];
  const stages = {
    published: ["已实发", "positive"],
    queued: ["已入队", "neutral"],
    publishing: ["发布中", "neutral"],
    failed: ["失败", "negative"],
    canceled: ["已取消", "neutral"],
    unknown: ["待核对", "warning"],
  };
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
  const count = (value) => Number.isInteger(value) && value >= 0;
  const fmt = (value) => count(value) ? number.format(value) : "未返回";
  const percent = (part, whole) => whole ? `${(part / whole * 100).toFixed(2)}%` : "—";
  const dayKey = (date) => date.toISOString().slice(0, 10);
  const stageIs = (target) => (video) => video.stage === target;
  const hasViews = (video) => count(video.views);
  const publishedOnly = (videos) => videos.filter(stageIs("published"));
  const sumBy = (items, field) => items.reduce((sum, item) => sum + item[field], 0);
  const pill = (text, tone = "neutral") => text
    ? `<span class="tag ${tone}">${escape(text)}</span>` : "";

  function dates(period, snapshot) {
    const toDay = (value) => {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new Error("统计日期需采用 YYYY-MM-DD。");
      const date = new Date(`${value}T00:00:00Z`);
      if (!Number.isFinite(+date) || dayKey(date) !== value) throw new Error("统计日期无效。");
      return date;
    };
    const from = +toDay(period.start);
    const through = +toDay(period.end);
    const length = (through - from) / 86400000 + 1;
    if (length < 1 || length > 7) throw new Error("统计周期需为 1 至 7 天。");
    const dayList = Array.from({ length }, (_, i) => dayKey(new Date(from + i * 86400000)));
    const fmtLocal = new Intl.DateTimeFormat("zh-CN", {
      timeZone: period.timezone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", hourCycle: "h23",
    });
    const parseTime = (value) => {
      if (typeof value !== "string" || !/(?:Z|[+-]\d{2}:\d{2})$/.test(value) ||
          !Number.isFinite(Date.parse(value))) throw new Error("发布时间和快照时间需使用含时区的 ISO 8601。");
      return new Date(value);
    };
    const localParts = (date) => {
      const parts = Object.fromEntries(fmtLocal.formatToParts(date).map(({ type, value }) => [type, value]));
      return { day: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}` };
    };
    return { dayList, parseTime, localParts, capturedAt: parseTime(snapshot) };
  }

  function dataset(data) {
    if (!data.period?.timezone) throw new Error("请提供统计时区，例如 Asia/Shanghai。");
    const { dayList, parseTime, localParts, capturedAt } = dates(data.period, data.snapshot);
    const days = new Set(dayList);
    const accounts = new Map();
    for (const account of data.accounts) {
      if (!account.id || !account.name || accounts.has(account.id)) throw new Error("账号需具备唯一 ID 和名称。");
      accounts.set(account.id, account);
    }
    const videoIds = new Set();
    const videos = [];
    for (const video of data.videos) {
      if (!video.id || videoIds.has(video.id)) throw new Error("视频或任务记录需具备唯一 ID。");
      videoIds.add(video.id);
      if (!Object.hasOwn(stages, video.stage)) throw new Error("视频状态无效。");
      if (!accounts.has(video.account)) throw new Error("视频引用了账号列表中没有的 ID。");
      if (fields.some((field) => video[field] != null && !count(video[field]))) {
        throw new Error("作品指标需为非负整数或 null。");
      }
      const date = parseTime(video.date);
      const local = localParts(date);
      if (days.has(local.day)) videos.push({ ...video, date, ...local });
    }
    videos.sort((a, b) => a.date - b.date);
    const published = publishedOnly(videos);
    const measured = published.filter(hasViews);
    const age24 = published.filter((video) => capturedAt - video.date >= 86400000);
    const daily = dayList.map((day) => ({
      day,
      count: published.filter((video) => video.day === day).length,
      commits: data.engineering?.commitsByDay?.[day],
    }));
    const commits = daily.filter((entry) => count(entry.commits));
    const snapshot = localParts(capturedAt);
    return { accounts, videos, published, measured, age24, daily, commits, snapshot };
  }

  function rate(videos) {
    const paired = videos.filter((video) => video.views > 0 && count(video.likes));
    return percent(sumBy(paired, "likes"), sumBy(paired, "views"));
  }

  function aggregate(videos, field) {
    const measured = videos.filter((video) => count(video[field]));
    return measured.length ? sumBy(measured, field) : null;
  }

  function meta(label, value) {
    return `<div><dt>${escape(label)}</dt><dd>${escape(value)}</dd></div>`;
  }

  function hero(data, state) {
    const title = weekly ? "TikTok 矩阵与工程周报" : "TikTok 视频效果统计";
    const range = `${data.period.start} 至 ${data.period.end}`;
    const snapshot = `${state.snapshot.day} ${state.snapshot.time}`;
    const source = data.sources || "未填写";
    const label = [data.period.label, data.sample ? "演示数据" : "", "AiToEarn"].filter(Boolean).join(" · ");
    return `<header class="hero">
      <div><p class="hero-label">${escape(label)}</p><h1>${title}</h1><p>${escape(data.intro)}</p></div>
      <dl class="meta">
        ${meta("统计周期", range)}${meta("快照时间", snapshot)}
        ${meta("统计时区", data.period.timezone)}${meta("数据来源", source)}
      </dl>
    </header>`;
  }

  function metric(label, value, unit, sub, color) {
    return `<dl class="metric" style="--accent:${color}">
      <dt>${label}</dt><dd class="number">${value}<span class="unit">${unit}</span></dd>
      <dd class="sub">${sub}</dd>
    </dl>`;
  }

  function metrics(state) {
    const { published, measured, videos, accounts, age24, commits, daily } = state;
    const success = published.length;
    const failed = videos.filter(stageIs("failed")).length;
    const active = new Set(published.map((video) => video.account)).size;
    const missing = success - measured.length;
    const zero = measured.filter((video) => video.views === 0).length;
    const plays = aggregate(published, "views");
    const likes = aggregate(published, "likes");
    const sampleRate = `实发成功率 ${percent(success, success + failed)} · ${failed} 条失败`;
    const activeRate = `${accounts.size} 个账号 · ${active} 个本周实发`;
    const common = metric("成功实发", fmt(success), "条视频", sampleRate, "var(--blue)");
    const custom = weekly ? [
      metric("账号矩阵", fmt(active), "个实发账号", activeRate, "var(--green)"),
      metric("发布满 24 小时样本", rate(age24), "点赞率", `${age24.length} 条作品 · ${age24.filter(hasViews).length} 条返回播放数据`, "var(--indigo)"),
      metric("已采集工程提交", fmt(aggregate(commits, "commits")), "次提交", `采集 ${commits.length} / ${daily.length} 天`, "var(--amber)"),
    ] : [
      metric("累计播放", fmt(plays), "次播放", `${measured.length} 条有播放值 · ${zero} 条零播放 · ${missing} 条未返回`, "var(--indigo)"),
      metric("累计点赞", fmt(likes), "赞", `点赞率 ${rate(published)} · ${fmt(aggregate(published, "comments"))} 评 · ${fmt(aggregate(published, "shares"))} 转`, "var(--green)"),
      metric("账号覆盖", fmt(active), "个实发账号", activeRate, "var(--amber)"),
    ];
    return `<section class="summary" aria-label="核心指标">${common}${custom.join("")}</section>`;
  }

  function panel(title, body, note = "") {
    return `<section class="panel">
      <div class="panel-title"><h2>${title}</h2>${note ? `<p class="heading-note">${note}</p>` : ""}</div>
      ${body}
    </section>`;
  }

  function itemCards(items = [], box = "list-item", tone = "neutral") {
    return items.map((item) => `<article class="${box}">
      <div class="list-head"><h3>${escape(item.title)}</h3>${pill(item.tag, tone)}</div>
      <p>${escape(item.body)}</p>
    </article>`).join("") || '<p class="empty-state">暂无条目</p>';
  }

  function ranking(state) {
    const ranked = state.measured.filter((video) => video.views > 0).sort((a, b) => b.views - a.views).slice(0, 6);
    const avg = state.measured.length ? decimal.format(sumBy(state.measured, "views") / state.measured.length) : "未返回";
    const rows = ranked.map((video) => `<div class="rank-row">
      <div class="rank-title"><strong>${escape(video.title)}</strong><small>${escape(state.accounts.get(video.account).name)}</small></div>
      <div class="rail" aria-hidden="true"><b style="--extent:${video.views / ranked[0].views * 100}%"></b></div>
      <div class="measure">${fmt(video.views)} 播 · ${rate([video])}</div>
    </div>`).join("");
    const chart = ranked.length ? `<div class="rank">${rows}</div>` : '<p class="empty-state">本期暂无有播放样本</p>';
    return panel("作品播放排行与点赞率", chart, `有播放值样本均播 ${avg} · 最多 6 条`);
  }

  function cadence(state) {
    const max = Math.max(1, ...state.daily.flatMap((day) => [day.count, weekly && count(day.commits) ? day.commits : 0]));
    const bar = (value, kind, label) => {
      const known = count(value);
      const note = known ? fmt(value) : "—";
      return `<div class="column ${kind}${!known || value === 0 ? " empty" : ""}" style="--extent:${known ? value / max * 100 : 0}%" aria-label="${label}${known ? note : "未返回"}"><span aria-hidden="true">${note}</span></div>`;
    };
    const body = state.daily.map(({ day, count: shipped, commits }) => `<div class="day">
      <div class="daily-bars">${weekly ? bar(commits, "", "提交") : ""}${bar(shipped, "shipped", "实发")}</div>
      <time datetime="${day}">${day.slice(5)}</time>
    </div>`).join("");
    const legend = `<div class="legend">${weekly ? "<span><i></i>Git 提交</span>" : ""}<span><i style="--swatch:#0e8b67"></i>视频实发</span>${weekly ? "<span>— 未采集提交数据</span>" : ""}</div>`;
    return panel(weekly ? "工程交付与实发节奏" : "逐日实发节奏",
      `<div class="cadence" style="--days:${state.daily.length}">${body}</div>${legend}`);
  }

  function accountMatrix(state) {
    const cards = [...state.accounts.values()].map((account) => {
      const own = state.published.filter((video) => video.account === account.id);
      const plays = aggregate(own, "views");
      const title = account.state || "待核对";
      return `<article class="account">
        <div class="account-head"><h3>${escape(account.name)}</h3>${pill(title, account.state === "在线" ? "positive" : "neutral")}</div>
        <p>${escape(account.handle)}</p>
        <dl class="account-stats">
          ${meta("本周实发", fmt(own.length))}
          ${meta("累计播放", own.length ? fmt(plays) : "—")}
          ${weekly ? meta("总作品数", fmt(account.totalWorks)) : meta("点赞率", rate(own))}
        </dl>
        ${weekly ? `<p class="footnote">${fmt(account.followers)} 粉丝</p>` : ""}
      </article>`;
    }).join("");
    return panel("平台账号矩阵", cards ? `<div class="accounts">${cards}</div>` : '<p class="empty-state">暂无平台账号</p>',
      `${state.accounts.size} 个账号 · ${[...state.accounts.values()].filter((account) => account.state === "在线").length} 个在线`);
  }

  function ledger(state) {
    const rows = state.videos.map((video) => {
      const [stageLabel, tone] = stages[video.stage];
      const isPublished = video.stage === "published";
      const hasMetricGap = isPublished && fields.some((field) => !count(video[field]));
      const cell = (field) => isPublished ? fmt(video[field]) : "—";
      const note = video.note || (hasMetricGap ? "部分指标未返回" : "");
      return `<tr${hasMetricGap ? ' class="metric-missing"' : ""}>
        <td><time datetime="${video.date.toISOString()}">${video.day.slice(5)} ${video.time}</time></td>
        <td>${escape(state.accounts.get(video.account).name)}</td>
        <td><strong>${escape(video.title)}</strong><small>${escape(video.id)}</small></td>
        <td class="number-cell measure" aria-label="播放 ${cell("views")}">${cell("views")}</td>
        <td class="number-cell">${fields.slice(1).map(cell).join(" / ")}</td>
        <td class="number-cell measure">${isPublished ? rate([video]) : "—"}</td>
        <td>${pill(stageLabel, tone)}${note ? `<small>${escape(note)}</small>` : ""}</td>
      </tr>`;
    }).join("");
    const columns = ["时间", "账号", "作品标题 / ID", "播放", "赞 / 评 / 转", "点赞率", "状态"];
    const table = `<div class="table-wrap" tabindex="0" role="region" aria-label="发布台账表格">
      <table><thead><tr>${columns.map((name, index) => `<th scope="col"${index >= 3 && index <= 5 ? ' class="number-cell"' : ""}>${name}</th>`).join("")}</tr></thead>
      <tbody>${rows || '<tr><td colspan="7">本期暂无发布记录</td></tr>'}</tbody></table>
    </div>`;
    return panel("视频发布台账", table, `${state.videos.length} 条记录 · ${state.published.length} 条实发`);
  }

  function engineering(data) {
    const tools = (data.tools || []).map((tool) => `<p>${escape(tool)}</p>`).join("");
    const milestones = panel("工程里程碑", `<div class="list">${itemCards(data.milestones, "event", "positive")}</div>`);
    const capability = panel("本周使用的 MCP 能力", tools ? `<div class="tools">${tools}</div>` : '<p class="empty-state">暂无工具条目</p>');
    return `<div class="detail-side">${milestones}${capability}</div>`;
  }

  function footer(data) {
    const notes = data.notes || [
      { title: "发布与作品统计", body: "实发以平台确认状态为准。未返回指标保留缺失状态。" },
      { title: "点赞率", body: "对同时返回播放和点赞、播放大于零的作品，用总点赞除以总播放。" },
    ];
    return `<footer class="report-notes">${notes.map((note) =>
      `<div><h3>${escape(note.title)}</h3><p>${escape(note.body)}</p></div>`).join("")}</footer>`;
  }

  try {
    const data = JSON.parse(document.getElementById("report-data").textContent);
    const state = dataset(data);
    const included = weekly
      ? `<div class="layout detail">${ledger(state)}${engineering(data.engineering || {})}</div>
         <div class="bottom">${panel("风险与数据边界", `<div class="list">${itemCards(data.risks, "list-item", "warning")}</div>`)}
         ${panel("下周行动", `<div class="list">${itemCards(data.actions, "list-item", "positive")}</div>`)}</div>`
      : ledger(state);
    root.innerHTML = [
      hero(data, state),
      metrics(state),
      panel("本周要点", `<div class="briefs">${itemCards(data.insights, "brief", "positive")}</div>`),
      `<div class="layout charts">${ranking(state)}${cadence(state)}</div>`,
      accountMatrix(state),
      included,
      footer(data),
    ].join("");
  } catch (error) {
    const message = document.createElement("p");
    message.className = "error";
    message.setAttribute("role", "alert");
    message.textContent = `报表数据无法加载。请检查 report-data JSON 数据块。 ${error.message}`;
    root.replaceChildren(message);
  }
})();
