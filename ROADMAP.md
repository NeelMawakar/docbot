# Roadmap

Work planned for Doc-Bot, most useful first. Each item ships with tests and any README changes it needs.

## Next

- [ ] **Plan mode.** `--plan` lists each module, its file count and the estimated number of Claude requests, without calling Claude or needing an API key.
- [ ] **Stale pages.** When a module is deleted or renamed, its Confluence page stays behind. Detect these pages and label them as outdated. Never delete a page, and never touch one without `docbot-state`.
- [ ] **Oversized files.** A single file larger than the per-request budget is sent whole. Split it across requests.
- [ ] **Dry-run name clashes.** Modules such as `a-b` and `a/b` produce the same dry-run filename, so one overwrites the other.
- [ ] **Token usage.** Add up the tokens used per run and show them in the run summary.

## Later

- [ ] **Parallel writing.** Document several modules at once, with a configurable limit.
- [ ] **Links between pages.** Link module names in the overview to their Confluence pages.
- [ ] **Real data in the dashboard.** Save a JSON report for each run and have `frontend/` read it instead of `mock-data.js`.
- [ ] **Markdown output.** Publish to a `docs/` folder for teams that don't use Confluence.

## Done

- [x] Clear errors for invalid integer inputs
- [x] Confluence retries for dropped connections and date-style `Retry-After` headers
- [x] One failed module no longer stops the run
