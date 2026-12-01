"""Extracting the text a reader sees from a fetched page (ADR 6).

- HTML: the visible text, without scripts, styles or the document head. Each
  block element starts a new line, so a table label and its value, or a heading
  and the paragraph after it, end up next to each other as a reader sees them.
- PDF: the text layer, through pypdf.
- Plain text and JSON: as served.
- Markdown, recognised by a ``.md`` path when served as plain text: rendered
  with a CommonMark parser (tables included) and read as HTML, so a quote
  copied from the rendered page matches (ADR 11).
- reStructuredText, recognised by a ``.rst`` path: with its markup stripped.
  The stripping is deliberately simple: it covers the markup that commonly
  sits inside a sentence (links, literals, roles), and the loose match in
  watchbook.evidence.match absorbs whatever punctuation is left over.
"""

import io
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit


class Unreadable(Exception):
    """The body can't be turned into text: an unsupported type, or a damaged file."""


HTML_TYPES = {"text/html", "application/xhtml+xml"}
PDF_TYPES = {"application/pdf"}
TEXT_TYPES = {"application/json", "application/xml", "application/ld+json"}

MARKDOWN_SUFFIXES = (".md", ".markdown")
RST_SUFFIXES = (".rst",)


def kind_of(content_type: str, url: str) -> str:
    """``html``, ``pdf``, ``markdown``, ``rst`` or ``text`` for a body, else raise Unreadable."""
    media = content_type.split(";")[0].strip().lower()
    path = urlsplit(url).path.lower()
    if media in HTML_TYPES:
        return "html"
    if media in PDF_TYPES:
        return "pdf"
    if media == "text/markdown" or (media == "text/plain" and path.endswith(MARKDOWN_SUFFIXES)):
        return "markdown"
    if media in ("text/x-rst", "text/prs.fallenstein.rst") or (
        media == "text/plain" and path.endswith(RST_SUFFIXES)
    ):
        return "rst"
    if media.startswith("text/") or media in TEXT_TYPES or media.endswith("+json"):
        return "text"
    shown = media or "no content type"
    raise Unreadable(f"the page is {shown}, which has no text Watchbook can check")


def extract(body: bytes, content_type: str, url: str, encoding: str | None = None) -> str:
    """The text a reader sees in ``body``. Raises Unreadable.

    ``encoding`` is the server's charset. If it gives none, or one Python
    doesn't know, an HTML page's own ``<meta>`` charset is used, then UTF-8.
    """
    kind = kind_of(content_type, url)
    if kind == "pdf":
        return pdf_text(body)
    if encoding is not None and not _known(encoding):
        encoding = None
    if encoding is None and kind == "html":
        encoding = declared_charset(body)
    text = body.decode(encoding or "utf-8", errors="replace")
    match kind:
        case "html":
            return html_text(text)
        case "markdown":
            return markdown_text(text)
        case "rst":
            return rst_text(text)
        case _:
            return text


# HTML

_META_CHARSET = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""", re.IGNORECASE
)


def declared_charset(body: bytes) -> str | None:
    """The charset an HTML page declares in a ``<meta>`` tag near its start, if Python knows it.

    Used only when the server's Content-Type gave none, as browsers do.
    """
    found = _META_CHARSET.search(body[:4096])
    if found is None:
        return None
    name = found.group(1).decode("ascii")
    return name if _known(name) else None


def _known(encoding: str) -> bool:
    """Whether ``encoding`` names a text encoding Python has (``base64`` and the like aren't)."""
    try:
        b"x".decode(encoding, errors="replace")  # empty bytes would skip the lookup
    except LookupError:
        return False
    return True


_SKIP = {
    "script",
    "style",
    "noscript",
    "template",
    "head",
    "title",
    "svg",
    "math",
    "iframe",
    "object",
}
# The elements a document head may hold. Any other start tag, or <body>, ends a
# head whose </head> was left out, as HTML allows.
_HEAD_CONTENT = {"title", "meta", "link", "style", "script", "base", "noscript", "template"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source"}
_BLOCK = {
    "address",
    "article",
    "aside",
    "blockquote",
    "body",
    "br",
    "caption",
    "dd",
    "details",
    "dialog",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "html",
    "legend",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "summary",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "ul",
}


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skipping == ["head"] and tag not in _HEAD_CONTENT:
            self.skipping.clear()  # the head ended without </head>
        if self.skipping:
            # Track a title, style or script inside the head, so its text isn't
            # taken for body text that ends an unclosed head.
            nested = tag == self.skipping[-1] or (self.skipping == ["head"] and tag in _SKIP)
            if nested and tag not in _VOID:
                self.skipping.append(tag)
            return
        if tag in _SKIP:
            self.skipping.append(tag)
        elif tag in _BLOCK:
            self.parts.append("\n\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.skipping and tag in _BLOCK:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if self.skipping:
            if tag == self.skipping[-1]:
                self.skipping.pop()
            return
        if tag in _BLOCK:
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self.skipping == ["head"] and data.strip():
            self.skipping.clear()  # text ends a head left without </head>, as in a browser
        if not self.skipping:
            self.parts.append(data)


def html_text(html: str) -> str:
    parser = _VisibleText()
    parser.feed(html)
    parser.close()
    # Whitespace inside a block is a space to a reader, newlines included.
    return "\n\n".join(re.sub(r"\s+", " ", block) for block in "".join(parser.parts).split("\n\n"))


# PDF


def pdf_text(body: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(body))
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError, OSError) as error:
        raise Unreadable(f"the PDF can't be read ({error})") from None


# Markdown


def markdown_text(text: str) -> str:
    """The text of Markdown as GitHub and most sites render it: CommonMark, with tables."""
    from markdown_it import MarkdownIt

    return html_text(MarkdownIt("commonmark").enable("table").render(text))


# reStructuredText

_DIRECTIVE = re.compile(r"^(\s*)\.\.\s.*(?:\n(?:\1\s+.*|\s*))*", re.MULTILINE)
_UNDERLINE = re.compile(r"^\s*([=\-~^\"'`#*+<>:._])\1{2,}\s*$", re.MULTILINE)
_NAMED_LINK = re.compile(r"`([^`<]+?)\s*<[^>]*>`__?")
_ROLE = re.compile(r":[\w.+-]+:`([^`]+?)`")
_LITERAL = re.compile(r"``(.+?)``")
_REFERENCE = re.compile(r"`([^`]+?)`__?")
_INTERPRETED = re.compile(r"`([^`]+?)`")
_WORD_REFERENCE = re.compile(r"(?<=\w)__?(?=[\s.,;:!?)\]'\"]|$)", re.MULTILINE)
_SUBSTITUTION = re.compile(r"\|([^|\s][^|]*?)\|")
_DOUBLE_COLON = re.compile(r"\s*::\s*$", re.MULTILINE)
_RST_BULLET = re.compile(r"^\s*(?:[*+\-•]|\d+\.|#\.)\s+", re.MULTILINE)
_STRONG = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_EMPHASIS = re.compile(r"(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\1(?![\w*])")


def rst_text(text: str) -> str:
    text = _DIRECTIVE.sub("", text)
    text = _UNDERLINE.sub("", text)
    text = _NAMED_LINK.sub(r"\1", text)
    text = _ROLE.sub(r"\1", text)
    text = _LITERAL.sub(r"\1", text)
    text = _REFERENCE.sub(r"\1", text)
    text = _INTERPRETED.sub(r"\1", text)
    text = _WORD_REFERENCE.sub("", text)
    text = _SUBSTITUTION.sub(r"\1", text)
    text = _DOUBLE_COLON.sub(":", text)
    text = _RST_BULLET.sub("", text)
    text = _STRONG.sub(r"\2", text)
    return _EMPHASIS.sub(r"\2", text)
