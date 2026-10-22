from docbot.config import Config
from docbot.confluence import Page
from docbot.pipeline import module_title, run
from docbot.writer import Writer
from tests.conftest import FakeAnthropic


class FakeConfluence:
    def __init__(self):
        self.pages: dict[str, Page] = {}
        self.parents: dict[str, str] = {}
        self.state: dict[str, dict] = {}
        self.updates: list[str] = []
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
        page = Page(page.id, page.title, page.version + 1, page.url)
        self.pages[page.title] = page
        return page

    def upsert_page(self, space_id, parent_id, title, body, message):
        if title in self.pages:
            return self.update_page(self.pages[title], body, message), False
        return self.create_page(space_id, parent_id, title, body), True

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
