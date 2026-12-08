import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from docbot import __main__ as cli
from docbot.config import Config
from docbot.pipeline import Result, run
from docbot.report import PageRecord, build_report
from docbot.writer import Writer, WriterError
from tests.conftest import FakeAnthropic
from tests.test_pipeline import FakeConfluence, _cfg

T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _writer():
    return Writer("k", "m", "low", client=FakeAnthropic())


def test_report_has_counts_pages_and_no_secrets():
    cfg = Config(repo_name="r", commit_sha="abcdef1234", anthropic_api_key="sk-secret",
                 confluence_api_token="tok-secret", confluence_space_key="ENG")
    result = Result(written=["a"], skipped=["b"], failed={"c": "declined"})
    result.pages = [PageRecord("a", "r / a", "written", 2, "https://x/a", "sum")]
    report = build_report(cfg, result, T0, T0 + timedelta(seconds=7.4))
    assert report["status"] == "failed"  # one module failed
    assert (report["written"], report["skipped"], report["duration_sec"]) == (1, 1, 7)
    assert report["started"] == "2026-01-02T03:04:05Z"
    assert report["commit"] == "abcdef1"
    assert report["pages"][0]["title"] == "r / a"
    text = json.dumps(report)
    assert "secret" not in text


def test_report_error_marks_failed():
    report = build_report(Config(repo_name="r"), Result(), T0, T0, error="bad key")
    assert report["status"] == "failed" and report["error"] == "bad key"
    assert build_report(Config(repo_name="r"), Result(), T0, T0)["status"] == "success"


def test_negative_duration_is_clamped():
    assert build_report(Config(), Result(), T0, T0 - timedelta(seconds=5))["duration_sec"] == 0


def test_pipeline_records_every_module_and_the_overview_first(sample_repo):
    conf = FakeConfluence()
    first = run(_cfg(sample_repo), writer=_writer(), confluence=conf)
    assert first.pages[0].module == "(overview)" and first.pages[0].status == "written"
    assert {p.module: p.status for p in first.pages[1:]} == {
        "(root)": "written", "lib": "written", "src": "written"}
    assert next(p for p in first.pages if p.module == "lib").files == 1
    again = run(_cfg(sample_repo), writer=_writer(), confluence=conf)
    assert {p.status for p in again.pages} == {"unchanged"}
    assert next(p for p in again.pages if p.module == "lib").summary == "Does things."


def test_dry_run_records_pages(sample_repo, tmp_path):
    result = run(_cfg(sample_repo, dry_run=True, out_dir=str(tmp_path / "o")), writer=_writer())
    assert result.pages[0].module == "(overview)"
    assert len(result.pages) == 4


def test_cli_writes_report_to_the_configured_path(sample_repo, monkeypatch, tmp_path):
    monkeypatch.setenv("INPUT_ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(cli, "Writer", None, raising=False)
    monkeypatch.setattr("docbot.pipeline.Writer", lambda *a, **k: _writer())
    out = tmp_path / "nested" / "r.json"
    code = cli.main(["--repo-root", str(sample_repo), "--dry-run", "--out-dir",
                     str(tmp_path / "o"), "--report", str(out)])
    assert code == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["version"] == 1 and data["dry_run"] is True and data["status"] == "success"
    assert data["usage"]["requests"] == 4


def test_empty_report_path_writes_nothing(sample_repo, monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("INPUT_ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr("docbot.pipeline.Writer", lambda *a, **k: _writer())
    cli.main(["--repo-root", str(sample_repo), "--dry-run", "--out-dir", "o", "--report", ""])
    assert not list(work.glob("*.json"))


def test_report_path_comes_from_the_action_input():
    assert Config.from_env({"INPUT_REPORT_PATH": " x/y.json "}).report_path == "x/y.json"
    assert Config.from_env({}).report_path == "docbot-report.json"


def test_run_stopped_by_an_account_error_still_leaves_a_failed_report(
    sample_repo, monkeypatch, tmp_path
):
    def boom(cfg):
        raise WriterError("bad key")

    monkeypatch.setattr(cli, "run", boom)
    out = tmp_path / "r.json"
    assert cli.main(["--repo-root", str(sample_repo), "--report", str(out)]) == 1
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["status"] == "failed" and data["error"] == "bad key"


def test_unwritable_report_does_not_fail_the_run(monkeypatch, tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(cli, "run", lambda cfg: Result())
    assert cli.main(["--report", str(blocker / "r.json")]) == 0
    assert "Could not write the report" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_dashboard_converter(tmp_path):
    script = Path(__file__).parent / "dashboard_check.js"
    report = {
        "version": 1, "repo": "r", "commit": "abc1234", "started": "2026-01-02T00:00:00Z",
        "duration_sec": 5, "status": "failed", "dry_run": False, "model": "m", "effort": "low",
        "module_depth": 1, "include": [], "exclude": ["x/"], "space": "ENG", "written": 1,
        "skipped": 0, "failed": {"lib": "declined"}, "stale": [],
        "usage": {"input_tokens": 10, "output_tokens": 5},
        "pages": [
            {"module": "(overview)", "title": "r", "status": "unchanged", "files": 0,
             "url": "https://x/o", "summary": ""},
            {"module": "lib", "title": "r / lib", "status": "failed", "files": 1,
             "url": "javascript:alert(1)", "summary": "<b>x</b>"},
        ],
    }
    old = dict(report, started="2025-12-31T00:00:00Z", status="success", failed={}, pages=[])
    f = tmp_path / "in.json"
    f.write_text(json.dumps([old, report, {"junk": True}]))
    out = subprocess.run(["node", str(script), str(f)], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "ok"


def test_long_errors_are_truncated():
    report = build_report(Config(repo_name="r"), Result(), T0, T0, error="x" * 5000)
    assert len(report["error"]) == 500
