"""Deterministic parsing for manually imported review drafts."""

from __future__ import annotations

from collections import Counter
import re


_SEPARATOR_RE = re.compile(r"(?m)^\s*---\s*$")
_FIELD_RE = re.compile(r"^\s*([^:：\n]+?)\s*[:：](.*)$")
_FIELD_ALIASES = {
    "标题名称": "title",
    "标题": "title",
    "title": "title",
    "帖子链接": "topic_url",
    "帖子 url": "topic_url",
    "链接": "topic_url",
    "url": "topic_url",
    "topic_url": "topic_url",
    "正文": "content",
    "内容": "content",
    "回复草稿": "content",
    "content": "content",
}
_TOPIC_URL_RE = re.compile(
    r"^https://talk\.nervos\.org/t/(?:[^/?#]+/)?(\d+)/?(?:[?#].*)?$",
    re.IGNORECASE,
)
_BARE_TOPIC_RE = re.compile(r"^(?:/t/)?(\d+)/?$")


def _empty_row() -> dict:
    return {
        "title": "",
        "topic_url": "",
        "content": "",
        "selected": False,
        "error": "",
    }


def _trim_boundary_blank_lines(lines: list[str]) -> list[str]:
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _normalize_topic(value: str) -> tuple[str, str]:
    value = value.strip()
    if not value:
        return "", "缺少帖子链接"
    if value.lower().startswith("http://"):
        return value, "帖子链接必须使用 HTTPS"
    match = _TOPIC_URL_RE.fullmatch(value)
    if match:
        return f"https://talk.nervos.org/t/{match.group(1)}", ""
    if value.lower().startswith("https://"):
        host = re.match(r"^https://([^/]+)", value)
        if host and host.group(1).lower() != "talk.nervos.org":
            return value, "帖子链接必须属于 Nervos Talk"
        return value, "帖子链接缺少有效 Topic ID"
    match = _BARE_TOPIC_RE.fullmatch(value)
    if match:
        return f"https://talk.nervos.org/t/{match.group(1)}", ""
    slug_match = re.fullmatch(r"/t/[^/?#]+/(\d+)/?", value)
    if slug_match:
        return f"https://talk.nervos.org/t/{slug_match.group(1)}", ""
    return value, "帖子链接缺少有效 Topic ID"


def _parse_block(block: str) -> dict:
    row = _empty_row()
    errors: list[str] = []
    seen: set[str] = set()
    content_lines: list[str] | None = None
    raw_topic = ""

    for line in block.split("\n"):
        if content_lines is not None:
            content_lines.append(line)
            continue
        match = _FIELD_RE.match(line)
        if not match:
            continue
        raw_name, value = match.groups()
        normalized_name = re.sub(r"\s+", " ", raw_name.strip().lower())
        field = _FIELD_ALIASES.get(normalized_name)
        if field is None:
            errors.append(f"正文前存在未知字段：{raw_name.strip()}")
            continue
        if field in seen:
            errors.append(f"字段重复：{raw_name.strip()}")
            continue
        seen.add(field)
        if field == "content":
            content_lines = [value[1:] if value.startswith(" ") else value]
        elif field == "title":
            row["title"] = value.strip()
        else:
            raw_topic = value.strip()
            row["topic_url"] = raw_topic

    normalized_topic, topic_error = _normalize_topic(raw_topic)
    row["topic_url"] = normalized_topic
    if topic_error:
        errors.append(topic_error)

    if content_lines is None:
        errors.append("缺少正文")
    else:
        row["content"] = "\n".join(_trim_boundary_blank_lines(content_lines))
        if not row["content"].strip():
            errors.append("正文不能为空")

    row["error"] = "；".join(dict.fromkeys(errors))
    row["selected"] = not row["error"]
    return row


def _parse_markdown_blocks(text: str) -> list[dict]:
    """Read TXT/Markdown replies headed by ``### 1. Project``."""
    blocks: list[tuple[str, list[str]]] = []
    title = ""
    content_lines: list[str] | None = None
    for line in text.split("\n"):
        heading = re.match(r"^\s*(#{2,3})\s+(.+?)\s*$", line)
        if heading:
            if content_lines is not None:
                blocks.append((title, content_lines))
            content_lines = None
            if heading.group(1) == "###":
                title = re.sub(
                    r"^\d+\s*[.、:：\-]\s*", "", heading.group(2)).strip()
                content_lines = []
            continue
        if content_lines is not None:
            content_lines.append(line)
    if content_lines is not None:
        blocks.append((title, content_lines))
    return [
        _parse_block(f"标题：{title}\n正文：\n" + "\n".join(lines))
        for title, lines in blocks
    ]


def _project_key(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.casefold(), flags=re.UNICODE)


def _apply_resolution_links(rows: list[dict], resolutions: list[dict]) -> None:
    links: dict[str, list[str]] = {}
    for resolution in resolutions:
        key = _project_key(str(resolution.get("project") or ""))
        topic_url, error = _normalize_topic(
            str(resolution.get("main_post_url") or ""))
        if key and topic_url and not error:
            links.setdefault(key, []).append(topic_url)
    for row in rows:
        if not row["topic_url"]:
            candidates = list(dict.fromkeys(links.get(_project_key(row["title"]), [])))
            if len(candidates) == 1:
                row["topic_url"] = candidates[0]
                row["error"] = "；".join(
                    error for error in row["error"].split("；")
                    if error and error != "缺少帖子链接"
                )
            elif len(candidates) > 1:
                row["error"] = "；".join(filter(None, [
                    row["error"], "同一项目关联了多个主帖，请手动修正链接"]))
        row["selected"] = not row["error"]


def parse_review_drafts(text: str, resolutions: list[dict] | None = None) -> list[dict]:
    """Parse independent draft blocks without network or storage side effects."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    has_field_content = False
    for line in normalized.split("\n"):
        match = _FIELD_RE.match(line)
        if match:
            name = re.sub(r"\s+", " ", match.group(1).strip().lower())
            if _FIELD_ALIASES.get(name) == "content":
                has_field_content = True
                break
    rows = [] if has_field_content else _parse_markdown_blocks(normalized)
    if has_field_content or not rows:
        rows = [
            _parse_block(block)
            for block in _SEPARATOR_RE.split(normalized)
            if block.strip()
        ]
    _apply_resolution_links(rows, resolutions or [])
    topic_counts = Counter(
        row["topic_url"]
        for row in rows
        if _TOPIC_URL_RE.fullmatch(row["topic_url"])
    )
    for row in rows:
        if topic_counts[row["topic_url"]] > 1:
            duplicate_error = "同一批次存在重复 Topic"
            row["error"] = "；".join(filter(None, [row["error"], duplicate_error]))
            row["selected"] = False
    return rows
