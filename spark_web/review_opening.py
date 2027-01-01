"""Read-only first floors for candidates without a verified whole-thread snapshot.

These observations never enter forum_intake, the review cursor or the ballot
basis. A failed check replaces the readable copy, not the committee's records.
"""
from . import committee_agenda, forum_intake, mcp_access, review_calendar
from .storage import checksum


PREFIX = "review_opening:"


def read(conn, topic):
    saved = review_calendar.get(conn, PREFIX + topic)
    if saved:
        signature = saved.pop("checksum")
        if saved["topic_id"] != topic or signature != checksum(saved):
            raise ValueError("首帖阅读副本与项目不符")
    return saved


def _parse(card, topic, data, at):
    if (not isinstance(data, dict) or str(data.get("id")) != topic
            or data.get("_fetch_error") or data.get("_fetch_incomplete")):
        raise ValueError
    stream = data["post_stream"]
    first, = [p for p in stream["posts"] if p["post_number"] == 1]
    index = stream["stream"]
    if (str(first["topic_id"]) != topic or not isinstance(index, list) or not index
            or index[0] != first["id"] or index.count(first["id"]) != 1):
        raise ValueError
    row = forum_intake._record(first, at)
    if row["restricted"]:
        return None
    owner = card.get("original_poster_username") or card.get("author")
    user_id = card.get("original_poster_id")
    creator = (data.get("details") or {}).get("created_by") or {}
    if (not (owner or user_id or creator.get("id")) or not row["text"].strip()
            or row["username"].casefold() in mcp_access.MEMBERS
            or any(name and name.casefold() != row["username"].casefold()
                   for name in (owner, creator.get("username")))
            or any(uid and forum_intake._number(uid) != forum_intake._number(first["user_id"])
                   for uid in (user_id, creator.get("id")))):
        raise ValueError
    return row, first


def _capture(store, card, topic, fetch, clock):
    try:
        data = fetch(topic, ingest=False)
    except Exception:
        data = None  # Upstream messages and unverified bodies stay out of audit logs.
    at = forum_intake._time(clock())
    try:
        post, raw = _parse(card, topic, data, at) or (None, {})
        state = "available" if post else "restricted"
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        post, state, raw = None, "failed", {}
    with store.transaction() as conn:
        if forum_intake.read(conn, topic):
            return "archived"
        prior = read(conn, topic)
        if prior and forum_intake._time(prior["observed_at"]) > at:
            raise ValueError("首帖观察时间倒退")
        # Keep a version watermark without retaining text after a restriction or failure.
        pin = prior.get("pin")
        if post:
            identity = checksum([post["post_id"], post["username"].casefold(), post["created_at"]])
            candidate = dict(identity=identity, updated=post["updated_at"], revision=post["revision"])
            if pin and candidate != pin and (identity != pin["identity"]
                    or forum_intake._time(candidate["updated"]) <= forum_intake._time(pin["updated"])
                    or forum_intake._time(prior["observed_at"]) == at):
                state, post = "failed", None
            else:
                pin = candidate
        from . import review_format_store
        review_format_store.save(conn, topic, 1, post, raw)
        saved = dict(topic_id=topic, observed_at=at.isoformat(), status=state, post=post, pin=pin)
        if prior != saved:
            review_calendar.put(conn, PREFIX + topic, dict(saved, checksum=checksum(saved)))
    return state


def scan(store, classified, phases, result, proposal, fetch, clock):
    """Run after normal intake. Do not overwrite a complete observation with one floor."""
    spark = classified.get("spark_program") or {}
    blocked = {str(p.get("id")) for group in ("official", "non_proposal") for p in spark.get(group) or []}
    candidates = {}
    for card in [*(classified.get("submitted") or []), *(spark.get("pre_review") or [])]:
        topic = str(card.get("id"))
        if (committee_agenda.TOPIC.fullmatch(topic) and topic not in blocked
                and phases.get(topic) in (None, "submitted") and proposal(card)
                and card.get("ai_classified") != "non_proposal"):
            candidates.setdefault(topic, card)
    if not candidates:
        return
    with store.read_snapshot() as conn:
        for topic in list(candidates):
            if forum_intake.read(conn, topic) or conn.execute(
                    "SELECT 1 FROM projects WHERE topic_id=? AND lifecycle IN ('closure','completion','rejection')",
                    (topic,)).fetchone():
                del candidates[topic]
    for topic, card in candidates.items():
        try:
            state = _capture(store, card, topic, fetch, clock)
        except Exception:
            state = "failed"
        result.setdefault("openings", []).append(dict(topic_id=topic, status=state))
        if state == "failed":
            result["errors"].append(f"论坛 {topic} 首帖核对未完成，请检查来源")
