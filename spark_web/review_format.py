"""Bounded display copy of a Talk post. Never a source for quotations or votes.

Block ranges address Unicode code points in this copy's text only. Consumers
render text nodes and the listed kinds, never HTML or remote media.
"""
from html.parser import HTMLParser
import json
import re
from urllib.parse import unquote, urlsplit

from .forum import TALK_ORIGIN
from .mcp_tools import PRIVATE


SCHEMA = "spark.review.format.v1"
MAX_BYTES = 64 * 1024
_VOID = set("area base br col embed hr img input link meta param source track wbr".split())
_DROP = set("script style iframe object form svg math noscript template canvas textarea".split())
_BREAK = set("p pre div li br hr h1 h2 h3 h4 h5 h6 blockquote table tr".split())
_KIND = {"a": "link", "table": "table", "tr": "row", "th": "cell", "td": "cell", "q": "quote",
         "blockquote": "quote", "del": "strike", "s": "strike", "strike": "strike"}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
_LIMITED_QUERY = re.compile(r"(?:v=[\w-]{11}|mode=wallet|(?:page|t)=[0-9]{1,7})", re.ASCII)
_CREDENTIAL = re.compile(
    r"(?i)(?:token|secret|password|credential|authorization|signature|api[_-]?key|session|sig)\s*[:=]\s*[^\s,;]+"
    r"|(?:javascript|data|vbscript)\s*:\S+")
_URL = re.compile(r"(?i)https?://[^\s<>]+")


def _href(value):
    if not isinstance(value, str) or not value or len(value) > 1536 or value.startswith("//"):
        return None
    if value.startswith("/"):
        value = TALK_ORIGIN + value
    try:
        decoded = unquote(value, errors="strict")
        if (_CONTROL.search(decoded) or re.search(r"""[\s\\<>"'@%]""", decoded)
                or PRIVATE.search(decoded) or _CREDENTIAL.search(decoded)):
            return None
        url = urlsplit(value)
        host = url.hostname or ""
        if (url.scheme not in ("https", "http") or not _HOST.fullmatch(host)
                or host.endswith((".local", ".internal", ".localhost", ".notion.so", ".notion.com"))
                or host in ("notion.so", "notion.com") or url.port not in (None, 80, 443)
                or url.query and not _LIMITED_QUERY.fullmatch(url.query)
                or url.fragment and not re.fullmatch(r"[\w.-]{1,80}", url.fragment)):
            return None
        return value
    except ValueError:
        return None


def _mask(match):
    # Preserve offsets without re-locating duplicate substrings after redaction.
    return "*" * len(match[0])


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.blocks, self.parts = [], [], []
        self.size = self.nodes = 0

    def _add(self, value):
        text = _CONTROL.sub("", value).replace("<", "＜").replace(">", "＞")
        self.size += len(text)
        if self.size > 32768:
            raise ValueError
        self.parts.append(text)

    def _block(self, kind, start, href=None):
        if not kind or self.size == start or kind == "link" and not href:
            return
        if len(self.blocks) >= 512:
            raise ValueError
        item = dict(kind=kind, start=start, end=self.size)
        if kind == "link":
            item["href"] = href
        self.blocks.append(item)

    def _break(self):
        if self.parts and not self.parts[-1].endswith("\n"):
            self._add("\n")

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 2000 or len(self.stack) >= 32 or len(attrs) > 64:
            raise ValueError
        attrs = dict(attrs)
        hidden = (tag in _DROP or "hidden" in attrs or attrs.get("aria-hidden") == "true"
                  or bool(self.stack and self.stack[-1][1]))
        if not hidden:
            if tag in _BREAK:
                self._break()
            elif tag == "img":
                self._add(" ")
                start = self.size
                self._add(attrs.get("alt") or attrs.get("title") or "图片")
                self._block("image", start)
                self._add(" ")
        if tag not in _VOID:
            href = _href(attrs.get("href")) if tag == "a" and not hidden else None
            self.stack.append((tag, hidden, self.size, href))

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if not self.stack or self.stack[-1][0] != tag:
            raise ValueError
        _, hidden, start, href = self.stack.pop()
        if not hidden:
            self._block(_KIND.get(tag), start, href)
            if tag in _BREAK:
                self._break()
            elif tag in ("td", "th"):
                self._add("\t")

    def handle_data(self, data):
        if not self.stack or not self.stack[-1][1]:
            self._add(data)


def render(cooked):
    """Return a safe, optional reading layer. Malformed or large posts fall back to plain text."""
    if not isinstance(cooked, str) or not cooked or len(cooked) > 98304:
        return None
    try:
        if len(cooked.encode()) > 98304:
            return None
        parser = _Reader()
        parser.feed(cooked)
        parser.close()
        if parser.stack or not parser.blocks:
            return None
        # Scrub the assembled text, including credentials split by inline markup.
        text = "".join(parser.parts)
        text = _URL.sub(lambda m: m[0] if _href(m[0]) else _mask(m), text)
        text = PRIVATE.sub(_mask, _CREDENTIAL.sub(_mask, text))
        blocks = sorted(parser.blocks, key=lambda b: (b["start"], -b["end"]))
        view = dict(schema=SCHEMA, text=text, blocks=blocks)
        if text.strip() and len(json.dumps(view, ensure_ascii=False).encode()) <= MAX_BYTES:
            return view
    except (AssertionError, ValueError, OverflowError):
        return None
    return None
