from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    files = {
        "README.md": "# Sample\n\nA sample project.\n",
        "src/app.py": "def main():\n    return 'hi'\n",
        "src/util/strings.py": "def shout(s):\n    return s.upper()\n",
        "lib/math.py": "def add(a, b):\n    return a + b\n",
        "package-lock.json": "{}\n",
        "node_modules/x/index.js": "module.exports = 1\n",
        "logo.png": "\x89PNG\0\0binary",
    }
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("latin-1"))
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=tmp_path, check=True)
    return tmp_path


class FakeMessages:
    def __init__(self, replies=None, stop_reason="end_turn", usage=None):
        self.usage = usage
        self.calls = []
        self.replies = list(replies or [])
        self.stop_reason = stop_reason

    def create(self, **kwargs):
        self.calls.append(kwargs)
        default = "## Purpose\nDoes things.\n\n## Gotchas\nNone noted."
        text = self.replies.pop(0) if self.replies else default
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            stop_reason=self.stop_reason,
            usage=self.usage,
        )


class FakeAnthropic:
    def __init__(self, **kw):
        self.beta = SimpleNamespace(messages=FakeMessages(**kw))


@pytest.fixture
def fake_client():
    return FakeAnthropic()


@pytest.fixture(autouse=True)
def _no_report_file(monkeypatch):
    """Keep tests from writing docbot-report.json into the working directory."""
    monkeypatch.setenv("INPUT_REPORT_PATH", "")
