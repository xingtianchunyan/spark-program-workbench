"""One optional reading copy per floor. Never alter a post or its voting digest."""
import json

from . import review_format
from .storage import checksum


def _key(topic, floor):
    return f"review_format:{topic}:{floor}"


def save(conn, topic, floor, post, raw):
    """Only called inside the observation's transaction, after validation."""
    key = _key(topic, floor)
    if not post or post.get("restricted", True):
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
        return
    cooked = raw.get("cooked")
    if (not isinstance(cooked, str) or str(raw.get("id")) != str(post["post_id"])
            or str(raw.get("topic_id", topic)) != topic or str(raw.get("post_number")) != str(floor)
            or checksum(cooked) != post["digest"]):
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
        return
    prefix = [topic, int(floor), post["post_id"], post["revision"]]
    old = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if old and _unpack(old[0], prefix):
        return
    # Wholesale replacement on an edit. A prior revision will show plain text.
    formatted = review_format.render(cooked)
    if formatted:
        value = json.dumps([checksum([prefix, formatted]), formatted], ensure_ascii=False)
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))
    elif old:
        conn.execute("DELETE FROM meta WHERE key=?", (key,))


def _unpack(value, prefix):
    try:
        signature, formatted = json.loads(value)
        if (isinstance(formatted, dict) and formatted.get("schema") == "spark.review.format.v1"
                and signature == checksum([prefix, formatted])):
            return formatted
    except (TypeError, ValueError, RecursionError):
        pass
    return None


def attach(conn, topic, posts):
    # Visibility, pagination and selected revision have already been resolved.
    for row in posts:
        if row.get("restricted", True) or row.get("partial", True):
            continue
        floor = row["floor"]
        value = conn.execute("SELECT value FROM meta WHERE key=?", (_key(topic, floor),)).fetchone()
        if value:
            formatted = _unpack(value[0], [topic, floor, row["post_id"], row["revision"]])
            if formatted:
                row["format"] = formatted
