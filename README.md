# Doc-Bot

Doc-Bot keeps your code documentation in Confluence up to date without anyone writing it by hand. On every push to `main`, a GitHub Action reads the repository, has Claude write a page for each module plus an overview, and publishes them to Confluence Cloud.

```
push to main
  -> scan      list tracked files, skip lock files, build output and binaries, group by folder
  -> diff      hash each module and skip the ones whose code hasn't changed
  -> write     Claude writes a page for each changed module, then the overview
  -> publish   create or update the pages in Confluence and save the new hashes
```

The pages come out like this in Confluence:

```
<parent page>
└── my-repo                  overview: what it does, architecture, module map, getting started
    ├── my-repo / Top-level files
    ├── my-repo / src
    └── my-repo / lib
```

Each module page has the same sections: Purpose, Key components, Public interface, How it works, Dependencies, Usage example, and Gotchas.

## Setup

### 1. Get the credentials

| What | Where to get it |
|---|---|
| Anthropic API key | [console.anthropic.com](https://console.anthropic.com) → API keys |
| Atlassian API token | [id.atlassian.com/manage-profile/security/api-tokens](https://id.atlassian.com/manage-profile/security/api-tokens) → Create API token |
| Confluence site URL | Your site, for example `https://your-site.atlassian.net` |
| Space key | Open the space → Space settings. The key is also in the URL: `/wiki/spaces/ENG/...` |
| Parent page ID (optional) | Open the page → ••• → Page information. The ID is in the URL. Without it, pages go under the space's home page. |

The Atlassian account behind the token needs permission to create and edit pages in that space.

### 2. Add them to the repo you want documented

In that repo, go to **Settings → Secrets and variables → Actions**.

Secrets:
- `ANTHROPIC_API_KEY`
- `CONFLUENCE_BASE_URL`
- `CONFLUENCE_EMAIL`
- `CONFLUENCE_API_TOKEN`

Variables:
- `CONFLUENCE_SPACE_KEY`
- `CONFLUENCE_PARENT_PAGE_ID` (optional)

Never commit these values to a file.

### 3. Add the workflow

Copy [`examples/consumer-workflow.yml`](examples/consumer-workflow.yml) to `.github/workflows/docs.yml` in that repo.

### 4. Run it

Push to `main`, or open the **Actions** tab → **Docs** → **Run workflow**. The run summary links to every page it wrote and shows how many Claude requests and tokens the run used (input, output, and prompt-cache read and write). Unchanged modules cost nothing, so a run with no changes reports no usage.

This repo documents itself with [`.github/workflows/docs.yml`](.github/workflows/docs.yml). That workflow is skipped until the `CONFLUENCE_SPACE_KEY` variable is set.

## Inputs

| Input | Default | What it does |
|---|---|---|
| `anthropic-api-key` | required | Anthropic API key |
| `confluence-base-url` | required unless dry run | `https://your-site.atlassian.net` |
| `confluence-email` | required unless dry run | Email of the Atlassian account that owns the token |
| `confluence-api-token` | required unless dry run | Atlassian API token |
| `confluence-space-key` | required unless dry run | Space to publish into |
| `parent-page-id` | space home page | Page to nest the docs under |
| `model` | `claude-opus-5-5` | Claude model ID |
| `effort` | `medium` | `low`, `medium`, `high`, `xhigh` or `max`. Higher means more thorough pages, more tokens and slower runs. |
| `include` | everything | Only document files that match these gitignore-style patterns, for example `src/**, lib/**` |
| `exclude` | built-in list | Extra patterns to skip, added to the built-in list of lock files, build output, images, `.env` files, and private-key and credential files (`*.pem`, `*.key`, `id_rsa`, `.npmrc`, `credentials.json`, Terraform state and similar) |
| `module-depth` | `1` | `1` gives each top-level folder a page. `2` gives each second-level folder a page. |
| `max-file-kb` | `200` | Skip files larger than this. A kept file bigger than one request's budget (about 300,000 characters) is split into parts at line breaks and summarized part by part |
| `concurrency` | `1` | How many modules to document at once, from 1 to 16. Only the Claude requests run in parallel; pages are still published one at a time, in module order. Higher values finish sooner but are more likely to hit API rate limits, which the client retries |
| `repo-name` | GitHub repo name | Name used in page titles |
| `dry-run` | `false` | Build the pages and upload them as a build artifact, without publishing |
| `force` | `false` | Regenerate every page, even ones whose code hasn't changed |
| `fact-check` | `true` | Check each page against the code graph, ask Claude to fix mistakes once, and flag what is still wrong (see [Fact checking](#fact-checking)). `--no-fact-check` turns it off locally |

## How changes are detected

Each module page stores a hash of its files in a Confluence page property named `docbot-state`. On the next run, Doc-Bot skips any module whose hash still matches, so a push that touches one folder costs one module request and one overview request. Changing `model` or `effort`, or upgrading to a Doc-Bot release with new prompts, regenerates every page.

### Changes in a dependency

A page also depends on the modules its code imports. Doc-Bot stores, next to each page's hash, a hash of the public interface (names and signatures of public functions, classes and methods, from the code graph) of every other module it imports from. When one of those interfaces changes, the page is regenerated even though its own files did not, and the run summary and report list it under `impacted` with the modules that changed. A change to a function body, or to an underscore-prefixed name, does not count.

Limits: only direct imports between scanned Python, TypeScript and JavaScript files are followed, so a name re-exported through `__init__.py`, `import *` or `export *` is not tracked, and other languages have no dependencies yet. Pages written by an earlier version have no record, so they are kept as they are and given one on the next run. A module whose regeneration fails keeps its old record, so the next run tries it again.

## Deleted and renamed modules

When a module is deleted or renamed, its old page stays in Confluence. Doc-Bot adds the label `docbot-outdated` to it and lists it in the run summary. It never deletes a page. It only looks at direct children of the overview page whose title starts with `<repo> / ` and which carry a `docbot-state` property, so hand-written pages are never touched. If the module comes back, the label is removed. The step needs the token's account to be able to add labels, and a failure there is logged without failing the run.

Doc-Bot overwrites its pages on every update, and each page says so at the top. Put hand-written notes on separate pages.

## When something fails

- If Claude declines a module or returns nothing, Doc-Bot keeps that module's existing page, carries on with the others, and tries it again on the next run. The run is marked as failed, and its summary lists the modules that were missed.
- Confluence rate limits are always retried. Server errors and dropped connections are retried too, except when creating a page, because a repeat could create it twice.
- A rejected API key, an unknown model or any other API error stops the run.

## Cost

Each changed module is one Claude request, and the overview is one more. A module with more than about 300,000 characters of source is summarized in parts first, which takes one extra request per part. To keep costs down:
- Use `include` to limit Doc-Bot to the code that matters.
- Use `exclude` to skip tests, fixtures and generated files.
- Symbolic links are never followed, so a link pointing outside the repository cannot send other files to Claude or Confluence.
- Lower `effort`.

If Claude declines a request, Doc-Bot uses the API's server-side fallback, which re-runs it on another model.

## Markdown output

Set `output: markdown` (or `--output markdown`) to write pages into a folder in the repository instead of Confluence. No Confluence settings are needed. The folder is `docs` unless `markdown-dir` says otherwise. It gets `index.md` (the overview) and one `<repo>-<module>.md` per module, and the overview links to the module files with relative links. A `.docbot-state.json` file in the folder keeps each module's hash and summary, so unchanged modules are skipped on the next run and cost nothing. Commit the folder, state file included, if you want that to work in CI.

- If `index.md` already exists in the folder and was not written by Doc-Bot, the run stops instead of overwriting it.
- The output folder is left out of scanning when it is inside the repository, so the docs are never documented as source.
- Files for modules that no longer exist are not deleted. Remove them yourself.
- If a module fails, its old file stays and it is retried on the next run.
- The action only writes the files. Commit them with a step of your own.
- `dry-run` still takes priority and writes to `docbot-out`.

## Links in the overview

Links and images in Claude's prose are limited to `http`, `https`, `mailto` and relative URLs; any other scheme (`javascript:`, `data:`) is dropped and the link text is kept.

After Claude writes the overview, Doc-Bot turns every code span that is exactly a module name (such as `` `lib` `` or `` `src/util/` ``) into a link to that module's page. The links are added by code, not by Claude, so they always point at real pages. Spans like `` `lib.add()` ``, text inside code blocks, and the top-level files module are left alone, and so is a module whose page failed and does not exist yet. In a dry run the links point at the sibling `.html` file. The overview prompt now asks for module names in backticks; an overview already published is updated the next time any module changes (or with `force`).

## Run report and dashboard

Every run writes `docbot-report.json` (change the path with the `report-path` input or `--report`; an empty value turns it off) and the action uploads it as the `docbot-report` build artifact. It holds the commit, timing, status, model settings, written/skipped/failed modules, token usage, and one row per page with its title, URL and summary. It contains no keys or tokens. A run stopped by a Confluence or Claude API error still leaves a report with `status: failed` and the error (cut to 500 characters), but no page rows. Configuration errors and `--plan` leave no report. A report that cannot be written is logged as a warning and never fails the run.

The dashboard in `frontend/` reads these files. Serve the folder (`python -m http.server --directory frontend`), put one or more reports next to it as `report.json`, or pass them as `?report=a.json&report=b.json`. Reports for the same repository become its run history; the newest one supplies the page list. With no readable report it shows mock data. The run buttons and settings form only work on mock data. With real reports, settings come from your workflow file. Page previews show each module's summary and a link to Confluence, not the full page.

## Planning a run

`python -m docbot --plan` lists each module, its file count and how many Claude requests documenting it would take, plus one for the overview. It needs no API key or Confluence settings and makes no network calls. The numbers are a worst case: it can't see Confluence, so it counts modules that a real run would skip as unchanged.

## Previewing a pull request

`python -m docbot --preview` (or `preview: true` in the action) lists which pages a run would create, update or label outdated, and why, without calling Claude and without publishing. It needs no Anthropic key. It reads the saved state from Confluence (or from the Markdown folder with `output: markdown`), so Confluence settings are still required for the default output, and `dry-run` is ignored. It prints the result, appends it to the job summary, and writes it to `docbot-preview.md` (change with `preview-path` / `--preview-path`), which the action uploads as the `docbot-preview` artifact so a later step can post it as a pull request comment.

For each page it gives the reason: new page, files added, changed or removed, a dependency whose public interface changed, a different model, effort or prompt version, or `force`. The number of Claude requests is a worst case (the same count as `--plan` for those modules, plus one for the overview) and leaves out fact-check corrections. `examples/preview-workflow.yml` shows a pull request workflow.

Limits: file names are only available for pages written by this version or later, because older pages did not record per-file hashes; until such a page is next rewritten, the preview says the code or settings changed without naming files. The preview shows why and how much, not the new text, which only Claude can write. A module with more than 200 files records no file list. A module that is back after being labelled outdated shows as unchanged (the label is removed on the real run). The overview is also rewritten by a real run when any module fails, which a preview cannot predict. If the pull request is merged with changes made elsewhere, the real run can differ. `--preview` takes priority over `--plan` and `--graph`.

### Dependency diagram

For Python, TypeScript and JavaScript code, the overview page ends with a **Module dependencies** section built from the code graph, not by the model: a table of which modules import from which, a list of import cycles (between modules, and between files, each shown as one concrete loop such as `a → b → a`), or "No import cycles found." With `output: markdown` it also has a Mermaid diagram, which GitHub renders; Confluence has no built-in Mermaid support, so Confluence pages and `--dry-run` output get the table and cycle list only. The diagram is left out above 60 dependencies, and cycle lists stop at 10 with a count of the rest. The section is left out when no module imports another and there are no file cycles (for example a repo with no Python, TypeScript or JavaScript). Only imports between scanned files of those languages count, so third-party and standard-library imports never appear.

### Code graph

`python -m docbot --graph` prints a JSON graph of the Python, TypeScript and JavaScript files that would be documented (the same include and exclude rules apply). It lists each file's functions, classes and methods with their signatures and whether they are public (not underscore-prefixed, or named in `__all__`), each file's imports and which scanned file each one points to, and each call with the symbol it resolves to. It needs no API key and makes no network calls.

Resolution is static and best effort. A call on a value of unknown type, an import of a package outside the scan, or a module name that matches two files is left unresolved rather than guessed. A file inside the repo is never taken for a standard-library module unless it is imported by its full path from the repo root. A parameter that has the same name as a function is still read as that function, and names re-exported through `__init__.py` or `import *` are not followed. A file that does not parse is listed with an `error` and no symbols. Files in other languages are not in the graph yet; `docbot/graph.py` has a `LanguageParser` interface and `register_parser` for adding one.

TypeScript and JavaScript (`.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`, `.cjs`) are read by a small scanner in `docbot/graph_ts.py` with no extra dependency. It finds functions, arrow-function and function-expression constants, classes and their methods, interfaces, enums and type aliases, with their signatures as written. A symbol is public when it is exported (`export`, `export { x }`, `export default`, `module.exports`, `exports.x`), its name does not start with `_`, and, for a class member, it is not `private`, `protected` or `#private` and the class is itself exported. Imports (`import ... from`, `import x = require()`, `require()`, `import()` and `export ... from`) that start with `.` are followed to the scanned file, trying the path as written, then `.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`, `.cjs`, then `/index` with each; `./a.js` also finds `a.ts`. Bare package imports are external. Calls resolve through named, default and namespace imports, `this.method()` and `new Class()`. Interface hashes cover each exported signature and the text of a type alias, interface or enum (up to 300 characters), not function bodies.

Limits: it is not a TypeScript parser. Path aliases from `tsconfig.json` (`@/x`), `baseUrl` and package `exports` are not followed, so such imports stay unresolved. Calls inside template literals, on values of unknown type, and through `export *` re-exports are not resolved. Properties that are not functions are not symbols. `Foo.prototype.x = ...` assignments are not symbols. JSX text with unbalanced brackets, or a file with unbalanced brackets or an unterminated comment or template literal, is listed with an `error` and no symbols. A regular expression written after `)` or a bare `/` in unusual places can be misread. The fact check applies its parameter and class-member checks to Python only; for TypeScript and JavaScript it checks file paths (not under `dist/`, `build/`, `node_modules/` or `.min.` bundles) and names defined in the graph, and it never reports an unknown function name when the repo has code that is not Python, since a language's own globals are not in the graph.

### Fact checking

After a module page is written, Doc-Bot reads its inline code spans (not fenced code blocks) and checks the ones the code graph can decide:

- a file path with a Python, TypeScript or JavaScript extension must exist in the scan or on disk;
- a call such as `helper(x)` must name a function, class or imported name that exists, and `Class.method(x)` must name a method the scanned class has;
- a signature, written as `def f(a, b)` or with annotations or `->`, must list the real parameter names. A bare `f(a, b)` is read as a call, not a signature, and is not compared.

If anything is wrong, Doc-Bot sends the page, the list of problems and the real files and signatures back to Claude once and checks the answer again. Whatever is still wrong is kept on the page under an **Unverified by Doc-Bot** note and listed as `unverified` for that page in the run report. A correction costs one extra Claude request for that module and none for pages with no mistakes.

Checks run against every scanned file, not only the modules being rewritten. A class with base classes is not checked for members, since they may be inherited, and neither are dunder methods. A signature may leave out parameters, `*args` and `**kwargs`, but every name it gives must be real and in order. A function name that is unknown is not reported when the repo has source files in other languages, which may define it.

A page that still carries an unverified note is recorded like any other page, so it is not retried until its code changes; use `force` to try again.

It is deliberately narrow. Third-party functions, config keys, bare words, `a.b.c` chains whose first name is not a scanned class, and anything in a module that contains files other than Python, TypeScript or JavaScript are not checked, so a clean result means no *detectable* mistake, not that the page is right. Statements about behaviour are not checked at all. The correction may itself introduce mistakes the check cannot see.

## Evaluating documentation

To compare prompt or model changes, Doc-Bot can score generated pages. Scores are heuristics computed by code, with no network calls, so the same pages always give the same numbers. They are a way to spot regressions, not a measure of quality.

- **Coverage**: the share of a module's public symbols (from the code graph) that its page mentions. A name counts when it appears as a whole word in a code span or code block, or in plain text if it looks like an identifier (underscore, digit or capital letter). A plain lowercase name such as `add` must be in code, because the word is common in prose. Methods also match as `Class.method`.
- **Accuracy**: `1 - mistakes / claims`, where a claim is an inline code span the fact checker can decide (a file path, a call or a signature). A page with no claims has no accuracy and is left out of the overall figure. The overall numbers pool all modules, so large modules weigh more.
- A module with no page scores 0 coverage and is listed as `no page`.

Commands:

```
# Document the bundled sample repository (eval/sample_repo) and score it.
# This makes real Claude requests and needs ANTHROPIC_API_KEY.
python -m docbot --evaluate --markdown-dir docbot-eval-pages --eval-json scores-new.json

# Score pages you already have, with no Claude requests. Page files must be named as
# Markdown output names them, from --repo-name (for example `myrepo-lib.md`).
python -m docbot --evaluate docs --repo-root . --repo-name myrepo --eval-json scores.json

# Show the change in percentage points between two saved results.
python -m docbot --compare scores-old.json scores-new.json
```

Limits: a mention is not a good explanation, and a claim that passes is only consistent with the code, not proof that the prose around it is right. Claude's output varies between runs, so compare several runs before drawing conclusions from small differences. The sample repository is three small modules; change it and old scores stop being comparable.

## Running locally

```bash
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"      # on macOS or Linux: .venv/bin/pip
export ANTHROPIC_API_KEY=...               # your own key, in your shell only
python -m docbot --repo-root . --dry-run   # writes pages to ./docbot-out instead of publishing
```

To publish from your machine, set the `INPUT_CONFLUENCE_*` environment variables that [`action.yml`](action.yml) uses and drop `--dry-run`.

In a dry run, two modules whose names turn into the same filename (such as `a-b` and `a/b`) are kept apart: the second one gets a short hash of its title added to the filename, for example `repo-a-b-3f9c1a.md`.

## Development

```bash
ruff check .
pytest
```

Code layout:
- `docbot/scanner.py`: finds files and groups them into modules
- `docbot/writer.py`: the Claude prompts and requests
- `docbot/render.py`: converts Markdown to Confluence storage format
- `docbot/confluence.py`: the Confluence v2 REST client
- `docbot/pipeline.py`: runs the steps in order
- `docbot/report.py`: the JSON run report
- `frontend/`: the dashboard; `reports.js` turns reports into what it draws
