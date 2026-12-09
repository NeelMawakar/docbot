from datetime import datetime

import pytest

from docbot.config import Config
from docbot.pipeline import _scan, module_dependencies, module_title, run
from docbot.report import build_report
from docbot.writer import ContentError, Writer
from tests.conftest import FakeAnthropic
from tests.test_pipeline import FakeConfluence, _cfg

FILES = {
    "lib/core.py": "def compute(a, b):\n    return a + b\n\ndef _secret():\n    return 1\n",
    "lib/more.py": "from lib.core import compute\n\ndef twice(x):\n    return compute(x, x)\n",
    "app/main.py": "from lib.core import compute\n\ndef main():\n    return compute(1, 2)\n",
    "tool/run.py": "def go():\n    return 1\n",
}


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, FILES)
    return tmp_path


def write(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def writer():
    return Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic())


def test_module_dependencies_ignores_same_module_imports_and_other_languages(repo):
    (repo / "web").mkdir()
    (repo / "web/a.js").write_text("import x from './b'\n")
    deps = module_dependencies(_scan(Config(repo_root=str(repo))), 1)
    assert set(deps["app"]) == {"lib"} and deps["lib"] == {}  # lib/more.py -> lib/core.py
    assert deps["tool"] == {} and deps["web"] == {}


def test_dependency_hash_tracks_the_interface_not_the_body(repo):
    def hashes():
        return module_dependencies(_scan(Config(repo_root=str(repo))), 1)["app"]["lib"]

    before = hashes()
    (repo / "lib/core.py").write_text(FILES["lib/core.py"].replace("a + b", "b + a"))
    assert hashes() == before
    (repo / "lib/core.py").write_text(FILES["lib/core.py"] + "\ndef _more():\n    pass\n")
    assert hashes() == before
    (repo / "lib/core.py").write_text(FILES["lib/core.py"].replace("(a, b)", "(a, b, c=0)"))
    assert hashes() != before


def run_twice_with_change(repo, new_core, conf=None):
    conf = conf or FakeConfluence()
    w = writer()
    run(_cfg(repo), writer=w, confluence=conf)
    (repo / "lib/core.py").write_text(new_core)
    conf.updates.clear()
    return run(_cfg(repo), writer=w, confluence=conf), conf


def test_interface_change_regenerates_dependents_only(repo):
    result, conf = run_twice_with_change(
        repo, FILES["lib/core.py"].replace("(a, b)", "(a, b, c=0)")
    )
    assert sorted(result.written) == ["app", "lib"]
    assert result.impacted == {"app": ["lib"]}
    assert result.skipped.count("tool") == 1
    assert module_title("sample", "app") in conf.updates


def test_body_change_does_not_regenerate_dependents(repo):
    result, _ = run_twice_with_change(repo, FILES["lib/core.py"].replace("a + b", "b + a"))
    assert result.written == ["lib"] and result.impacted == {}


def test_private_change_does_not_regenerate_dependents(repo):
    result, _ = run_twice_with_change(repo, FILES["lib/core.py"].replace("_secret", "_other"))
    assert result.written == ["lib"] and result.impacted == {}


def test_page_saved_before_tracking_is_kept_and_given_a_record(repo):
    conf = FakeConfluence()
    w = writer()
    run(_cfg(repo), writer=w, confluence=conf)
    app = conf.pages[module_title("sample", "app")]
    conf.state[app.id].pop("deps")
    result = run(_cfg(repo), writer=w, confluence=conf)
    assert result.written == [] and result.impacted == {}
    assert set(conf.state[app.id]["deps"]) == {"lib"}


def test_failed_regeneration_is_retried_on_the_next_run(repo):
    conf = FakeConfluence()
    run(_cfg(repo), writer=writer(), confluence=conf)
    (repo / "lib/core.py").write_text(FILES["lib/core.py"].replace("(a, b)", "(a, b, c=0)"))
    declining = writer()
    real = declining.document_module

    def document_module(module, repo_name):
        if module.name == "app":
            raise ContentError("declined")
        return real(module, repo_name)

    declining.document_module = document_module
    failed = run(_cfg(repo), writer=declining, confluence=conf)
    assert "app" in failed.failed
    retry = run(_cfg(repo), writer=writer(), confluence=conf)
    assert retry.written == ["app"] and retry.impacted == {"app": ["lib"]}


def test_force_and_first_run_report_no_impact(repo):
    result = run(_cfg(repo), writer=writer(), confluence=FakeConfluence())
    assert result.impacted == {}


def test_markdown_output_uses_the_same_rule(repo):
    cfg = Config(
        repo_root=str(repo), repo_name="sample", anthropic_api_key="k", output="markdown"
    )
    w = writer()
    run(cfg, writer=w)
    assert run(cfg, writer=w).written == []
    (repo / "lib/core.py").write_text(FILES["lib/core.py"].replace("(a, b)", "(a, b, c=0)"))
    result = run(cfg, writer=w)
    assert sorted(result.written) == ["app", "lib"] and result.impacted == {"app": ["lib"]}
    # Body-only change: only the module itself.
    changed = FILES["lib/core.py"].replace("(a, b)", "(a, b, c=0)")
    (repo / "lib/core.py").write_text(changed + "\n# x\n")
    assert run(cfg, writer=w).written == ["lib"]


def test_report_lists_impacted_modules(repo):
    result, _ = run_twice_with_change(
        repo, FILES["lib/core.py"].replace("(a, b)", "(a, b, c=0)")
    )
    now = datetime.now()
    assert build_report(_cfg(repo), result, now, now)["impacted"] == {"app": ["lib"]}
