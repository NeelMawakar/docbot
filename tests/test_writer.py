import pytest

from docbot import writer as writer_mod
from docbot.scanner import Module, SourceFile
from docbot.writer import Writer, WriterError, _chunks, estimate_requests, extract_summary
from tests.conftest import FakeAnthropic


def test_module_request_shape(fake_client):
    w = Writer("key", "claude-opus-5-5", "medium", client=fake_client)
    doc = w.document_module(Module("src", [SourceFile("src/a.py", "x = 1")]), "repo")
    call = fake_client.beta.messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"] == {"effort": "medium"}
    assert call["fallbacks"] == "default"
    assert "thinking" not in call and "temperature" not in call
    assert '<file path="src/a.py">' in call["messages"][0]["content"]
    assert doc.summary == "Does things."


def test_no_fallbacks_for_other_models(fake_client):
    Writer("key", "claude-haiku-5-5", "low", client=fake_client).document_overview("r", {}, [])
    assert "fallbacks" not in fake_client.beta.messages.calls[0]


def test_large_module_is_chunked(monkeypatch, fake_client):
    monkeypatch.setattr(writer_mod, "MODULE_CHAR_BUDGET", 10)
    files = [SourceFile(f"m/{i}.py", "x" * 8) for i in range(3)]
    Writer("key", "claude-opus-5-5", "medium", client=fake_client).document_module(
        Module("m", files), "repo"
    )
    # Three chunk notes, then one final page.
    assert len(fake_client.beta.messages.calls) == 4


def test_oversized_file_is_split_at_line_ends():
    text = "".join(f"line {i:02d}\n" for i in range(10))  # 8 chars per line
    chunks = _chunks([SourceFile("big.py", text)], 30)
    parts = [f for c in chunks for f in c]
    assert [f.path for f in parts] == [f"big.py (part {i} of 4)" for i in (1, 2, 3, 4)]
    assert all(len(f.text) <= 30 for f in parts)
    assert all(f.text.endswith("\n") for f in parts)
    assert "".join(f.text for f in parts) == text


def test_single_long_line_is_cut_to_budget():
    chunks = _chunks([SourceFile("min.js", "x" * 25)], 10)
    parts = [f for c in chunks for f in c]
    assert [len(f.text) for f in parts] == [10, 10, 5]


def test_file_within_budget_keeps_its_path():
    chunks = _chunks([SourceFile("a.py", "x" * 10)], 10)
    assert [f.path for c in chunks for f in c] == ["a.py"]


def test_oversized_file_is_documented_in_parts(monkeypatch, fake_client):
    monkeypatch.setattr(writer_mod, "MODULE_CHAR_BUDGET", 20)
    module = Module("m", [SourceFile("m/big.py", "abcdefghi\n" * 6)])
    assert estimate_requests(module) == 4
    Writer("key", "claude-opus-5-5", "medium", client=fake_client).document_module(module, "repo")
    calls = fake_client.beta.messages.calls
    assert len(calls) == 4
    assert 'm/big.py (part 1 of 3)' in calls[0]["messages"][0]["content"]


def test_refusal_raises():
    client = FakeAnthropic(stop_reason="refusal")
    with pytest.raises(WriterError):
        Writer("key", "claude-opus-5-5", "medium", client=client).document_overview("r", {}, [])


def test_extract_summary():
    md = "## Purpose\nFirst line.\nSecond.\n\n## Key components\nTable"
    assert extract_summary(md) == "First line.\nSecond."
    assert extract_summary("no headings here") == "no headings here"


def _usage(**kw):
    from types import SimpleNamespace

    return SimpleNamespace(**kw)


def test_usage_adds_up_every_request(monkeypatch):
    from docbot.writer import Usage

    client = FakeAnthropic(
        usage=_usage(
            input_tokens=100,
            output_tokens=20,
            cache_read_input_tokens=5,
            cache_creation_input_tokens=7,
        )
    )
    w = Writer("key", "claude-opus-5-5", "medium", client=client)
    w.document_overview("r", {}, [])
    w.document_overview("r", {}, [])
    assert w.usage == Usage(2, 200, 40, 10, 14)
    assert w.usage.total == 264


def test_usage_tolerates_missing_and_null_figures():
    # No usage object, None fields (cache fields can be null) and odd types all count as zero.
    odd = _usage(input_tokens=3, output_tokens=None, cache_read_input_tokens="x")
    client = FakeAnthropic(usage=odd)
    w = Writer("key", "claude-opus-5-5", "medium", client=client)
    w.document_overview("r", {}, [])
    assert (w.usage.requests, w.usage.input_tokens, w.usage.total) == (1, 3, 3)
    w2 = Writer("key", "claude-opus-5-5", "medium", client=FakeAnthropic())
    w2.document_overview("r", {}, [])
    assert (w2.usage.requests, w2.usage.total) == (1, 0)


def test_refused_request_still_counts_its_tokens():
    client = FakeAnthropic(stop_reason="refusal", usage=_usage(input_tokens=50, output_tokens=1))
    w = Writer("key", "claude-opus-5-5", "medium", client=client)
    with pytest.raises(WriterError):
        w.document_overview("r", {}, [])
    assert w.usage.total == 51


def test_usage_is_exact_when_requests_finish_on_many_threads():
    from concurrent.futures import ThreadPoolExecutor

    from docbot.writer import Usage

    usage, one = Usage(), _usage(input_tokens=1, output_tokens=2)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: usage.add(one), range(4000)))
    assert (usage.requests, usage.input_tokens, usage.output_tokens) == (4000, 4000, 8000)
