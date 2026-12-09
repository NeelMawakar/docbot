"""Score documentation pages so prompt or model changes can be compared.

Two heuristic scores per module page, computed with no network calls:

* coverage: the share of the module's public symbols (from the code graph) that the page
  mentions. A symbol counts as mentioned when its name appears as a whole word inside a code
  span or fenced code block, or in plain prose when the name looks like an identifier (it has
  an underscore, a digit or a capital letter). Plain lowercase names such as `add` must be in
  code, because the same word is common in prose. A method also counts when `Class.method`
  appears. Redefinitions of one name (property setters) count once.
* accuracy: the share of checkable claims that pass the fact checker. A claim is a code span
  the fact checker can decide: a path to a file in a language the graph reads, or a call
  or signature such as `add(a, b)`. Accuracy is 1 - mistakes / claims. With no claims it is
  `None` (not scored), and such pages are left out of the overall accuracy.

The overall scores pool every module (total mentioned / total public symbols, and total
passing / total claims), so a large module counts for more than a small one.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import Config
from .factcheck import _CALL, _FENCE, _PATH, FactChecker, _balanced, code_spans
from .graph import CodeGraph, parser_for
from .pipeline import _scan, run
from .scanner import ROOT_MODULE, Module
from .writer import Writer


class EvaluationError(Exception):
    pass


SCORE_VERSION = 1
SAMPLE_REPO = Path(__file__).resolve().parent.parent / "eval" / "sample_repo"
SAMPLE_NAME = "sample-shop"
_FENCE_BODY = re.compile(r"^(```|~~~).*?\n(.*?)^\1[ \t]*$", re.DOTALL | re.MULTILINE)


@dataclass
class ModuleScore:
    module: str
    page: bool  # False when there is no page for the module
    symbols: int = 0  # public symbols
    covered: int = 0
    missing: list[str] = field(default_factory=list)  # public symbols not mentioned
    claims: int = 0
    issues: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float | None:
        return round(self.covered / self.symbols, 4) if self.symbols else None

    @property
    def accuracy(self) -> float | None:
        if not self.claims:
            return None
        return round(1 - len(self.issues) / self.claims, 4)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["coverage"], d["accuracy"] = self.coverage, self.accuracy
        return d


def _split_code(markdown: str) -> tuple[str, str]:
    """(text that is code, prose). Code is every fenced block plus every inline span."""
    fenced = "\n".join(m.group(2) for m in _FENCE_BODY.finditer(markdown))
    prose = _FENCE.sub("", markdown)
    return fenced + "\n" + "\n".join(code_spans(markdown)), prose


def _word(name: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


def _identifier_like(name: str) -> bool:
    return "_" in name.strip("_") or any(c.isdigit() or c.isupper() for c in name)


def _mentioned(symbol, code: str, prose: str) -> bool:
    if symbol.parent and _word(symbol.qualname).search(code + "\n" + prose):
        return True
    if _word(symbol.name).search(code):
        return True
    return _identifier_like(symbol.name) and bool(_word(symbol.name).search(prose))


def count_claims(markdown: str, symbols: bool = True) -> int:
    """How many code spans on the page the fact checker can decide."""
    n = 0
    for span in code_spans(markdown):
        if _PATH.match(span) and not _CALL.match(span):
            n += parser_for(span) is not None
        elif symbols and (m := _CALL.match(span)) and _balanced(m.group(2)):
            n += 1
    return n


def score_module(
    module: str, paths: list[str], markdown: str | None, graph: CodeGraph, checker: FactChecker
) -> ModuleScore:
    """Score one page. `markdown` is None when the page does not exist."""
    unique = {}
    for p in sorted(paths):
        for s in graph.public_symbols(p):
            unique.setdefault(s.id, s)
    if markdown is None:
        missing = sorted(s.qualname for s in unique.values())
        return ModuleScore(module, False, len(unique), 0, missing)
    code, prose = _split_code(markdown)
    hit = [s for s in unique.values() if _mentioned(s, code, prose)]
    check_symbols = all(parser_for(p) for p in paths)  # as the pipeline does
    issues = checker.check(markdown, check_symbols)
    return ModuleScore(
        module,
        True,
        len(unique),
        len(hit),
        sorted(s.qualname for s in unique.values() if s not in hit),
        count_claims(markdown, check_symbols),
        [str(i) for i in issues],
    )


def page_stem(repo: str, module: str) -> str:
    """The file stem the Markdown output uses for a module page (no clash suffix)."""
    label = "Top-level files" if module == ROOT_MODULE else module
    return re.sub(r"[^A-Za-z0-9]+", "-", f"{repo} / {label}").strip("-").lower() or "page"


def load_pages(pages_dir: str, repo: str, modules: list[Module]) -> dict[str, str]:
    """Module name -> page text for every module whose Markdown file is in `pages_dir`."""
    root = Path(pages_dir)
    pages = {}
    for m in modules:
        f = root / f"{page_stem(repo, m.name)}.md"
        if f.is_file():
            pages[m.name] = f.read_text(encoding="utf-8", errors="replace")
    return pages


def evaluate(modules: list[Module], pages: dict[str, str], repo_root: str = ".") -> dict:
    """Score `pages` (module -> Markdown) against the code in `modules`. Deterministic."""
    graph = CodeGraph.build([f for m in modules for f in m.files])
    checker = FactChecker(graph, repo_root, [f.path for m in modules for f in m.files])
    rows = [
        score_module(m.name, [f.path for f in m.files], pages.get(m.name), graph, checker)
        for m in sorted(modules, key=lambda m: m.name)
    ]
    symbols = sum(r.symbols for r in rows)
    claims = sum(r.claims for r in rows)
    bad = sum(len(r.issues) for r in rows)
    return {
        "version": SCORE_VERSION,
        "modules": {r.module: r.to_dict() for r in rows},
        "overall": {
            "symbols": symbols,
            "covered": sum(r.covered for r in rows),
            "coverage": round(sum(r.covered for r in rows) / symbols, 4) if symbols else None,
            "claims": claims,
            "issues": bad,
            "accuracy": round(1 - bad / claims, 4) if claims else None,
            "missing_pages": sorted(r.module for r in rows if not r.page),
        },
    }


def to_json(scores: dict) -> str:
    return json.dumps(scores, indent=2, sort_keys=True) + "\n"


def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.1f}%"


def format_table(scores: dict) -> str:
    rows = scores["modules"]
    width = max([len("Module"), len("Overall"), *map(len, rows)])
    out = [f"{'Module'.ljust(width)}  Coverage  Accuracy  Claims"]
    for name, r in rows.items():
        cov = "no page" if not r["page"] else _pct(r["coverage"])
        out.append(f"{name.ljust(width)}  {cov:>8}  {_pct(r['accuracy']):>8}  {r['claims']:>6}")
    o = scores["overall"]
    cov, acc = _pct(o["coverage"]), _pct(o["accuracy"])
    out.append(f"{'Overall'.ljust(width)}  {cov:>8}  {acc:>8}  {o['claims']:>6}")
    out.append("Scores are heuristics: see 'Evaluating documentation' in the README.")
    return "\n".join(out)


def compare(old: dict, new: dict) -> dict:
    """Score changes in percentage points. A metric missing on either side is None."""

    def diff(a, b):
        return None if a is None or b is None else round((b - a) * 100, 1)

    mods = {}
    for name in sorted(old["modules"].keys() | new["modules"].keys()):
        a, b = old["modules"].get(name), new["modules"].get(name)
        mods[name] = {
            "status": "added" if a is None else "removed" if b is None else "both",
            "coverage": diff(a and a["coverage"], b and b["coverage"]),
            "accuracy": diff(a and a["accuracy"], b and b["accuracy"]),
        }
    return {
        "modules": mods,
        "overall": {
            k: diff(old["overall"][k], new["overall"][k]) for k in ("coverage", "accuracy")
        },
    }


def format_compare(delta: dict) -> str:
    rows = delta["modules"]
    width = max([len("Module"), len("Overall"), *map(len, rows)])
    out = [f"{'Module'.ljust(width)}  Coverage  Accuracy  (points)"]

    def fmt(v):
        return "n/a" if v is None else (f"{v:+.1f}" if v else "0.0")

    for name, r in rows.items():
        note = "" if r["status"] == "both" else f"  {r['status']}"
        out.append(f"{name.ljust(width)}  {fmt(r['coverage']):>8}  {fmt(r['accuracy']):>8}{note}")
    o = delta["overall"]
    out.append(f"{'Overall'.ljust(width)}  {fmt(o['coverage']):>8}  {fmt(o['accuracy']):>8}")
    return "\n".join(out)


def load_scores(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise EvaluationError(f"Cannot read scores from {path}: {e}") from e
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("modules"), dict)
        or not isinstance(data.get("overall"), dict)
        or not {"coverage", "accuracy"} <= data["overall"].keys()
    ):
        raise EvaluationError(f"{path} is not an evaluation result")
    if data.get("version") != SCORE_VERSION:
        raise EvaluationError(
            f"{path} has score version {data.get('version')}, expected {SCORE_VERSION}"
        )
    return data


def evaluate_dir(cfg: Config, pages_dir: str) -> dict:
    """Score the Markdown pages in `pages_dir` against the repo in `cfg.repo_root`.

    Page files are found by the names Markdown output gives them, from `cfg.repo_name`.
    """
    if not Path(pages_dir).is_dir():
        raise EvaluationError(f"Pages folder not found: {pages_dir}")
    cfg.output, cfg.markdown_dir = "markdown", str(Path(pages_dir).resolve())  # not scanned
    modules = _scan(cfg)
    if not modules:
        raise EvaluationError("No source files matched. Check the include and exclude patterns.")
    pages = load_pages(pages_dir, cfg.repo_name, modules)
    if not pages:
        raise EvaluationError(
            f"No page files for repo name '{cfg.repo_name}' found in {pages_dir}. "
            "Check the folder and --repo-name."
        )
    return evaluate(modules, pages, cfg.repo_root)


def evaluate_sample(cfg: Config, out_dir: str, writer: Writer | None = None) -> dict:
    """Document the bundled sample repository with the configured writer, then score it.

    This makes real Claude requests unless a `writer` is passed (tests pass a fake).
    """
    if not SAMPLE_REPO.is_dir():
        raise EvaluationError(f"The sample repository is missing: {SAMPLE_REPO}")
    cfg.repo_root, cfg.repo_name = str(SAMPLE_REPO), SAMPLE_NAME
    cfg.output, cfg.markdown_dir = "markdown", str(Path(out_dir).resolve())
    cfg.dry_run, cfg.force, cfg.include = False, True, []
    cfg.module_depth = 1
    result = run(cfg, writer)
    if result.failed:
        raise EvaluationError("Could not document: " + "; ".join(result.failed))
    return evaluate_dir(cfg, out_dir)
