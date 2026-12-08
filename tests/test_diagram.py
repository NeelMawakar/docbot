from __future__ import annotations

import subprocess

from docbot.config import Config
from docbot.diagram import architecture_section, cycles, module_dependencies
from docbot.graph import CodeGraph
from docbot.pipeline import run
from docbot.scanner import SourceFile, module_name
from docbot.writer import Writer
from tests.conftest import FakeAnthropic


def graph(files: dict[str, str]) -> CodeGraph:
    return CodeGraph.build([SourceFile(p, t) for p, t in files.items()])


def mod(path: str) -> str:
    return module_name(path, 1)


def test_module_dependencies_skip_same_module_imports():
    g = graph(
        {
            "a/x.py": "import a.y\nimport b.z\n",
            "a/y.py": "",
            "b/z.py": "def f(): ...\n",
        }
    )
    assert module_dependencies(g, mod) == {"a": {"b"}, "b": set()}


def test_cycles_find_groups_and_ignore_chains():
    deps = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}, "e": set(), "f": {"g"}, "g": {"f"}}
    assert cycles(deps) == [["a", "b", "c"], ["f", "g"]]
    assert cycles({"a": {"b"}, "b": set()}) == []
    assert cycles({}) == []


def test_cycles_survive_a_very_long_chain():
    n = 3000
    deps = {str(i): {str(i + 1)} for i in range(n)}
    deps[str(n)] = {"0"}
    assert len(cycles(deps)[0]) == n + 1


def test_section_lists_edges_table_and_cycle_path():
    g = graph(
        {
            "a/x.py": "import b.y\n",
            "b/y.py": "import c.z\n",
            "c/z.py": "import a.x\n",
        }
    )
    text = architecture_section(g, mod, mermaid=True)
    assert "```mermaid\ngraph LR" in text
    assert '["a"] --> n1["b"]' in text or '["a"] -->' in text
    assert "| `a` | `b` | `c` |" in text
    assert "- `a` → `b` → `c` → `a`" in text
    assert "No import cycles found." not in text


def test_section_without_mermaid_has_no_diagram_block():
    g = graph({"a/x.py": "import b.y\n", "b/y.py": "x = 1\n"})
    text = architecture_section(g, mod)
    assert "mermaid" not in text
    assert "| `a` | `b` | - |" in text
    assert "No import cycles found." in text


def test_section_is_empty_without_dependencies():
    assert architecture_section(graph({"a/x.py": "x = 1\n"}), mod) == ""
    assert architecture_section(graph({}), mod) == ""


def test_file_cycle_inside_one_module_is_reported():
    g = graph({"a/x.py": "import a.y\n", "a/y.py": "import a.x\n"})
    text = architecture_section(g, mod)
    assert "Between files" in text and "`a/x.py` → `a/y.py` → `a/x.py`" in text
    assert "Between modules" not in text


def test_large_diagram_is_left_out_but_table_stays():
    files = {f"m{i}/f.py": "" for i in range(40)}
    for i in range(40):
        files[f"m{i}/f.py"] = "".join(f"import m{j}.f\n" for j in range(40) if j != i)
    text = architecture_section(graph(files), mod, mermaid=True)
    assert "diagram is left out" in text and "```mermaid" not in text
    assert "| `m0` |" in text


def test_many_cycles_are_capped():
    files = {}
    for i in range(15):
        files[f"p{i}/a.py"] = f"import q{i}.b\n"
        files[f"q{i}/b.py"] = f"import p{i}.a\n"
    text = architecture_section(graph(files), mod)
    assert "- and 5 more" in text


def test_root_module_is_labelled():
    g = graph({"top.py": "import lib.x\n", "lib/x.py": "x = 1\n"})
    assert "`Top-level files`" in architecture_section(g, mod)


def _repo(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_markdown_overview_gets_the_section_with_links(tmp_path):
    root = _repo(tmp_path, {"a/x.py": "import b.y\n", "b/y.py": "x = 1\n"})
    cfg = Config(repo_root=str(root), repo_name="r", anthropic_api_key="k", output="markdown")
    run(cfg, writer=Writer("k", "m", "low", client=FakeAnthropic(replies=["p", "p", "Overview."])))
    index = (root / "docs" / "index.md").read_text(encoding="utf-8")
    assert "Overview.\n\n## Module dependencies" in index
    assert "```mermaid" in index
    assert "[`b`](r-b.md)" in index


def test_dry_run_overview_has_table_but_no_mermaid(tmp_path):
    root = _repo(tmp_path, {"a/x.py": "import b.y\n", "b/y.py": "x = 1\n"})
    cfg = Config(
        repo_root=str(root), repo_name="r", anthropic_api_key="k", dry_run=True,
        out_dir=str(tmp_path / "out"),
    )
    run(cfg, writer=Writer("k", "m", "low", client=FakeAnthropic()))
    md = (tmp_path / "out" / "r.md").read_text(encoding="utf-8")
    assert "## Module dependencies" in md and "mermaid" not in md
    assert "Module dependencies" in (tmp_path / "out" / "r.html").read_text(encoding="utf-8")


def test_no_section_when_nothing_imports_anything(sample_repo, tmp_path):
    cfg = Config(
        repo_root=str(sample_repo), repo_name="s", anthropic_api_key="k", dry_run=True,
        out_dir=str(tmp_path / "out"),
    )
    run(cfg, writer=Writer("k", "m", "low", client=FakeAnthropic()))
    assert "Module dependencies" not in (tmp_path / "out" / "s.md").read_text(encoding="utf-8")
