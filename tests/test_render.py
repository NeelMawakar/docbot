from docbot.render import build_page, markdown_to_storage


def test_fenced_code_becomes_code_macro():
    out = markdown_to_storage("```py\nif a < b:\n    print('x')\n```\n")
    assert '<ac:structured-macro ac:name="code">' in out
    assert '<ac:parameter ac:name="language">python</ac:parameter>' in out
    assert "<![CDATA[if a < b:\n    print('x')]]>" in out


def test_unknown_language_has_no_language_param():
    out = markdown_to_storage("```weird\nhello\n```\n")
    assert "ac:name=\"language\"" not in out


def test_cdata_terminator_is_escaped():
    out = markdown_to_storage("```\nx = ']]>'\n```\n")
    assert "]]]]><![CDATA[>" in out


def test_tables_and_headings():
    out = markdown_to_storage("## Key components\n\n| A | B |\n|---|---|\n| 1 | 2 |\n")
    assert "<h2>Key components</h2>" in out
    assert "<table>" in out


def test_build_page_has_info_panel():
    out = build_page("## Purpose\nHi", "repo", "abcdef1234")
    assert out.startswith('<ac:structured-macro ac:name="info">')
    assert "commit abcdef1" in out
