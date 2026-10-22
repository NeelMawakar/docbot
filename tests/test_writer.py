import pytest

from docbot import writer as writer_mod
from docbot.scanner import Module, SourceFile
from docbot.writer import Writer, WriterError, extract_summary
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


def test_refusal_raises():
    client = FakeAnthropic(stop_reason="refusal")
    with pytest.raises(WriterError):
        Writer("key", "claude-opus-5-5", "medium", client=client).document_overview("r", {}, [])


def test_extract_summary():
    md = "## Purpose\nFirst line.\nSecond.\n\n## Key components\nTable"
    assert extract_summary(md) == "First line.\nSecond."
    assert extract_summary("no headings here") == "no headings here"
