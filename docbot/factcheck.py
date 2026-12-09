"""Check what a generated page says about the code against the code graph.

Only inline code spans are read, and only claims that can be decided from the graph:

- a file path (`pkg/mod.py`) must exist in the scan or on disk;
- a call such as `helper(x)` must name a function, class or imported name that exists, and
  `Class.method(x)` must name a method that the scanned class really has;
- a signature (`def f(a, b)` or `f(a: int) -> str`) must list the real parameter names.

Anything the graph cannot decide, such as a third-party function, a config key or a bare
word, is left alone: a wrong flag costs more trust than a missed one. Fenced code blocks
are not read, because examples there are often calls on made-up values.
"""

from __future__ import annotations

import ast
import builtins
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .graph import CodeGraph, parser_for
from .writer import ModuleDoc, Writer, WriterError, extract_summary

log = logging.getLogger(__name__)

_FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.DOTALL | re.MULTILINE)
_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_PATH = re.compile(r"^(?:\.{0,2}/)?(?:[\w.-]+/)*[\w.-]+\.[A-Za-z0-9]{1,5}$")
_CALL = re.compile(r"^(?:async\s+def\s+|def\s+|class\s+)?([A-Za-z_][\w.]*)\((.*)\)(\s*->.*)?$")
_BUILTINS = set(dir(builtins))
# Output and dependency folders: a `.js` file named there is generated, so it is not checked.
_GENERATED = ("dist/", "build/", "out/", "node_modules/", "coverage/", ".next/")
# Source files in these languages are not in the graph, so names defined there are unknown.
_OTHER_CODE = {
    ".go", ".rs", ".java", ".kt", ".rb", ".sh", ".c", ".h",
    ".cc", ".cpp", ".cs", ".php", ".swift", ".scala", ".lua", ".pl",
}


def _balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if depth < 0:
            return False
    return depth == 0


@dataclass(frozen=True)
class Issue:
    claim: str  # the code span as written
    problem: str  # what is wrong, in one sentence

    def __str__(self) -> str:
        return f"`{self.claim}`: {self.problem}"


def code_spans(markdown: str) -> list[str]:
    """Inline code spans outside fenced blocks, in order, without duplicates."""
    text = _FENCE.sub("", markdown)
    seen: dict[str, None] = {}
    for m in _SPAN.finditer(text):
        span = m.group(2).strip()
        if span and "\n" not in span:
            seen.setdefault(span)
    return list(seen)


def _param_names(args: ast.arguments) -> list[str]:
    names = [a.arg for a in [*args.posonlyargs, *args.args]]
    if args.vararg:
        names.append(args.vararg.arg)
    names += [a.arg for a in args.kwonlyargs]
    if args.kwarg:
        names.append(args.kwarg.arg)
    return [n for n in names if n not in ("self", "cls")]


def _claimed_params(span: str) -> list[str] | None:
    """Parameter names written in a signature-like span, or None if it is not one."""
    m = _CALL.match(span)
    if not m or not _balanced(m.group(2)):
        return None
    is_def = span.startswith(("def ", "async def "))
    args = m.group(2)
    if not (is_def or m.group(3) or ":" in args):
        return None  # `f(a, b)` reads as a call with variables, not a signature
    try:
        tree = ast.parse(f"def _({args}): pass")
    except SyntaxError:
        return None
    return _param_names(tree.body[0].args)  # type: ignore[union-attr]


class FactChecker:
    def __init__(self, graph: CodeGraph, repo_root: str = ".", paths: list[str] | None = None):
        """`paths` are every scanned file. If some are in languages the graph cannot read,
        an unknown function name is not reported, because it may be defined there. The same
        goes when the graph holds code that is not Python: the Python builtins do not apply
        and a language's own globals (`parseInt`, `fetch`) are not in the graph."""
        self.graph = graph
        self.other_code = any(Path(p).suffix.lower() in _OTHER_CODE for p in paths or []) or any(
            info.language != "python" for info in graph.files.values()
        )
        self.root = Path(repo_root)
        self.by_name: dict[str, list] = {}
        for info in graph.files.values():
            for s in info.symbols:
                self.by_name.setdefault(s.name, []).append(s)
        self.imported = {
            n.split(".")[0]
            for info in graph.files.values()
            for imp in info.imports
            for n in [*imp.names, imp.alias, imp.target.split(".")[0]]
            if n
        }

    def _file_exists(self, path: str) -> bool:
        rel = path[2:] if path.startswith("./") else path
        if rel in self.graph.files:
            return True
        if "/" not in rel and any(p.rsplit("/", 1)[-1] == rel for p in self.graph.files):
            return True  # a bare name such as `app.py` matches any scanned file with that name
        if any(p.endswith("/" + rel) for p in self.graph.files):
            return True  # a path written from a subfolder
        try:
            return (self.root / rel).exists()
        except OSError:
            return False

    def _check_path(self, span: str) -> Issue | None:
        # Only files of a language the graph understands are checked, so generated output,
        # version numbers and host names are never flagged.
        if parser_for(span) is None or self._file_exists(span):
            return None
        rel = "/" + span.lstrip("./")
        if span.lower().endswith(".js") and (
            ".min." in span or any(f"/{g}" in rel for g in _GENERATED)
        ):
            return None  # bundles and build output are not in the scan
        return Issue(span, "this file does not exist in the repository")

    def _check_symbol(self, name: str, params: list[str] | None, span: str) -> Issue | None:
        parts = name.split(".")
        owner = parts[0]
        if len(parts) > 1:
            classes = [s for s in self.by_name.get(owner, []) if s.kind == "class"]
            if not classes:
                return None  # a module, a variable or a library: not decidable here
            if any(self._language(c) != "python" for c in classes):
                return None  # fields and inherited members are not all in the graph
            if any("(" in c.signature for c in classes) or (
                parts[1].startswith("__") and parts[1].endswith("__")
            ):
                return None  # members may be inherited, or implicit like `__init__`
            members = {
                s.name for s in self.graph_symbols() if s.parent in {c.qualname for c in classes}
            }
            if parts[1] not in members and len(parts) == 2:
                return Issue(span, f"class `{owner}` has no member `{parts[1]}`")
            return None
        found = self.by_name.get(owner, [])
        if not found:
            if (
                owner in _BUILTINS
                or owner in self.imported
                or self.other_code
                or not self._has_parsed_code()
            ):
                return None
            return Issue(span, f"no function or class named `{owner}` exists in the code")
        if params is not None:
            funcs = [s for s in found if s.kind != "class" and self._language(s) == "python"]
            if funcs and not any(self._params_match(params, self._params_of(s)) for s in funcs):
                actual = ", ".join(self._params_of(funcs[0]))
                return Issue(span, f"the real parameters are ({actual})")
        return None

    def _language(self, symbol) -> str:
        info = self.graph.files.get(symbol.file)
        return info.language if info else "python"

    def graph_symbols(self):
        return [s for info in self.graph.files.values() for s in info.symbols]

    def _has_parsed_code(self) -> bool:
        return any(info.symbols for info in self.graph.files.values())

    @staticmethod
    def _params_match(claimed: list[str], actual: list[str]) -> bool:
        """Docs often leave out `*args`, `**kwargs` and optional parameters, so the claimed
        names only have to be real parameters, in the real order."""
        positions = [actual.index(n) if n in actual else -1 for n in claimed]
        return -1 not in positions and positions == sorted(positions)

    @staticmethod
    def _params_of(symbol) -> list[str]:
        try:
            tree = ast.parse(f"{symbol.signature}: pass")
        except SyntaxError:
            return []
        return _param_names(tree.body[0].args)  # type: ignore[union-attr]

    def check(self, markdown: str, symbols: bool = True) -> list[Issue]:
        """Mistakes in `markdown`. Pass `symbols=False` to check file paths only."""
        issues: list[Issue] = []
        for span in code_spans(markdown):
            issue = None
            if _PATH.match(span) and not _CALL.match(span):
                issue = self._check_path(span)
            elif symbols and (m := _CALL.match(span)) and _balanced(m.group(2)):
                params = None if span.startswith("class ") else _claimed_params(span)
                issue = self._check_symbol(m.group(1), params, span)
            if issue:
                issues.append(issue)
        return issues


def module_facts(graph: CodeGraph, paths: list[str]) -> str:
    """The real files and signatures of a module, as plain lines for the correction request."""
    lines = []
    for path in sorted(paths):
        lines.append(path)
        info = graph.files.get(path)
        lines += [f"  {s.signature}" if s.kind != "class" else f"  class {s.qualname}"
                  for s in (info.symbols if info else [])]
    return "\n".join(lines)


def verify(
    doc: ModuleDoc, paths: list[str], graph: CodeGraph, writer: Writer, checker: FactChecker
) -> ModuleDoc:
    """Check a page, ask for one correction if it has mistakes, and check again.

    Returns the page to publish: with a note, and `unverified` set, for any mistake that is
    still there. Symbols are only checked when every file of the module is in a
    language the graph understands; file paths are always checked.
    """
    symbols = all(parser_for(p) for p in paths)
    issues = checker.check(doc.markdown, symbols)
    if not issues:
        return doc
    try:
        fixed = writer.correct(doc.markdown, [str(i) for i in issues], module_facts(graph, paths))
    except WriterError as e:
        log.warning("Could not correct %s: %s", doc.module, e)
        fixed = ""  # keep the original page and flag it below
    if fixed:
        doc = ModuleDoc(doc.module, fixed, extract_summary(fixed))
        issues = checker.check(fixed, symbols)
    if issues:
        doc = ModuleDoc(
            doc.module,
            doc.markdown.rstrip() + flag_note(issues),
            doc.summary,
            [str(i) for i in issues],
        )
    return doc


def flag_note(issues: list[Issue]) -> str:
    """A block appended to a page for mistakes that survived the correction."""
    lines = "\n".join(f"- {i}" for i in issues)
    return (
        "\n\n> **Unverified by Doc-Bot.** These statements did not match the code and could "
        "not be corrected automatically. Treat them with care:\n>\n"
        + "\n".join(f"> {line}" for line in lines.splitlines())
    )
