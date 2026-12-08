// Turns Doc-Bot JSON run reports (see docbot/report.py) into the shape the dashboard draws.
(function (root) {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const STATUS = { written: "updated", unchanged: "unchanged", failed: "failed" };

  const arr = (v) => (Array.isArray(v) ? v : []);

  function isReport(r) {
    return !!r && typeof r === "object" && r.version === 1 && typeof r.repo === "string" && typeof r.started === "string" && !Number.isNaN(Date.parse(r.started));
  }

  function pageBody(p) {
    const summary = p.summary ? `<p>${esc(p.summary)}</p>` : "<p>No summary was saved for this page.</p>";
    const link = /^https?:\/\//.test(p.url || "") ? `<p><a href="${esc(p.url)}" target="_blank" rel="noopener">Open in Confluence</a></p>` : "";
    return summary + link;
  }

  // Reports for the same repo become one entry; the newest report supplies pages and settings.
  function toData(reports) {
    const valid = reports.filter(isReport);
    const byRepo = new Map();
    for (const r of valid) {
      if (!byRepo.has(r.repo)) byRepo.set(r.repo, []);
      byRepo.get(r.repo).push(r);
    }
    const repos = [];
    for (const [name, list] of byRepo) {
      list.sort((a, b) => Date.parse(b.started) - Date.parse(a.started));
      const latest = list[0];
      repos.push({
        name,
        branch: "",
        model: latest.model,
        effort: latest.effort,
        moduleDepth: latest.module_depth,
        include: arr(latest.include).join(", "),
        exclude: arr(latest.exclude).join(", "),
        runs: list.map((r, i) => ({
          id: list.length - i,
          sha: r.commit || "—",
          message: r.dry_run ? "Dry run" : "Run",
          trigger: "action",
          status: r.status,
          started: r.started,
          durationSec: r.duration_sec,
          written: r.written,
          skipped: r.skipped,
          inputTokens: r.usage?.input_tokens || 0,
          outputTokens: r.usage?.output_tokens || 0,
          error: r.error || Object.entries(r.failed && typeof r.failed === "object" ? r.failed : {}).map(([m, why]) => `${m}: ${why}`).join("; "),
        })),
        pages: arr(latest.pages).map((p) => ({
          module: p.module,
          title: p.title,
          status: STATUS[p.status] || p.status,
          files: p.files,
          version: "—",
          updated: latest.started,
          body: pageBody(p),
        })),
      });
    }
    return { site: valid[0]?.space ? `space ${valid[0].space}` : "", space: valid[0]?.space || "", repos, live: true };
  }

  const api = { toData, isReport };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.DocbotReports = api;
})(typeof window !== "undefined" ? window : globalThis);
