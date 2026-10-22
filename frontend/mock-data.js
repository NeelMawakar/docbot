// Mock data for the Doc-Bot dashboard. Replace with real run data later.
window.MOCK = {
  site: "neel-personal.atlassian.net",
  space: "DOCS",
  repos: [
    {
      name: "docbot",
      branch: "main",
      model: "claude-opus-5-5",
      effort: "medium",
      moduleDepth: 1,
      include: "",
      exclude: "tests/**",
      runs: [
        { id: 412, sha: "1276455", message: "Add Doc-Bot: Claude-written code docs published to Confluence", trigger: "push", status: "success", started: "2026-10-22T21:49:17Z", durationSec: 94, written: 4, skipped: 0, inputTokens: 61200, outputTokens: 14800 },
        { id: 409, sha: "9a1c0e2", message: "Tighten module prompt sections", trigger: "manual", status: "success", started: "2026-10-21T18:02:40Z", durationSec: 71, written: 2, skipped: 2, inputTokens: 33900, outputTokens: 8100 },
        { id: 407, sha: "c44b7f1", message: "Retry Confluence 429s with backoff", trigger: "push", status: "failed", started: "2026-10-21T16:40:05Z", durationSec: 12, written: 0, skipped: 0, inputTokens: 0, outputTokens: 0, error: "Space 'DOCS' not found, or the API token's account can't see it" },
        { id: 401, sha: "0be93d4", message: "Initial scanner and render", trigger: "push", status: "success", started: "2026-10-20T11:15:22Z", durationSec: 58, written: 3, skipped: 0, inputTokens: 28700, outputTokens: 7300 },
      ],
      pages: [
        {
          module: "(overview)", title: "docbot", status: "updated", files: 0, version: 4, updated: "2026-10-22T21:50:51Z",
          body: `
<h2>What this repo does</h2>
<p>Doc-Bot is a GitHub Action that reads a repository, has Claude write documentation for each module, and publishes it to Confluence Cloud on every push to <code>main</code>.</p>
<h2>Architecture</h2>
<ol>
  <li><code>scanner</code> lists tracked files and groups them into modules by folder.</li>
  <li><code>pipeline</code> hashes each module and skips the ones that match the stored hash.</li>
  <li><code>writer</code> asks Claude for a page per changed module, then the overview.</li>
  <li><code>render</code> converts Markdown to Confluence storage format, and <code>confluence</code> publishes it.</li>
</ol>
<h2>Module map</h2>
<table><thead><tr><th>Module</th><th>Purpose</th></tr></thead><tbody>
<tr><td><code>docbot</code></td><td>The Python package that runs the pipeline.</td></tr>
<tr><td><code>examples</code></td><td>A workflow other repos copy to use the action.</td></tr>
<tr><td>Top-level files</td><td>The composite action definition and packaging.</td></tr>
</tbody></table>
<h2>Getting started</h2>
<pre><code>pip install -e ".[dev]"
python -m docbot --repo-root . --dry-run</code></pre>`,
        },
        {
          module: "docbot", title: "docbot / docbot", status: "updated", files: 7, version: 3, updated: "2026-10-22T21:50:30Z",
          body: `
<h2>Purpose</h2>
<p>The core package. It scans a repository, asks Claude to document each module, and publishes the results to Confluence.</p>
<h2>Key components</h2>
<table><thead><tr><th>Name</th><th>Kind</th><th>Responsibility</th></tr></thead><tbody>
<tr><td><code>scan()</code></td><td>function</td><td>Lists files and groups them into <code>Module</code> objects.</td></tr>
<tr><td><code>Writer</code></td><td>class</td><td>Builds prompts and calls the Claude API.</td></tr>
<tr><td><code>Confluence</code></td><td>class</td><td>A thin client for the v2 REST API with retries.</td></tr>
<tr><td><code>run()</code></td><td>function</td><td>Runs scan → diff → write → publish.</td></tr>
</tbody></table>
<h2>Gotchas</h2>
<ul><li>A POST that returns 5xx is not retried, so a page is never created twice.</li></ul>`,
        },
        {
          module: "examples", title: "docbot / examples", status: "updated", files: 1, version: 2, updated: "2026-10-22T21:50:12Z",
          body: `<h2>Purpose</h2><p>Holds <code>consumer-workflow.yml</code>, the workflow other repositories copy to run Doc-Bot.</p>`,
        },
        {
          module: "(root)", title: "docbot / Top-level files", status: "updated", files: 4, version: 3, updated: "2026-10-22T21:49:58Z",
          body: `<h2>Purpose</h2><p>Packaging and the composite action definition in <code>action.yml</code>.</p>`,
        },
      ],
    },
    {
      name: "apartment-agent",
      branch: "main",
      model: "claude-opus-5-5",
      effort: "high",
      moduleDepth: 2,
      include: "src/**",
      exclude: "",
      runs: [
        { id: 88, sha: "e7f21aa", message: "Add transit-time filter", trigger: "push", status: "success", started: "2026-10-22T15:30:00Z", durationSec: 66, written: 2, skipped: 5, inputTokens: 40100, outputTokens: 9600 },
        { id: 85, sha: "31d0b9c", message: "Landlord messaging queue", trigger: "push", status: "running", started: "2026-10-22T22:05:00Z", durationSec: 0, written: 1, skipped: 3, inputTokens: 12000, outputTokens: 2900 },
      ],
      pages: [
        { module: "(overview)", title: "apartment-agent", status: "updated", files: 0, version: 6, updated: "2026-10-22T15:31:06Z", body: `<h2>What this repo does</h2><p>An agent that collects apartment listings, ranks them by budget and commute, and books viewings.</p>` },
        { module: "src/listings", title: "apartment-agent / src/listings", status: "unchanged", files: 9, version: 4, updated: "2026-10-19T10:02:11Z", body: `<h2>Purpose</h2><p>Fetches and normalizes listings from several sources into one <code>Listing</code> shape.</p>` },
        { module: "src/transit", title: "apartment-agent / src/transit", status: "updated", files: 5, version: 2, updated: "2026-10-22T15:30:48Z", body: `<h2>Purpose</h2><p>Computes door-to-door transit time from each listing to the user's work or campus address.</p>` },
        { module: "src/messaging", title: "apartment-agent / src/messaging", status: "writing", files: 6, version: 1, updated: "2026-10-22T22:05:40Z", body: `<p class="muted">Doc-Bot is writing this page.</p>` },
        { module: "src/scoring", title: "apartment-agent / src/scoring", status: "unchanged", files: 4, version: 3, updated: "2026-10-18T09:44:00Z", body: `<h2>Purpose</h2><p>Scores listings against the user's criteria and student reviews.</p>` },
      ],
    },
    {
      name: "portfolio-site",
      branch: "main",
      model: "claude-opus-5-5",
      effort: "low",
      moduleDepth: 1,
      include: "",
      exclude: "public/**",
      runs: [
        { id: 12, sha: "aa90f13", message: "Update projects section", trigger: "push", status: "success", started: "2026-10-17T20:11:00Z", durationSec: 31, written: 1, skipped: 2, inputTokens: 9100, outputTokens: 2200 },
      ],
      pages: [
        { module: "(overview)", title: "portfolio-site", status: "updated", files: 0, version: 2, updated: "2026-10-17T20:11:31Z", body: `<h2>What this repo does</h2><p>A personal portfolio site built with static HTML and a small build script.</p>` },
        { module: "src", title: "portfolio-site / src", status: "updated", files: 8, version: 2, updated: "2026-10-17T20:11:20Z", body: `<h2>Purpose</h2><p>Page templates and styles.</p>` },
        { module: "scripts", title: "portfolio-site / scripts", status: "unchanged", files: 2, version: 1, updated: "2026-10-10T08:00:00Z", body: `<h2>Purpose</h2><p>The build and deploy scripts.</p>` },
      ],
    },
  ],
};
