# Roadmap

Work planned for Doc-Bot, most useful first. Each item ships with tests and any README changes it needs.

## Next

- [ ] **Token usage.** Add up the tokens used per run and show them in the run summary.

## Later

- [ ] **Parallel writing.** Document several modules at once, with a configurable limit.
- [ ] **Links between pages.** Link module names in the overview to their Confluence pages.
- [ ] **Real data in the dashboard.** Save a JSON report for each run and have `frontend/` read it instead of `mock-data.js`.
- [ ] **Markdown output.** Publish to a `docs/` folder for teams that don't use Confluence.

## Done

- [x] Dry-run name clashes: pages whose titles slug to the same filename get a short title hash suffix instead of overwriting each other
- [x] Oversized files: a file larger than the request budget is split at line breaks and summarized in parts
- [x] Stale pages: pages for deleted or renamed modules get a `docbot-outdated` label
- [x] Plan mode: `--plan` lists modules and estimated requests without credentials
- [x] Clear errors for invalid integer inputs
- [x] Confluence retries for dropped connections and date-style `Retry-After` headers
- [x] One failed module no longer stops the run
