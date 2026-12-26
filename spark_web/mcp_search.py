"""Rank public candidates only. These matches are never used to assign a Talk topic."""
import re
import unicodedata

from . import draft_templates, legacy
from .forum import TALK_ORIGIN, _simplify_project_name

CATALOG = "ckb/existing-projects.md"
ALIAS = re.compile(r"[（(]([^()（）]{1,96})[)）]")


def _plain(value):
    from .mcp_tools import clean
    return clean(value).strip() if isinstance(value, str) else ""


def _words(text):
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("rgb++", "rgbpp")
    return legacy._project_words(normalized)


def _catalog():
    root = legacy.knowledge_root()
    path = root / CATALOG
    if (root.is_symlink() or path.parent.is_symlink() or path.is_symlink() or not path.is_file()
            or draft_templates.safe_scope(CATALOG, legacy.knowledge_scopes().get(
                CATALOG, draft_templates.knowledge_scope(CATALOG))) == "manual"):
        return
    heading = ""
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("## "):
            heading = _plain(line[3:])
        elif line.startswith("|") and heading:
            cells = [_plain(cell.replace("**", "")) for cell in line.strip("|").split("|")]
            if len(cells) < 2 or cells[0] in ("项目", "渠道", "") or re.fullmatch(r"[:\s-]+", cells[0]):
                continue
            # Some table rows group several independent products. Do not alias them to one another.
            for title in cells[0].split(" / "):
                yield dict(title=title, topic_id="", bucket=heading, link="", source=CATALOG), [], " · ".join(cells[1:])


def _sources(conn, rows, include_catalog):
    cache = legacy.load_cache() or {}
    posts = {str(p.get("id")): p for p in legacy._all_cached_posts(cache)}
    # Read only the public main-post prefix, in one pass, never committee
    # opinions, tracking notes, draft bodies or generation prompts.
    bodies = dict(conn.execute("""SELECT json_extract(value,'$.topic_id'),
                         substr(json_extract(value,'$.posts[0].text'),1,5000)
                         FROM meta WHERE key GLOB 'mcp_thread:*' AND json_valid(value)
                         AND key='mcp_thread:'||json_extract(value,'$.topic_id')
                         AND json_extract(value,'$.posts[0].floor')=1"""))
    for item in rows:
        topic = item["topic_id"]
        if not re.fullmatch(r"[1-9][0-9]{0,14}", topic):
            continue
        post = posts.get(topic) or {}
        title = _plain(post.get("title")) or _plain(item.get("title")) or "#" + topic
        alias = post.get("aliases", [])
        alias = alias if isinstance(alias, list) else [alias]
        aliases = [_plain(x) for x in [*alias, post.get("short_name"), post.get("alias")]]
        tags = " ".join(_plain(v) for v in post.get("tags") or [] if isinstance(v, str))
        body = _plain(bodies.get(topic) or post.get("content_full") or post.get("content") or post.get("excerpt"))
        if include_catalog:
            item = dict(topic_id=topic, title=title, bucket=item.get("bucket", ""), source="Nervos Talk",
                        link=f"{TALK_ORIGIN}/t/{topic}")
        else:
            item = dict(item, title=title)
        yield item, aliases, (tags + " " + body[:5000]).strip()
    if include_catalog:
        yield from _catalog()


def _match(item, aliases, description, tokens, exact):
    if exact:
        return (1000, "主题号完全匹配") if item["topic_id"] == exact else None
    title = _simplify_project_name(item["title"])
    aliases += [re.sub(r"^(?:原名?|曾用名|formerly)\s*", "", name.strip(), flags=re.I)
                for name in ALIAS.findall(title)]
    title = ALIAS.sub(" ", title)
    wanted = "".join(tokens)
    name = "".join(_words(title))
    if wanted == name:
        return 900, "项目名完全匹配"
    nicknames = ["".join(_words(alias)) for alias in aliases if alias]
    if wanted in nicknames:
        return 850, "别名完全匹配"
    if wanted in name:
        return 760, "项目名包含关键词"
    if any(wanted in synonym for synonym in nicknames):
        return 720, "别名包含关键词"
    fields = [(60, "项目名", name), (45, "别名", " ".join(nicknames)),
              (15, "分类", "".join(_words(item.get("bucket") or ""))),
              (10, "标签或正文", "".join(_words(description)))]
    # Require every term. An unrelated project mentioning only "CKB" should
    # not appear for a multi-keyword search.
    labels, score = [], 0
    for token in tokens:
        for weight, label, text in fields:
            if token in text:
                labels.append(label)
                score += weight
                break
        else:
            return None
    return 100 + score // len(tokens), "、".join(dict.fromkeys(labels)) + "命中关键词"


def rank(conn, rows, query, *, include_catalog=False):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 120:
        raise ValueError("请输入 1–120 字的项目关键词")
    query = query.strip()
    exact = re.fullmatch(r"[#＃]?([1-9][0-9]{0,14})", query)
    tokens = list(dict.fromkeys(_words(query)))
    if not exact and not tokens:
        raise ValueError("请输入可识别的项目名称、别名、关键词或主题号")
    results = []
    for item, aliases, description in _sources(conn, rows, include_catalog):
        found = _match(item, aliases, description, tokens, exact[1] if exact else "")
        if found:
            item["score"], item["match"] = found
            if include_catalog:
                start = min((description.casefold().find(w) for w in tokens if w in description.casefold()), default=0)
                item["excerpt"] = description[max(0, start - 45):start+150]
            results.append(item)
    return sorted(results, key=lambda row: (-row["score"], row["title"].casefold(), row["topic_id"]))
