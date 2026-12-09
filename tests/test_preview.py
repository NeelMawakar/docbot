import json
import subprocess

import pytest

from docbot import __main__ as cli
from docbot.config import Config, ConfigError
from docbot.pipeline import module_title, run
from docbot.preview import NEW, OUTDATED, UNCHANGED, UPDATE, format_preview, preview
from docbot.writer import Writer
from tests.conftest import FakeAnthropic
from tests.test_pipeline import FakeConfluence


def _cfg(root, **kw):
    return Config(
        repo_root=str(root), repo_name="sample", anthropic_api_key="k", confluence_base_url="https://x",
        confluence_email="e", confluence_api_token="t", confluence_space_key="S", **kw
    )


def _published(root):
    conf = FakeConfluence()
    writer = Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic())
    run(_cfg(root), writer=writer, confluence=conf)
    return conf


def _by_module(changes):
    return {c.module: c for c in changes}


def _no_writes(conf):
    conf.create_page = conf.update_page = conf.set_state = conf.add_label = None  # type: ignore


def test_first_preview_lists_everything_as_new_without_credentials_for_claude(sample_repo):
    cfg = _cfg(sample_repo, preview=True)
    cfg.anthropic_api_key = ""
    conf = FakeConfluence()
    changes = preview(cfg, confluence=conf)
    assert {c.status for c in changes} == {NEW}
    assert [c.module for c in changes][0] == "(overview)"
    assert changes[0].requests == 1
    assert conf.pages == {}  # nothing created, not even the placeholder overview


def test_unchanged_repo_previews_no_changes(sample_repo):
    conf = _published(sample_repo)
    _no_writes(conf)
    changes = preview(_cfg(sample_repo, preview=True), confluence=conf)
    assert {c.status for c in changes} == {UNCHANGED}
    assert "No documentation pages would change." in format_preview(changes, _cfg(sample_repo))


def test_changed_file_is_named_and_overview_follows(sample_repo):
    conf = _published(sample_repo)
    (sample_repo / "lib" / "math.py").write_text("def add(a, b):\n    return b + a\n")
    (sample_repo / "lib" / "extra.py").write_text("X = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=sample_repo, check=True)
    _no_writes(conf)
    changes = _by_module(preview(_cfg(sample_repo, preview=True), confluence=conf))
    lib = changes["lib"]
    assert lib.status == UPDATE and lib.changed == ["lib/math.py"] and lib.added == ["lib/extra.py"]
    assert changes["src"].status == UNCHANGED
    assert changes["(overview)"].status == UPDATE
    assert lib.requests >= 1
    text = format_preview(list(changes.values()), _cfg(sample_repo))
    assert "`lib/math.py`" in text and "added: `lib/extra.py`" in text


def test_removed_file_is_named(sample_repo):
    conf = _published(sample_repo)
    (sample_repo / "src" / "app.py").unlink()
    changes = _by_module(preview(_cfg(sample_repo, preview=True), confluence=conf))
    assert changes["src"].removed == ["src/app.py"]


def test_page_saved_without_file_list_still_previews(sample_repo):
    conf = _published(sample_repo)
    for state in conf.state.values():
        state.pop("files", None)
    (sample_repo / "lib" / "math.py").write_text("def add(a, b):\n    return 0\n")
    changes = _by_module(preview(_cfg(sample_repo, preview=True), confluence=conf))
    assert changes["lib"].status == UPDATE and not changes["lib"].changed
    assert "did not record" in changes["lib"].reasons[0]
    assert changes["src"].status == UNCHANGED


def test_model_change_is_reported_as_settings_not_files(sample_repo):
    conf = _published(sample_repo)
    cfg = _cfg(sample_repo, preview=True, model="another-model")
    changes = _by_module(preview(cfg, confluence=conf))
    assert changes["lib"].reasons == ["model, effort or prompt version changed"]


def test_force_marks_unchanged_pages(sample_repo):
    conf = _published(sample_repo)
    changes = _by_module(preview(_cfg(sample_repo, preview=True, force=True), confluence=conf))
    assert changes["lib"].status == UPDATE and changes["lib"].reasons == ["force is on"]


def test_dependency_interface_change_is_reported(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "app").mkdir()
    (tmp_path / "core" / "c.py").write_text("def f(a):\n    return a\n")
    (tmp_path / "app" / "a.py").write_text("from core.c import f\n\ndef g():\n    return f(1)\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    conf = _published(tmp_path)
    (tmp_path / "core" / "c.py").write_text("def f(a, b):\n    return a\n")
    changes = _by_module(preview(_cfg(tmp_path, preview=True), confluence=conf))
    assert changes["core"].status == UPDATE
    assert changes["app"].status == UPDATE and changes["app"].reasons == [
        "public interface changed in core"
    ]
    assert changes["app"].changed == []


def test_deleted_module_would_be_labelled_outdated(sample_repo):
    conf = _published(sample_repo)
    for p in sorted((sample_repo / "lib").rglob("*"), reverse=True):
        p.unlink()
    (sample_repo / "lib").rmdir()
    _no_writes(conf)
    changes = preview(_cfg(sample_repo, preview=True), confluence=conf)
    gone = [c for c in changes if c.status == OUTDATED]
    assert [c.title for c in gone] == [module_title("sample", "lib")]
    assert "labelled outdated" in format_preview(changes, _cfg(sample_repo))


def test_markdown_preview_uses_state_file_and_writes_nothing(sample_repo):
    cfg = Config(repo_root=str(sample_repo), repo_name="sample", anthropic_api_key="k",
                 output="markdown")
    run(cfg, writer=Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic()))
    before = sorted(p.name for p in (sample_repo / "docs").iterdir())
    (sample_repo / "lib" / "math.py").write_text("def add(a, b):\n    return 0\n")
    cfg.preview, cfg.anthropic_api_key = True, ""
    changes = _by_module(preview(cfg))
    assert changes["lib"].changed == ["lib/math.py"] and changes["src"].status == UNCHANGED
    assert sorted(p.name for p in (sample_repo / "docs").iterdir()) == before


def test_markdown_preview_with_empty_output_folder_is_all_new(sample_repo):
    cfg = Config(repo_root=str(sample_repo), repo_name="sample", output="markdown", preview=True)
    assert {c.status for c in preview(cfg)} == {NEW}


def test_no_source_files_gives_empty_preview(tmp_path):
    cfg = Config(repo_root=str(tmp_path), repo_name="x", output="markdown", preview=True)
    assert preview(cfg) == []
    assert "No documentation pages would change." in format_preview([], cfg)


def test_preview_with_dry_run_still_needs_confluence_settings(sample_repo):
    cfg = Config(repo_root=str(sample_repo), repo_name="sample", preview=True, dry_run=True)
    with pytest.raises(ConfigError, match="confluence-base-url"):
        preview(cfg)


def test_cli_preview_prints_and_writes_file_and_summary(sample_repo, tmp_path, monkeypatch, capsys):
    out, summary = tmp_path / "p.md", tmp_path / "s.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    code = cli.main(["--repo-root", str(sample_repo), "--repo-name", "sample", "--output",
                     "markdown", "--preview", "--preview-path", str(out)])
    assert code == 0
    assert "Doc-Bot preview" in capsys.readouterr().out
    assert out.read_text() == summary.read_text()
    assert "new" in out.read_text()


def test_preview_input_reads_from_environment():
    cfg = Config.from_env({"INPUT_PREVIEW": "true", "INPUT_PREVIEW_PATH": "x.md"})
    assert cfg.preview and cfg.preview_path == "x.md"


def test_state_records_file_hashes(sample_repo):
    conf = _published(sample_repo)
    state = conf.state[conf.pages[module_title("sample", "lib")].id]
    assert list(state["files"]) == ["lib/math.py"]
    json.dumps(state)


def test_markdown_preview_creates_no_folder(sample_repo):
    cfg = Config(repo_root=str(sample_repo), repo_name="sample", output="markdown", preview=True)
    preview(cfg)
    assert not (sample_repo / "docs").exists()


def test_markdown_preview_refuses_foreign_index_like_a_real_run(sample_repo):
    (sample_repo / "docs").mkdir()
    (sample_repo / "docs" / "index.md").write_text("mine\n")
    cfg = Config(repo_root=str(sample_repo), repo_name="sample", output="markdown", preview=True)
    with pytest.raises(ConfigError, match="not written by Doc-Bot"):
        preview(cfg)


def test_markdown_preview_names_files_like_a_real_run_when_titles_collide(tmp_path):
    for d in ("a-b", "a/b"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "x.py").write_text("X = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    cfg = Config(repo_root=str(tmp_path), repo_name="r", anthropic_api_key="k",
                 output="markdown", module_depth=2)
    run(cfg, writer=Writer("k", "claude-opus-5-5", "medium", client=FakeAnthropic()))
    cfg.preview = True
    changes = preview(cfg)
    assert {c.status for c in changes} == {UNCHANGED}


def test_large_module_records_no_file_list_and_preview_falls_back(tmp_path):
    for i in range(201):
        (tmp_path / "big").mkdir(exist_ok=True)
        (tmp_path / "big" / f"f{i}.py").write_text(f"X = {i}\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    conf = _published(tmp_path)
    state = conf.state[conf.pages[module_title("sample", "big")].id]
    assert state["files"] == {}
    (tmp_path / "big" / "f0.py").write_text("X = 'changed'\n")
    big = _by_module(preview(_cfg(tmp_path, preview=True), confluence=conf))["big"]
    assert big.status == UPDATE and "did not record" in big.reasons[0]


def test_returned_module_with_stale_flag_previews_as_unchanged(sample_repo):
    conf = _published(sample_repo)
    conf.state[conf.pages[module_title("sample", "lib")].id]["stale"] = True
    changes = _by_module(preview(_cfg(sample_repo, preview=True), confluence=conf))
    assert changes["lib"].status == UNCHANGED


def test_overview_hash_difference_alone_updates_overview(sample_repo):
    conf = _published(sample_repo)
    conf.state[conf.pages["sample"].id] = {}
    ov = preview(_cfg(sample_repo, preview=True), confluence=conf)[0]
    assert ov.status == UPDATE and "set of modules" in ov.reasons[0]


def test_empty_preview_path_writes_no_file(sample_repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cli.main(["--repo-root", str(sample_repo), "--repo-name", "s", "--output", "markdown",
              "--preview", "--preview-path", ""])
    assert not (tmp_path / "docbot-preview.md").exists()
