"""Scan the repo, write docs for changed modules, and publish them."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, ConfigError
from .confluence import OUTDATED_LABEL, Confluence, ConfluenceError
from .diagram import architecture_section
from .factcheck import FactChecker, verify
from .graph import CodeGraph
from .render import build_page, info_panel, link_modules
from .report import PageRecord
from .scanner import ROOT_MODULE, Module, module_name, scan
from .writer import PROMPT_VERSION, ContentError, ModuleDoc, Usage, Writer, estimate_requests

log = logging.getLogger(__name__)

OVERVIEW = "(overview)"
NO_SUMMARY = "No documentation is available for this module yet."


@dataclass
class Result:
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # module name -> reason
    urls: dict[str, str] = field(default_factory=dict)
    stale: list[str] = field(default_factory=list)  # titles newly labelled outdated
    usage: Usage = field(default_factory=Usage)  # tokens used by Claude during this run
    pages: list[PageRecord] = field(default_factory=list)  # one per module, for the report
    impacted: dict[str, list[str]] = field(default_factory=dict)  # module -> changed dependencies


@dataclass
class PlanRow:
    module: str
    files: int
    requests: int


def markdown_root(cfg: Config) -> Path:
    out = Path(cfg.markdown_dir)
    return out if out.is_absolute() else Path(cfg.repo_root) / out


def _scan(cfg: Config) -> list[Module]:
    """Scan the repo, leaving out the Markdown output folder so docs are never read as source."""
    exclude = list(cfg.exclude)
    if cfg.output == "markdown":
        try:
            rel = markdown_root(cfg).resolve().relative_to(Path(cfg.repo_root).resolve())
        except ValueError:
            pass  # the output folder is outside the repo, so it cannot be scanned anyway
        else:
            if rel.parts:
                exclude.append(f"/{rel.as_posix()}/")
    return scan(cfg.repo_root, cfg.include, exclude, cfg.module_depth, cfg.max_file_kb)


def plan(cfg: Config) -> list[PlanRow]:
    """What a full run would document, without calling Claude or Confluence.

    Without Confluence there is no way to know which modules are unchanged, so every
    module is counted. The overview adds one more request, shown as its own row.
    """
    cfg.validate()
    modules = _scan(cfg)
    if not modules:
        return []
    rows = [PlanRow(m.name, len(m.files), estimate_requests(m)) for m in modules]
    rows.append(PlanRow(OVERVIEW, 0, 1))
    return rows


def build_graph(cfg: Config) -> CodeGraph:
    """The code graph of every scanned file. Needs no credentials and makes no network calls."""
    return CodeGraph.build([f for m in _scan(cfg) for f in m.files])


def _overview_markdown(
    writer: Writer, cfg: Config, modules: list[Module], summaries: dict[str, str], mermaid: bool
) -> str:
    """The model's overview followed by the dependency section drawn from the code graph."""
    top = next((m.files for m in modules if m.name == ROOT_MODULE), [])
    md = writer.document_overview(cfg.repo_name, summaries, top)
    graph = CodeGraph.build([f for m in modules for f in m.files])
    section = architecture_section(
        graph, lambda path: module_name(path, cfg.module_depth), mermaid=mermaid
    )
    return f"{md.rstrip()}\n\n{section}" if section else md


def module_dependencies(modules: list[Module], depth: int) -> dict[str, dict[str, str]]:
    """For each module, the modules it imports from and a hash of each one's public interface.

    The hash covers public names and signatures only (`CodeGraph.interface_hash`), so a page
    is regenerated when something it depends on changes shape, not when a body changes.
    Only direct imports between scanned files count, and only languages the graph
    understands; a module with no such imports maps to an empty dict.
    """
    graph = CodeGraph.build([f for m in modules for f in m.files])
    owner = {f.path: module_name(f.path, depth) for m in modules for f in m.files}
    interface: dict[str, hashlib._Hash] = {}
    for path in sorted(owner):
        interface.setdefault(owner[path], hashlib.sha256()).update(
            f"{path}={graph.interface_hash(path)}\n".encode()
        )
    deps: dict[str, dict[str, str]] = {m.name: {} for m in modules}
    for path, targets in graph.file_dependencies().items():
        for target in targets:
            if owner[target] != owner[path]:
                deps[owner[path]][owner[target]] = interface[owner[target]].hexdigest()
    return deps


def changed_dependencies(state: dict, deps: dict[str, str]) -> list[str]:
    """Dependencies whose interface differs from the one a page was written against.

    A page saved before this was tracked has no record, so it counts as current and is
    given one on this run rather than regenerated.
    """
    if "deps" not in state or not isinstance(state["deps"], dict):
        return []
    old = state["deps"]
    return sorted(name for name in old.keys() | deps.keys() if old.get(name) != deps.get(name))


MAX_TITLE_CHARS = 200


def module_title(repo: str, module: str) -> str:
    label = "Top-level files" if module == ROOT_MODULE else module
    title = f"{repo} / {label}"
    if len(title) <= MAX_TITLE_CHARS:
        return title
    # Confluence rejects titles over 255 characters and a file name over 255 bytes fails to
    # write. A hash of the full title keeps two long modules with the same start distinct.
    digest = hashlib.sha256(title.encode()).hexdigest()[:8]
    return f"{title[: MAX_TITLE_CHARS - 9].rstrip()} {digest}"


def _module_urls(modules: list[Module], repo: str, urls: dict[str, str], dry: bool) -> dict:
    """Module name -> where its page lives, for modules that have one. The root module is
    skipped: its name is a placeholder that never appears in an overview.

    Dry runs link to the sibling file by name, so the output folder works wherever it is put.
    """
    found = {}
    for m in modules:
        url = urls.get(module_title(repo, m.name))
        if m.name != ROOT_MODULE and url:
            found[m.name] = Path(url).name if dry else url
    return found


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower() or "page"


def _hash_salt(cfg: Config) -> str:
    return f"v{PROMPT_VERSION}|{cfg.model}|{cfg.effort}"


def overview_hash(modules: list[Module], salt: str) -> str:
    h = hashlib.sha256(salt.encode())
    for m in modules:
        h.update(m.name.encode() + b"=" + m.content_hash(salt).encode() + b"\n")
    return h.hexdigest()


class _DryRunPublisher:
    """Writes pages to a local folder instead of Confluence."""

    def __init__(self, out_dir: str, create: bool = True):
        self.out = Path(out_dir)
        if create:
            self.out.mkdir(parents=True, exist_ok=True)
        self._claimed: dict[str, str] = {}  # file stem -> title that owns it

    def _stem(self, title: str) -> str:
        """A file stem unique to this title, so `a-b` and `a/b` never share a file.

        The first title keeps the plain slug; a later one that collides gets a short hash
        of its own title appended, so the name does not depend on how many clashes came
        before it.
        """
        stem = _slug(title)
        if self._claimed.get(stem, title) != title:
            digest = hashlib.sha256(title.encode()).hexdigest()
            for n in range(6, len(digest) + 1):
                stem = f"{_slug(title)}-{digest[:n]}"
                if self._claimed.get(stem, title) == title:
                    break
        self._claimed[stem] = title
        return stem

    def save(self, title: str, markdown: str, storage: str) -> str:
        base = self.out / self._stem(title)
        base.with_suffix(".md").write_text(f"# {title}\n\n{markdown}\n", encoding="utf-8")
        base.with_suffix(".html").write_text(storage, encoding="utf-8")
        return str(base.with_suffix(".html"))


class _MarkdownPublisher(_DryRunPublisher):
    """Writes one `.md` file per page into the docs folder, with `index.md` as the overview."""

    NOTE = "<!-- Generated by Doc-Bot. Edits here are overwritten on the next run. -->"

    def save_page(self, title: str, markdown: str, name: str | None = None) -> str:
        path = self.out / ((name or self._stem(title)) + ".md")
        path.write_text(f"{self.NOTE}\n\n# {title}\n\n{markdown}\n", encoding="utf-8")
        return str(path)


def _documents(
    writer: Writer,
    modules: list[Module],
    repo: str,
    workers: int,
    cfg: Config | None = None,
    universe: list[Module] | None = None,
) -> Iterator[tuple[Module, ModuleDoc | ContentError]]:
    """Document modules on up to `workers` threads, yielding results in module order.

    Only Claude requests run in parallel. The caller publishes each result as it is
    yielded, so Confluence is still called from one thread, in a stable order. A
    `ContentError` is yielded as a value so one declined module does not stop the rest.
    Any other error is raised when its turn comes, and modules not yet started are dropped.
    """

    checker = graph = None
    if cfg is not None and cfg.fact_check and modules:
        # Pages may mention code in modules that are not being rewritten, so check against all.
        files = [f for m in universe or modules for f in m.files]
        graph = CodeGraph.build(files)
        checker = FactChecker(graph, cfg.repo_root, [f.path for f in files])

    def work(m: Module) -> ModuleDoc | ContentError:
        log.info("Writing %s (%d files)", m.name, len(m.files))
        try:
            doc = writer.document_module(m, repo)
            if checker:
                doc = verify(doc, [f.path for f in m.files], graph, writer, checker)
                if doc.unverified:
                    log.warning("%s: %d unverified statement(s)", m.name, len(doc.unverified))
            return doc
        except ContentError as e:
            return e

    if not modules:
        return
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(work, m) for m in modules]
        try:
            for m, future in zip(modules, futures, strict=True):
                yield m, future.result()
        finally:
            for future in futures:
                future.cancel()


def _mark_stale(
    conf: Confluence, overview_id: str, repo: str, current: set[str], result: Result
) -> None:
    """Label pages of modules that no longer exist. Never deletes or edits a page.

    Only direct children of the overview with this repo's title prefix and a
    `docbot-state` property are touched, so hand-written pages are left alone. A failure
    here is logged rather than raised: the docs themselves have already been published.
    """
    prefix = f"{repo} / "
    try:
        for page in conf.child_pages(overview_id):
            if not page.title.startswith(prefix) or page.title in current:
                continue
            state = conf.get_state(page.id)
            if not state or state.get("stale"):
                continue
            log.warning("Module for %r no longer exists; labelling it outdated", page.title)
            conf.add_label(page.id, OUTDATED_LABEL)
            conf.set_state(page.id, {**state, "stale": True})
            result.stale.append(page.title)
    except ConfluenceError as e:
        log.warning("Could not check for outdated pages: %s", e)


STATE_FILE = ".docbot-state.json"


def _load_state(path: Path) -> dict:
    """Saved hashes and summaries from the last run. A missing or damaged file means no state."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _run_markdown(
    cfg: Config, writer: Writer, modules: list[Module], salt: str, result: Result, deps: dict
):
    """Publish to a folder of Markdown files. Unchanged modules are skipped using a state file."""
    repo = cfg.repo_name
    pub = _MarkdownPublisher(str(markdown_root(cfg)))
    index = pub.out / "index.md"
    if index.exists() and not index.read_text(encoding="utf-8", errors="replace").startswith(
        _MarkdownPublisher.NOTE
    ):
        raise ConfigError(
            f"{index} exists and was not written by Doc-Bot. "
            "Move it or choose another markdown-dir."
        )
    state_path = pub.out / STATE_FILE
    old = _load_state(state_path)
    new: dict[str, dict] = {}
    summaries: dict[str, str] = {}
    files: dict[str, str] = {}  # title -> file path
    pending: list[Module] = []
    for m in modules:
        title = module_title(repo, m.name)
        digest = m.content_hash(salt)
        prev = old.get(title) if isinstance(old.get(title), dict) else {}
        stem_file = pub.out / (pub._stem(title) + ".md")
        files[title] = str(stem_file)
        moved = changed_dependencies(prev, deps[m.name])
        if not cfg.force and prev.get("hash") == digest and stem_file.exists() and not moved:
            new[title] = {**prev, "deps": deps[m.name]}
            summaries[m.name] = prev.get("summary", "")
            result.skipped.append(m.name)
            result.pages.append(
                PageRecord(
                    m.name, title, "unchanged", len(m.files), files[title], summaries[m.name]
                )
            )
        else:
            if moved and prev.get("hash") == digest:
                result.impacted[m.name] = moved
            pending.append(m)
    for m, doc in _documents(writer, pending, repo, cfg.concurrency, cfg, modules):
        title = module_title(repo, m.name)
        prev = old.get(title) if isinstance(old.get(title), dict) else {}
        if isinstance(doc, ContentError):
            log.error("Could not document %s: %s", m.name, doc)
            result.failed[m.name] = str(doc)
            summaries[m.name] = prev.get("summary") or NO_SUMMARY
            if prev:
                new[title] = prev  # keep the old file and hash so the next run retries
            result.pages.append(PageRecord(m.name, title, "failed", len(m.files)))
            continue
        path = pub.save_page(title, doc.markdown)
        files[title] = path
        new[title] = {
            "hash": m.content_hash(salt),
            "summary": doc.summary,
            "deps": deps[m.name],
            "files": m.file_hashes(),
        }
        summaries[m.name] = doc.summary
        result.written.append(m.name)
        result.pages.append(
            PageRecord(m.name, title, "written", len(m.files), path, doc.summary, doc.unverified)
        )
    result.urls.update(files)

    ov_digest = overview_hash(modules, salt)
    overview_status = "unchanged"
    if (
        result.written
        or cfg.force
        or result.failed
        or old.get(repo, {}).get("hash") != ov_digest
        or not index.exists()
    ):
        md = _overview_markdown(writer, cfg, modules, summaries, mermaid=True)
        existing = {t: f for t, f in files.items() if Path(f).exists()}
        md = link_modules(md, _module_urls(modules, repo, existing, dry=True))
        pub.save_page(repo, md, name="index")
        overview_status = "written"
        if not result.failed:
            new[repo] = {"hash": ov_digest}
    elif isinstance(old.get(repo), dict):
        new[repo] = old[repo]
    result.urls[repo] = str(index)
    result.pages.insert(0, PageRecord(OVERVIEW, repo, overview_status, 0, str(index)))
    state_path.write_text(json.dumps(new, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def run(cfg: Config, writer: Writer | None = None, confluence: Confluence | None = None) -> Result:
    cfg.validate()
    salt = _hash_salt(cfg)
    result = Result()

    modules = _scan(cfg)
    if not modules:
        log.warning("No source files matched. Check the include and exclude patterns.")
        return result
    log.info("Found %d modules in %s", len(modules), cfg.repo_name)

    writer = writer or Writer(cfg.anthropic_api_key, cfg.model, cfg.effort)
    result.usage = writer.usage
    deps = module_dependencies(modules, cfg.module_depth)
    repo = cfg.repo_name
    overview_title = repo

    if cfg.output == "markdown" and not cfg.dry_run:
        return _run_markdown(cfg, writer, modules, salt, result, deps)

    if cfg.dry_run:
        dry = _DryRunPublisher(cfg.out_dir)
        summaries = {}
        for m, doc in _documents(writer, modules, repo, cfg.concurrency, cfg):
            if isinstance(doc, ContentError):
                log.error("Could not document %s: %s", m.name, doc)
                result.failed[m.name] = str(doc)
                summaries[m.name] = NO_SUMMARY
                result.pages.append(
                    PageRecord(m.name, module_title(repo, m.name), "failed", len(m.files))
                )
                continue
            title = module_title(repo, m.name)
            storage = build_page(doc.markdown, repo, cfg.commit_sha)
            result.urls[title] = dry.save(title, doc.markdown, storage)
            result.written.append(m.name)
            summaries[m.name] = doc.summary
            result.pages.append(
                PageRecord(
                    m.name, title, "written", len(m.files), result.urls[title],
                    doc.summary, doc.unverified,
                )
            )
        md = _overview_markdown(writer, cfg, modules, summaries, mermaid=False)
        md = link_modules(md, _module_urls(modules, repo, result.urls, dry=True))
        result.urls[overview_title] = dry.save(
            overview_title, md, build_page(md, repo, cfg.commit_sha)
        )
        result.pages.insert(
            0, PageRecord(OVERVIEW, overview_title, "written", 0, result.urls[overview_title])
        )
        return result

    conf = confluence or Confluence(
        cfg.confluence_base_url, cfg.confluence_email, cfg.confluence_api_token
    )
    space_id, homepage_id = conf.space(cfg.confluence_space_key)
    parent_id = cfg.parent_page_id or homepage_id
    message = f"Doc-Bot update from {cfg.commit_sha[:7] or 'manual run'}"

    # The overview page is the parent of every module page, so it has to exist first.
    overview = conf.find_page(space_id, overview_title)
    if overview is None:
        overview, _ = conf.upsert_page(
            space_id,
            parent_id,
            overview_title,
            info_panel("Doc-Bot is generating this documentation. Check back in a few minutes."),
            message,
        )

    summaries: dict[str, str] = {}
    changed = False
    # Decide what is current before any request is sent, so only stale modules are paid for.
    pending: list[Module] = []
    known: dict[str, tuple] = {}  # module name -> (existing page, state, digest)
    for m in modules:
        title = module_title(repo, m.name)
        digest = m.content_hash(salt)
        existing = conf.find_page(space_id, title)
        state = conf.get_state(existing.id) if existing else {}
        if state.get("stale"):
            # The module is back, so the page is current again.
            conf.remove_label(existing.id, OUTDATED_LABEL)
            state = {k: v for k, v in state.items() if k != "stale"}
            conf.set_state(existing.id, state)
        known[m.name] = (existing, state, digest)
        moved = changed_dependencies(state, deps[m.name])
        if existing and not cfg.force and state.get("hash") == digest and not moved:
            if "deps" not in state:
                conf.set_state(existing.id, {**state, "deps": deps[m.name]})
            log.info("Unchanged: %s", m.name)
            summaries[m.name] = state.get("summary", "")
            result.skipped.append(m.name)
            result.urls[title] = existing.url
            result.pages.append(
                PageRecord(
                    m.name, title, "unchanged", len(m.files), existing.url, summaries[m.name]
                )
            )
        else:
            if existing and moved and state.get("hash") == digest:
                log.info("Regenerating %s: %s changed its interface", m.name, ", ".join(moved))
                result.impacted[m.name] = moved
            pending.append(m)

    for m, doc in _documents(writer, pending, repo, cfg.concurrency, cfg, modules):
        title = module_title(repo, m.name)
        existing, state, digest = known[m.name]
        if isinstance(doc, ContentError):
            # Leave the old page and its hash alone, so the next run tries this module again.
            log.error("Could not document %s: %s", m.name, doc)
            result.failed[m.name] = str(doc)
            summaries[m.name] = state.get("summary") or NO_SUMMARY
            result.pages.append(
                PageRecord(m.name, title, "failed", len(m.files), existing.url if existing else "")
            )
            continue
        body = build_page(doc.markdown, repo, cfg.commit_sha)
        if existing:
            page = conf.update_page(existing, body, message)
        else:
            page = conf.create_page(space_id, overview.id, title, body)
        conf.set_state(
            page.id,
            {
                "hash": digest,
                "summary": doc.summary,
                "deps": deps[m.name],
                "files": m.file_hashes(),
            },
        )
        summaries[m.name] = doc.summary
        result.written.append(m.name)
        result.urls[title] = page.url
        result.pages.append(
            PageRecord(
                m.name, title, "written", len(m.files), page.url, doc.summary, doc.unverified
            )
        )
        changed = True

    _mark_stale(conf, overview.id, repo, {module_title(repo, m.name) for m in modules}, result)

    ov_digest = overview_hash(modules, salt)
    overview_status = "unchanged"
    if changed or cfg.force or conf.get_state(overview.id).get("hash") != ov_digest:
        overview_status = "written"
        log.info("Writing overview")
        md = _overview_markdown(writer, cfg, modules, summaries, mermaid=False)
        md = link_modules(md, _module_urls(modules, repo, result.urls, dry=False))
        overview = conf.update_page(overview, build_page(md, repo, cfg.commit_sha), message)
        conf.set_state(overview.id, {"hash": ov_digest})
    result.urls[overview_title] = overview.url
    result.pages.insert(0, PageRecord(OVERVIEW, overview_title, overview_status, 0, overview.url))
    return result
