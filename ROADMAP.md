# Roadmap

Work planned for Doc-Bot, most useful first. Each item ships with tests and any README changes it needs.

## Next


## Later


## Deeper work

## Done

- [x] Character references with thousands of digits (`&#999…;`) no longer crash page conversion; they are shown as text
- [x] Private keys and credential files (`*.pem`, `*.key`, `id_rsa`, `.npmrc`, `credentials.json`, Terraform state and similar) are excluded by default, so they never reach prompts or pages
- [x] Very long module paths no longer break a run: page titles are capped at 200 characters with a short hash so Confluence accepts them and dry-run file names fit

- [x] Pages no longer fail in Confluence when the Markdown converter leaks an internal placeholder character into image alt text
- [x] Links and images in Claude's prose keep only `http`, `https`, `mailto` and relative URLs, so a `javascript:` or `data:` link (for example from a prompt injected through repository text) never reaches a page
- [x] Raw HTML in Claude's prose (`List<String>`, `<br>`, `&nbsp;`) is escaped or converted, so Confluence no longer rejects pages as malformed XML
- [x] Symbolic links are skipped when scanning, so a link to a file outside the repository cannot leak its contents into prompts or pages
- [x] Pull request previews: `--preview` shows which pages a run would create, update or label outdated, and why (named files, interface changes, settings), without calling Claude or publishing
- [x] Documentation evaluation: `--evaluate` scores pages for coverage of public symbols and fact-check accuracy on a fixed sample repository, and `--compare` shows score changes between runs
- [x] TypeScript and JavaScript in the code graph: symbols, imports with path resolution, calls, diagrams, impact hashes, and a fact check that applies only Python rules to Python
- [x] Impact-aware updates: a page is regenerated when a module it imports changes its public interface, not only when its own files change
- [x] Fact checking: file paths, calls and signatures on a page are checked against the code graph, corrected once, and flagged on the page if still wrong
- [x] Architecture diagrams: the overview lists module dependencies and import cycles from the code graph, with a Mermaid diagram in Markdown output
- [x] Code graph: `--graph` prints Python symbols, imports and calls from `ast`; other languages plug in through `register_parser`
- [x] Markdown output: `output: markdown` writes pages to a `docs/` folder, with links and unchanged-module skipping
- [x] Links between pages: module names in the overview link to their Confluence pages
- [x] Real data in the dashboard: each run saves a JSON report that `frontend/` reads, falling back to mock data
- [x] Parallel writing: the `concurrency` input documents several modules at once; publishing stays sequential and ordered
- [x] Token usage: the run summary and console show Claude requests and tokens (input, output, cache read, cache write) for the run
- [x] Dry-run name clashes: pages whose titles slug to the same filename get a short title hash suffix instead of overwriting each other
- [x] Oversized files: a file larger than the request budget is split at line breaks and summarized in parts
- [x] Stale pages: pages for deleted or renamed modules get a `docbot-outdated` label
- [x] Plan mode: `--plan` lists modules and estimated requests without credentials
- [x] Clear errors for invalid integer inputs
- [x] Confluence retries for dropped connections and date-style `Retry-After` headers
- [x] One failed module no longer stops the run
