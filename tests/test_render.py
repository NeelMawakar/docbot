import pytest

from docbot.render import build_page, link_modules, markdown_to_storage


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


URLS = {"lib": "https://x/lib", "src/util": "https://x/util"}


def test_link_modules_links_whole_module_names():
    out = link_modules("See `lib` and `src/util/` here.", URLS)
    assert out == "See [`lib`](https://x/lib) and [`src/util/`](https://x/util) here."


def test_link_modules_leaves_other_code_alone():
    md = "Call `lib.add()` from `other` or `libs`."
    assert link_modules(md, URLS) == md


def test_link_modules_skips_fences_and_existing_links():
    md = "```\n`lib`\n```\n[`lib`](https://y/) and [see `lib`](https://y/)\n~~~\n`lib`\n~~~"
    assert link_modules(md, URLS) == md


def test_link_modules_handles_tables_and_repeats():
    out = link_modules("| `lib` | `lib` |", URLS)
    assert out.count("[`lib`](https://x/lib)") == 2


def test_link_modules_escapes_awkward_urls():
    out = link_modules("`lib`", {"lib": "https://x/a (b)"})
    assert out == "[`lib`](https://x/a%20%28b%29)"


def test_link_modules_without_urls_changes_nothing():
    assert link_modules("`lib`", {}) == "`lib`"


def test_linked_overview_becomes_an_anchor():
    out = markdown_to_storage(link_modules("| `lib` | x |", URLS))
    assert '<a href="https://x/lib"><code>lib</code></a>' in out


def test_link_modules_does_not_nest_links_inside_link_text():
    md = "[the `lib` module](https://y/) and `lib`"
    assert link_modules(md, URLS) == "[the `lib` module](https://y/) and [`lib`](https://x/lib)"


def test_link_modules_ignores_double_backtick_spans():
    assert link_modules("``lib``", URLS) == "``lib``"


def test_link_modules_fence_closes_only_with_its_own_marker():
    md = "```\n~~~\n`lib`\n```\n`lib`"
    out = link_modules(md, URLS)
    assert out.split("\n")[2] == "`lib`" and out.endswith("[`lib`](https://x/lib)")


def test_link_modules_escapes_open_parens_too():
    assert link_modules("`lib`", {"lib": "https://x/a(b)"}) == "[`lib`](https://x/a%28b%29)"


def _well_formed(storage: str) -> None:
    from xml.dom.minidom import parseString

    parseString(f'<r xmlns:ac="urn:ac">{storage}</r>')


@pytest.mark.parametrize(
    "md",
    [
        "Returns List<String> or <T>",
        "line one<br>line two",
        "<div>raw block</div>",
        "<img src=x>",
        "<!-- a comment -->",
        "> <quoted>",
        "| a |\n|---|\n| <x> |",
        "AT&T and &bogus; and &nbsp;",
        "bad refs &#0; &#11; &#xD800; &#1114112; ok &#65; &#x41;",
        "control \x00 and \x0b chars",
        "```\ncode \x00 \x0b\n```",
    ],
)
def test_raw_html_in_prose_keeps_the_page_well_formed(md):
    _well_formed(markdown_to_storage(md))


def test_raw_html_is_shown_as_text():
    assert markdown_to_storage("a <br> b") == "<p>a &lt;br&gt; b</p>"


def test_html_only_entities_become_numeric():
    assert markdown_to_storage("a&nbsp;b &copy; &amp; &lt;") == "<p>a&#160;b &#169; &amp; &lt;</p>"


def test_unknown_entity_is_shown_literally():
    assert markdown_to_storage("&bogus;") == "<p>&amp;bogus;</p>"


def test_code_blocks_keep_entities_and_tags_untouched():
    out = markdown_to_storage("```\n<y> &nbsp; &amp;\n```\n\nand `<b>&nbsp;`")
    assert "<![CDATA[<y> &nbsp; &amp;]]>" in out
    assert "<code>&lt;b&gt;&amp;nbsp;</code>" in out
    _well_formed(out)


def test_invalid_character_references_are_shown_as_text():
    assert markdown_to_storage("&#0; &#65;") == "<p>&amp;#0; &#65;</p>"


def test_control_characters_are_dropped():
    assert markdown_to_storage("a\x00b\x0bc") == "<p>abc</p>"


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "JaVa\tScript:x", "data:text/html,x", "&#106;avascript:x"]
)
def test_unsafe_link_schemes_are_dropped(url):
    out = markdown_to_storage(f"[click]({url}) ![pic]({url})")
    assert "script:" not in out.lower() and "data:" not in out.lower()
    assert 'href="#"' in out and ">click</a>" in out
    assert 'src=""' in out


@pytest.mark.parametrize(
    "url", ["https://a.b/?x=1&y=2", "http://a.b", "mailto:a@b.c", "../docs/x.md", "#frag"]
)
def test_safe_links_are_kept(url):
    out = markdown_to_storage(f"[t]({url})")
    assert 'href="#"' not in out or url == "#frag"
    assert url.replace("&", "&amp;") in out


def test_leaked_markdown_placeholder_never_reaches_the_page():
    # Python-Markdown can leave its internal STX/ETX placeholder in image alt text.
    from xml.dom import minidom

    out = markdown_to_storage("<![CDATA[&amp;&* ](http://a?b=1&c=2)`](http://a?b=1&c=2)")
    assert "klzzwxh" not in out and "\x02" not in out and "\x03" not in out
    minidom.parseString("<r>" + out + "</r>")


def test_overlong_numeric_references_are_shown_as_text():
    # More than 4300 decimal digits used to raise ValueError and fail the whole page.
    for ref in ("&#" + "9" * 5000 + ";", "&#x" + "f" * 5000 + ";"):
        assert markdown_to_storage(f"a {ref} b") == f"<p>a &amp;{ref[1:]} b</p>"


def test_numeric_references_with_leading_zeros_still_work():
    assert markdown_to_storage("&#0000000065; &#x000041;") == "<p>&#0000000065; &#x000041;</p>"
