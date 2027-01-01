"""Resolve committee quotations only against the visible, redacted Talk snapshot."""
from . import forum_intake, review_thread
from .storage import ReviewConflict

MAX_REFERENCES = 12
MAX_LENGTH = 1000
_FIELDS = {"topic_id", "post_id", "floor", "revision", "start", "end"}


def _revision(value):
    return isinstance(value, str) and review_thread.HASH.fullmatch(value)


def _locator(topic, ref):
    if (not isinstance(ref, dict) or ref.keys() != _FIELDS
            or not isinstance(ref["topic_id"], str) or not review_thread.NUMBER.fullmatch(ref["topic_id"])
            or not _revision(ref["revision"])
            or any(type(ref[k]) is not int or not 0 < ref[k] < 10**15 for k in ("post_id", "floor"))
            or type(ref["start"]) is not int or type(ref["end"]) is not int
            or ref["start"] < 0 or not 0 < ref["end"] - ref["start"] <= MAX_LENGTH):
        raise ValueError("请核对引用所属主题、楼层、版本和选段范围")
    if ref["topic_id"] != topic:
        raise ReviewConflict("引用与当前项目不一致，请返回原帖核对")
    return dict(ref)


def _resolve(conn, topic, ref, cache):
    # The caller owns the cache for a single read snapshot. Never reuse it
    # between HTTP requests or keep unredacted strings in an opinion.
    try:
        key = (conn, topic, conn.total_changes)
        if key not in cache:
            meta, rows = review_thread._read(conn, topic)
            forum_intake._time(meta["observed_at"])
            cache[key] = meta, rows, {}
        meta, rows, versions = cache[key]
        floor, revision = ref["floor"], ref["revision"]
        if (meta["source"] != "forum_intake" or meta["stale"] or rows[floor]["restricted"]
                or rows[floor]["post_id"] != ref["post_id"]):
            raise LookupError
        if (floor, revision) not in versions:
            versions[floor, revision] = review_thread._one(conn, topic, rows, meta, floor, revision)
        post = versions[floor, revision]
        if (post["partial"] or post["restricted"] or post["post_id"] != ref["post_id"]
                or not isinstance(post["text"], str) or not isinstance(post["username"], str)):
            raise LookupError
        text = post["text"]
    except (LookupError, TypeError, ValueError, AttributeError):
        raise ReviewConflict("来源当前不可见或无法核实，请保留意见并重新核对原帖") from None
    # Python str offsets count Unicode code points. Do not normalize or
    # search for a duplicate phrase at a different position.
    excerpt = text[ref["start"]:ref["end"]]
    if ref["end"] > len(text) or not excerpt.strip():
        raise ValueError("引用为空或超出原文范围")
    return dict(ref, text=excerpt, username=post["username"], link=post["link"],
                current_revision=post["current_revision"],
                status="current" if revision == post["current_revision"] else "changed")


def validate(conn, topic, references, *, confirmed=None):
    """Return only locators. The author must acknowledge the exact newer revision."""
    if not isinstance(references, list) or len(references) > MAX_REFERENCES:
        raise ValueError(f"每条意见最多引用 {MAX_REFERENCES} 段原文")
    if confirmed is None:
        confirmed = [None] * len(references)
    if (not isinstance(confirmed, list) or len(confirmed) != len(references)
            or any(v is not None and not _revision(v) for v in confirmed)):
        raise ValueError("请逐条核对引用的版本确认信息")
    result, cache = [], {}
    for raw, ack in zip(references, confirmed):
        ref = _locator(topic, raw)
        if ref in result:
            raise ValueError("请移除重复的引用")
        view = _resolve(conn, topic, ref, cache)
        expected = view["current_revision"] if view["status"] == "changed" else None
        if ack != expected:
            raise ReviewConflict("原帖已编辑，请对照最新版本并确认是否继续引用原版")
        result.append(ref)
    return result


def render(conn, topic, references, *, cache=None):
    """Recheck each saved locator. An unavailable source exposes no metadata."""
    if cache is None:
        cache = {}
    unavailable = dict(status="unavailable", reason="来源当前不可见")
    if not isinstance(references, list) or len(references) > MAX_REFERENCES:
        return [unavailable]
    result = []
    for raw in references:
        try:
            result.append(_resolve(conn, topic, _locator(topic, raw), cache))
        except (ValueError, ReviewConflict):
            result.append(unavailable.copy())
    return result
