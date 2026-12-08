(async () => {
  // Real reports come from ?report=<file> (repeat it for several runs), or report.json next to
  // this page. Without any, the dashboard falls back to mock data.
  async function load() {
    const asked = new URLSearchParams(location.search).getAll("report");
    const urls = asked.length ? asked : ["report.json"];
    const reports = [];
    for (const u of urls) {
      try {
        const res = await fetch(u, { cache: "no-store" });
        if (!res.ok) continue;
        const json = await res.json();
        reports.push(...(Array.isArray(json) ? json : [json]));
      } catch (e) { /* missing or unreadable: skip it */ }
    }
    try {
      const real = window.DocbotReports.toData(reports);
      return real.repos.length ? real : window.MOCK;
    } catch (e) {
      return window.MOCK; // a malformed report must not blank the page
    }
  }
  const $ = (id) => document.getElementById(id);
  const data = await load();
  const live = !!data.live;
  document.querySelector(".mock-note").textContent = live ? "Showing run reports" : "Showing mock data";
  if (live) $("btn-run").disabled = $("btn-dry").disabled = true;
  // Claude Opus 5.5 list prices, USD per million tokens.
  const PRICE = { input: 4, output: 20 };

  const state = { repo: 0, tab: "runs", page: 0 };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const fmtTime = (iso) =>
    new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const fmtDuration = (s) => (s ? (s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`) : "—");
  const cost = (r) => (r.inputTokens * PRICE.input + r.outputTokens * PRICE.output) / 1e6;
  const fmtCost = (n) => (n ? `$${n.toFixed(2)}` : "—");
  const fmtTokens = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));
  const pill = (status) => `<span class="pill ${esc(status)}">${esc(status)}</span>`;

  function toast(msg) {
    const t = $("toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => (t.hidden = true), 3200);
  }

  const repo = () => data.repos[state.repo];

  function renderSidebar() {
    $("site").textContent = live ? data.site : `${data.site} · ${data.space}`;
    $("repo-list").innerHTML = data.repos
      .map((r, i) => {
        const last = r.runs[0];
        return `<button class="repo-btn" type="button" data-repo="${i}" aria-current="${i === state.repo}">
          <span>${esc(r.name)}</span>${last ? pill(last.status) : ""}</button>`;
      })
      .join("");
  }

  function renderHeader() {
    const r = repo();
    $("repo-title").textContent = r.name;
    $("repo-meta").textContent = [r.branch, r.model, `effort ${r.effort}`, `${r.pages.length} pages`].filter(Boolean).join(" · ");
    document.querySelectorAll(".tab").forEach((t) => t.setAttribute("aria-selected", t.dataset.tab === state.tab));
    ["runs", "pages", "settings"].forEach((v) => ($(`view-${v}`).hidden = v !== state.tab));
  }

  function renderRuns() {
    const r = repo();
    const done = r.runs.filter((x) => x.status === "success");
    const month = r.runs.reduce((sum, x) => sum + cost(x), 0);
    const lastOk = done[0];
    const spent = live && r.runs.every((x) => !x.inputTokens && !x.outputTokens);
    const stats = [
      ["Last successful run", lastOk ? fmtTime(lastOk.started) : "Never"],
      [live ? "Pages in last run" : "Pages in Confluence", r.pages.length],
      ["Runs shown", r.runs.length],
      ["Estimated spend", spent ? "—" : fmtCost(month)],
    ];
    const rows = r.runs
      .map(
        (x) => `<tr>
        <td>${pill(x.status)}</td>
        <td class="commit-msg"><div>${esc(x.message)}</div>
          <div class="mono muted">${esc(x.sha)} · ${esc(x.trigger)}</div>
          ${x.error ? `<div class="err">${esc(x.error)}</div>` : ""}</td>
        <td class="num">${x.written} / ${x.skipped}</td>
        <td class="num">${fmtTokens(x.inputTokens)} / ${fmtTokens(x.outputTokens)}</td>
        <td class="num">${fmtCost(cost(x))}</td>
        <td class="num">${fmtDuration(x.durationSec)}</td>
        <td class="num">${fmtTime(x.started)}</td>
      </tr>`
      )
      .join("");
    $("view-runs").innerHTML = `
      <div class="stats">${stats
        .map(([l, v]) => `<div class="stat"><div class="stat-label">${l}</div><div class="stat-value">${esc(v)}</div></div>`)
        .join("")}</div>
      <div class="panel table-wrap"><table class="grid">
        <thead><tr><th>Status</th><th>Commit</th><th class="num">Written / skipped</th>
        <th class="num">Tokens in / out</th><th class="num">Cost</th><th class="num">Duration</th><th class="num">Started</th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
  }

  function renderPages() {
    const r = repo();
    const p = r.pages[state.page] || r.pages[0];
    if (!p) { $("view-pages").innerHTML = '<div class="panel" style="padding:16px">The latest run published no pages.</div>'; return; }
    const list = r.pages
      .map(
        (pg, i) => `<button type="button" class="page-item ${i ? "child" : ""}" data-page="${i}" aria-current="${i === state.page}">
          <span class="name">${esc(i ? pg.title.split(" / ").slice(1).join(" / ") : pg.title)}</span>${pill(pg.status)}
          <span class="sub">${i ? `${pg.files} files · ` : "Overview · "}${live ? "" : `v${pg.version} · `}${fmtTime(pg.updated)}</span>
        </button>`
      )
      .join("");
    $("view-pages").innerHTML = `
      <div class="pages">
        <div class="panel page-list">${list}</div>
        <article class="panel">
          <div class="preview-head">
            <div class="preview-title">${esc(p.title)}</div>
            <span class="mono muted">${live ? "" : `version ${p.version}`}</span>
          </div>
          <div class="info-panel">Generated by Doc-Bot from ${esc(r.name)} at commit ${esc(r.runs[0]?.sha)}. Edits made in Confluence are overwritten on the next run.</div>
          <div class="doc">${p.body}</div>
        </article>
      </div>`;
  }

  function renderSettings() {
    const r = repo();
    const efforts = ["low", "medium", "high", "xhigh", "max"]
      .map((e) => `<option ${e === r.effort ? "selected" : ""}>${e}</option>`)
      .join("");
    $("view-settings").innerHTML = `
      <form class="panel" id="settings-form">
        <div class="settings">
          <div class="field"><label for="f-model">Model</label>
            <input id="f-model" value="${esc(r.model)}"><span class="hint">Claude model ID</span></div>
          <div class="field"><label for="f-effort">Effort</label>
            <select id="f-effort">${efforts}</select><span class="hint">Higher is more thorough and costs more</span></div>
          <div class="field"><label for="f-include">Include</label>
            <input id="f-include" value="${esc(r.include)}" placeholder="src/**, lib/**"><span class="hint">Leave empty to document everything</span></div>
          <div class="field"><label for="f-exclude">Exclude</label>
            <input id="f-exclude" value="${esc(r.exclude)}" placeholder="tests/**"><span class="hint">Added to the built-in skip list</span></div>
          <div class="field"><label for="f-depth">Module depth</label>
            <input id="f-depth" type="number" min="1" max="5" value="${r.moduleDepth}"><span class="hint">1 gives each top-level folder a page</span></div>
          <div class="field"><label for="f-space">Confluence space</label>
            <input id="f-space" value="${esc(data.space)}" disabled><span class="hint">Set as a repo variable in GitHub</span></div>
        </div>
        <div class="settings-foot"><button class="btn primary" type="submit">Save settings</button></div>
      </form>`;
    $("settings-form").addEventListener("submit", (e) => {
      e.preventDefault();
      if (live) { toast("Settings come from the workflow file. Edit it there."); return; }
      r.model = $("f-model").value.trim() || r.model;
      r.effort = $("f-effort").value;
      r.include = $("f-include").value.trim();
      r.exclude = $("f-exclude").value.trim();
      r.moduleDepth = Math.max(1, parseInt($("f-depth").value, 10) || 1);
      renderHeader();
      toast("Settings saved (mock data only, nothing was sent)");
    });
  }

  function render() {
    renderSidebar();
    renderHeader();
    renderRuns();
    renderPages();
    renderSettings();
  }

  // Simulates a workflow run so the dashboard can be exercised without a backend.
  function simulateRun(dry) {
    const r = repo();
    const run = {
      id: (r.runs[0]?.id || 0) + 1, sha: Math.random().toString(16).slice(2, 9),
      message: dry ? "Manual dry run" : "Manual run", trigger: "manual", status: "running",
      started: new Date().toISOString(), durationSec: 0, written: 0, skipped: 0, inputTokens: 0, outputTokens: 0,
    };
    r.runs.unshift(run);
    $("btn-run").disabled = $("btn-dry").disabled = true;
    state.tab = "runs";
    render();
    toast(dry ? "Dry run started. Pages will be built without publishing." : "Run started");
    setTimeout(() => {
      const changed = 1 + Math.floor(Math.random() * 2);
      Object.assign(run, {
        status: "success", durationSec: 40 + Math.floor(Math.random() * 40),
        written: changed, skipped: Math.max(0, r.pages.length - 1 - changed),
        inputTokens: 9000 * changed + 4000, outputTokens: 2400 * changed + 1500,
      });
      $("btn-run").disabled = $("btn-dry").disabled = false;
      render();
      toast(dry ? "Dry run finished. Nothing was published." : `Run finished. ${changed} page(s) updated.`);
    }, 2500);
  }

  document.addEventListener("click", (e) => {
    const repoBtn = e.target.closest("[data-repo]");
    if (repoBtn) { state.repo = +repoBtn.dataset.repo; state.page = 0; render(); return; }
    const tab = e.target.closest("[data-tab]");
    if (tab) { state.tab = tab.dataset.tab; renderHeader(); return; }
    const page = e.target.closest("[data-page]");
    if (page) { state.page = +page.dataset.page; renderPages(); }
  });
  $("btn-run").addEventListener("click", () => simulateRun(false));
  $("btn-dry").addEventListener("click", () => simulateRun(true));

  render();
})();
