// Run by tests/test_report.py: checks frontend/reports.js against a sample report file.
const assert = require("assert");
const fs = require("fs");
const { toData } = require("../frontend/reports.js");

const data = toData(JSON.parse(fs.readFileSync(process.argv[2], "utf8")));
assert.strictEqual(data.repos.length, 1, "unknown objects are ignored; same repo is merged");
const r = data.repos[0];
assert.deepStrictEqual(r.runs.map((x) => x.started), ["2026-01-02T00:00:00Z", "2025-12-31T00:00:00Z"]);
assert.strictEqual(r.runs[0].error, "lib: declined");
assert.strictEqual(r.runs[0].inputTokens, 10);
assert.strictEqual(r.exclude, "x/");
assert.deepStrictEqual(r.pages.map((p) => p.status), ["unchanged", "failed"]);
assert.ok(r.pages[1].body.includes("&lt;b&gt;"), "summary is escaped");
assert.ok(!r.pages[1].body.includes("javascript:"), "non-http links are dropped");
assert.ok(r.pages[0].body.includes("No summary"));
assert.strictEqual(toData([]).repos.length, 0);
// Malformed but versioned reports must not throw.
const bad = { version: 1, repo: "b", started: "2026-01-01T00:00:00Z", pages: "no", include: "a", failed: 3 };
assert.doesNotThrow(() => toData([bad]));
assert.strictEqual(toData([bad]).repos[0].pages.length, 0);
assert.strictEqual(toData([{ ...bad, started: "bad" }]).repos.length, 0, "bad dates are rejected");
console.log("ok");
