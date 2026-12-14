from pathlib import Path

import pytest

from docbot import __main__ as cli
from docbot.config import Config
from docbot.confluence import Page
from docbot.pipeline import NO_SUMMARY, Result, _DryRunPublisher, module_title, plan, run
from docbot.writer import ContentError, Writer, WriterError
from tests.conftest import FakeAnthropic


class FakeConfluence:
    def __init__(self):
        self.pages: dict[str, Page] = {}
        self.parents: dict[str, str] = {}
        self.state: dict[str, dict] = {}
        self.updates: list[str] = []
        self.bodies: dict[str, str] = {}
        self.labels: dict[str, set[str]] = {}
        self._next = 1

    def space(self, key):
        return "S", "HOME"

    def find_page(self, space_id, title):
        return self.pages.get(title)

    def create_page(self, space_id, parent_id, title, body):
        page = Page(str(self._next), title, 1, f"https://x/{self._next}")
        self._next += 1
        self.pages[title] = page
        self.parents[title] = parent_id
        return page

    def update_page(self, page, body, message):
        self.updates.append(page.title)
        self.bodies[page.title] = body
        page = Page(page.id, page.title, page.version + 1, page.url)
        self.pages[page.title] = page
        return page

    def upsert_page(self, space_id, parent_id, title, body, message):
        if title in self.pages:
            return self.update_page(self.pages[title], body, message), False
        return self.create_page(space_id, parent_id, title, body), True

    def child_pages(self, page_id):
        return [p for t, p in self.pages.items() if self.parents.get(t) == page_id]

    def add_label(self, page_id, name):
        self.labels.setdefault(page_id, set()).add(name)

    def remove_label(self, page_id, name):
        self.labels.get(page_id, set()).discard(name)

    def get_state(self, page_id):
        return self.state.get(page_id, {})

    def set_state(self, page_id, state):
        self.state[page_id] = state


def _cfg(root, **kw):
    return Config(
        repo_root=str(root),
        repo_name="sample",
        anthropic_api_key="k",
        confluence_base_url="https://x.atlassian.net",
        confluence_email="e",
        confluence_api_token="t",
        confluence_space_key="ENG",
        **kw,
    )


def test_first_run_creates_everything_then_skips_unchanged(sample_repo):
    conf = FakeConfluence()
    client = FakeAnthropic()
    writer = Writer("k", "claude-opus-5-5", "medium", client=client)

    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert sorted(result.written) == ["(root)", "lib", "src"]
    overview = conf.pages["sample"]
    assert conf.parents["sample"] == "HOME"
    assert conf.parents[module_title("sample", "lib")] == overview.id
    calls_after_first = len(client.beta.messages.calls)
    assert calls_after_first == 4  # three modules + overview

    # Second run with no code changes: no Claude calls, no page updates.
    conf.updates.clear()
    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert result.written == [] and len(result.skipped) == 3
    assert len(client.beta.messages.calls) == calls_after_first
    assert conf.updates == []

    # Change one module: only that page and the overview are rewritten.
    (sample_repo / "lib" / "math.py").write_text("def add(a, b):\n    return b + a\n")
    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert result.written == ["lib"]
    assert conf.updates == [module_title("sample", "lib"), "sample"]


def _delete_module(root, name):
    for p in sorted((root / name).rglob("*"), reverse=True):
        p.unlink() if p.is_file() else p.rmdir()
    (root / name).rmdir()


def test_deleted_module_page_is_labelled_outdated_once(sample_repo):
    conf = FakeConfluence()
    writer = Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic())
    run(_cfg(sample_repo), writer=writer, confluence=conf)
    lib = conf.pages[module_title("sample", "lib")]

    _delete_module(sample_repo, "lib")
    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert result.stale == [lib.title]
    assert conf.labels[lib.id] == {"docbot-outdated"}
    assert conf.state[lib.id]["stale"] is True
    assert lib.title in conf.pages  # never deleted

    # A later run does not label it again.
    assert run(_cfg(sample_repo), writer=writer, confluence=conf).stale == []


def test_restored_module_loses_its_outdated_label(sample_repo):
    conf = FakeConfluence()
    writer = Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic())
    run(_cfg(sample_repo), writer=writer, confluence=conf)
    lib = conf.pages[module_title("sample", "lib")]
    conf.add_label(lib.id, "docbot-outdated")
    conf.state[lib.id]["stale"] = True

    run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert conf.labels[lib.id] == set()
    assert "stale" not in conf.state[lib.id]


def test_pages_without_docbot_state_or_prefix_are_never_touched(sample_repo):
    conf = FakeConfluence()
    writer = Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic())
    run(_cfg(sample_repo), writer=writer, confluence=conf)
    overview = conf.pages["sample"]
    handwritten = conf.create_page("S", overview.id, "sample / Notes", "x")
    other = conf.create_page("S", overview.id, "Meeting notes", "x")
    conf.set_state(other.id, {"hash": "h"})

    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert result.stale == []
    assert conf.labels == {} and handwritten.id not in conf.state


def test_no_modules_means_no_stale_marking(tmp_path):
    conf = FakeConfluence()
    writer = Writer("k", "m", "medium", client=FakeAnthropic())
    result = run(_cfg(tmp_path), writer=writer, confluence=conf)
    assert result.stale == [] and conf.pages == {}


class FlakyWriter(Writer):
    """Raises `error` for the modules in `failing` and documents the rest normally."""

    def __init__(self, failing, error):
        super().__init__("k", "claude-opus-5-5", "medium", client=FakeAnthropic())
        self.failing = set(failing)
        self.error = error
        self.overview_summaries = {}

    def document_module(self, module, repo):
        if module.name in self.failing:
            raise self.error
        return super().document_module(module, repo)

    def document_overview(self, repo, summaries, top_level):
        self.overview_summaries = dict(summaries)
        return super().document_overview(repo, summaries, top_level)


def test_one_declined_module_does_not_stop_the_rest(sample_repo):
    conf = FakeConfluence()
    writer = FlakyWriter(["lib"], ContentError("declined"))

    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert result.failed == {"lib": "declined"}
    assert result.written == ["(root)", "src"]
    assert module_title("sample", "lib") not in conf.pages
    assert writer.overview_summaries["lib"] == NO_SUMMARY

    # The next run retries only the module that failed.
    writer.failing.clear()
    result = run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert result.written == ["lib"] and result.failed == {}


def test_failed_update_keeps_the_old_page_and_summary(sample_repo):
    conf = FakeConfluence()
    writer = FlakyWriter([], ContentError("declined"))
    run(_cfg(sample_repo), writer=writer, confluence=conf)
    page = conf.pages[module_title("sample", "lib")]
    state = dict(conf.state[page.id])

    (sample_repo / "lib" / "math.py").write_text("def add(a, b):\n    return b + a\n")
    writer.failing.add("lib")
    run(_cfg(sample_repo), writer=writer, confluence=conf)
    assert conf.pages[page.title] == page
    assert conf.state[page.id] == state
    assert writer.overview_summaries["lib"] == "Does things."


def test_account_level_errors_still_stop_the_run(sample_repo):
    writer = FlakyWriter(["lib"], WriterError("bad key"))
    with pytest.raises(WriterError, match="bad key"):
        run(_cfg(sample_repo), writer=writer, confluence=FakeConfluence())


def test_cli_exits_nonzero_and_reports_failed_modules(monkeypatch, tmp_path, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(cli, "run", lambda cfg: Result(failed={"lib": "declined"}))
    assert cli.main([]) == 1
    assert "::error::Could not document lib: declined" in capsys.readouterr().err
    assert "- `lib`: declined" in summary.read_text(encoding="utf-8")


def test_dry_run_writes_files(sample_repo, tmp_path):
    out = tmp_path / "out"
    cfg = Config(
        repo_root=str(sample_repo),
        repo_name="sample",
        anthropic_api_key="k",
        dry_run=True,
        out_dir=str(out),
    )
    run(cfg, writer=Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic()))
    names = sorted(p.name for p in out.iterdir())
    assert "sample.html" in names and "sample-lib.md" in names


def test_dry_run_names_do_not_clash(tmp_path):
    dry = _DryRunPublisher(str(tmp_path))
    a = dry.save("r / a-b", "first", "<p>first</p>")
    b = dry.save("r / a/b", "second", "<p>second</p>")
    c = dry.save("r / A_B", "third", "<p>third</p>")
    assert len({a, b, c}) == 3
    assert a.endswith("r-a-b.html")
    assert "first" in (tmp_path / "r-a-b.md").read_text(encoding="utf-8")
    assert "second" in Path(b).with_suffix(".md").read_text(encoding="utf-8")
    assert "third" in Path(c).with_suffix(".md").read_text(encoding="utf-8")
    assert len(list(tmp_path.glob("*.html"))) == 3
    # Saving the same title again overwrites its own file rather than making a new one.
    assert dry.save("r / a-b", "again", "<p>again</p>") == a
    assert len(list(tmp_path.glob("*.html"))) == 3


def test_dry_run_clash_names_are_stable(tmp_path):
    def names(order):
        dry = _DryRunPublisher(str(tmp_path / str(len(order)) / order[0]))
        return {t: dry.save(t, "m", "s") for t in order}

    one = names(["r / a-b", "r / a/b"])
    assert one["r / a-b"].endswith("r-a-b.html")
    assert one["r / a/b"] != one["r / a-b"]
    assert one["r / a/b"].rsplit("/", 1)[1].startswith("r-a-b-")


def test_dry_run_clashing_modules_end_to_end(tmp_path):
    repo = tmp_path / "repo"
    for d in ("a-b", "a/b"):
        (repo / d).mkdir(parents=True)
        (repo / d / "m.py").write_text("x = 1\n", encoding="utf-8")
    out = tmp_path / "out"
    cfg = Config(
        repo_root=str(repo),
        repo_name="r",
        anthropic_api_key="k",
        dry_run=True,
        out_dir=str(out),
        module_depth=2,
    )
    result = run(cfg, writer=Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic()))
    assert len(set(result.urls.values())) == len(result.urls)
    assert len(list(out.glob("*.html"))) == len(result.urls)


def test_plan_counts_requests_without_credentials(sample_repo):
    cfg = Config(repo_root=str(sample_repo), repo_name="sample", plan=True)
    rows = plan(cfg)
    assert [(r.module, r.files, r.requests) for r in rows] == [
        ("(root)", 1, 1),
        ("lib", 1, 1),
        ("src", 2, 1),
        ("(overview)", 0, 1),
    ]


def test_plan_counts_extra_requests_for_large_modules(tmp_path, monkeypatch):
    monkeypatch.setattr("docbot.writer.MODULE_CHAR_BUDGET", 10)
    (tmp_path / "big").mkdir()
    for name in "abc":
        (tmp_path / "big" / f"{name}.py").write_text("x" * 8)
    cfg = Config(repo_root=str(tmp_path), repo_name="r", plan=True)
    rows = plan(cfg)
    assert rows[0].requests == 4  # three parts plus the final page


def test_plan_with_no_files_is_empty(tmp_path):
    assert plan(Config(repo_root=str(tmp_path), repo_name="r", plan=True)) == []


def test_plan_cli_needs_no_keys_and_makes_no_calls(sample_repo, monkeypatch, capsys):
    for var in ("ANTHROPIC_API_KEY", "INPUT_ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    def boom(*a, **kw):
        raise AssertionError("must not call Claude or Confluence")

    monkeypatch.setattr(cli, "run", boom)
    assert cli.main(["--repo-root", str(sample_repo), "--plan"]) == 0
    out = capsys.readouterr().out
    assert "src" in out and "Total" in out and "(overview)" in out


def test_plan_cli_reports_no_files(tmp_path, capsys):
    assert cli.main(["--repo-root", str(tmp_path), "--plan"]) == 0
    assert "No source files matched" in capsys.readouterr().out


def test_run_result_carries_token_usage(sample_repo):
    from types import SimpleNamespace

    usage = SimpleNamespace(input_tokens=10, output_tokens=2)
    writer = Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic(usage=usage))
    result = run(_cfg(sample_repo), writer=writer, confluence=FakeConfluence())
    # One request per module plus the overview.
    assert result.usage.requests == len(result.written) + 1
    assert result.usage.total == 12 * result.usage.requests


def test_unchanged_run_makes_no_requests(sample_repo):
    conf = FakeConfluence()
    first = Writer("k", "m", "medium", client=FakeAnthropic())
    run(_cfg(sample_repo), writer=first, confluence=conf)
    second = Writer("k", "m", "medium", client=FakeAnthropic())
    result = run(_cfg(sample_repo), writer=second, confluence=conf)
    assert result.usage.requests == 0


def test_step_summary_shows_token_usage(monkeypatch, tmp_path):
    from docbot.writer import Usage

    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    cli.write_step_summary(Result(usage=Usage(3, 1200, 340, 0, 56)))
    text = summary.read_text(encoding="utf-8")
    assert "Claude requests: 3. Tokens used: 1,596." in text
    assert "| 1,200 | 340 | 0 | 56 |" in text


def test_step_summary_omits_usage_when_nothing_was_requested(monkeypatch, tmp_path):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    cli.write_step_summary(Result())
    assert "Tokens" not in summary.read_text(encoding="utf-8")


class _Barrier(Writer):
    """Only finishes a module once `n` modules are in flight, proving they overlap."""

    def __init__(self, n):
        super().__init__("k", "claude-opus-5-5", "medium", client=FakeAnthropic())
        import threading

        self.barrier = threading.Barrier(n, timeout=5)

    def document_module(self, module, repo):
        self.barrier.wait()
        return super().document_module(module, repo)


def test_concurrency_runs_modules_at_the_same_time(sample_repo):
    cfg = _cfg(sample_repo)
    cfg.concurrency = 3  # the sample repo has three modules
    conf = FakeConfluence()
    result = run(cfg, writer=_Barrier(3), confluence=conf)
    assert sorted(result.written) == ["(root)", "lib", "src"]
    assert result.usage.requests == 4


def test_parallel_run_publishes_in_module_order_with_same_result(sample_repo):
    serial, parallel = FakeConfluence(), FakeConfluence()
    cfg = _cfg(sample_repo)
    r1 = run(cfg, writer=Writer("k", "m", "medium", client=FakeAnthropic()), confluence=serial)
    cfg.concurrency = 4
    r2 = run(cfg, writer=Writer("k", "m", "medium", client=FakeAnthropic()), confluence=parallel)
    assert r1.written == r2.written
    assert list(serial.pages) == list(parallel.pages)
    assert r1.usage.requests == r2.usage.requests == 4


def test_parallel_declined_module_does_not_stop_the_rest(sample_repo):
    cfg = _cfg(sample_repo)
    cfg.concurrency = 3
    writer = FlakyWriter(["lib"], ContentError("declined"))
    result = run(cfg, writer=writer, confluence=FakeConfluence())
    assert result.failed == {"lib": "declined"}
    assert sorted(result.written) == ["(root)", "src"]


def test_parallel_account_error_still_stops_the_run(sample_repo):
    cfg = _cfg(sample_repo)
    cfg.concurrency = 3
    with pytest.raises(WriterError, match="bad key"):
        run(cfg, writer=FlakyWriter(["lib"], WriterError("bad key")), confluence=FakeConfluence())


def test_parallel_only_writes_changed_modules(sample_repo):
    conf = FakeConfluence()
    cfg = _cfg(sample_repo)
    cfg.concurrency = 3
    run(cfg, writer=Writer("k", "m", "medium", client=FakeAnthropic()), confluence=conf)
    (sample_repo / "lib" / "math.py").write_text("def sub(a, b):\n    return a - b\n")
    second = Writer("k", "m", "medium", client=FakeAnthropic())
    result = run(cfg, writer=second, confluence=conf)
    assert result.written == ["lib"]
    assert second.usage.requests == 2  # the module and the overview


def test_parallel_dry_run(sample_repo, tmp_path):
    cfg = _cfg(sample_repo)
    cfg.dry_run, cfg.out_dir, cfg.concurrency = True, str(tmp_path / "out"), 3
    result = run(cfg, writer=Writer("k", "m", "medium", client=FakeAnthropic()))
    assert sorted(result.written) == ["(root)", "lib", "src"]
    assert len(list((tmp_path / "out").glob("*.md"))) == 4


OVERVIEW_MD = "# Overview\n\n| Module | Purpose |\n|---|---|\n| `lib` | math |\n| `src` | app |\n"


def test_overview_links_module_names_to_their_pages(sample_repo):
    conf = FakeConfluence()
    client = FakeAnthropic(replies=["## Purpose\nA"] * 3 + [OVERVIEW_MD])
    run(_cfg(sample_repo), writer=Writer("k", "m", "low", client=client), confluence=conf)
    body = conf.bodies["sample"]
    assert f'<a href="{conf.pages["sample / lib"].url}"><code>lib</code></a>' in body
    assert f'<a href="{conf.pages["sample / src"].url}"><code>src</code></a>' in body


def test_overview_links_unchanged_modules_and_skips_failed_new_ones(sample_repo):
    conf = FakeConfluence()
    run(_cfg(sample_repo), writer=Writer("k", "m", "low", client=FakeAnthropic()), confluence=conf)
    # Change only src; lib stays unchanged but must still be linked.
    (sample_repo / "src" / "app.py").write_text("def main():\n    return 'bye'\n")
    client = FakeAnthropic(replies=["## Purpose\nB", OVERVIEW_MD])
    run(_cfg(sample_repo), writer=Writer("k", "m", "low", client=client), confluence=conf)
    assert f'href="{conf.pages["sample / lib"].url}"' in conf.bodies["sample"]


def test_failed_new_module_is_not_linked(sample_repo):
    conf = FakeConfluence()
    writer = FlakyWriter(["lib"], ContentError("declined"))
    writer.client = FakeAnthropic(replies=["## Purpose\nA", "## Purpose\nB", OVERVIEW_MD])
    run(_cfg(sample_repo), writer=writer, confluence=conf)
    body = conf.bodies["sample"]
    assert "<code>lib</code>" in body and "<code>src</code>" in body
    assert f'href="{conf.pages["sample / src"].url}"><code>src</code>' in body
    assert "><code>lib</code></a>" not in body


def test_long_module_title_is_capped_and_stays_unique():
    from docbot.pipeline import MAX_TITLE_CHARS, module_title

    deep = "/".join(["verylongdirectoryname"] * 15)
    a, b = module_title("r", deep + "/a"), module_title("r", deep + "/b")
    assert len(a) <= MAX_TITLE_CHARS and len(b) <= MAX_TITLE_CHARS
    assert a != b
    assert a == module_title("r", deep + "/a")  # stable between runs
    assert module_title("r", "lib") == "r / lib"  # short titles are untouched


def test_dry_run_writes_page_for_very_long_module_path(tmp_path):
    from docbot.pipeline import _DryRunPublisher, module_title

    title = module_title("r", "/".join(["verylongdirectoryname"] * 15))
    pub = _DryRunPublisher(str(tmp_path))
    pub.save(title, "body", "<p>body</p>")
    assert len(list(tmp_path.glob("*.md"))) == 1
