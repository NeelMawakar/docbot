from __future__ import annotations

import json

import pytest

from docbot import evaluate as ev
from docbot.__main__ import main
from docbot.config import Config
from docbot.factcheck import FactChecker
from docbot.graph import CodeGraph
from docbot.scanner import SourceFile, scan
from docbot.writer import Writer

from .conftest import FakeAnthropic


def mods(files: dict[str, str]):
    root = [SourceFile(p, t) for p, t in files.items()]
    by = {}
    for f in root:
        by.setdefault(f.path.split("/")[0] if "/" in f.path else "(root)", []).append(f)
    return [ev.Module(n, fs) for n, fs in by.items()]


LIB = {"lib/a.py": "def add(a, b):\n    return a\n\n\ndef _hidden():\n    pass\n\n\nclass Box:\n"
       "    def open(self):\n        pass\n\n    def _lock(self):\n        pass\n"}


def one(pages, files=LIB):
    return ev.evaluate(mods(files), pages)["modules"]["lib"]


def test_coverage_counts_code_mentions_and_ignores_private():
    s = one({"lib": "Use `add(a, b)` and `Box`. Call `Box.open()`."})
    assert s["symbols"] == 3  # add, Box, Box.open; _hidden and _lock are private
    assert s["covered"] == 3 and s["coverage"] == 1.0 and s["missing"] == []


def test_plain_lowercase_word_in_prose_is_not_a_mention():
    s = one({"lib": "We add things and open boxes."})
    assert s["covered"] == 0 and s["missing"] == ["Box", "Box.open", "add"]


def test_identifier_like_name_counts_in_prose():
    s = one({"lib": "The Box class holds things."})
    assert s["covered"] == 1


def test_word_boundary_and_private_looking_name():
    s = one({"lib": "`address` and `_hidden` and `Boxes`"})
    assert s["covered"] == 0  # not whole words; private names are not symbols at all


def test_fenced_code_counts_for_coverage_but_not_claims():
    s = one({"lib": "```python\nadd(1, 2)\nBox().open()\n```"})
    assert s["covered"] == 3 and s["claims"] == 0 and s["accuracy"] is None


def test_no_public_symbols():
    s = one({"lib": "Nothing here."}, {"lib/a.py": "def _x():\n    pass\n"})
    assert s["symbols"] == 0 and s["coverage"] is None


def test_missing_page_scores_zero_coverage():
    out = ev.evaluate(mods(LIB), {})
    assert out["modules"]["lib"]["page"] is False
    assert out["modules"]["lib"]["coverage"] == 0.0
    assert out["overall"]["missing_pages"] == ["lib"]
    assert out["overall"]["accuracy"] is None


def test_duplicate_definitions_count_once():
    src = ("class C:\n    @property\n    def v(self):\n        return 1\n\n"
           "    @v.setter\n    def v(self, x):\n        pass\n")
    s = one({"lib": "`C.v`"}, {"lib/a.py": src})
    assert s["symbols"] == 2 and s["covered"] == 2


def test_accuracy_counts_claims_and_issues():
    page = "`add(a, b)` ok. `def add(zzz)` wrong. `nothere()` invented. `lib/a.py` exists."
    s = one({"lib": page})
    assert s["claims"] == 4 and len(s["issues"]) == 2
    assert s["accuracy"] == 0.5


def test_zero_claims_is_not_scored_and_excluded_from_overall():
    files = {**LIB, "x/b.py": "def go():\n    pass\n"}
    out = ev.evaluate(mods(files), {"lib": "`add(a, b)`", "x": "Prose only."})
    assert out["modules"]["x"]["accuracy"] is None
    assert out["overall"]["claims"] == 1 and out["overall"]["accuracy"] == 1.0


def test_overall_is_pooled():
    files = {**LIB, "x/b.py": "def go():\n    pass\n"}
    out = ev.evaluate(mods(files), {"lib": "`add`", "x": "`go`"})
    assert out["overall"]["symbols"] == 4 and out["overall"]["covered"] == 2
    assert out["overall"]["coverage"] == 0.5


def test_deterministic_json():
    a = ev.to_json(ev.evaluate(mods(LIB), {"lib": "`add(a, b)`"}))
    b = ev.to_json(ev.evaluate(mods(LIB), {"lib": "`add(a, b)`"}))
    assert a == b and json.loads(a)["version"] == ev.SCORE_VERSION


def test_table_shows_no_page_and_dash():
    text = ev.format_table(ev.evaluate(mods(LIB), {}))
    assert "no page" in text and "Overall" in text and "heuristics" in text


def test_compare_with_missing_modules_and_none():
    old = ev.evaluate(mods(LIB), {"lib": "`add`"})
    files = {**LIB, "x/b.py": "def go():\n    pass\n"}
    new = ev.evaluate(mods(files), {"lib": "`add` `Box`", "x": "`go`"})
    d = ev.compare(old, new)
    assert d["modules"]["x"]["status"] == "added" and d["modules"]["x"]["coverage"] is None
    assert d["modules"]["lib"]["coverage"] == 33.3  # 1/3 -> 2/3
    assert d["modules"]["lib"]["accuracy"] is None
    text = ev.format_compare(d)
    assert "added" in text and "+33.3" in text and "n/a" in text
    assert "removed" in ev.format_compare(ev.compare(new, old))


def test_load_scores_rejects_bad_files(tmp_path):
    bad = tmp_path / "b.json"
    bad.write_text("{}")
    with pytest.raises(ev.EvaluationError):
        ev.load_scores(str(bad))
    with pytest.raises(ev.EvaluationError):
        ev.load_scores(str(tmp_path / "none.json"))
    bad.write_text(json.dumps({"modules": {}, "overall": {}, "version": 99}))
    with pytest.raises(ev.EvaluationError):
        ev.load_scores(str(bad))


def test_load_pages_names_match_markdown_output(tmp_path):
    ms = [ev.Module("lib"), ev.Module("(root)")]
    (tmp_path / "r-lib.md").write_text("x")
    (tmp_path / "r-top-level-files.md").write_text("y")
    assert ev.load_pages(str(tmp_path), "r", ms) == {"lib": "x", "(root)": "y"}


def sample_cfg(tmp_path):
    return Config(repo_name="sample-shop", anthropic_api_key="k", report_path="")


def test_sample_repo_has_expected_shape():
    ms = scan(str(ev.SAMPLE_REPO), [], [], 1, 200)
    names = {m.name for m in ms}
    assert {"shop", "billing", "notify"} <= names
    g = CodeGraph.build([f for m in ms for f in m.files])
    assert any(c.resolved.endswith("::total_with_tax") for i in g.files.values() for c in i.calls)
    assert FactChecker(g).check("`total_with_tax(amount, country)`") == []


def test_evaluate_sample_with_fake_writer(tmp_path):
    good = "## Purpose\nDoes things.\n\nUses `tax_rate(country)` and `Cart`."
    client = FakeAnthropic(replies=[good] * 4)
    w = Writer("k", "m", "low", client=client)
    out = ev.evaluate_sample(Config(anthropic_api_key="k", report_path=""), str(tmp_path / "p"), w)
    assert set(out["modules"]) == {"billing", "notify", "shop"}
    assert out["modules"]["billing"]["covered"] == 1  # tax_rate only
    assert out["overall"]["issues"] == 0


def test_cli_evaluate_dir_and_compare(tmp_path, capsys, sample_repo):
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "sample-lib.md").write_text("`add(a, b)` adds. `def add(zzz)` wrong.")
    out1 = tmp_path / "a.json"
    rc = main(["--evaluate", str(pages), "--repo-root", str(sample_repo), "--repo-name",
               "sample", "--eval-json", str(out1)])
    assert rc == 0 and "Overall" in capsys.readouterr().out
    data = json.loads(out1.read_text())
    assert data["modules"]["lib"]["claims"] == 2 and data["modules"]["src"]["page"] is False
    (pages / "sample-lib.md").write_text("`add(a, b)` adds.")
    out2 = tmp_path / "b.json"
    main(["--evaluate", str(pages), "--repo-root", str(sample_repo), "--repo-name", "sample",
          "--eval-json", str(out2)])
    capsys.readouterr()
    assert main(["--compare", str(out1), str(out2)]) == 0
    assert "+50.0" in capsys.readouterr().out


def test_cli_compare_bad_file_is_an_error(tmp_path, capsys):
    assert main(["--compare", str(tmp_path / "x"), str(tmp_path / "y")]) == 1
    assert "Cannot read scores" in capsys.readouterr().err


def test_compare_rejects_malformed_scores(tmp_path):
    import pytest

    from docbot.evaluate import EvaluationError, load_scores

    f = tmp_path / "s.json"
    f.write_text('{"version": 1, "modules": [], "overall": {}}')
    with pytest.raises(EvaluationError):
        load_scores(str(f))


def test_evaluate_dir_errors_on_missing_or_empty_folder(tmp_path):
    import pytest

    from docbot.config import Config
    from docbot.evaluate import EvaluationError, evaluate_dir

    cfg = Config(repo_root="eval/sample_repo")
    with pytest.raises(EvaluationError):
        evaluate_dir(cfg, str(tmp_path / "nope"))
    with pytest.raises(EvaluationError):
        evaluate_dir(cfg, str(tmp_path))
