"""A graph of the repo's modules, symbols, imports and calls, built with `ast`.

Languages plug in through `LanguageParser`: a parser turns one file into a `FileInfo`
(symbols, imports, calls as plain names) and `CodeGraph` does the language-independent work
of linking them. Python (below) and TypeScript/JavaScript (`graph_ts.py`) are built in; call
`register_parser` to add another.

A parser whose import targets are file paths, not dotted names, may define
`resolve_import(path, target, files)` to map a target to a scanned file itself, and
`self_names` for the receiver of its method calls (`this`).

Resolution is static and best effort. An import that points outside the scanned files, or a
call on a value whose type is unknown, stays unresolved rather than being guessed.
"""

from __future__ import annotations

import ast
import hashlib
import sys
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from typing import Protocol

from .scanner import SourceFile

GRAPH_VERSION = 1


@dataclass
class Symbol:
    id: str  # "path::qualname"; redefinitions of one name (property setters) share an id
    kind: str  # function, async_function, class, method, async_method
    name: str
    qualname: str
    file: str
    line: int
    signature: str
    public: bool
    parent: str = ""  # qualname of the enclosing class, if any


@dataclass
class Import:
    target: str  # dotted name as written, with leading dots for relative imports
    names: list[str]  # names taken with `from x import a, b`; empty for `import x`
    line: int
    alias: str = ""  # `import x as y` -> "y"
    resolved: str = ""  # repo file the import points to, or "" when outside the scan
    submodules: list[str] = field(default_factory=list)  # files named by `from pkg import mod`


@dataclass
class Call:
    caller: str  # symbol id, or "path::<module>" for module-level code
    callee: str  # the call as written: "f", "obj.method", "mod.f"
    line: int
    resolved: str = ""  # symbol id, or "" when it could not be determined


@dataclass
class FileInfo:
    path: str
    language: str
    symbols: list[Symbol] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)
    error: str = ""  # why the file could not be parsed
    default_export: str = ""  # qualname of the symbol a default import receives, if any


class LanguageParser(Protocol):
    language: str
    extensions: tuple[str, ...]

    def parse(self, path: str, text: str) -> FileInfo: ...

    def module_names(self, path: str) -> list[str]:
        """Dotted names other files may use to import this file. The first is the full path
        from the repo root; the rest drop leading folders one at a time."""
        ...

    def resolve_relative(self, path: str, target: str) -> str:
        """Turn a relative import target such as `..x` into an absolute dotted name."""
        ...


# ---------------------------------------------------------------- Python


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _dotted(node: ast.AST) -> str:
    """`a.b.c` for a chain of names and attributes; empty for anything else."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _all_names(tree: ast.Module) -> set[str] | None:
    """The names in a top-level `__all__ = [...]`, or None when there is none."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            if isinstance(node.value, (ast.List, ast.Tuple)):
                return {
                    e.value
                    for e in node.value.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                }
    return None


class _PythonVisitor(ast.NodeVisitor):
    def __init__(self, path: str, exported: set[str] | None):
        self.info = FileInfo(path, "python")
        self.exported = exported
        self.scope: list[tuple[str, str]] = []  # (kind, name) of enclosing class/function
        self.module_id = f"{path}::<module>"

    def _qual(self, name: str) -> str:
        return ".".join([n for _, n in self.scope] + [name])

    def _caller(self) -> str:
        """The innermost enclosing function, or the module for module and class-body code."""
        for i in range(len(self.scope) - 1, -1, -1):
            if self.scope[i][0] == "function":
                return f"{self.info.path}::{'.'.join(n for _, n in self.scope[: i + 1])}"
        return self.module_id

    def _is_public(self, name: str) -> bool:
        if any(k == "function" for k, _ in self.scope):
            return False  # nested in a function: not reachable from outside
        names = [n for _, n in self.scope] + [name]
        top = names[0]
        if self.exported is not None:
            if top not in self.exported:
                return False  # `__all__` decides; members follow their class
        elif top.startswith("_") and not (
            len(names) == 1 and top.startswith("__") and top.endswith("__")
        ):
            return False
        return not any(n.startswith("_") for n in names[1:])

    def _add(self, node, kind: str, signature: str) -> None:
        qual = self._qual(node.name)
        parent = ".".join(n for _, n in self.scope) if self.scope else ""
        in_class = bool(self.scope) and self.scope[-1][0] == "class"
        if kind != "class" and in_class:
            kind = "method" if kind == "function" else "async_method"
        self.info.symbols.append(
            Symbol(
                id=f"{self.info.path}::{qual}",
                kind=kind,
                name=node.name,
                qualname=qual,
                file=self.info.path,
                line=node.lineno,
                signature=signature,
                public=self._is_public(node.name),
                parent=parent if in_class else "",
            )
        )

    def _function(self, node, kind: str) -> None:
        self._add(node, kind, _signature(node))
        for deco in node.decorator_list:
            self.visit(deco)
        for default in [*node.args.defaults, *node.args.kw_defaults]:
            if default is not None:
                self.visit(default)
        self.scope.append(("function", node.name))
        for child in node.body:
            self.visit(child)
        self.scope.pop()

    def visit_FunctionDef(self, node):
        self._function(node, "function")

    def visit_AsyncFunctionDef(self, node):
        self._function(node, "async_function")

    def visit_ClassDef(self, node):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        self._add(node, "class", f"class {node.name}({bases})" if bases else f"class {node.name}")
        for deco in node.decorator_list:
            self.visit(deco)
        for base in node.bases:
            self.visit(base)
        self.scope.append(("class", node.name))
        for child in node.body:
            self.visit(child)
        self.scope.pop()

    def visit_Import(self, node):
        for a in node.names:
            self.info.imports.append(Import(a.name, [], node.lineno, a.asname or ""))

    def visit_ImportFrom(self, node):
        target = "." * node.level + (node.module or "")
        names = [f"{a.name} as {a.asname}" if a.asname else a.name for a in node.names]
        self.info.imports.append(Import(target, names, node.lineno))

    def visit_Call(self, node):
        callee = _dotted(node.func)
        if callee:
            self.info.calls.append(Call(self._caller(), callee, node.lineno))
        self.generic_visit(node)


class PythonParser:
    language = "python"
    extensions = (".py",)

    def parse(self, path: str, text: str) -> FileInfo:
        try:
            tree = ast.parse(text, filename=path)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as e:
            return FileInfo(path, self.language, error=f"{type(e).__name__}: {e}")
        visitor = _PythonVisitor(path, _all_names(tree))
        try:
            visitor.visit(tree)
        except RecursionError as e:  # an expression nested deeper than the interpreter allows
            return FileInfo(path, self.language, error=f"RecursionError: {e}")
        return visitor.info

    def is_external(self, name: str) -> bool:
        return name.split(".")[0] in sys.stdlib_module_names

    def module_names(self, path: str) -> list[str]:
        parts = list(PurePosixPath(path).with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        # `src/pkg/mod.py` can be imported as `src.pkg.mod`, `pkg.mod` or (from a
        # sibling) `mod`; leading folders are dropped one at a time.
        return [".".join(parts[i:]) for i in range(len(parts))]

    def resolve_relative(self, path: str, target: str) -> str:
        dots = len(target) - len(target.lstrip("."))
        rest = target[dots:]
        pkg = list(PurePosixPath(path).parent.parts)
        if dots - 1 > len(pkg):
            return ""
        base = pkg[: len(pkg) - (dots - 1)] if dots > 1 else pkg
        return ".".join(base + ([rest] if rest else []))


_PARSERS: dict[str, LanguageParser] = {}


def register_parser(parser: LanguageParser) -> None:
    """Handle the file extensions of `parser` with it. A later registration wins."""
    for ext in parser.extensions:
        _PARSERS[ext] = parser


register_parser(PythonParser())


def parser_for(path: str) -> LanguageParser | None:
    return _PARSERS.get(PurePosixPath(path).suffix.lower())


# ---------------------------------------------------------------- the graph


class CodeGraph:
    def __init__(self, files: dict[str, FileInfo]):
        self.files = files
        self.symbols: dict[str, Symbol] = {s.id: s for f in files.values() for s in f.symbols}
        self._link()

    @classmethod
    def build(cls, sources: list[SourceFile]) -> CodeGraph:
        """Parse every file a parser exists for. Other files are not part of the graph."""
        files = {}
        for src in sources:
            parser = parser_for(src.path)
            if parser:
                files[src.path] = parser.parse(src.path, src.text)
        return cls(files)

    # -- linking

    def _index(self):
        """Per language: dotted name -> file for every way a file can be imported (names that
        match two files are dropped), and the same for the full path from the repo root."""
        index: dict[str, dict[str, str]] = {}
        exact: dict[str, dict[str, str]] = {}
        ambiguous: dict[str, set[str]] = {}
        for path in sorted(self.files):
            parser = parser_for(path)
            if not parser:
                continue
            names = index.setdefault(parser.language, {})
            bad = ambiguous.setdefault(parser.language, set())
            for i, name in enumerate(parser.module_names(path)):
                if name in names and names[name] != path:
                    bad.add(name)
                names.setdefault(name, path)
                if i == 0:
                    exact.setdefault(parser.language, {}).setdefault(name, path)
        for lang, bad in ambiguous.items():
            for name in bad:
                del index[lang][name]
        return index, exact

    def _lookup(self, path: str, parser, name: str) -> str:
        """The scanned file `name` means. A full path from the repo root always wins. A
        shorter name (`pkg.mod` for `src/pkg/mod.py`) is accepted only if it is not the name
        of a standard-library module, so `pkg/logging.py` does not capture `import logging`."""
        if not name:
            return ""
        lang = parser.language
        if name in self._exact.get(lang, {}):
            return self._exact[lang][name]
        is_external = getattr(parser, "is_external", None)
        if is_external and is_external(name):
            return ""
        return self._names.get(lang, {}).get(name, "")

    def _link(self) -> None:
        self._names, self._exact = self._index()
        for path, info in self.files.items():
            parser = parser_for(path)
            # local name -> ("file", path) for `import x`, ("symbol", id) for `from x import f`
            local: dict[str, tuple[str, str]] = {}
            for imp in info.imports:
                target = imp.target
                resolver = getattr(parser, "resolve_import", None)
                if resolver:
                    imp.resolved = resolver(path, target, self.files)
                else:
                    if target.startswith("."):
                        target = parser.resolve_relative(path, target) if parser else ""
                    imp.resolved = self._lookup(path, parser, target) if target else ""
                if imp.names:
                    for item in imp.names:
                        name, _, alias = item.partition(" as ")
                        local_name = alias or name
                        sym = f"{imp.resolved}::{name}" if imp.resolved else ""
                        if name == "default" and imp.resolved:
                            default = self.files[imp.resolved].default_export
                            sym = f"{imp.resolved}::{default}" if default else ""
                        if sym in self.symbols:
                            local[local_name] = ("symbol", sym)
                            continue
                        if resolver:
                            continue  # file-path imports have no `from pkg import module`
                        sub = self._lookup(path, parser, f"{target}.{name}" if target else name)
                        if sub:  # `from pkg import module`
                            local[local_name] = ("file", sub)
                            imp.submodules.append(sub)
                elif imp.resolved:
                    local[imp.alias or imp.target] = ("file", imp.resolved)
            own = {s.qualname: s.id for s in info.symbols}
            for call in info.calls:
                call.resolved = self._resolve_call(call, path, own, local)

    def _resolve_call(self, call, path, own, local) -> str:
        parts = call.callee.split(".")
        scope = call.caller.partition("::")[2].split(".") if "<module>" not in call.caller else []
        if len(parts) == 1:
            # a function defined inside the caller (or an enclosing function), then the file
            for i in range(len(scope), -1, -1):
                found = own.get(".".join([*scope[:i], parts[0]]))
                if found:
                    return found
            kind, value = local.get(parts[0], ("", ""))
            return value if kind == "symbol" else ""
        receivers = getattr(parser_for(path), "self_names", ("self", "cls"))
        if parts[0] in receivers:
            for i in range(len(scope) - 1, 0, -1):
                owner = ".".join(scope[:i])
                if any(s.qualname == owner and s.kind == "class" for s in self.files[path].symbols):
                    return own.get(f"{owner}.{parts[1]}", "") if len(parts) == 2 else ""
            return ""
        if call.callee in own:
            return own[call.callee]  # Class.method in this file
        for i in range(len(parts) - 1, 0, -1):
            kind, value = local.get(".".join(parts[:i]), ("", ""))
            rest = ".".join(parts[i:])
            if kind == "file":
                return f"{value}::{rest}" if f"{value}::{rest}" in self.symbols else ""
            if kind == "symbol":
                return f"{value}.{rest}" if f"{value}.{rest}" in self.symbols else ""
        return ""

    # -- queries

    def file_dependencies(self) -> dict[str, set[str]]:
        """File -> the other scanned files it imports."""
        deps: dict[str, set[str]] = {p: set() for p in self.files}
        for path, info in self.files.items():
            for imp in info.imports:
                deps[path].update(t for t in [imp.resolved, *imp.submodules] if t)
            deps[path].discard(path)
        return deps

    def dependents(self, path: str) -> set[str]:
        return {p for p, d in self.file_dependencies().items() if path in d}

    def public_symbols(self, path: str) -> list[Symbol]:
        info = self.files.get(path)
        return [s for s in info.symbols if s.public] if info else []

    def interface_hash(self, path: str) -> str:
        """Changes when the public names or signatures of a file change, not when bodies do."""
        h = hashlib.sha256()
        for s in sorted(self.public_symbols(path), key=lambda s: s.id):
            h.update(f"{s.kind}|{s.qualname}|{s.signature}\n".encode())
        return h.hexdigest()

    def to_dict(self) -> dict:
        return {
            "version": GRAPH_VERSION,
            "files": {
                p: {
                    "language": i.language,
                    **({"error": i.error} if i.error else {}),
                    "symbols": [asdict(s) for s in i.symbols],
                    "imports": [asdict(x) for x in i.imports],
                    "calls": [asdict(c) for c in i.calls],
                }
                for p, i in sorted(self.files.items())
            },
        }


from . import graph_ts  # noqa: E402,F401  (registers the TypeScript and JavaScript parser)
