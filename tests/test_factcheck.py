import json

from docbot.config import Config
from docbot.factcheck import FactChecker, code_spans, flag_note, verify
from docbot.graph import CodeGraph
from docbot.pipeline import run
from docbot.report import build_report
from docbot.scanner import SourceFile
from docbot.writer import ModuleDoc, Writer, WriterError
from tests.conftest import FakeAnthropic

CODE = {
    "lib/math.py": (
        "import json\n\n"
        "class Calc:\n"
        "    def add(self, a: int, b: int) -> int:\n        return a + b\n\n"
        "def scale(x, *, factor=2):\n    return x * factor\n"
    ),
    "lib/util.py": "def helper():\n    return 1\n",
}


def graph(files=CODE) -> CodeGraph:
    return CodeGraph.build([SourceFile(p, t) for p, t in files.items()])


def check(md: str, symbols: bool = True, root: str = "/nonexistent"):
    return [str(i) for i in FactChecker(graph(), root).check(md, symbols)]


def test_code_spans_skip_fenced_blocks_and_duplicates():
    md = "Use `a` and `a`.\n\n```py\nnope(`x`)\n```\n\nAlso ``b(`c`)``."
    assert code_spans(md) == ["a", "b(`c`)"]


def test_correct_claims_pass():
    md = (
        "See `lib/math.py` and `math.py`; `Calc.add(1, 2)` and `scale(3)` and `helper()` and "
        "`len(x)`, `json.dumps(x)`, `def scale(x, *, factor=2)`."
    )
    assert check(md) == []


def test_missing_file_is_flagged_but_non_source_names_are_not():
    out = check("`lib/missing.py`, `lib/other/math.py`, `v1.2`, `example.com`, `docs/x.html`")
    assert [o.split(":")[0] for o in out] == ["`lib/missing.py`", "`lib/other/math.py`"]


def test_file_on_disk_but_not_scanned_is_accepted(tmp_path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/gen.py").write_text("x = 1\n")
    assert check("`tools/gen.py`", root=str(tmp_path)) == []


def test_unknown_function_and_member_are_flagged():
    out = check("`nothing(1)`, `Calc.subtract(1)`, `Calc.add(1, 2)`")
    assert len(out) == 2
    assert "no function or class named `nothing`" in out[0]
    assert "has no member `subtract`" in out[1]


def test_unknown_owner_with_dots_is_not_decidable():
    assert check("`requests.get(u)`, `self.helper2()`") == []


def test_imported_names_are_not_flagged():
    g = graph({"a.py": "from yaml import safe_load\n\ndef f():\n    safe_load('')\n"})
    assert FactChecker(g).check("`safe_load(x)`") == []


def test_signature_must_match_parameter_names():
    out = check("`def scale(x, factor=2)`, `scale(x: int, scale: int) -> int`, `scale(x, y)`")
    # Names are compared, not defaults or the keyword-only marker, so the first one passes.
    assert len(out) == 1
    assert all("real parameters are (x, factor)" in o for o in out)
    # `scale(x, y)` reads as a call with variables, so it is not treated as a signature.
    assert not any(o.startswith("`scale(x, y)`") for o in out)


def test_signature_ignores_self_and_accepts_kwonly():
    assert check("`def add(a: int, b: int) -> int`") == []


def test_symbols_can_be_switched_off():
    assert check("`nothing(1)`, `lib/missing.py`", symbols=False) == [
        "`lib/missing.py`: this file does not exist in the repository"
    ]


def test_repo_with_no_parsed_code_never_flags_symbols():
    g = graph({"app.js": "function a() {}\n"})
    assert FactChecker(g).check("`a()`, `b()`") == []


def make_doc(md):
    return ModuleDoc("lib", md, "summary")


def writer(replies):
    return Writer("k", "claude-opus-5-5", "low", client=FakeAnthropic(replies=replies))


def test_verify_leaves_a_correct_page_alone_and_makes_no_request():
    w = writer([])
    doc = make_doc("## Purpose\nUses `helper()`.")
    out = verify(doc, list(CODE), graph(), w, FactChecker(graph()))
    assert out is doc and w.client.beta.messages.calls == []


def test_verify_replaces_a_page_that_the_correction_fixes():
    w = writer(["## Purpose\nFixed, uses `helper()`."])
    out = verify(
        make_doc("## Purpose\nUses `ghost()`."), list(CODE), graph(), w, FactChecker(graph())
    )
    assert out.markdown.startswith("## Purpose\nFixed") and out.unverified == []
    assert "Fixed" in out.summary
    [call] = w.client.beta.messages.calls
    sent = call["messages"][0]["content"]
    assert "ghost" in sent and "def scale(x, *, factor=2)" in sent and "class Calc" in sent


def test_verify_flags_what_is_still_wrong_after_one_correction():
    w = writer(["## Purpose\nStill `ghost()`."])
    out = verify(make_doc("## Purpose\n`ghost()`"), list(CODE), graph(), w, FactChecker(graph()))
    assert len(w.client.beta.messages.calls) == 1
    assert out.unverified and "Unverified by Doc-Bot" in out.markdown
    assert "`ghost()`" in out.markdown.split("Unverified")[1]


def test_verify_flags_the_original_when_the_correction_is_declined():
    w = Writer("k", "m", "low", client=FakeAnthropic(stop_reason="refusal"))
    out = verify(make_doc("`ghost()`"), list(CODE), graph(), w, FactChecker(graph()))
    assert out.markdown.startswith("`ghost()`") and out.unverified


def test_verify_survives_an_api_failure_during_correction():
    w = writer([])

    def boom(*a):
        raise WriterError("down")

    w.correct = boom
    out = verify(make_doc("`ghost()`"), list(CODE), graph(), w, FactChecker(graph()))
    assert out.unverified


def test_symbols_are_skipped_for_modules_with_unparsed_files():
    files = {**CODE, "lib/x.js": "function z() {}\n"}
    w = writer([])
    out = verify(make_doc("`ghost()`"), list(files), graph(files), w, FactChecker(graph(files)))
    assert out.unverified == [] and w.client.beta.messages.calls == []


def test_flag_note_is_a_blockquote():
    from docbot.factcheck import Issue

    note = flag_note([Issue("a()", "bad")])
    assert all(line.startswith(">") for line in note.strip().splitlines())


def repo(tmp_path):
    for p, t in CODE.items():
        f = tmp_path / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(t)
    return tmp_path


def cfg(tmp_path, **kw):
    return Config(
        repo_root=str(repo(tmp_path)), repo_name="r", anthropic_api_key="k", dry_run=True,
        out_dir=str(tmp_path / "out"), **kw,
    )


def test_run_corrects_and_reports(tmp_path):
    client = FakeAnthropic(replies=["## Purpose\nUses `ghost()`.", "## Purpose\nFixed."])
    w = Writer("k", "m", "low", client=client)
    result = run(cfg(tmp_path), writer=w)
    page = next(p for p in result.pages if p.module == "lib")
    assert page.unverified == [] and page.summary.startswith("Fixed")
    assert "Fixed" in (tmp_path / "out/r-lib.md").read_text()
    # module, correction, overview
    assert len(client.beta.messages.calls) == 3


def test_run_flags_in_page_and_report(tmp_path):
    client = FakeAnthropic(replies=["## Purpose\n`ghost()`", "## Purpose\n`ghost()`"])
    result = run(cfg(tmp_path), writer=Writer("k", "m", "low", client=client))
    page = next(p for p in result.pages if p.module == "lib")
    assert len(page.unverified) == 1
    assert "Unverified by Doc-Bot" in (tmp_path / "out/r-lib.md").read_text()
    report = build_report(cfg(tmp_path), result, *(__import__("datetime").datetime.now(),) * 2)
    assert json.dumps(report) and any(p["unverified"] for p in report["pages"])


def test_run_with_fact_check_off_sends_no_correction(tmp_path):
    client = FakeAnthropic(replies=["## Purpose\n`ghost()`"])
    result = run(cfg(tmp_path, fact_check=False), writer=Writer("k", "m", "low", client=client))
    assert len(client.beta.messages.calls) == 2
    assert all(not p.unverified for p in result.pages)


def test_cli_flag_turns_it_off(monkeypatch):
    from docbot import __main__ as cli

    monkeypatch.delenv("INPUT_FACT_CHECK", raising=False)
    assert cli.build_config(cli.parse_args([])).fact_check is True
    assert cli.build_config(cli.parse_args(["--no-fact-check"])).fact_check is False


def test_fact_check_input_parsing():
    assert Config.from_env({"INPUT_FACT_CHECK": "false"}).fact_check is False
    assert Config.from_env({}).fact_check is True


def test_inherited_and_implicit_members_are_not_flagged():
    g = graph(
        {
            "a.py": "class Base:\n    def run(self, x):\n        pass\n\n"
            "class Child(Base):\n    pass\n\nclass Plain:\n    pass\n"
        }
    )
    c = FactChecker(g)
    assert c.check("`Child.run(x)`, `Plain.__init__()`, `Child.__init__()`") == []
    assert [i.problem for i in c.check("`Plain.run(x)`")] == ["class `Plain` has no member `run`"]


def test_abbreviated_signatures_pass_but_wrong_order_or_names_do_not():
    g = graph({"a.py": "def helper(a, b=1, *args, **kw):\n    pass\n"})
    c = FactChecker(g)
    assert c.check("`def helper(a)`, `helper(a: int, b: int = 1)`, `def helper(a, b, *args)`") == []
    assert len(c.check("`def helper(b, a)`")) == 1
    assert len(c.check("`def helper(a, c)`")) == 1


def test_chained_calls_are_not_read_as_a_call_to_the_first_name():
    assert check("`Path(x).exists()`, `Foo(x).bar(y)`, `f(g(x))`") == [
        "`f(g(x))`: no function or class named `f` exists in the code"
    ]


def test_names_that_may_live_in_other_languages_are_not_reported():
    files = {**CODE, "b/c.js": "function foo() {}\n"}
    g = graph(files)
    assert FactChecker(g, paths=list(files)).check("`foo(a, b)`, `def foo(a, b)`") == []
    assert len(FactChecker(g, paths=list(CODE)).check("`foo(a, b)`")) == 1


def test_run_checks_against_every_module_not_only_the_rewritten_ones(tmp_path):
    root = repo(tmp_path)
    (root / "app").mkdir()
    (root / "app/main.py").write_text("def main():\n    return 1\n")
    page = "## Purpose\nCalls `scale(x)` from `lib/math.py`."
    c = cfg(tmp_path)
    c.dry_run, c.output = False, "markdown"
    c.markdown_dir = str(tmp_path / "docs")
    w = Writer("k", "m", "low", client=FakeAnthropic(replies=[page] * 3))
    run(c, writer=w)
    (root / "app/main.py").write_text("def main():\n    return 2\n")
    w2 = Writer("k", "m", "low", client=FakeAnthropic(replies=[page] * 3))
    result = run(c, writer=w2)
    assert result.written == ["app"]
    assert len(w2.client.beta.messages.calls) == 2  # the page and the overview, no correction
    assert not any(p.unverified for p in result.pages)
