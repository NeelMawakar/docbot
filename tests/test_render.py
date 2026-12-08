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
