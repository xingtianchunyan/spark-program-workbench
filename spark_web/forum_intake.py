"""Private Talk observations, independent of extraction jobs and committee decisions.

One current record per topic. Superseded evidence is archived once per revision
inside the same SQLite transaction. Never expose the archive through the current
view, especially after a post becomes hidden or is removed.
"""
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import re

from .forum import clean_html
from .storage import checksum

_KEY = "forum_intake:"
REVIEW_FAILURE = "review_fetch_failure:"


class IntakeError(ValueError):
    """A complete, ordered observation could not be established."""


def _time(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (AttributeError, ValueError, TypeError, OverflowError):
        pass
    raise IntakeError("楼层或采集时间无效")


def _number(value, minimum=1):
    text = str(value)
    if text.isascii() and text.isdecimal() and len(text) <= 15 and int(text) >= minimum:
        return int(text)
    raise IntakeError("主题、帖子编号或楼层无效")


def _record(row, at):
    # Apply the same field-level redactions as the public Talk cache. A hidden
    # post is evidence of a floor only, never evidence of what was said.
    from .mcp_tools import clean
    from .chain import ADDRESS_RE

    item = dict(post_id=_number(row.get("id")), restricted=bool(
        row.get("hidden") or row.get("deleted_at") or row.get("user_deleted")
        or row.get("post_type", 1) != 1))
    if not item["restricted"]:
        body = row.get("cooked") or row.get("raw")
        user = row.get("username")
        if not isinstance(user, str) or not user.strip() or not isinstance(body, str) or not body.strip():
            raise IntakeError("公开楼层缺少正文或作者")
        created = _time(row.get("created_at"))
        updated = _time(row.get("updated_at") or row.get("created_at"))
        if not created <= updated <= at:
            raise IntakeError("楼层版本时间异常")
        plain = clean_html(body)
        item.update(username=clean(user), created_at=created.isoformat(), updated_at=updated.isoformat(),
                    text=clean(plain), digest=checksum(body))
        # Preserve the existing revision format. The hint is derived from the
        # same original digest and is never used as an address or an approval.
        if ADDRESS_RE.search(plain.lower()):
            item["address_mentioned"] = True
    item["revision"] = checksum(item)
    return item


def gaps(floors):
    """Return bounded ranges, never allocate one entry per absent number."""
    ordered = sorted(map(int, floors))
    return [[a + 1, b - 1] for a, b in zip(ordered, ordered[1:]) if b > a + 1]


def validate_snapshot(source):
    """Old continuous archives remain valid. Never infer gaps from damaged storage."""
    posts = source["posts"]
    numbers = [_number(n) for n in posts]
    if ("1" not in posts or any(str(int(n)) != n for n in posts)
            or max(numbers) != source["highest"] or gaps(numbers) != source.get("gaps", [])
            or len(posts) != source.get("visible_count", len(posts))
            or len({_number(p["post_id"]) for p in posts.values()}) != len(posts)):
        raise IntakeError("材料楼层缺失")


def _collect(post, topic, key, at):
    if (not isinstance(topic, dict) or str(topic.get("id")) != key or topic.get("_fetch_error")
            or topic.get("_fetch_incomplete")):
        raise IntakeError("主题不匹配或论坛采集不完整")
    stream = topic.get("post_stream")
    if not isinstance(stream, dict) or not isinstance(stream.get("posts"), list):
        raise IntakeError("无有效的楼层列表")
    rows, ids = {}, set()
    for row in stream["posts"]:
        if not isinstance(row, dict) or str(row.get("topic_id", key)) != key:
            raise IntakeError("楼层所属主题不匹配")
        number = _number(row.get("post_number"))
        item = _record(row, at)
        if number in rows or item["post_id"] in ids:
            raise IntakeError("楼层或帖子编号重复")
        rows[number] = item
        ids.add(item["post_id"])
    # A short first window can look contiguous even though Discourse supplied
    # more post IDs in the full thread index.
    index = stream.get("stream")
    if index is not None and (not isinstance(index, list) or len(index) != len(ids)
                              or {_number(post_id) for post_id in index} != ids):
        raise IntakeError("论坛帖子索引与实际楼层不一致")
    if 1 not in rows:
        raise IntakeError("缺少首帖，未推进采集进度")
    highest = max(rows)
    if highest != len(rows):
        # A Discourse post number is not an index into the visible stream.
        # Without the complete ID index we cannot distinguish a gap from a
        # missing page, including a window beginning after a deleted reply.
        counted = sum(p.get("post_type", 1) != 3 for p in stream["posts"])
        if (index is None or _number(topic.get("posts_count") or 0, 0) not in (counted, len(rows))
                or _number(topic.get("highest_post_number") or 0, 0) != highest):
            raise IntakeError("楼层不连续且缺少完整索引，未推进采集进度")
    if any(_number(obj.get("posts_count") or 0, 0) > len(rows)
           or _number(obj.get("highest_post_number") or 0, 0) > highest for obj in (post, topic)):
        raise IntakeError("楼层尾部不完整")
    owner = post.get("original_poster_username") or post.get("author")
    if owner and not rows[1]["restricted"] and rows[1]["username"].casefold() != str(owner).casefold():
        raise IntakeError("申请人不匹配")
    return {str(k): rows[k] for k in sorted(rows)}


def read(conn, topic_id):
    """Return the last complete observation, never the historical archive."""
    key = str(_number(topic_id))
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_KEY + key,)).fetchone()
    return json.loads(row[0]) if row else {}


def _review_evidence(topic, rows):
    """Hash the same non-quoted text and link targets used by agenda rounds.

    A digest of the redacted display text cannot identify a changed link.
    Keep these derived hints outside the archived post and its revision ID.
    """
    from . import execution_signals, review_impact
    owner = rows["1"].get("username", "").casefold()
    applicants = []
    for post in topic["post_stream"]["posts"]:
        floor = int(post["post_number"])
        item = rows[str(floor)]
        if not owner or item["restricted"] or item["username"].casefold() != owner:
            continue
        applicants.append(dict(post, username=owner, post_number=floor))
    events = execution_signals.observe(applicants, owner, {})["events"]
    impact = review_impact.overview(events)
    return dict(latest=max((e["floor"] for e in events), default=0),
                materials={str(e["floor"]): e["digest"] for e in events if not e.get("courtesy")},
                delivery={n: data["delivery"] for n, data in impact.items()}, impact=impact)


def capture(store, post, topic, stamp, *, connection=None):
    """Persist one fetched topic without interpreting, publishing or marking it handled."""
    key = str(_number(post.get("id")))
    at = _time(stamp)
    rows = _collect(post, topic, key, at)
    evidence = _review_evidence(topic, rows)
    with (store.transaction() if connection is None else nullcontext(connection)) as conn:
        before = read(conn, key)
        old = before.get("posts", {})
        for n, item in rows.items():
            prior = old.get(n, {})
            if (item.get("address_mentioned") and "address_mentioned" not in prior
                    and {k:v for k,v in item.items() if k not in ("revision","address_mentioned")}
                    == {k:v for k,v in prior.items() if k != "revision"}):
                # Previously captured address text was masked. Preserve its original revision.
                rows[n] = prior
        if before:
            validate_snapshot(before)
            previous = _time(before["observed_at"])
            if previous > at or (previous == at and rows != old):
                raise IntakeError("已有更新或同期不同的采集记录")
            if not old.keys() <= rows.keys():
                raise IntakeError("缺少此前采集的楼层")
        shape = dict(highest=max(map(int, rows)))
        if shape["highest"] != len(rows):
            shape.update(gaps=gaps(rows), visible_count=len(rows))
        result = dict(topic_id=key, **shape, first_scan=not before,
                      added=[], edited=[], restricted=[])
        previous_review = before.get("review") or {}
        for n, item in rows.items():
            prior = old.get(n)
            if item == prior:
                # Re-reading the exact same applicant revision must not invalidate
                # existing ballots just because the delivery comparison changed.
                digest = previous_review.get("delivery", {}).get(n)
                if (n in evidence["materials"] and digest != evidence["delivery"][n]
                        and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
                        and digest == previous_review.get("impact", {}).get(n, {}).get("delivery")
                        and evidence["materials"][n] == previous_review.get("materials", {}).get(n)):
                    evidence["delivery"][n] = evidence["impact"][n]["delivery"] = digest
                continue
            if prior:
                if prior["post_id"] != item["post_id"]:
                    raise IntakeError(f"第 {n} 楼帖子编号改变，请复核")
                if not item["restricted"]:
                    if prior["restricted"]:
                        raise IntakeError(f"第 {n} 楼重新可见，请核对原帖")
                    if (item["created_at"] != prior["created_at"]
                            or _time(item["updated_at"]) <= _time(prior["updated_at"])):
                        raise IntakeError(f"第 {n} 楼版本冲突，请复核")
                archive = f"forum_prior:{key}:{n}:{prior['revision']}"
                conn.execute("INSERT OR IGNORE INTO meta VALUES (?,?)",
                             (archive, json.dumps(dict(observed_at=before["observed_at"], post=prior),
                                                  ensure_ascii=False)))
            group = "restricted" if item["restricted"] else "edited" if prior else "added"
            result[group].append(int(n))
        current = dict(topic_id=key, **shape, observed_at=at.isoformat(), posts=rows,
                       review=evidence)
        if current != before:
            conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                         (_KEY + key, json.dumps(current, ensure_ascii=False)))
        from . import review_format_store
        for raw in topic["post_stream"]["posts"]:
            n = str(_number(raw["post_number"]))
            review_format_store.save(conn, key, n, rows[n], raw)
        conn.execute("DELETE FROM meta WHERE key=?", (REVIEW_FAILURE + key,))
    return result
