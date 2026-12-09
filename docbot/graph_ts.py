"""TypeScript and JavaScript for the code graph, read with a small hand-written scanner.

There is no dependency on a TypeScript compiler. A tokenizer reads comments, strings,
template literals and regular expressions safely (it always moves forward and gives up with
an error on unbalanced brackets or unterminated comments and templates), then a declaration
scanner picks out functions, arrow-function constants, classes and their methods, interfaces,
enums and type aliases, imports and calls.

This is not a full parser. It reads the shape of the top level of a file and does not
understand every corner of the syntax, so unusual code can be missed or read wrongly; it
never invents a symbol that is not written in the file.
"""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath

from .graph import Call, FileInfo, Import, Symbol, register_parser

_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_JS = (".js", ".jsx", ".mjs", ".cjs")
_MAX_SIGNATURE = 300

_KEYWORDS_BEFORE_REGEX = {
    "return",
    "typeof",
    "instanceof",
    "in",
    "of",
    "new",
    "delete",
    "void",
    "throw",
    "case",
    "do",
    "else",
    "yield",
    "await",
}
_NO_CALL = {
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "function",
    "return",
    "typeof",
    "await",
    "void",
    "delete",
    "in",
    "of",
    "new",
    "throw",
    "case",
    "do",
    "else",
    "super",
    "with",
    "yield",
    "instanceof",
    "class",
    "extends",
    "async",
    "import",
}
# Tokens after which a new line continues the same statement, and tokens that continue one
# when they start a line. Used where automatic semicolon insertion decides where a
# declaration ends.
_CONT_PREV = {
    "=",
    ",",
    ":",
    "?",
    ".",
    "?.",
    "+",
    "-",
    "*",
    "/",
    "%",
    "&",
    "|",
    "^",
    "!",
    "~",
    "<",
    ">",
    "=>",
    "&&",
    "||",
    "??",
    "extends",
    "keyof",
    "typeof",
    "in",
    "of",
    "instanceof",
    "as",
    "satisfies",
    "new",
    "await",
    "implements",
    "is",
    "asserts",
    "infer",
    "(",
    "[",
    "{",
}
_CONT_NEXT = {
    ".",
    "?.",
    "(",
    "[",
    "+",
    "-",
    "*",
    "/",
    "%",
    "&",
    "|",
    "^",
    "<",
    ">",
    "=",
    "?",
    ":",
    "&&",
    "||",
    "??",
    ",",
    "=>",
    "as",
    "satisfies",
    "instanceof",
    "in",
    "extends",
    "implements",
}
_NOT_STATEMENT_START = {
    "=",
    "(",
    ",",
    ":",
    "?",
    "=>",
    "||",
    "&&",
    "??",
    "[",
    "+",
    "-",
    "*",
    "/",
    "!",
    "return",
    "typeof",
    "await",
    "yield",
    "new",
    "in",
    "of",
    ".",
    "?.",
    "...",
    "<",
    ">",
    "|",
    "&",
}
_DECL_WORDS = {
    "export",
    "import",
    "function",
    "class",
    "interface",
    "type",
    "enum",
    "const",
    "let",
    "var",
    "declare",
    "abstract",
    "async",
    "module",
    "exports",
    "namespace",
}
_MEMBER_MODS = {
    "public",
    "private",
    "protected",
    "static",
    "readonly",
    "abstract",
    "override",
    "async",
    "get",
    "set",
    "declare",
    "accessor",
}
_TYPE_OPS = {":", "|", "&", "=>", "<", ",", "extends", "keyof", "?", "(", "[", "is", "asserts"}
_OPEN = {"(": ")", "[": "]", "{": "}"}


class _Tok:
    __slots__ = ("kind", "text", "line", "start", "end", "nl")

    def __init__(self, kind, text, line, start, end, nl):
        self.kind, self.text, self.line = kind, text, line
        self.start, self.end, self.nl = start, end, nl  # nl: a line break comes before it


# ---------------------------------------------------------------- tokenizer


def _is_id_start(c: str) -> bool:
    return c.isalpha() or c in "_$" or ord(c) > 127


def _is_id_part(c: str) -> bool:
    return c.isalnum() or c in "_$" or ord(c) > 127


def _skip_string(text: str, i: int) -> int:
    """End of the string that starts at `i`. A string ends at a line break if not closed."""
    quote, j, n = text[i], i + 1, len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
        elif ch == quote:
            return j + 1
        elif ch == "\n":
            return j
        else:
            j += 1
    return n


def _scan_template(text: str, i: int, depth: int) -> int:
    if depth > 40:
        raise ValueError("template literals are nested too deeply")
    j, n = i + 1, len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
        elif ch == "`":
            return j + 1
        elif ch == "$" and text[j + 1 : j + 2] == "{":
            j = _skip_interpolation(text, j + 2, depth)
        else:
            j += 1
    raise ValueError("unterminated template literal")


def _skip_interpolation(text: str, j: int, depth: int) -> int:
    n, level = len(text), 1
    while j < n:
        ch = text[j]
        if ch == "{":
            level += 1
        elif ch == "}":
            level -= 1
            if level == 0:
                return j + 1
        elif ch in "'\"":
            j = _skip_string(text, j)
            continue
        elif ch == "`":
            j = _scan_template(text, j, depth + 1)
            continue
        elif text.startswith("//", j):
            k = text.find("\n", j)
            j = n if k < 0 else k
            continue
        elif text.startswith("/*", j):
            k = text.find("*/", j + 2)
            j = n if k < 0 else k + 2
            continue
        j += 1
    raise ValueError("unterminated template literal")


def _regex_end(text: str, i: int) -> int:
    """End of a regular expression literal starting at `i`, or -1 if it is not one."""
    j, n, in_class = i + 1, len(text), False
    while j < n:
        ch = text[j]
        if ch == "\n":
            return -1
        if ch == "\\":
            j += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            j += 1
            while j < n and text[j].isalpha():
                j += 1
            return j
        j += 1
    return -1


def _tokenize(text: str) -> tuple[list[_Tok], list[int]]:
    """Tokens (comments and white space dropped) and, for each bracket, the index of its mate.
    Raises ValueError for an unterminated comment or template or for unbalanced brackets."""
    toks: list[_Tok] = []
    match: list[int] = []
    stack: list[int] = []
    i, n, line, nl = 0, len(text), 1, False
    if text.startswith("#!"):
        k = text.find("\n")
        i = n if k < 0 else k

    def add(kind, start, end):
        nonlocal nl
        toks.append(_Tok(kind, text[start:end], line, start, end, nl))
        match.append(-1)
        nl = False

    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            nl = True
            i += 1
        elif c.isspace() or c == "\ufeff":
            i += 1
        elif text.startswith("//", i):
            k = text.find("\n", i)
            i = n if k < 0 else k
        elif text.startswith("/*", i):
            k = text.find("*/", i + 2)
            if k < 0:
                raise ValueError(f"unterminated comment on line {line}")
            lines = text.count("\n", i, k)
            line += lines
            nl = nl or lines > 0
            i = k + 2
        elif c in "'\"":
            j = _skip_string(text, i)
            add("str", i, j)
            line += text.count("\n", i, j)
            i = j
        elif c == "`":
            j = _scan_template(text, i, 0)
            add("tmpl", i, j)
            line += text.count("\n", i, j)
            i = j
        elif _is_id_start(c) or (c == "#" and i + 1 < n and _is_id_start(text[i + 1])):
            j = i + 1
            while j < n and _is_id_part(text[j]):
                j += 1
            add("id", i, j)
            i = j
        elif c.isdigit() or (c == "." and text[i + 1 : i + 2].isdigit()):
            j = i + 1
            while j < n and (
                _is_id_part(text[j]) or text[j] == "." or (text[j] in "+-" and text[j - 1] in "eE")
            ):
                j += 1
            add("num", i, j)
            i = j
        else:
            if c == "/":
                prev = toks[-1] if toks else None
                allowed = prev is None or (
                    prev.text in _KEYWORDS_BEFORE_REGEX
                    if prev.kind == "id"
                    else prev.kind == "punct" and prev.text not in (")", "]", "<")
                )
                end = _regex_end(text, i) if allowed else -1
                if end > 0:
                    add("regex", i, end)
                    i = end
                    continue
            if text.startswith("...", i):
                length = 3
            elif text.startswith("=>", i):
                length = 2
            elif text.startswith("?.", i) and not text[i + 2 : i + 3].isdigit():
                length = 2
            else:
                length = 1
            add("punct", i, i + length)
            idx = len(toks) - 1
            if c in _OPEN:
                stack.append(idx)
            elif c in ")]}":
                if not stack or _OPEN[toks[stack[-1]].text] != c:
                    raise ValueError(f"unbalanced '{c}' on line {line}")
                mate = stack.pop()
                match[mate], match[idx] = idx, mate
            i += length
    if stack:
        raise ValueError(f"unclosed '{toks[stack[-1]].text}' on line {toks[stack[-1]].line}")
    return toks, match


# ---------------------------------------------------------------- scanner


class _Scanner:
    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        self.t, self.match = _tokenize(text)
        self.n = len(self.t)
        lang = "javascript" if PurePosixPath(path).suffix.lower() in _JS else "typescript"
        self.info = FileInfo(path, lang)
        self.module_id = f"{path}::<module>"
        self.exported_ids: set[str] = set()  # top-level symbols named by an export statement
        self.exported_names: set[str] = set()
        self.private_ids: set[str] = set()  # members marked private or protected
        self.public_classes: set[str] = set()

    # -- helpers

    def tx(self, k: int) -> str:
        return self.t[k].text if 0 <= k < self.n else ""

    def slice(self, a: int, b: int) -> str:
        """The source of tokens a..b-1 with comments dropped and white space collapsed."""
        if a >= b:
            return ""
        parts = [self.t[a].text]
        for k in range(a + 1, b):
            gap = self.text[self.t[k - 1].end : self.t[k].start]
            parts.append(" " if gap else "")
            parts.append(self.t[k].text)
        out = " ".join("".join(parts).split())
        return out if len(out) <= _MAX_SIGNATURE else out[: _MAX_SIGNATURE - 1] + "…"

    def group_end(self, k: int) -> int:
        return self.match[k] + 1

    def skip_angle(self, k: int) -> int:
        """Index after the `>` that closes the `<` at `k`; `k + 1` if it does not close."""
        depth, j, limit = 0, k, min(self.n, k + 400)
        while j < limit:
            x = self.t[j].text
            if x == "<":
                depth += 1
            elif x == ">":
                depth -= 1
                if depth == 0:
                    return j + 1
            elif x in _OPEN:
                j = self.match[j]
            elif x == ";":
                break
            j += 1
        return k + 1

    def asi_break(self, k: int) -> bool:
        x, prev = self.t[k], self.t[k - 1]
        return x.nl and prev.text not in _CONT_PREV and x.text not in _CONT_NEXT

    def skip_expression(self, start: int) -> int:
        """End of the expression or declaration at `start`: the `;`, `,` or closing bracket
        that ends it, or the line break where a new statement begins."""
        k = start
        if k < self.n and self.t[k].text == "<":
            k = self.skip_angle(k)
        while k < self.n:
            x = self.t[k]
            if x.text in (";", ",", ")", "]", "}"):
                return k
            if k > start and self.asi_break(k):
                return k
            k = self.group_end(k) if x.text in _OPEN else k + 1
        return k

    def skip_type(self, start: int) -> int:
        """End of a type annotation: stops at `=`, `;`, `,`, a closing bracket or the line
        break that ends the statement. `<...>` is always read as type arguments here."""
        k = start
        while k < self.n:
            x = self.t[k]
            if x.text in ("=", ";", ",", ")", "]", "}"):
                return k
            if k > start and self.asi_break(k):
                return k
            if x.text == "<":
                k = self.skip_angle(k)
            elif x.text in _OPEN:
                k = self.group_end(k)
            else:
                k += 1
        return k

    def find_body(self, k: int) -> tuple[int, int]:
        """After a parameter list: (index of the `{` that opens the body or -1, end index)."""
        start = k
        while k < self.n:
            x = self.t[k]
            prev = self.t[k - 1]
            if x.text == "{":
                if prev.text in _TYPE_OPS and k > start:
                    k = self.group_end(k)  # an object type, as in `): { a: number } {`
                    continue
                return k, self.group_end(k)
            if x.text in (";", "}", ")", "]"):
                return -1, k
            if k > start and self.asi_break(k):
                return -1, k
            if x.text == "<":
                k = self.skip_angle(k)
            elif x.text in _OPEN:
                k = self.group_end(k)
            else:
                k += 1
        return -1, k

    def at_statement_start(self, i: int) -> bool:
        if i == 0:
            return True
        prev, x = self.t[i - 1], self.t[i]
        if prev.text in (";", "}", "{", ")", "export", "default", "declare", "abstract", "async"):
            return True
        return x.nl and prev.text not in _NOT_STATEMENT_START

    # -- symbols

    def add_symbol(self, kind, name, line, signature, exported=False, parent="", member_ok=True):
        qual = f"{parent}.{name}" if parent else name
        sym = Symbol(
            id=f"{self.path}::{qual}",
            kind=kind,
            name=name,
            qualname=qual,
            file=self.path,
            line=line,
            signature=signature,
            public=False,
            parent=parent,
        )
        self.info.symbols.append(sym)
        if parent:
            if not member_ok:
                self.private_ids.add(sym.id)
        elif exported:
            self.exported_ids.add(sym.id)
        return sym

    def finish(self) -> FileInfo:
        for s in self.info.symbols:
            if s.parent:
                top = f"{self.path}::{s.parent}"
                s.public = (
                    top in self.public_classes
                    and s.id not in self.private_ids
                    and not s.name.startswith(("_", "#"))
                )
            else:
                s.public = (
                    s.id in self.exported_ids or s.name in self.exported_names
                ) and not s.name.startswith("_")
                if s.kind == "class" and s.public:
                    self.public_classes.add(s.id)
        # member visibility depends on the class, which may be exported after the members
        # are read, so it is settled once all classes are known
        for s in self.info.symbols:
            if s.parent:
                s.public = (
                    f"{self.path}::{s.parent}" in self.public_classes
                    and s.id not in self.private_ids
                    and not s.name.startswith(("_", "#"))
                )
        return self.info

    # -- calls and requires

    def scan_range(self, a: int, b: int, caller: str) -> None:
        t, k = self.t, a
        while k < b:
            x = t[k]
            if x.kind != "id":
                k += 1
                continue
            prev = t[k - 1].text if k > 0 else ""
            if (
                x.text in ("require", "import")
                and prev not in (".", "?.")
                and self.tx(k + 1) == "("
                and k + 3 < self.n
                and t[k + 2].kind == "str"
                and t[k + 3].text == ")"
            ):
                self.add_require(k, x.text == "require")
                k += 4
                continue
            if x.text in _NO_CALL or prev in (".", "?."):
                k += 1
                continue
            m = k
            parts = [x.text]
            while self.tx(m + 1) in (".", "?.") and m + 2 < self.n and t[m + 2].kind == "id":
                parts.append(t[m + 2].text)
                m += 2
            q = m + 1
            if self.tx(q) == "!":
                q += 1
            if self.tx(q) == "<":
                after = self.skip_angle(q)
                q = after if after > q + 1 and self.tx(after) == "(" else q
            if self.tx(q) == "(" and prev not in ("function", "class", "get", "set", "*"):
                if not (prev in ("{", ",") and self.tx(self.group_end(q)) == "{"):
                    self.info.calls.append(Call(caller, ".".join(parts), x.line))
            k = m + 1

    def add_require(self, k: int, is_require: bool) -> None:
        t = self.t
        target = _unquote(t[k + 2].text)
        line = t[k].line
        if not is_require:  # dynamic import(): a dependency, with no names to follow
            self.info.imports.append(Import(target, [], line))
            return
        p = k - 1
        if p >= 1 and t[p].text == "=" and t[p - 1].kind == "id" and self.tx(p - 2) != ".":
            self.info.imports.append(Import(target, [], line, alias=t[p - 1].text))
        elif p >= 1 and t[p].text == "=" and t[p - 1].text == "}":
            names = self.pattern_names(self.match[p - 1], p - 1)
            self.info.imports.append(Import(target, names, line))
        else:
            self.info.imports.append(Import(target, [], line))

    def pattern_names(self, a: int, b: int) -> list[str]:
        """Names taken in `{ a, b: c, ...rest }`, as `a` and `b as c`."""
        names, k = [], a + 1
        while k < b:
            x = self.t[k]
            if x.kind == "id":
                if self.tx(k + 1) == ":" and k + 2 < b and self.t[k + 2].kind == "id":
                    names.append(f"{x.text} as {self.t[k + 2].text}")
                    k += 3
                    continue
                if self.tx(k - 1) != "...":
                    names.append(x.text)
            if x.text in _OPEN or (x.text == ":" and self.tx(k + 1) in _OPEN):
                k = self.group_end(k + (x.text == ":"))
                continue
            k += 1
        return names

    # -- module level

    def run(self) -> FileInfo:
        i = scan_from = 0
        while i < self.n:
            end = None
            if self.t[i].text in _DECL_WORDS or self.t[i].text == "@":
                if self.at_statement_start(i):
                    end = self.declaration(i, scan_from)
            if end is None:
                i += 1
                continue
            i = max(end, i + 1)
            scan_from = i
        self.scan_range(scan_from, self.n, self.module_id)
        return self.finish()

    def declaration(self, i: int, scan_from: int) -> int | None:
        """Read the declaration at `i`. Returns the index after it, or None if there is none.
        Code between `scan_from` and the declaration is scanned for calls first."""
        t = self.t
        j = i
        if t[j].text == "@":
            self.scan_range(scan_from, j, self.module_id)
            scan_from = j
            j = self.skip_decorators(j)
            if j >= self.n:
                return j
        exported = default = False
        while (
            j < self.n
            and t[j].kind == "id"
            and t[j].text in ("export", "default", "declare", "abstract", "async")
        ):
            word = t[j].text
            if word == "async" and not (self.tx(j + 1) == "function" and not t[j + 1].nl):
                break
            if word == "export":
                exported = True
                nxt = j + 1
                if self.tx(nxt) == "type" and self.tx(nxt + 1) in ("{", "*"):
                    nxt += 1
                if self.tx(nxt) == "{":
                    self.scan_range(scan_from, i, self.module_id)
                    return self.export_list(nxt)
                if self.tx(nxt) == "*":
                    self.scan_range(scan_from, i, self.module_id)
                    return self.export_star(nxt)
                if self.tx(nxt) == "=":
                    self.scan_range(scan_from, i, self.module_id)
                    if self.tx(nxt + 1) and t[nxt + 1].kind == "id":
                        self.exported_names.add(t[nxt + 1].text)
                        self.info.default_export = t[nxt + 1].text
                    return nxt + 1
            elif word == "default":
                default = True
            j += 1
        if j >= self.n:
            return j
        word = t[j].text
        self.scan_range(scan_from, i, self.module_id)

        if t[j].kind == "id":
            if word == "import" and j == i:
                return self.import_decl(j)
            if word == "function":
                async_at = j - 1 if j > 0 and t[j - 1].text == "async" else None
                return self.function_decl(j, exported, default, async_at)
            if word == "class":
                return self.class_decl(j, exported, default)
            if word == "interface" and self.tx(j + 1) and t[j + 1].kind == "id":
                return self.type_like(j, "interface", exported)
            if word == "enum" or (word == "const" and self.tx(j + 1) == "enum"):
                return self.type_like(j + (word == "const"), "enum", exported)
            if (
                word == "type"
                and t[j + 1 : j + 2]
                and t[j + 1].kind == "id"
                and (self.tx(j + 2) in ("=", "<"))
            ):
                return self.type_like(j, "type", exported)
            if word in ("const", "let", "var") and not default:
                return self.var_decl(j, exported)
            if word in ("module", "exports") and j == i:
                return self.commonjs(j)
        if default and exported:
            return self.default_expression(j)
        if j > i:
            return j
        return None

    def skip_decorators(self, j: int) -> int:
        while j < self.n and self.t[j].text == "@":
            k = j + 1
            while k < self.n and (self.t[k].kind == "id" or self.tx(k) == "."):
                k += 1
            if self.tx(k) == "(":
                self.scan_range(k, self.group_end(k), self.module_id)
                k = self.group_end(k)
            j = k
        return j

    # -- imports and exports

    def import_decl(self, j: int) -> int | None:
        t, n = self.t, self.n
        if self.tx(j + 1) in ("(", "."):
            return None  # import(...) and import.meta are expressions
        line = t[j].line
        k = j + 1
        if self.tx(k) == "type" and self.tx(k + 1) not in ("from", ","):
            k += 1
        if k < n and t[k].kind == "str":
            self.info.imports.append(Import(_unquote(t[k].text), [], line))
            return self.skip_attributes(k + 1)
        names: list[str] = []
        namespace = ""
        alias_require = ""
        while k < n and self.tx(k) != "from":
            x = t[k]
            if x.text == ";" or (k > j + 1 and x.nl and self.tx(k - 1) not in (",", "{", "as")):
                return None
            if x.text == "{":
                end = self.match[k]
                m = k + 1
                while m < end:
                    if self.tx(m) == "type" and t[m + 1].kind == "id" and self.tx(m + 1) != "as":
                        m += 1
                    if t[m].kind in ("id", "str"):
                        name = _unquote(t[m].text) if t[m].kind == "str" else t[m].text
                        if self.tx(m + 1) == "as" and m + 2 < end:
                            names.append(f"{name} as {t[m + 2].text}")
                            m += 3
                            continue
                        names.append(name)
                    m += 1
                k = end + 1
                continue
            if x.text == "*" and self.tx(k + 1) == "as" and k + 2 < n:
                namespace = t[k + 2].text
                k += 3
                continue
            if x.kind == "id" and self.tx(k + 1) == "=" and self.tx(k + 2) == "require":
                alias_require = x.text
                k += 2
                break
            if x.kind == "id":
                names.insert(0, f"default as {x.text}")
            k += 1
        if alias_require:
            if k + 3 < n and self.tx(k + 1) == "(" and t[k + 2].kind == "str":
                self.info.imports.append(
                    Import(_unquote(t[k + 2].text), [], line, alias=alias_require)
                )
                return k + 4
            return None
        if self.tx(k) != "from" or k + 1 >= n or t[k + 1].kind != "str":
            return None
        target = _unquote(t[k + 1].text)
        if names:
            self.info.imports.append(Import(target, names, line))
        if namespace:
            self.info.imports.append(Import(target, [], line, alias=namespace))
        if not names and not namespace:
            self.info.imports.append(Import(target, [], line))
        return self.skip_attributes(k + 2)

    def skip_attributes(self, k: int) -> int:
        if self.tx(k) in ("with", "assert") and self.tx(k + 1) == "{":
            return self.group_end(k + 1)
        return k

    def export_list(self, k: int) -> int:
        """`export { a, b as c }` with an optional `from '...'`."""
        end = self.match[k]
        after = end + 1
        if self.tx(after) == "from" and after + 1 < self.n and self.t[after + 1].kind == "str":
            self.info.imports.append(Import(_unquote(self.t[after + 1].text), [], self.t[k].line))
            return self.skip_attributes(after + 2)
        m = k + 1
        while m < end:
            if self.t[m].kind == "id" and self.tx(m - 1) in ("{", ",", "type"):
                name = self.t[m].text
                if self.tx(m + 1) == "as" and self.tx(m + 2) == "default":
                    self.info.default_export = name
                self.exported_names.add(name)
            m += 1
        return after

    def export_star(self, k: int) -> int:
        m = k + 1
        if self.tx(m) == "as" and m + 1 < self.n:
            m += 2
        if self.tx(m) == "from" and m + 1 < self.n and self.t[m + 1].kind == "str":
            self.info.imports.append(Import(_unquote(self.t[m + 1].text), [], self.t[k].line))
            return self.skip_attributes(m + 2)
        return k + 1

    def default_expression(self, j: int) -> int:
        """`export default <expression>`: a name, or an anonymous function."""
        t = self.t
        if (
            t[j].kind == "id"
            and t[j].text not in ("async", "new")
            and (j + 1 >= self.n or self.tx(j + 1) in (";", "}") or t[j + 1].nl)
        ):
            self.exported_names.add(t[j].text)
            self.info.default_export = t[j].text
            return j + 1
        end = self.skip_expression(j)
        if self.function_like(j, end, "default", "", True, t[j].line):
            self.info.default_export = "default"
            return end
        return j

    def commonjs(self, j: int) -> int | None:
        """`module.exports = ...`, `module.exports.x = ...` and `exports.x = ...`."""
        t = self.t
        k = j
        if t[k].text == "module":
            if self.tx(k + 1) != "." or self.tx(k + 2) != "exports":
                return None
            k += 2
        if self.tx(k + 1) == "=":
            q = k + 2
            if self.tx(q) == "{":
                end = self.match[q]
                m = q + 1
                while m < end:
                    if (
                        t[m].kind == "id"
                        and self.tx(m - 1) in ("{", ",")
                        and (self.tx(m + 1) in (",", "}", ":", "("))
                    ):
                        self.exported_names.add(t[m].text)
                        if (
                            self.tx(m + 1) == ":"
                            and t[m + 2].kind == "id"
                            and (self.tx(m + 3) in (",", "}"))
                        ):
                            self.exported_names.add(t[m + 2].text)
                    if t[m].text in _OPEN:
                        m = self.match[m]
                    m += 1
            elif (
                q < self.n
                and t[q].kind == "id"
                and (q + 1 >= self.n or self.tx(q + 1) in (";", "}") or t[q + 1].nl)
            ):
                self.exported_names.add(t[q].text)
                self.info.default_export = t[q].text
            return q
        if (
            self.tx(k + 1) == "."
            and k + 3 < self.n
            and t[k + 2].kind == "id"
            and (self.tx(k + 3) == "=")
        ):
            name, q = t[k + 2].text, k + 4
            end = self.skip_expression(q)
            self.exported_names.add(name)
            if self.function_like(q, end, name, "", True, t[j].line):
                return end
            if q < self.n and t[q].kind == "id" and end == q + 1:
                self.exported_names.add(t[q].text)
            return q
        return None

    # -- declarations

    def function_decl(self, j: int, exported: bool, default: bool, async_at) -> int:
        t = self.t
        k = j + 1
        if self.tx(k) == "*":
            k += 1
        name = "default"
        if k < self.n and t[k].kind == "id":
            name = t[k].text
            k += 1
        if self.tx(k) == "<":
            k = self.skip_angle(k)
        if self.tx(k) != "(":
            return k
        body, end = self.find_body(self.match[k] + 1)
        first = async_at if async_at is not None else j
        sig = self.slice(first, body if body >= 0 else end)
        kind = "async_function" if async_at is not None else "function"
        sym = self.add_symbol(kind, name, t[j].line, sig, exported)
        if default:
            self.info.default_export = name
        self.scan_range(k, self.match[k], sym.id)
        if body >= 0:
            self.scan_range(body, end, sym.id)
        return end

    def arrow_at(self, q: int, end: int) -> int:
        """Index of the `=>` of an arrow function that starts at `q`, or -1."""
        t = self.t
        if q < end and t[q].text == "<":
            q = self.skip_angle(q)
        if q >= end:
            return -1
        if t[q].kind == "id" and self.tx(q + 1) == "=>":
            return q + 1
        if t[q].text != "(":
            return -1
        k = self.group_end(q)
        if self.tx(k) == "=>":
            return k
        if self.tx(k) != ":":
            return -1
        k += 1
        while k < end:
            x = t[k].text
            if x == "=>":
                return k
            if x in (";", "=", ","):
                return -1
            if x == "<":
                k = self.skip_angle(k)
            elif x in _OPEN:
                k = self.group_end(k)
            else:
                k += 1
        return -1

    def function_like(self, q: int, end: int, name: str, prefix: str, exported: bool, line):
        """If an arrow function or function expression starts at `q`, record it as `name`."""
        t = self.t
        first = q
        is_async = self.tx(q) == "async" and self.tx(q + 1) != "=>" and q + 1 < end
        if is_async:
            q += 1
        kind = "async_function" if is_async else "function"
        lead = f"{prefix} " if prefix else ""
        if self.tx(q) == "function":
            k = q + 1
            if self.tx(k) == "*":
                k += 1
            if k < end and t[k].kind == "id":
                k += 1
            if self.tx(k) == "<":
                k = self.skip_angle(k)
            if self.tx(k) != "(":
                return False
            body, bend = self.find_body(self.match[k] + 1)
            sig = f"{lead}{name} = {self.slice(first, body if body >= 0 else bend)}"
            sym = self.add_symbol(kind, name, line, sig, exported)
            if body >= 0:
                self.scan_range(body, bend, sym.id)
            return True
        arrow = self.arrow_at(q, end)
        if arrow < 0:
            return False
        sig = f"{lead}{name} = {self.slice(first, arrow + 1)}"
        sym = self.add_symbol(kind, name, line, sig, exported)
        self.scan_range(arrow + 1, end, sym.id)
        return True

    def var_decl(self, j: int, exported: bool) -> int:
        t, n = self.t, self.n
        kw = t[j].text
        k = j + 1
        while True:
            start = k
            if k >= n:
                return n
            if t[k].kind == "id":
                name, k = t[k].text, k + 1
            else:
                name, k = "", (self.group_end(k) if t[k].text in _OPEN else k + 1)
            if self.tx(k) == "!":
                k += 1
            if self.tx(k) == ":":
                k = self.skip_type(k + 1)
            if self.tx(k) == "=":
                end = self.skip_expression(k + 1)
                if not (name and self.function_like(k + 1, end, name, kw, exported, t[start].line)):
                    self.scan_range(k + 1, end, self.module_id)
            else:
                end = max(k, start + 1)
            if end < n and t[end].text == ",":
                k = end + 1
                continue
            return max(end, start + 1)

    def type_like(self, j: int, kind: str, exported: bool) -> int:
        t = self.t
        name_at = j + 1
        if name_at >= self.n or t[name_at].kind != "id":
            return j + 1
        k = name_at + 1
        if kind == "type":
            if self.tx(k) == "<":
                k = self.skip_angle(k)
            end = self.skip_type(k + 1) if self.tx(k) == "=" else k
        else:
            while k < self.n and self.tx(k) != "{":
                if self.tx(k) in (";", "}"):
                    break
                k = self.skip_angle(k) if self.tx(k) == "<" else k + 1
            end = self.group_end(k) if self.tx(k) == "{" else k
        first = j
        while (
            first > 0
            and t[first - 1].text in ("const", "declare", "abstract")
            and (t[first - 1].text == "const" or kind != "enum")
        ):
            first -= 1
        self.add_symbol(kind, t[name_at].text, t[j].line, self.slice(first, end), exported)
        return end

    # -- classes

    def class_decl(self, j: int, exported: bool, default: bool) -> int:
        t = self.t
        k = j + 1
        name = "default"
        if k < self.n and t[k].kind == "id" and t[k].text not in ("extends", "implements"):
            name = t[k].text
            k += 1
        while k < self.n and self.tx(k) != "{":
            if self.tx(k) in (";", "}"):
                return k
            if self.tx(k) == "<":
                k = self.skip_angle(k)
            elif self.tx(k) in _OPEN:
                self.scan_range(k, self.group_end(k), self.module_id)
                k = self.group_end(k)
            else:
                k += 1
        if k >= self.n:
            return k
        first = j - 1 if j > 0 and t[j - 1].text == "abstract" else j
        sym = self.add_symbol("class", name, t[j].line, self.slice(first, k), exported)
        if default:
            self.info.default_export = name
        end = self.group_end(k)
        self.members(k, end - 1, name, sym)
        return end

    def members(self, a: int, b: int, cls: str, cls_sym: Symbol) -> None:
        t = self.t
        k = a + 1
        while k < b:
            x = t[k]
            if x.text in (";", ","):
                k += 1
                continue
            if x.text == "@":
                k = self.skip_decorators(k)
                continue
            if x.text == "static" and self.tx(k + 1) == "{":
                self.scan_range(k + 1, self.group_end(k + 1), self.module_id)
                k = self.group_end(k + 1)
                continue
            start = k
            mods: list[str] = []
            while (
                k < b
                and t[k].text in _MEMBER_MODS
                and self.tx(k + 1) not in ("(", "=", ";", ":", "?", "<", "!", ",", "}")
                and not t[k + 1].nl
            ):
                mods.append(t[k].text)
                k += 1
            star = self.tx(k) == "*"
            if star:
                k += 1
            if k >= b:
                break
            name_at = k
            if t[k].text == "[":
                k = self.group_end(k)
                name = self.slice(name_at, k)
            else:
                name = _unquote(t[k].text) if t[k].kind == "str" else t[k].text
                k += 1
            if self.tx(k) in ("?", "!"):
                k += 1
            ok = "private" not in mods and "protected" not in mods
            shown = [m for m in mods if m in ("static", "async", "get", "set")] + (
                ["*"] if star else []
            )
            prefix = (" ".join(shown) + " ") if shown else ""
            if self.tx(k) == "<" or self.tx(k) == "(":
                params = self.skip_angle(k) if self.tx(k) == "<" else k
                if self.tx(params) != "(":
                    k = max(params, k + 1)
                    continue
                body, end = self.find_body(self.match[params] + 1)
                sig = prefix + self.slice(name_at, body if body >= 0 else end)
                kind = "async_method" if "async" in mods else "method"
                sym = self.add_symbol(kind, name, t[name_at].line, sig, parent=cls, member_ok=ok)
                self.scan_range(params, self.match[params], sym.id)
                if body >= 0:
                    self.scan_range(body, end, sym.id)
                k = max(end, k + 1)
                continue
            end = min(self.skip_member_end(k), b)
            eq = self.top_level_equals(k, end)
            if eq >= 0 and not self.function_member(eq + 1, end, name, prefix, cls, ok, name_at):
                self.scan_range(eq + 1, end, self.module_id)
            k = max(end, start + 1, k)
            if k < b and t[k].text == "}":
                k += 1

    def skip_member_end(self, k: int) -> int:
        """End of a class property: `;`, or the line break after it."""
        start = k
        while k < self.n:
            x = self.t[k]
            if x.text in (";", "}"):
                return k
            if k > start and self.asi_break(k):
                return k
            if x.text == "<" and k == start:
                k = self.skip_angle(k)
            else:
                k = self.group_end(k) if x.text in _OPEN else k + 1
        return k

    def top_level_equals(self, a: int, b: int) -> int:
        k = a
        while k < b:
            x = self.t[k].text
            if x == "=":
                return k
            if x == "<":
                k = self.skip_angle(k)
            elif x in _OPEN:
                k = self.group_end(k)
            else:
                k += 1
        return -1

    def function_member(self, q, end, name, prefix, cls, ok, name_at) -> bool:
        """A class property whose value is an arrow function or function expression."""
        t = self.t
        is_async = self.tx(q) == "async" and self.tx(q + 1) != "=>"
        if is_async:
            q += 1
        if self.tx(q) == "function":
            k = q + 1
            if self.tx(k) == "*":
                k += 1
            if k < end and t[k].kind == "id":
                k += 1
            if self.tx(k) != "(":
                return False
            body, bend = self.find_body(self.match[k] + 1)
            sig = prefix + name + self.slice(k, body if body >= 0 else bend)
            sym = self.add_symbol(
                "async_method" if is_async else "method",
                name,
                t[name_at].line,
                sig,
                parent=cls,
                member_ok=ok,
            )
            if body >= 0:
                self.scan_range(body, bend, sym.id)
            return True
        arrow = self.arrow_at(q, end)
        if arrow < 0:
            return False
        params_at = q
        if t[q].kind == "id":  # `x => ...`
            sig = f"{prefix}{name}({t[q].text})"
        else:
            if t[q].text == "<":
                params_at = q
            sig = prefix + name + self.slice(params_at, arrow)
        sym = self.add_symbol(
            "async_method" if is_async else "method",
            name,
            t[name_at].line,
            sig,
            parent=cls,
            member_ok=ok,
        )
        self.scan_range(arrow + 1, end, sym.id)
        return True


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return raw[1:] if raw[:1] in "'\"" else raw


# ---------------------------------------------------------------- the parser


class TypeScriptParser:
    language = "typescript"
    extensions = _EXTENSIONS
    self_names = ("this",)

    def parse(self, path: str, text: str) -> FileInfo:
        lang = "javascript" if PurePosixPath(path).suffix.lower() in _JS else "typescript"
        try:
            return _Scanner(path, text).run()
        except Exception as e:  # noqa: BLE001 - any failure must end as an error on the file
            return FileInfo(path, lang, error=f"{type(e).__name__}: {e}")

    def module_names(self, path: str) -> list[str]:
        return [path]

    def resolve_relative(self, path: str, target: str) -> str:
        return ""

    def resolve_import(self, path: str, target: str, files) -> str:
        """The scanned file a relative import points to, or "" for a package or a file that
        is not in the scan. Tries the path as written, then each extension, then `/index`."""
        if not target.startswith("."):
            return ""
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        if base == ".." or base.startswith("../") or base == ".":
            if base != ".":
                return ""
            base = "."
        stem = base
        for ext in _JS:  # `./a.js` in TypeScript means `./a.ts`
            if base.endswith(ext):
                stem = base[: -len(ext)]
        candidates = [base]
        candidates += [stem + ext for ext in _EXTENSIONS]
        candidates += [f"{base}/index{ext}" for ext in _EXTENSIONS]
        if base == ".":
            candidates = [f"index{ext}" for ext in _EXTENSIONS]
        for c in candidates:
            if c in files and PurePosixPath(c).suffix.lower() in _EXTENSIONS:
                return c
        return ""


register_parser(TypeScriptParser())
