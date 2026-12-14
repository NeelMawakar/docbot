"""Convert Claude's Markdown into Confluence storage format (XHTML)."""

from __future__ import annotations

import html
import re

import markdown
from markdown.treeprocessors import Treeprocessor

# Languages the Confluence code macro highlights; anything else renders as plain text.
_CODE_LANGS = {
    "bash", "c", "cpp", "csharp", "css", "diff", "go", "groovy", "html", "java",
    "javascript", "json", "kotlin", "php", "powershell", "python", "ruby", "rust",
    "scala", "sql", "swift", "typescript", "xml", "yaml",
}
_LANG_ALIASES = {
    "sh": "bash", "shell": "bash", "zsh": "bash", "js": "javascript", "ts": "typescript",
    "tsx": "typescript", "jsx": "javascript", "py": "python", "yml": "yaml", "rb": "ruby",
    "cs": "csharp", "c++": "cpp", "kt": "kotlin", "ps1": "powershell", "toml": "text",
}

_CODE_BLOCK = re.compile(
    r'<pre><code(?: class="language-(?P<lang>[^"]+)")?>(?P<body>.*?)</code></pre>', re.DOTALL
)


def _code_macro(match: re.Match) -> str:
    lang = (match.group("lang") or "").lower()
    lang = _LANG_ALIASES.get(lang, lang)
    code = html.unescape(match.group("body")).replace("]]>", "]]]]><![CDATA[>")
    lang_param = (
        f'<ac:parameter ac:name="language">{lang}</ac:parameter>' if lang in _CODE_LANGS else ""
    )
    return (
        '<ac:structured-macro ac:name="code">'
        f"{lang_param}"
        f"<ac:plain-text-body><![CDATA[{code.rstrip()}]]></ac:plain-text-body>"
        "</ac:structured-macro>"
    )


_XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}
_ENTITY = re.compile(r"&(#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);")
# Characters XML 1.0 forbids, including raw control characters and surrogates.
_ILLEGAL_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _legal_xml_char(code: int) -> bool:
    return code in (9, 10, 13) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or (
        0x10000 <= code <= 0x10FFFF
    )


def _numeric_entity(m: re.Match) -> str:
    """Rewrite an HTML-only entity such as &nbsp; as a number; XML only knows five names."""
    name = m.group(1)
    if name.startswith("#"):
        digits = name[2:] if name[1] in "xX" else name[1:]
        # int() refuses more than 4300 decimal digits, and no legal code point needs more
        # than a few, so an overlong reference is shown as text instead of failing the page.
        if len(digits.lstrip("0")) > 8:
            return "&amp;" + m.group(0)[1:]
        code = int(digits, 16) if name[1] in "xX" else int(digits)
        return m.group(0) if _legal_xml_char(code) else "&amp;" + m.group(0)[1:]
    if name in _XML_ENTITIES:
        return m.group(0)
    char = html.unescape(m.group(0))
    if char == m.group(0):
        return "&amp;" + m.group(0)[1:]  # not a real entity: show it as text
    return "".join(f"&#{ord(c)};" for c in char)


_SAFE_SCHEME = re.compile(r"^(https?|mailto):", re.I)
_ANY_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.I)


def _is_safe_url(url: str) -> bool:
    """Relative links, anchors and http, https or mailto links; never javascript: or data:."""
    cleaned = re.sub(r"[\x00-\x20]", "", html.unescape(url))
    return bool(_SAFE_SCHEME.match(cleaned)) or not _ANY_SCHEME.match(cleaned)


class _SafeLinks(Treeprocessor):
    """Drop the URL of a link or image whose scheme could run code, keeping its text."""

    def run(self, root):
        for el in root.iter():
            attr = {"a": "href", "img": "src"}.get(el.tag)
            if attr and not _is_safe_url(el.get(attr, "")):
                el.set(attr, "#" if attr == "href" else "")
        return None


def _new_markdown() -> markdown.Markdown:
    """A converter that treats raw HTML as text, so `List<String>` or `<br>` cannot break the page.

    Confluence rejects a page whose storage format is not well-formed XML. Claude's prose
    sometimes contains angle brackets outside code spans; escaping them keeps the page valid.
    """
    md = markdown.Markdown(
        extensions=["fenced_code", "tables", "sane_lists"], output_format="xhtml"
    )
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    md.treeprocessors.register(_SafeLinks(md), "safe_links", 5)
    return md


# Python-Markdown stashes some text (such as an entity inside image alt text) behind a
# placeholder wrapped in STX and ETX control characters. It sometimes fails to put the text back,
# and the leftover is an illegal XML character that makes Confluence reject the whole page.
_LEAKED_PLACEHOLDER = re.compile("\x02klzzwxh:\\d+\x03")


def markdown_to_storage(md: str) -> str:
    body = _new_markdown().convert(_ILLEGAL_XML.sub("", md))
    body = _ILLEGAL_XML.sub("", _LEAKED_PLACEHOLDER.sub("", body))
    out, last = [], 0
    for m in _CODE_BLOCK.finditer(body):  # code is converted as is; only prose is repaired
        out.append(_ENTITY.sub(_numeric_entity, body[last : m.start()]))
        out.append(_code_macro(m))
        last = m.end()
    out.append(_ENTITY.sub(_numeric_entity, body[last:]))
    return "".join(out)


def info_panel(text: str) -> str:
    return (
        '<ac:structured-macro ac:name="info">'
        f"<ac:rich-text-body><p>{html.escape(text)}</p></ac:rich-text-body>"
        "</ac:structured-macro>"
    )


def build_page(md: str, repo: str, commit_sha: str) -> str:
    sha = commit_sha[:7] if commit_sha else "working tree"
    note = (
        f"Generated by Doc-Bot from {repo} at commit {sha}. "
        "Edits made here are overwritten on the next run."
    )
    return info_panel(note) + markdown_to_storage(md)


_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
# A code span written with single backticks that is not already the text of a Markdown link.
_CODE_SPAN = re.compile(r"(?<![`\[])`([^`\n]+)`(?![`\]\(])")


def link_modules(md: str, urls: dict[str, str]) -> str:
    """Turn code spans that name a module into links to that module's page.

    Only a span whose whole text is a module name is linked (a trailing `/` is allowed), so
    `lib` becomes a link but `lib.add()` does not. Fenced code blocks, spans inside link
    text, and spans with more than one backtick are left alone. Modules without a URL are
    left as plain code.
    """
    if not urls:
        return md
    fence = ""  # the marker that opened the current code block, if any
    out = []

    def link_line(line: str) -> str:
        def replace(m: re.Match) -> str:
            url = urls.get(m.group(1).strip().rstrip("/"))
            before = line[: m.start()]
            if not url or before.count("[") > before.count("]"):
                return m.group(0)
            safe = url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")
            return f"[`{m.group(1)}`]({safe})"

        return _CODE_SPAN.sub(replace, line)

    for line in md.split("\n"):
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = ""
            out.append(line)
        elif m:
            fence = m.group(1)
            out.append(line)
        else:
            out.append(link_line(line))
    return "\n".join(out)
