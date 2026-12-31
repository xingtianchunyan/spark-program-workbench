"""Refresh lagging, uncommitted in-progress materials without touching unrelated rows.

This entry runs only during a full board scan holding the forum scan gate. It
never interprets a weekly job (or its summary) as a post, a ballot or a reply.
"""
import json
from datetime import datetime

from . import (agenda_rounds, business_records, committee_agenda, execution_signals, legacy, live_meeting,
               mcp_access, meeting_agenda, panel_details, review_calendar, review_reconcile, weekly_roster)
from .forum import TopicPosts


class _KeepOriginal(Exception):
    """The previous material needs to stay in place for explicit review."""


class _ProtectedRound(_KeepOriginal):
    """The observation was received but an existing review protects its basis."""


def _stamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not parsed.tzinfo:
        raise ValueError("Missing observation timezone")
    return parsed


def _prepare(post, topic, stamp, bucket="in_progress"):
    key = str(post["id"])
    posts = TopicPosts(topic)
    floor = max(int(post.get("highest_post_number") or 0), int(topic.get("highest_post_number") or 0))
    count = max(int(post.get("posts_count") or 0), int(topic.get("posts_count") or 0))
    if (str(posts.topic_id) != key or topic.get("_fetch_error") or posts.incomplete
            or not posts or len(posts) < count or max(p["post_number"] for p in posts) < floor):
        raise _KeepOriginal("跟帖不完整")
    # Include hidden/system floors in the count, but never use them as evidence.
    at = _stamp(stamp)
    for p in posts:
        if (p.get("hidden") or p.get("deleted_at") or p.get("user_deleted") or p.get("post_type", 1) != 1):
            continue
        if (not p.get("username") or not (p.get("cooked") or p.get("raw"))
                or _stamp(p["created_at"]) > at or (p.get("updated_at") and _stamp(p["updated_at"]) > at)):
            raise _KeepOriginal("楼层内容或发布时间异常")
    classified = {"spark_program": {"pre_review": [post]}} if bucket == "pre_review" else {bucket: [post]}
    data = legacy.collect_known_posts(classified, lambda _: posts, stamp, {})
    refreshed, _, _, _ = data
    if key not in refreshed["applicant_updates"]:
        raise _KeepOriginal("主题或楼层不匹配")
    main = next((p for p in posts if p["post_number"] == 1), {})
    owner = post.get("original_poster_username") or post.get("author")
    if owner and main.get("username", "").casefold() != owner.casefold():
        raise _KeepOriginal("申请人不匹配")
    return data


def _guard(conn, key, week, info, data, *, explicit=False):
    refreshed, _, observations, history = data
    stamp = _stamp(refreshed["updated_at"])
    previous = review_calendar.get(conn, "panel_posts:" + key)
    thread = review_calendar.get(conn, "mcp_thread:" + key)
    execution = review_calendar.get(conn, "execution_history:" + key)
    if ((previous.get("at") and _stamp(previous["at"]) > stamp)
            or (thread.get("as_of") and _stamp(thread["as_of"]) > stamp)
            or execution.get("week", "") > week):
        raise _KeepOriginal("已有更新的跟帖记录")
    if key in history:
        current = {r["floor"]: r for r in history[key]}
        for prior in thread.get("posts", ()):
            item = current.get(prior["floor"])
            if (not item or item["role"] != prior["role"] or
                    (prior.get("updated_at") and item["updated_at"]
                     and _stamp(prior["updated_at"]) > _stamp(item["updated_at"]))):
                raise _KeepOriginal("旧楼缺失或回帖版本倒退")
    old = conn.execute("SELECT floors FROM applicant_floors WHERE topic_id=?", (key,)).fetchone()
    known = set(json.loads(old[0])) if old else set()
    known.update(r["floor"] for r in thread.get("posts", ()) if r.get("role") == "applicant")
    known.update(r["floor"] for r in execution.get("events", ()) if r.get("applicant"))
    known.update(floor for floor in (previous.get("floor"), info.get("floor")) if floor)
    if not known.issubset(refreshed["author_floors"][key]):
        raise _KeepOriginal("缺少既有申请人楼层")
    if explicit:
        # Explicit refresh has already validated the project, owner, votes,
        # meetings, drafts, published state and all post revisions in SQLite.
        return
    if (_locked(conn, key, week, info)
            or any(k in info for k in ("execution_override", "execution_host", "deferred_fingerprint",
                                        "execution_ballots", "execution_scene", "carried_resolution"))):
        raise _ProtectedRound("本轮已有处理记录，请单独核对")
    signal = refreshed["applicant_updates"][key]
    if info.get("body") and info["body"] != signal["body_hash"]:
        raise _KeepOriginal("主帖同时发生改变")
    events = {str(e["floor"]): e["digest"] for e in observations[key][1]["events"] if e["applicant"]}
    if any(events.get(n) != digest for n, digest in info.get("execution_materials", {}).items()):
        raise _KeepOriginal("历史材料不一致")


def _locked(conn, key, week, info):
    return (info.get("inherited") or info.get("warning") or info.get("closed")
            or any(business_records.meeting_topic(res) == key
                   for row in legacy.decision_meetings(conn)
                   if business_records.date_week(row.get("date")) == week
                   for res in row.get("resolutions") or ())
            or key in live_meeting.queued_topics(conn, week)
            or (week, key) in review_reconcile.links(conn)
            or key in review_calendar.get(conn, review_calendar.LINKS + week)
            or review_calendar.get(conn, review_calendar.EVENT + week).get("status") == "finished"
            or conn.execute("""SELECT 1 FROM meeting_opinions WHERE topic_id=? AND week=?
                UNION ALL SELECT 1 FROM async_minutes WHERE topic_id=? AND week=?
                UNION ALL SELECT 1 FROM review_drafts WHERE topic_id=? AND reply_week=? LIMIT 1""",
                            (key, week) * 3).fetchone())


def _commit(conn, key, week, before, data, *, explicit=False):
    refreshed, snapshots, observations, history = data
    info = agenda_rounds.read(conn, key, week)
    if info != before:
        raise _KeepOriginal("读取期间轮次已变化")
    _guard(conn, key, week, info, data, explicit=explicit)
    cards = {key: dict(refreshed["applicant_updates"][key])}
    execution_signals.capture(conn, week, refreshed, cards=cards, observations=observations)
    if cards[key].get("execution_terminal"):
        raise _KeepOriginal("当前执行已结束")
    if explicit:
        from . import pending_timeout, review_materials
        pending_timeout.capture(conn, refreshed, partial=True)
        review_materials.align_correction(conn, key, week, info, cards[key])
    stamp = refreshed["updated_at"]
    agenda_rounds.sync(conn, week, cards, (), stamp)
    panel_details.remember_posts(conn, refreshed, snapshots=snapshots)
    conn.execute("INSERT OR REPLACE INTO applicant_floors VALUES(?,?)",
                 (key, json.dumps(refreshed["author_floors"][key])))
    weekly_roster.capture(conn, week, refreshed=refreshed)
    if mcp_access.enabled():
        from . import mcp_history
        mcp_history.persist_topic(conn, key, stamp, history[key])


def flag_review(result, key, before, after, reason):
    items = result.setdefault("agenda_review", [])
    for item in items:
        if item["topic_id"] == key:
            item.update(before=before, after=after, reason=reason)
            return
    items.append(dict(topic_id=key, before=before, after=after, reason=reason))


def catch_up(store, board, topics, result, *, fetch, clock):
    """A Notion cursor may already reach the newest reply while the agenda lags."""
    week = meeting_agenda.week_start(clock())
    classified = board["classified"]
    stages = committee_agenda.stages(classified)
    with store.read_snapshot() as conn:
        saved = {k: json.loads(raw) for k, raw in conn.execute(
            "SELECT topic_id,data FROM agenda_rounds WHERE week=? AND bucket='in_progress'", (week,))}
    for post in classified.get("in_progress", ()):
        key = str(post["id"])
        if fetch is None:
            if key not in topics:
                continue
            saved.setdefault(key, {})
        if key not in saved or stages.get(key) != "in_progress" or not committee_agenda.TOPIC.fullmatch(key):
            continue
        info = saved.pop(key)
        floor = info.get("floor") or 0
        if fetch is not None and (info.get("bucket") != "in_progress" or not floor):
            continue
        try:
            last = max(int(post.get("posts_count") or 0), int(post.get("highest_post_number") or 0))
            if fetch is not None and last <= floor:
                continue
            topic = topics[key] if key in topics else fetch(key)
            stamp = clock()
            if meeting_agenda.week_start(stamp) != week:
                raise _KeepOriginal("扫描跨过评审周边界")
            data = _prepare(post, topic, stamp)
            latest = data[0]["applicant_updates"][key]["latest_op_floor"]
            if latest <= floor:
                continue
            with store.transaction() as conn, legacy._LOCK:
                if board.get("snapshot_at") and legacy.load_cache().get("snapshot_at") != board["snapshot_at"]:
                    raise _KeepOriginal("看板已变化")
                try:
                    _commit(conn, key, week, info, data)
                except _ProtectedRound:
                    # Standalone intake has already durably archived this
                    # observation. A routine report or courtesy does not
                    # require changing the ballot basis or reporting failure.
                    if (fetch is None and info.get("execution_ballots") and info.get("opinion_bases")
                            and not conn.execute("SELECT 1 FROM review_drafts WHERE topic_id=? AND reply_week=?",
                                                 (key, week)).fetchone()):
                        from . import review_materials
                        state = review_materials.status(conn, key, week)
                        if state["complete"] and not state["pending"] and state["latest_floor"] == latest:
                            continue
                    if fetch is not None:
                        raise  # Legacy mode has no independently archived observation.
                    flag_review(result, key, floor, latest, "已有处理记录，原评审依据已保留")
                    continue
            legacy.merge_scanned_topic(key, *data)
            result.setdefault("agenda_updates", []).append(dict(topic_id=key, before=floor, after=latest))
        except _KeepOriginal as exc:
            result["errors"].append(f"agenda {key}: {exc}")
        except Exception:
            result["errors"].append(f"agenda {key}: 上会材料同步未完成，请核对原帖")
