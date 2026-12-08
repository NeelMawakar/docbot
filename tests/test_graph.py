from __future__ import annotations

import json

from docbot.config import Config
from docbot.graph import CodeGraph, FileInfo, register_parser
from docbot.scanner import SourceFile


def build(files: dict[str, str]) -> CodeGraph:
    return CodeGraph.build([SourceFile(p, t) for p, t in files.items()])


def test_symbols_signatures_and_visibility():
    g = build(
        {
            "m.py": (
                "class A(Base):\n"
                "    def run(self, x: int = 1) -> str: ...\n"
                "    async def go(self): ...\n"
                "    def _hidden(self): ...\n"
                "def f(a, *args, k=None, **kw): ...\n"
                "def _private(): ...\n"
                "def outer():\n"
                "    def inner(): ...\n"
                "class _Internal:\n"
                "    def m(self): ...\n"
            )
        }
    )
    syms = {s.qualname: s for s in g.files["m.py"].symbols}
    assert syms["A"].signature == "class A(Base)"
    assert syms["A.run"].signature == "def run(self, x: int=1) -> str"
    assert syms["A.run"].kind == "method" and syms["A.run"].parent == "A"
    assert syms["A.go"].kind == "async_method"
    assert syms["f"].signature == "def f(a, *args, k=None, **kw)"
    assert syms["A"].public and syms["f"].public and syms["A.run"].public
    assert not syms["A._hidden"].public
    assert not syms["_private"].public
    assert not syms["outer.inner"].public
    assert not syms["_Internal.m"].public


def test_dunder_all_controls_public_names():
    g = build({"m.py": "__all__ = ['a']\ndef a(): ...\ndef b(): ...\n"})
    assert [s.name for s in g.public_symbols("m.py")] == ["a"]


def test_syntax_error_is_recorded_not_raised():
    g = build({"bad.py": "def (:\n", "ok.py": "def f(): ...\n"})
    assert g.files["bad.py"].error.startswith("SyntaxError")
    assert g.files["bad.py"].symbols == []
    assert len(g.files["ok.py"].symbols) == 1


def test_null_bytes_do_not_crash():
    g = build({"x.py": "a = 1\0\n"})
    assert g.files["x.py"].error


def test_non_python_files_are_ignored():
    g = build({"a.js": "function f(){}", "README.md": "x"})
    assert g.files == {}


def test_imports_resolve_across_layouts_and_relative_forms():
    g = build(
        {
            "src/pkg/__init__.py": "",
            "src/pkg/a.py": "from . import b\nfrom .c import thing\nimport os\n",
            "src/pkg/b.py": "",
            "src/pkg/c.py": "def thing(): ...\n",
            "src/pkg/sub/__init__.py": "",
            "src/pkg/sub/d.py": "from ..b import nothing\nfrom pkg.c import thing\n",
        }
    )
    deps = g.file_dependencies()
    # `from . import b` also runs the package's __init__.py
    assert deps["src/pkg/a.py"] == {"src/pkg/__init__.py", "src/pkg/b.py", "src/pkg/c.py"}
    assert deps["src/pkg/sub/d.py"] == {"src/pkg/b.py", "src/pkg/c.py"}
    os_import = [i for i in g.files["src/pkg/a.py"].imports if i.target == "os"][0]
    assert os_import.resolved == ""


def test_relative_import_beyond_the_root_is_unresolved():
    g = build({"a.py": "from ... import x\nfrom .. import y\n"})
    assert g.file_dependencies()["a.py"] == set()


def test_ambiguous_module_names_are_not_guessed():
    g = build(
        {
            "one/util.py": "def f(): ...\n",
            "two/util.py": "def f(): ...\n",
            "main.py": "import util\nutil.f()\n",
        }
    )
    assert g.file_dependencies()["main.py"] == set()
    assert g.files["main.py"].calls[0].resolved == ""


def test_calls_resolve_locally_through_imports_and_self():
    g = build(
        {
            "lib.py": "def helper(): ...\nclass K:\n    def a(self): ...\n",
            "app.py": (
                "import lib\n"
                "import lib as L\n"
                "from lib import helper as h, K\n"
                "def run():\n"
                "    lib.helper()\n"
                "    L.helper()\n"
                "    h()\n"
                "    K.a(1)\n"
                "    unknown()\n"
                "    local()\n"
                "def local(): ...\n"
                "class C:\n"
                "    def x(self):\n"
                "        self.y()\n"
                "        self.missing()\n"
                "    def y(self): ...\n"
            ),
        }
    )
    calls = {(c.caller, c.callee): c.resolved for c in g.files["app.py"].calls}
    assert calls[("app.py::run", "lib.helper")] == "lib.py::helper"
    assert calls[("app.py::run", "L.helper")] == "lib.py::helper"
    assert calls[("app.py::run", "h")] == "lib.py::helper"
    assert calls[("app.py::run", "K.a")] == "lib.py::K.a"
    assert calls[("app.py::run", "unknown")] == ""
    assert calls[("app.py::run", "local")] == "app.py::local"
    assert calls[("app.py::C.x", "self.y")] == "app.py::C.y"
    assert calls[("app.py::C.x", "self.missing")] == ""


def test_module_level_calls_belong_to_the_module():
    g = build({"a.py": "def f(): ...\nf()\nclass C:\n    x = f()\n"})
    assert [c.caller for c in g.files["a.py"].calls] == ["a.py::<module>"] * 2
    assert all(c.resolved == "a.py::f" for c in g.files["a.py"].calls)


def test_dependents_and_import_cycle_edges():
    g = build({"a.py": "import b\n", "b.py": "import a\n", "c.py": "import a\n"})
    assert g.dependents("a.py") == {"b.py", "c.py"}
    assert g.file_dependencies()["a.py"] == {"b.py"}


def test_self_import_is_not_an_edge():
    g = build({"a.py": "import a\n"})
    assert g.file_dependencies()["a.py"] == set()


def test_interface_hash_ignores_bodies_but_not_signatures():
    base = build({"m.py": "def f(a):\n    return 1\n"}).interface_hash("m.py")
    body = build({"m.py": "def f(a):\n    return 2\n"}).interface_hash("m.py")
    sig = build({"m.py": "def f(a, b):\n    return 1\n"}).interface_hash("m.py")
    private = build({"m.py": "def f(a):\n    return 1\ndef _g(): ...\n"}).interface_hash("m.py")
    assert base == body == private
    assert base != sig


def test_to_dict_is_json_and_stable():
    files = {"a.py": "import b\ndef f(): b.g()\n", "b.py": "def g(): ...\n"}
    one = json.dumps(build(files).to_dict(), sort_keys=True)
    two = json.dumps(build(dict(reversed(files.items()))).to_dict(), sort_keys=True)
    assert one == two
    data = json.loads(one)
    assert data["version"] == 1
    assert data["files"]["a.py"]["calls"][0]["resolved"] == "b.py::g"


def test_another_language_can_be_registered():
    class Toy:
        language = "toy"
        extensions = (".toy",)

        def parse(self, path, text):
            return FileInfo(path, "toy")

        def module_names(self, path):
            return [path.removesuffix(".toy")]

        def resolve_relative(self, path, target):
            return ""

    register_parser(Toy())
    try:
        g = build({"x.toy": "anything", "y.py": ""})
        assert g.files["x.toy"].language == "toy"
        assert "y.py" in g.files
    finally:
        from docbot import graph

        del graph._PARSERS[".toy"]


def test_graph_cli_prints_json_without_credentials(sample_repo, monkeypatch, capsys):
    from docbot.__main__ import main

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["--repo-root", str(sample_repo), "--repo-name", "s", "--graph"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "src/app.py" in data["files"]
    assert data["files"]["lib/math.py"]["symbols"][0]["name"] == "add"


def test_graph_respects_exclude_and_include(sample_repo):
    from docbot.pipeline import build_graph

    cfg = Config(repo_root=str(sample_repo), repo_name="s", include=["lib/"])
    assert list(build_graph(cfg).files) == ["lib/math.py"]


def test_very_long_expression_is_recorded_as_an_error():
    g = build({"a.py": "x = " + "+".join(["1"] * 5000) + "\n", "b.py": "def f(): ...\n"})
    assert g.files["a.py"].error
    assert len(g.files["b.py"].symbols) == 1


def test_repo_file_does_not_capture_a_stdlib_import():
    g = build(
        {"pkg/logging.py": "def f(): ...\n", "a.py": "import logging\nlogging.f()\n"}
    )
    assert g.file_dependencies()["a.py"] == set()
    assert g.files["a.py"].calls[0].resolved == ""


def test_full_path_import_still_wins_for_a_stdlib_named_file():
    g = build({"logging.py": "def f(): ...\n", "a.py": "import logging\nlogging.f()\n"})
    assert g.file_dependencies()["a.py"] == {"logging.py"}
    assert g.files["a.py"].calls[0].resolved == "logging.py::f"


def test_dunder_all_applies_to_underscore_names_and_class_members():
    g = build(
        {
            "m.py": (
                "__all__ = ['A', '_h']\n"
                "class A:\n    def m(self): ...\n    def _p(self): ...\n"
                "class B:\n    def m(self): ...\n"
                "def _h(): ...\n"
            )
        }
    )
    public = {s.qualname for s in g.public_symbols("m.py")}
    assert public == {"A", "A.m", "_h"}


def test_dotted_import_calls_resolve():
    g = build({"a/b.py": "def f(): ...\n", "m.py": "import a.b\na.b.f()\n"})
    assert g.files["m.py"].calls[0].resolved == "a/b.py::f"


def test_self_and_local_calls_inside_nested_functions_resolve():
    g = build(
        {
            "m.py": (
                "class C:\n"
                "    def h(self): ...\n"
                "    def m(self):\n"
                "        def inner():\n"
                "            self.h()\n"
                "        inner()\n"
            )
        }
    )
    calls = {c.callee: c.resolved for c in g.files["m.py"].calls}
    assert calls["self.h"] == "m.py::C.h"
    assert calls["inner"] == "m.py::C.m.inner"


def test_calls_in_default_arguments_are_found():
    g = build({"m.py": "def g(): ...\ndef f(x=g()): ...\n"})
    assert [c.callee for c in g.files["m.py"].calls] == ["g"]
