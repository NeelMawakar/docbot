from __future__ import annotations

import random
import time

import pytest

from docbot.diagram import architecture_section, cycles, module_dependencies
from docbot.factcheck import FactChecker
from docbot.graph import CodeGraph, parser_for
from docbot.graph_ts import _tokenize
from docbot.pipeline import module_dependencies as pipeline_deps
from docbot.scanner import Module, SourceFile, module_name


def build(files: dict[str, str]) -> CodeGraph:
    return CodeGraph.build([SourceFile(p, t) for p, t in files.items()])


def one(text: str, path: str = "m.ts"):
    info = build({path: text}).files[path]
    assert info.error == ""
    return info


def sym(info, qualname: str):
    found = [s for s in info.symbols if s.qualname == qualname]
    assert found, f"no symbol {qualname} in {[s.qualname for s in info.symbols]}"
    return found[0]


def test_every_extension_uses_the_parser():
    for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        assert parser_for(f"a{ext}").language == "typescript"
    assert one("", "a.js").language == "javascript"
    assert one("", "a.tsx").language == "typescript"


def test_functions_arrows_and_visibility():
    info = one(
        "export function plain<T>(a: T, b?: number): Promise<T> { return a; }\n"
        "export async function* gen(x) {}\n"
        "function local() {}\n"
        "export function _hidden() {}\n"
        "export const arrow = async (x: number): Promise<void> => { };\n"
        "const quiet = x => x * 2, loud = function (q) { return q };\n"
        "export { loud };\n"
        "const value = 42;\n"
    )
    assert sym(info, "plain").signature == "function plain<T>(a: T, b?: number): Promise<T>"
    assert sym(info, "plain").public and sym(info, "plain").kind == "function"
    assert sym(info, "gen").kind == "async_function" and sym(info, "gen").public
    assert not sym(info, "local").public and not sym(info, "_hidden").public
    assert sym(info, "arrow").signature == "const arrow = async (x: number): Promise<void> =>"
    assert sym(info, "arrow").kind == "async_function" and sym(info, "arrow").public
    assert not sym(info, "quiet").public and sym(info, "loud").public  # export { loud }
    assert "value" not in {s.name for s in info.symbols}  # plain constants are not symbols


def test_classes_methods_and_member_visibility():
    info = one(
        "export class Foo<T> extends Base implements I {\n"
        "  private secret = 1;\n"
        "  static make(): Foo<any> { return new Foo(); }\n"
        "  constructor(private x: number) { super(); }\n"
        "  public async run(a: string): Promise<{ ok: boolean }> { return this.go(); }\n"
        "  protected guarded() {}\n"
        "  private hidden() {}\n"
        "  #priv() {}\n"
        "  _under() {}\n"
        "  get val(): number { return 1 }\n"
        "  go = () => 1;\n"
        "  [Symbol.iterator]() {}\n"
        "}\n"
        "class Inner { visible() {} }\n"
    )
    assert sym(info, "Foo").signature == "class Foo<T> extends Base implements I"
    assert sym(info, "Foo.make").signature == "static make(): Foo<any>"
    assert sym(info, "Foo.run").signature == "async run(a: string): Promise<{ ok: boolean }>"
    assert sym(info, "Foo.run").kind == "async_method"
    assert sym(info, "Foo.run").parent == "Foo"
    assert sym(info, "Foo.val").signature == "get val(): number"
    assert sym(info, "Foo.go").kind == "method"
    public = {s.qualname for s in info.symbols if s.public}
    assert public == {
        "Foo",
        "Foo.make",
        "Foo.constructor",
        "Foo.run",
        "Foo.val",
        "Foo.go",
        "Foo.[Symbol.iterator]",
    }
    assert not sym(info, "Inner.visible").public  # the class is not exported


def test_exporting_a_class_later_makes_its_members_public():
    info = one("class A { m() {} _n() {} }\nexport { A };\n")
    assert sym(info, "A").public and sym(info, "A.m").public and not sym(info, "A._n").public


def test_interfaces_enums_and_type_aliases():
    info = one(
        "export interface Opts<T> extends Base { a: T }\n"
        "export type U =\n  | 'a'\n  | 'b';\n"
        "export const enum E { A, B }\n"
        "type Local = { x: number };\n"
        "export const after = () => 1;\n"
    )
    assert sym(info, "Opts").kind == "interface" and sym(info, "Opts").public
    assert sym(info, "U").signature == "type U = | 'a' | 'b'"
    assert sym(info, "E").kind == "enum" and sym(info, "E").signature.endswith("E { A, B }")
    assert not sym(info, "Local").public
    assert sym(info, "after").public  # a type alias does not swallow what follows


def test_overloads_decorators_and_default_exports():
    info = one(
        "export function over(a: string): string;\n"
        "export function over(a: number): number;\n"
        "export function over(a: any) { return a; }\n"
        "@Component({ selector: 'x' })\n"
        "export class Widget {\n"
        "  @Input() name: string;\n"
        "  @HostListener('click') onClick(e: Event) {}\n"
        "  m(a: string): void;\n"
        "  m(a: any) {}\n"
        "}\n"
        "export default function main() {}\n"
    )
    assert [s.signature for s in info.symbols if s.name == "over"] == [
        "function over(a: string): string",
        "function over(a: number): number",
        "function over(a: any)",
    ]
    assert sym(info, "Widget").public and sym(info, "Widget.onClick").public
    assert sym(info, "main").public and info.default_export == "main"
    assert len([s for s in info.symbols if s.qualname == "Widget.m"]) == 2


def test_default_export_forms():
    assert one("export default class {}\n").default_export == "default"
    info = one("export default () => 1;\n")
    assert sym(info, "default").public and info.default_export == "default"
    assert one("function f() {}\nexport default f;\n").default_export == "f"
    assert sym(one("function f() {}\nexport default f;\n"), "f").public


def test_comments_and_strings_hide_code():
    info = one(
        "// function fake() {}\n"
        "/* export class Nope { m() {} } */\n"
        "const s = 'function inString() {}';\n"
        'const d = "export function alsoNot() {}";\n'
        "const t = `function inTemplate() { ${ call(`nested ${deep()}`) } }`;\n"
        "export function real() {}\n"
    )
    assert [s.name for s in info.symbols] == ["real"]
    assert info.calls == []  # calls inside template literals are not read


def test_regex_literals_and_division():
    info = one(
        "const re = /ab+c[/]\\/'`/g;\n"
        "const d = 4 / 2 / 1;\n"
        "const e = (a + b) / c; const f = x[0] / y;\n"
        "if (ok) { /re{/.test(s); }\n"
        "export function after() {}\n"
    )
    assert sym(info, "after").public


def test_jsx_closing_tags_do_not_start_a_regex():
    info = one(
        "export function App() { return <div>a</div>; }\nexport const B = () => <b>x</b>;\n",
        "a.tsx",
    )
    assert sym(info, "App").public and sym(info, "B").public


def test_asi_separates_declarations_without_semicolons():
    info = one(
        "export const a = () => 1\n"
        "export const b = () => 2\n"
        "const c = foo\n  .bar()\n"
        "export function d() {}\n"
    )
    assert {s.name for s in info.symbols if s.public} == {"a", "b", "d"}


def test_return_type_object_before_body():
    info = one("export function f(): { a: number } { return { a: 1 }; }\nexport function g() {}\n")
    assert sym(info, "f").signature == "function f(): { a: number }"
    assert sym(info, "g").public


def test_imports_in_all_forms():
    info = one(
        "import def, { a as b, type C, d } from './lib';\n"
        "import * as ns from './util/index.js';\n"
        "import type { T } from './types';\n"
        "import './side-effect';\n"
        "import React from 'react';\n"
        "import eq = require('./eq');\n"
        "const fs = require('./cjs');\n"
        "const { x, y: z, ...rest } = require('./destructured');\n"
        "require('./bare');\n"
        "const lazy = () => import('./lazy');\n"
        "export * from './re';\n"
        "export * as star from './star';\n"
        "export { q, r as s } from './named';\n"
    )
    got = [(i.target, i.names, i.alias) for i in info.imports]
    assert got == [
        ("./lib", ["default as def", "a as b", "C", "d"], ""),
        ("./util/index.js", [], "ns"),
        ("./types", ["T"], ""),
        ("./side-effect", [], ""),
        ("react", ["default as React"], ""),
        ("./eq", [], "eq"),
        ("./cjs", [], "fs"),
        ("./destructured", ["x", "y as z"], ""),
        ("./bare", [], ""),
        ("./lazy", [], ""),
        ("./re", [], ""),
        ("./star", [], ""),
        ("./named", [], ""),
    ]


def test_relative_resolution_extensions_and_index():
    g = build(
        {
            "src/main.ts": (
                "import a from './a';\nimport b from './b.js';\nimport c from './dir';\n"
                "import d from '../top';\nimport e from './style.css';\nimport f from './nope';\n"
                "import g from '../../outside';\nimport h from 'lodash';\nimport i from '.';\n"
            ),
            "src/a.tsx": "",
            "src/b.ts": "",
            "src/dir/index.js": "",
            "top.js": "",
            "src/index.ts": "",
            "src/style.css": "",
        }
    )
    assert [i.resolved for i in g.files["src/main.ts"].imports] == [
        "src/a.tsx",
        "src/b.ts",
        "src/dir/index.js",
        "top.js",
        "",
        "",
        "",
        "",
        "src/index.ts",
    ]


def test_extension_priority_and_exact_file_wins():
    g = build({"a/m.ts": "import x from './x';", "a/x.ts": "", "a/x.js": "", "a/x/index.ts": ""})
    assert g.files["a/m.ts"].imports[0].resolved == "a/x.ts"
    g = build({"m.ts": "import x from './x.js';", "x.js": "", "x.ts": ""})
    assert g.files["m.ts"].imports[0].resolved == "x.js"  # a file as written is taken first


def test_python_names_do_not_resolve_typescript_imports():
    g = build({"m.ts": "import x from 'pkg.mod';\nimport y from 'mod';", "pkg/mod.py": ""})
    assert [i.resolved for i in g.files["m.ts"].imports] == ["", ""]


def test_calls_resolve_through_imports_this_and_new():
    g = build(
        {
            "src/lib.ts": (
                "export function helper() {}\nexport default function main() {}\n"
                "export class K { run() {} }\n"
            ),
            "src/app.ts": (
                "import main, { helper as h, K } from './lib';\n"
                "import * as lib from './lib';\n"
                "const fs = require('./lib');\n"
                "function local() {}\n"
                "export class A {\n"
                "  one() { this.two(); h(); main(); new K(); lib.helper(); fs.helper(); }\n"
                "  two() { local(); other(); }\n"
                "}\n"
                "export const arrow = () => h();\n"
                "local();\n"
            ),
        }
    )
    calls = {
        (c.caller.partition("::")[2], c.callee): c.resolved for c in g.files["src/app.ts"].calls
    }
    assert calls == {
        ("A.one", "this.two"): "src/app.ts::A.two",
        ("A.one", "h"): "src/lib.ts::helper",
        ("A.one", "main"): "src/lib.ts::main",
        ("A.one", "K"): "src/lib.ts::K",
        ("A.one", "lib.helper"): "src/lib.ts::helper",
        ("A.one", "fs.helper"): "src/lib.ts::helper",
        ("A.two", "local"): "src/app.ts::local",
        ("A.two", "other"): "",
        ("arrow", "h"): "src/lib.ts::helper",
        ("<module>", "local"): "src/app.ts::local",
    }


def test_control_flow_and_declarations_are_not_calls():
    info = one(
        "function f(a) { if (a) { while (a) {} } for (;;) {} switch (a) {} try {} catch (e) {} }\n"
        "const o = { method(x) { return x; }, other: g(1) };\n"
        "const w = foo!(1); const t = bar<string>(2);\n"
    )
    assert [c.callee for c in info.calls] == ["g", "foo", "bar"]


def test_commonjs_exports():
    info = one(
        "function a() {}\nfunction b() {}\nfunction c() {}\nfunction d() {}\n"
        "exports.e = function () {};\n"
        "module.exports.f = () => 1;\n"
        "module.exports = { a, bee: b, c() {} };\n",
        "m.js",
    )
    public = {s.name for s in info.symbols if s.public}
    assert public == {"a", "b", "c", "e", "f"}
    info = one("function main() {}\nmodule.exports = main;\n", "m.js")
    assert sym(info, "main").public and info.default_export == "main"


def test_default_import_resolves_to_the_default_symbol():
    g = build(
        {
            "a.ts": "import X from './b';\nexport function f() { X(); }\n",
            "b.ts": "export default function thing() {}\n",
        }
    )
    assert g.files["a.ts"].calls[0].resolved == "b.ts::thing"


@pytest.mark.parametrize(
    "text",
    [
        "function f( {",
        "const x = (1;",
        "}",
        "class A { m() {",
        "/* never closed",
        "const t = `open ${ x ",
        "const t = `${`${`",
        "const t = `${" * 60 + "`" * 60,
        "([)]",
    ],
)
def test_malformed_input_becomes_an_error_not_a_crash(text):
    info = build({"bad.ts": text}).files["bad.ts"]
    assert info.error and info.symbols == []


def test_error_file_does_not_hurt_other_files_and_shows_in_to_dict():
    g = build({"bad.ts": "function (", "ok.ts": "export function f() {}"})
    assert g.to_dict()["files"]["bad.ts"]["error"]
    assert g.files["ok.ts"].symbols[0].name == "f"


def test_unterminated_string_ends_at_the_line():
    info = one("const s = 'oops\nexport function after() {}\n")
    assert sym(info, "after").public


def test_shebang_bom_and_unicode_names():
    info = one("#!/usr/bin/env node\n﻿export function café() {}\nexport const π = () => 3;\n")
    assert {s.name for s in info.symbols} == {"café", "π"}


def test_truncated_and_scrambled_source_never_crashes_or_hangs():
    source = (
        "import a, { b as c } from './x';\n@Deco({a: [1]})\nexport class K<T> extends B<T> {\n"
        "  async m<U>(x: U[]): Promise<{ q: number }> {"
        " return /r[/]/.test(x) ? 1 : 2 / 3; }\n"
        "  h = (e: Event) => { g(e); };\n}\n"
        "export const f = async <T,>(x: T): Promise<T> => x;\n"
        "export type U = | 'a' | { k: () => void };\n"
        "module.exports = { f };\nconst { z } = require('./y');\n"
    )
    rng = random.Random(7)
    start = time.monotonic()
    cases = [source[:i] for i in range(0, len(source), 3)]
    for _ in range(300):
        chars = list(source)
        for _ in range(rng.randint(1, 6)):
            chars[rng.randrange(len(chars))] = rng.choice("(){}[]<>`'\"/*;,=\n @#$")
        cases.append("".join(chars))
    for text in cases:
        info = build({"f.ts": text}).files["f.ts"]
        assert isinstance(info.error, str)
    assert time.monotonic() - start < 20


def test_large_inputs_stay_fast():
    body = "export function f(a) { return g(a) + h[0](a); }\n" * 4000
    deep = "(" * 3000 + ")" * 3000
    start = time.monotonic()
    info = build({"big.ts": body, "deep.ts": f"const x = {deep};"})
    assert len(info.files["big.ts"].symbols) == 4000
    assert time.monotonic() - start < 10


def test_tokenizer_matches_brackets_and_lines():
    toks, match = _tokenize("a(\n  [1]\n)")
    assert [t.text for t in toks] == ["a", "(", "[", "1", "]", ")"]
    assert match[1] == 5 and match[2] == 4 and toks[5].line == 3 and toks[2].nl


def test_interface_hash_tracks_signatures_not_bodies():
    def h(text):
        return build({"m.ts": text}).interface_hash("m.ts")

    base = "export function f(a: number) { return a; }\nfunction p() {}\n"
    assert h(base) == h(base.replace("return a", "return a + 1"))
    assert h(base) == h(base + "function q(z) {}\n")
    assert h(base) != h(base.replace("a: number", "a: string"))
    assert h(base) != h(base + "export function g() {}\n")


# -- the graph, diagrams and impact


FILES = {
    "web/ui/button.ts": "import { fmt } from '../lib/format';\n"
    "export const Button = () => fmt(1);\n",
    "web/lib/format.ts": "import { Button } from '../ui/button';\n"
    "export function fmt(x: number) { return x; }\n",
    "web/lib/index.ts": "export * from './format';\n",
    "web/app.tsx": "import { fmt } from './lib';\nimport x from 'react';\n"
    "export const App = () => fmt(2);\n",
    "tool/run.py": "def go():\n    return 1\n",
}


def test_dependencies_cycles_and_index_reach_the_diagram():
    g = build(FILES)
    deps = g.file_dependencies()
    assert deps["web/app.tsx"] == {"web/lib/index.ts"}
    assert deps["web/lib/index.ts"] == {"web/lib/format.ts"}
    assert cycles(deps) == [["web/lib/format.ts", "web/ui/button.ts"]]

    def module_of(path):
        return module_name(path, 2)

    md = module_dependencies(g, module_of)
    assert md["web/ui"] == {"web/lib"} and md["web/lib"] == {"web/ui"}
    section = architecture_section(g, module_of, mermaid=True)
    assert "web/ui" in section and "web/lib" in section and "mermaid" in section


def test_impact_hash_changes_when_an_imported_interface_changes():
    def hashes(files):
        mods = {}
        for path, text in files.items():
            mods.setdefault(module_name(path, 2), Module(module_name(path, 2))).files.append(
                SourceFile(path, text)
            )
        return pipeline_deps(list(mods.values()), 2)

    before = hashes(FILES)
    assert before["web"]["web/lib"]
    body = {
        **FILES,
        "web/lib/format.ts": FILES["web/lib/format.ts"].replace("return x", "return 0"),
    }
    assert hashes(body) == before
    sig = {
        **FILES,
        "web/lib/format.ts": FILES["web/lib/format.ts"].replace("x: number", "x: string"),
    }
    assert hashes(sig)["web"] != before["web"]


def test_factcheck_applies_only_python_checks_to_typescript_pages():
    g = build(
        {
            "src/a.ts": "export class Box { size = 1; open(a: number) {} }\n"
            "export function make(x?: number) {}\n",
            "src/b.py": "def py(a, b): ...\n",
        }
    )
    c = FactChecker(g, "/nonexistent", ["src/a.ts", "src/b.py"])
    ok = (
        "`make(x?: number)`, `make(1)`, `parseInt(s)`, `fetch(url)`, "
        "`Box.size`, `Box.open(1)`, `src/a.ts`"
    )
    assert c.check(ok) == []
    assert c.check("`dist/bundle.js`, `vendor.min.js`, `node_modules/x/index.js`") == []
    flagged = [i.claim for i in c.check("`src/missing.ts`, `def py(a, c)`")]
    assert flagged == ["src/missing.ts", "def py(a, c)"]
