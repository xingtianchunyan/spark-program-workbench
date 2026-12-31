"""Public Talk text, separate from the small agenda and from all write targets.

Only a successful, same-topic observation replaces a thread. Older compact
snapshots remain readable but never certify a complete forum history.
"""
import json
import re
from datetime import datetime, timezone

from . import legacy, mcp_access
from .forum import TALK_ORIGIN, clean_html
from .storage import checksum

KEY = "mcp_thread:"
CHUNK = 12000
PREVIEW = 24000


def require(grant):
    if grant.get("member") not in mcp_access.MEMBERS:
        raise PermissionError("仅限已授权的委员会成员读取")


def _text(value):
    from .mcp_tools import clean
    # Redact the whole field BEFORE creating any excerpts or resumable slices.
    return clean(value) if isinstance(value, str) else ""


def _role(username, applicant):
    name = username.casefold() if isinstance(username, str) else ""
    if name and name == applicant:
        return "applicant"
    return "committee" if name in mcp_access.MEMBERS else "community"


def capture(posts, applicant):
    """The refresh has already validated topic, visibility and floor uniqueness."""
    return [dict(floor=p["post_number"], role=_role(p.get("username"), applicant),
                 at=_text(p.get("created_at")), updated_at=_text(p.get("updated_at")),
                 text=_text(clean_html(p.get("cooked") or p.get("raw") or "")))
            for p in sorted(posts, key=lambda p: p["post_number"])]


def _store_thread(conn, topic, at, posts):
    obj = dict(topic_id=topic, as_of=at, source="agenda", posts=posts, complete=True)
    conn.execute("""INSERT INTO meta VALUES(?,?) ON CONFLICT(key)
                 DO UPDATE SET value=excluded.value WHERE value!=excluded.value""",
                 (KEY + topic, json.dumps(obj, ensure_ascii=False)))


def persist_topic(conn, topic, at, posts):
    """Do not advance the full-snapshot clock when only one project was refreshed."""
    row = conn.execute("SELECT value FROM meta WHERE key='mcp_board'").fetchone()
    board = json.loads(row[0]) if row else {}
    _store_thread(conn, topic, at, posts)
    board.setdefault("topic_at", {})[topic] = at
    board["observed"] = sorted(set(board.get("observed", ())) | {topic})
    board["failed_topics"] = sorted(set(board.get("failed_topics", ())) - {topic})
    conn.execute("INSERT OR REPLACE INTO meta VALUES('mcp_board',?)", (json.dumps(board, ensure_ascii=False),))


def persist(conn, refreshed, previews):
    """One copy of each sanitized public thread. No copy in the meeting JSON."""
    at = refreshed["updated_at"]
    full = legacy.topic_snapshot(refreshed)
    failed = set(map(str, refreshed.get("failed_topics") or ()))
    # Upgrade pre-existing recent-post samples once, including archived topics.
    row = conn.execute("SELECT value FROM meta WHERE key='mcp_board'").fetchone()
    old = json.loads(row[0]) if row else {}
    # The global lightweight preview may belong to a later refresh. Only
    # accept an explicit legacy snapshot or the identity-bound full observation.
    explicit = {} if previews is legacy.applicant_snapshot() else previews
    for stamp, samples in [(old.get("at"), old.get("posts") or {}), (at, explicit)]:
        for topic, items in samples.items():
            if (topic in full or not items or not re.fullmatch(r"[1-9][0-9]{0,14}", topic)
                    or (samples is explicit and topic in failed)):
                continue
            obj = _legacy(topic, stamp, items)
            conn.execute("INSERT OR IGNORE INTO meta VALUES (?,?)", (KEY + topic, json.dumps(obj, ensure_ascii=False)))
    times = refreshed.get("topic_at", {})
    for topic, posts in full.items():
        if topic not in failed and re.fullmatch(r"[1-9][0-9]{0,14}", topic):
            _store_thread(conn, topic, times.get(topic, at), posts)
    return dict(failed_topics=sorted(failed), observed=sorted(full), **({"topic_at": times} if times else {}))


def _legacy(topic, at, items):
    rows = []
    for post in items:
        if str(post.get("topic_id", topic)) != topic or type(post.get("floor")) is not int:
            continue
        text = post.get("text") or ""
        rows.append(dict(floor=post["floor"], role="applicant", text=_text(text), at=_text(post.get("at")),
                         partial=len(text) >= PREVIEW))
    return dict(topic_id=topic, as_of=at, source="legacy_preview", posts=rows, complete=False)


def _fallback(conn, topic):
    """Only public fields, for a known Spark topic. Never fetch on an MCP read."""
    cache = legacy.load_cache() or {}
    board = next((p for p in legacy._all_cached_posts(cache) if str(p.get("id")) == topic), None)
    if not board and not conn.execute("""SELECT 1 FROM projects WHERE topic_id=?
            UNION ALL SELECT 1 FROM agenda_rounds WHERE topic_id=? LIMIT 1""", (topic, topic)).fetchone():
        return {}
    entry = (cache.get("topic_text_cache") or {}).get(topic) or {}
    value = entry.get("value") or {}
    posts = value.get("posts") or []
    if str(value.get("id")) == topic and posts:
        rows = {}
        for p in posts:
            n = p.get("post_number")
            if (str(p.get("topic_id", topic)) != topic or type(n) is not int or n <= 0 or n in rows):
                return {}
            if not (p.get("hidden") or p.get("deleted_at") or p.get("user_deleted")) and p.get("post_type", 1) == 1:
                rows[n] = p
        if 1 not in rows:
            return {}
        op = (rows[1].get("username") or "").casefold()
        try:
            when = datetime.fromtimestamp(entry["fetched_at"], timezone.utc).isoformat()
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            when = None
        return dict(as_of=when, source="topic_text_cache", complete=value.get("incomplete") is False,
                    posts=[dict(floor=n, at=_text(p.get("created_at")), role="applicant" if n == 1 else
                                _role(p.get("username"), op), text=_text(p.get("text")))
                           for n, p in sorted(rows.items())])
    if board:
        text = _text(board.get("content_full") or board.get("content") or board.get("excerpt"))
        if text:
            return dict(as_of=cache.get("last_update"), source="board", complete=False,
                        posts=[dict(floor=1, role="applicant", at=_text(board.get("created_at")), text=text,
                                    partial=not bool(board.get("content_full")))])
    return {}


def load(conn, topic, cache=None):
    if not isinstance(topic, str) or not re.fullmatch(r"[1-9][0-9]{0,14}", topic):
        raise ValueError("请核对 Talk 主题编号")
    if cache is None:
        head = conn.execute("SELECT value FROM meta WHERE key='mcp_board'").fetchone()
        cache = json.loads(head[0]) if head else {}
    row = conn.execute("SELECT value FROM meta WHERE key=?", (KEY + topic,)).fetchone()
    old = (cache.get("posts") or {}).get(topic)
    if row:
        obj = json.loads(row[0])
        if obj.get("topic_id") != topic:
            raise ValueError("主题快照不一致，请重新同步")
    elif old:
        obj = _legacy(topic, cache.get("at"), old)
    else:
        obj = _fallback(conn, topic)
    stamp = obj.get("as_of")
    failed = topic in cache.get("failed_topics", ())
    source = obj.get("source", "uncached")
    expected = cache.get("topic_at", {}).get(topic, cache.get("at"))
    stale = failed or (source == "agenda" and (stamp != expected or topic not in cache.get("observed", ())))
    out = {}
    for p in obj.get("posts", []):
        floor = p["floor"]
        if (type(floor) is not int or floor <= 0 or floor in out or str(p.get("topic_id", topic)) != topic):
            raise ValueError("帖子楼层不一致，请重新同步")
        text = _text(p.get("text"))
        role = p.get("role") if p.get("role") in ("applicant", "committee") else "community"
        info = dict(floor=floor, role=role, at=_text(p.get("at")), updated_at=_text(p.get("updated_at")),
                    link=f"{TALK_ORIGIN}/t/{topic}/{floor}", length=len(text),
                    cached=bool(text), partial=bool(p.get("partial")))
        info["version"] = checksum([topic, stamp, source, info, text])
        out[floor] = dict(**info, text=text)
    meta = dict(topic_id=topic, as_of=stamp, source=source, stale=stale,
                complete=bool(obj.get("complete") and out and all(r["cached"] for r in out.values())),
                total=len(out), cached=bool(out), link=f"{TALK_ORIGIN}/t/{topic}")
    if not out:
        meta["warning"] = "未缓存该主题正文，不能据此判定没有回复。"
    elif stale:
        meta["warning"] = "本次未取得完整跟帖，显示上次缓存，请核对原帖。"
    elif not meta["complete"]:
        meta["warning"] = "仅有部分缓存或历史完整性未知，请核对原帖。"
    return meta, out


def _cursor(offset, size, version, actual):
    if type(offset) is not int or offset < 0 or (offset and offset >= size):
        raise ValueError("请核对读取起点")
    if (version or offset) and (not actual or version != actual):
        raise ValueError("快照、主题或楼层已变化，请从头重新读取")


def index(conn, topic, offset, version):
    meta, posts = load(conn, topic)
    digest = checksum([meta, [post["version"] for post in posts.values()]])
    _cursor(offset, len(posts), version, digest)
    end = offset + 30
    items = [{k: v for k, v in p.items() if k != "text"} for p in list(posts.values())[offset:end]]
    return dict(meta, items=items, version=digest, next_offset=end if end < len(posts) else None)


def portion(post, offset, size):
    text = post["text"]
    end = offset + size
    return dict(post, text=text[offset:end], offset=offset,
                truncated=end < len(text) or post["partial"], next_offset=end if end < len(text) else None)


def read(conn, topic, floor, offset, version):
    if type(floor) is not int or not 1 <= floor <= 999999999:
        raise ValueError("请核对 Talk 楼层")
    meta, posts = load(conn, topic)
    post = posts.get(floor) or {}
    _cursor(offset, post.get("length", 0), version, post.get("version"))
    if not post or not post["cached"]:
        return dict(meta, floor=floor, cached=False, text="", next_offset=None, truncated=False,
                    link=f"{TALK_ORIGIN}/t/{topic}/{floor}", warning="该楼正文未缓存，请核对原帖。")
    result = dict(meta, **portion(post, offset, CHUNK))
    if post["partial"]:
        result["warning"] = "原缓存仅含截断片段，未缓存部分请查原帖。"
    return result


def applicants(meta, posts):
    rows = [p for p in posts.values() if p["role"] == "applicant" and p["floor"] != 1]
    sample = ([posts[1]] if 1 in posts else []) + rows[-5:]
    return dict(meta, posts=[portion(p, 0, PREVIEW) for p in sample],
                omitted_applicant_replies=max(0, len(rows)-5), history_tool="list_topic_posts")
