"""Preview what a run would change, without calling Claude and without publishing."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, ConfigError
from .confluence import Confluence
from .pipeline import (
    OVERVIEW,
    STATE_FILE,
    _hash_salt,
    _load_state,
    _MarkdownPublisher,
    _scan,
    changed_dependencies,
    markdown_root,
    module_dependencies,
    module_title,
    overview_hash,
)
from .scanner import Module
from .writer import estimate_requests

NEW, UPDATE, UNCHANGED, OUTDATED = "new", "update", "unchanged", "outdated"


@dataclass
class PageChange:
    module: str
    title: str
    status: str
    reasons: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    requests: int = 0  # Claude requests a real run would start for this page (worst case)


def _why_changed(module: Module, state: dict, digest: str, cfg: Config, deps: dict) -> PageChange:
    """Compare one module with what its page was last written from."""
    title = module_title(cfg.repo_name, module.name)
    change = PageChange(module.name, title, UNCHANGED)
    old_files = state.get("files") if isinstance(state.get("files"), dict) else None
    old_files = old_files or None  # an empty record means too many files were tracked
    content_differs = state.get("hash") != digest
    if content_differs:
        if old_files is None:
            change.reasons.append(
                "code or settings changed (the last run did not record which files)"
            )
        else:
            new_files = module.file_hashes()
            change.added = sorted(new_files.keys() - old_files.keys())
            change.removed = sorted(old_files.keys() - new_files.keys())
            change.changed = sorted(
                p for p in new_files.keys() & old_files.keys() if new_files[p] != old_files[p]
            )
            if change.added or change.removed or change.changed:
                change.reasons.append("files changed")
            else:
                change.reasons.append("model, effort or prompt version changed")
    moved = changed_dependencies(state, deps)
    if moved:
        change.reasons.append("public interface changed in " + ", ".join(moved))
    if cfg.force and not change.reasons:
        change.reasons.append("force is on")
    if change.reasons:
        change.status = UPDATE
        change.requests = estimate_requests(module)
    return change


def _new_page(module: Module, cfg: Config) -> PageChange:
    return PageChange(
        module.name, module_title(cfg.repo_name, module.name), NEW, ["no page yet"],
        added=[f.path for f in module.files], requests=estimate_requests(module),
    )


def _confluence_states(cfg: Config, conf: Confluence, modules: list[Module]):
    """Yield (module, page exists, state) and the overview state, reading only."""
    space_id, _ = conf.space(cfg.confluence_space_key)
    found = []
    for m in modules:
        page = conf.find_page(space_id, module_title(cfg.repo_name, m.name))
        found.append((m, page is not None, conf.get_state(page.id) if page else {}))
    overview = conf.find_page(space_id, cfg.repo_name)
    ov_state = conf.get_state(overview.id) if overview else None
    outdated = []
    if overview:
        prefix = f"{cfg.repo_name} / "
        current = {module_title(cfg.repo_name, m.name) for m in modules}
        for page in conf.child_pages(overview.id):
            if page.title.startswith(prefix) and page.title not in current:
                state = conf.get_state(page.id)
                if state and not state.get("stale"):
                    outdated.append(page.title)
    return found, ov_state, outdated


def _markdown_states(cfg: Config, modules: list[Module]):
    pub_dir = markdown_root(cfg)
    old = _load_state(pub_dir / STATE_FILE)
    index = pub_dir / "index.md"
    if index.exists() and not index.read_text(encoding="utf-8", errors="replace").startswith(
        _MarkdownPublisher.NOTE
    ):
        raise ConfigError(
            f"{index} exists and was not written by Doc-Bot. "
            "Move it or choose another markdown-dir."
        )
    names = _MarkdownPublisher(str(pub_dir), create=False)  # one instance, as a real run does
    found = []
    for m in modules:
        title = module_title(cfg.repo_name, m.name)
        stem = names._stem(title)
        exists = (pub_dir / f"{stem}.md").exists()
        state = old.get(title) if isinstance(old.get(title), dict) else {}
        found.append((m, exists, state))
    ov_state = None
    if (pub_dir / "index.md").exists():
        ov_state = old.get(cfg.repo_name) if isinstance(old.get(cfg.repo_name), dict) else {}
    return found, ov_state, []


def preview(cfg: Config, confluence: Confluence | None = None) -> list[PageChange]:
    """What a real run would do to each page. Reads the saved state; writes nothing anywhere."""
    cfg.validate()
    modules = _scan(cfg)
    if not modules:
        return []
    salt = _hash_salt(cfg)
    deps = module_dependencies(modules, cfg.module_depth)
    if cfg.output == "markdown":
        found, ov_state, outdated = _markdown_states(cfg, modules)
    else:
        conf = confluence or Confluence(
            cfg.confluence_base_url, cfg.confluence_email, cfg.confluence_api_token
        )
        found, ov_state, outdated = _confluence_states(cfg, conf, modules)

    changes: list[PageChange] = []
    for m, exists, state in found:
        if not exists:
            changes.append(_new_page(m, cfg))
        else:
            changes.append(_why_changed(m, state, m.content_hash(salt), cfg, deps[m.name]))
    for title in outdated:
        changes.append(
            PageChange("", title, OUTDATED, ["its code is gone; it would be labelled outdated"])
        )

    rewrites = any(c.status in (NEW, UPDATE) for c in changes)
    if ov_state is None:
        reasons = ["no overview page yet"]
    elif rewrites or cfg.force:
        reasons = ["module pages change"] if rewrites else ["force is on"]
    elif ov_state.get("hash") != overview_hash(modules, salt):
        reasons = ["the set of modules or their contents changed"]
    else:
        reasons = []
    overview = PageChange(OVERVIEW, cfg.repo_name, NEW if ov_state is None else UNCHANGED, reasons)
    if reasons:
        overview.status = NEW if ov_state is None else UPDATE
        overview.requests = 1
    changes.insert(0, overview)
    return changes


def _names(label: str, paths: list[str], limit: int = 5) -> str:
    shown = ", ".join(f"`{p}`" for p in paths[:limit])
    more = f" and {len(paths) - limit} more" if len(paths) > limit else ""
    return f"{label}: {shown}{more}"


def format_preview(changes: list[PageChange], cfg: Config) -> str:
    """Markdown for a step summary or pull request comment."""
    lines = ["## Doc-Bot preview", ""]
    todo = [c for c in changes if c.status != UNCHANGED]
    if not todo:
        lines.append("No documentation pages would change.")
        return "\n".join(lines) + "\n"
    lines.append(
        f"{sum(c.status == NEW for c in todo)} new, "
        f"{sum(c.status == UPDATE for c in todo)} updated, "
        f"{sum(c.status == OUTDATED for c in todo)} labelled outdated, "
        f"{sum(c.status == UNCHANGED for c in changes)} unchanged. "
        f"At most {sum(c.requests for c in todo)} Claude request(s), before any fact-check "
        "corrections. The overview can also be rewritten when a module fails, which is not "
        "predictable. Nothing was published and Claude was not called."
    )
    lines.append("")
    for c in todo:
        what = {NEW: "new", UPDATE: "update", OUTDATED: "outdated"}[c.status]
        lines.append(f"- **{c.title}** ({what}): " + "; ".join(c.reasons))
        for label, paths in (("added", c.added), ("changed", c.changed), ("removed", c.removed)):
            if paths and c.status != NEW:
                lines.append("  - " + _names(label, paths))
    return "\n".join(lines) + "\n"


def write_preview(path: str, text: str) -> None:
    Path(path).write_text(text, encoding="utf-8")
