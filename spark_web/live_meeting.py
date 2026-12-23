"""One committee meeting at a time, shared across tabs and server restarts.

Only the discussion cursor lives here. A confirmation writes the minutes and
moves the cursor in the same SQLite transaction. A manual skip only advances
the discussion, without recording a deferral or decision. Audio and interim
text never enter the session or its audit log.
"""
import json
import secrets
import time

from . import agenda_rounds, execution_context, meeting_agenda, weekly_minutes, weekly_roster


SCHEMA = """
CREATE TABLE IF NOT EXISTS live_meeting (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  week TEXT NOT NULL, host_seen REAL NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS live_meeting_busy (
  member TEXT NOT NULL, client TEXT NOT NULL, seen REAL NOT NULL,
  PRIMARY KEY(member, client)
);
"""
MEMBERS = meeting_agenda.VOTING_MEMBERS | {"xingtianchunyan"}
BUCKETS = ("in_progress", "pending", "pre_review")
HOST_TTL = 90
BUSY_TTL = 45


def _check(member, week):
    if not isinstance(member, str) or member not in MEMBERS:
        raise PermissionError("仅委员会成员可进入会议")
    meeting_agenda.validate_week(week)


def _load(conn, week):
    row = conn.execute("SELECT payload,host_seen FROM live_meeting WHERE week=?", (week,)).fetchone()
    return (json.loads(row["payload"]), row["host_seen"]) if row else (None, 0)


def guard_opinion(conn, member, week, topic, number, meeting):
    """Validate a live submission inside the same write transaction as the ballot."""
    from .storage import ReviewConflict

    _check(member, week)
    if (not isinstance(meeting, dict) or not isinstance(meeting.get("session_id"), str)
            or type(meeting.get("revision")) is not int or type(number) is not int):
        raise ValueError("缺少有效的会议进度或项目轮次")
    session, _ = _load(conn, week)
    if (not session or meeting["session_id"] != session["session_id"]
            or meeting["revision"] != session["revision"]):
        raise ReviewConflict("会议进度已变化，请同步后重试")
    index = len(session["completed"])
    if index >= len(session["queue"]):
        raise ReviewConflict("会议已进入草稿审阅阶段")
    card = session["queue"][index]
    info = agenda_rounds.read(conn, topic, week)
    if (card["topic_id"] != topic or card["number"] != number
            or any(info.get(k) != card[k] for k in ("number", "bucket"))
            or agenda_rounds.closed(conn, topic, week, info)
            or agenda_rounds.prior_publication(conn, topic, week)):
        raise ReviewConflict("当前项目或评审轮次已变化，请同步后重试")
    if "expected_own" in meeting:
        # Only another edit by this member conflicts. Colleagues can vote concurrently.
        items = meeting_agenda.opinion_items(agenda_rounds.effective(conn, topic, week))
        own = next((item for item in items if item["username"] == member), None)
        snapshot = ({key: own.get(key) or "" for key in ("decision", "note", "origin_week", "updated_at")}
                    if own else None)
        if own and own.get("review_scene"):
            snapshot.update(review_scene=own["review_scene"], budget=own.get("budget", ""))
            if own.get("budget_basis"):
                snapshot["budget_basis"] = own["budget_basis"]
            expected = meeting["expected_own"]
            if isinstance(expected, dict) and expected.get("review_scene"):
                expected = dict(expected, budget=expected.get("budget", ""))
        else:
            expected = meeting["expected_own"]
        if expected != snapshot:
            raise ReviewConflict("你在另一处修改过本轮意见，请刷新核对后再提交")


def queued_topics(conn, week):
    """Keep the host's frozen agenda accessible after a restart or board refresh."""
    session, _ = _load(conn, week)
    return [card["topic_id"] for card in session["queue"]] if session else []


def pending(conn, topic, week):
    """New ballots on the live agenda wait for the host, even if the tally is clear."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='live_meeting'").fetchone():
        return False
    session, _ = _load(conn, week)
    if not session:
        return False
    upcoming = session["queue"][len(session["completed"]):]
    return any(card["topic_id"] == topic for card in upcoming)


def _view(conn, member, week, session, host_seen, now):
    from .storage import checksum

    view = dict(active=bool(session), member=member, week=week, session_id="", revision=0,
                host="", can_takeover=False, can_skip=False, phase="idle", queue=[], completed=[], skipped=[],
                index=0, current=None, votes={}, opinions=[], missing=[], busy=[], majority="",
                stale=False, token="", warning="", draft_id=0, review_topics=[], meeting_id="")
    if not session:
        return view
    view.update(session)
    view["can_takeover"] = member != session["host"] and now - host_seen >= HOST_TTL
    view["busy"] = [r[0] for r in conn.execute(
        "SELECT DISTINCT member FROM live_meeting_busy WHERE seen>? ORDER BY member", (now - BUSY_TTL,))]
    view["review_topics"] = [card["topic_id"] for card in session["completed"]
                             if not card["defer"] and not card.get("skipped")]
    view["review_topics"].extend(card["topic_id"] for card in session["skipped"] if card["settled"])
    index = len(session["completed"])
    view["index"] = index
    if index == len(session["queue"]):
        view["phase"] = "review"
        return view

    card = session["queue"][index]
    topic = card["topic_id"]
    info = agenda_rounds.read(conn, topic, week)
    closed = agenda_rounds.closed(conn, topic, week, info)
    info, items, prior = agenda_rounds.context(conn, topic, week, info)
    stale = closed or bool(prior) or any(info.get(key) != card[key] for key in ("number", "bucket"))
    opinions = meeting_agenda.opinion_items(items)
    summary = meeting_agenda.ballot_summary(opinions)
    # An inherited vote is historical evidence, not a click in this week's meeting.
    voters = {o["username"] for o in opinions if o["decision"] in meeting_agenda.OPINION_GROUP
              and not o.get("origin_week")}
    warning = info.get("warning", "")
    if stale:
        warning = "本轮已发布或评审轮次已变更，请暂缓此项，重新核对项目"
    view.update(phase="discussion", stale=stale, warning=warning, opinions=opinions,
                can_skip=member == session["host"] and not stale,
                missing=sorted(meeting_agenda.VOTING_MEMBERS - voters), **summary)
    view["current"] = dict(card, majority=summary["majority"],
                           suggested_note="" if stale else weekly_minutes.suggested_note(conn, topic, week))
    if card["bucket"] == "in_progress":
        view["current"]["execution"] = execution_context.describe(conn, topic, week)
    elif card["bucket"] == "pending" and not stale:
        from . import pending_timeout
        data = pending_timeout.read(conn, topic)
        if data.get("state") == "overdue" and not next(pending_timeout.recorded(conn, topic, data), None):
            view["current"].update(timeout_hint=pending_timeout.hint(data), timeout_basis=data["key"])
    # A stale dialog cannot confirm new votes or acknowledge a newly busy member.
    view["token"] = checksum([session["session_id"], session["revision"], topic, info, opinions,
                              closed, view["busy"], view["current"]])
    return view


def state(store, member, week):
    _check(member, week)
    with store.read_snapshot() as conn:
        return _view(conn, member, week, *_load(conn, week), time.time())


def _start(conn, member, week, topics):
    if not isinstance(topics, list) or not topics or len(topics) > 1000:
        raise ValueError("请先刷新本周上会项目，选择有项目的队列")
    queue, skipped, seen, order = [], [], set(), []
    for topic in topics:
        if not isinstance(topic, (int, str)):
            raise ValueError("无效的上会项目")
        topic, _ = meeting_agenda.opinion_key(str(topic), week)
        if topic in seen:
            continue
        seen.add(topic)
        info = agenda_rounds.read(conn, topic, week)
        if info.get("bucket") not in BUCKETS:
            skipped.append(dict(topic_id=topic, title="#" + topic, bucket="", number=0,
                                reason="不在本周评审范围", settled=False))
            continue
        order.append(topic)
        card = dict(topic_id=topic, title=info.get("title") or "#" + topic,
                    bucket=info["bucket"], number=info["number"])
        if agenda_rounds.closed(conn, topic, week, info):
            skipped.append(dict(card, reason="本轮已发布", settled=False))
        elif agenda_rounds.prior_publication(conn, topic, week):
            skipped.append(dict(card, reason="此前已发布", settled=False))
        elif weekly_minutes.settled(conn, topic, week):
            skipped.append(dict(card, reason="已有明确决议", settled=True))
        else:
            queue.append(card)
    if not queue and not any(card["settled"] for card in skipped):
        raise ValueError("本周没有可评审的项目，请先刷新上会项目")
    # Stable sorting keeps the host's card order within each column.
    queue.sort(key=lambda card: BUCKETS.index(card["bucket"]))
    weekly_roster.capture(conn, week, host=order)
    return dict(session_id=secrets.token_hex(16), revision=1, host=member, queue=queue,
                skipped=skipped, completed=[], draft_id=0, meeting_id="async-" + week)


def _heartbeat(conn, data, member, now):
    client = data.get("client_id", "")
    if not isinstance(client, str) or len(client) > 80 or type(data.get("busy", False)) is not bool:
        raise ValueError("会议状态格式无效")
    # A second tab polling while idle must not clear this tab's unfinished speech.
    if data.get("busy"):
        conn.execute("DELETE FROM live_meeting_busy WHERE seen<=?", (now - BUSY_TTL,))
        conn.execute("INSERT OR REPLACE INTO live_meeting_busy VALUES(?,?,?)", (member, client, now))
    else:
        conn.execute("DELETE FROM live_meeting_busy WHERE member=? AND client=?", (member, client))


def _advance(conn, week, member, session, view, data, at):
    from .storage import ReviewConflict

    if view["phase"] != "discussion" or view["token"] != data.get("token"):
        raise ReviewConflict("项目、委员意见或录入状态已变更，请重新核对")
    skip = data["action"] == "skip"
    defer = data.get("defer", False)
    if skip and (defer or any(data.get(k) for k in ("decision", "budget", "note"))):
        raise ValueError("跳过本项时不能同时暂缓或提交决议")
    if view["stale"] and not defer:
        raise ReviewConflict(view["warning"])
    if (view["busy"] or (view["missing"] and not skip)) and not data.get("force"):
        messages = []
        if view["missing"] and not skip:
            messages.append("尚未表决：" + "、".join(view["missing"]))
        if view["busy"]:
            messages.append("仍在录入或尚未提交：" + "、".join(view["busy"]))
        raise ValueError("。".join(messages) + "。请核对后再确认")
    card = session["queue"][view["index"]]
    result = dict(card, defer=defer, decision="", meeting_id="", resolution_index=None)
    if skip:
        result["skipped"] = True
        weekly_minutes.preserve_skipped_ballot(conn, card["topic_id"], week)
    elif defer:
        if not view["stale"]:
            weekly_minutes.defer(conn, card["topic_id"], week)
    else:
        resolution = weekly_minutes.confirm(conn, card["topic_id"], week, member, data, at)
        for key in ("decision", "meeting_id", "resolution_index"):
            result[key] = resolution[key]
    session["completed"].append(result)
    return dict(topic_id=card["topic_id"], number=card["number"], defer=defer,
                missing=view["missing"], busy=view["busy"])


def _end(conn, week, session, view, data):
    remaining = session["queue"][view["index"]:]
    if (remaining or view["busy"]) and not data.get("force"):
        raise ValueError("尚有未完成的评审或录入，请确认是否结束会议")
    # A partial meeting must not turn live votes into automatic approvals on
    # the next sync. Untouched cards keep their original weekly status.
    for card in remaining:
        topic = card["topic_id"]
        info = agenda_rounds.read(conn, topic, week)
        if (info.get("number") == card["number"] and info.get("bucket") == card["bucket"]
                and not agenda_rounds.closed(conn, topic, week, info)):
            weekly_minutes.defer(conn, topic, week, only_with_opinions=True)
    return dict(remaining=len(remaining), busy=view["busy"])


def _select_draft(conn, week, session, view, data):
    draft = data.get("draft_id")
    if view["phase"] != "review" or type(draft) is not int or not 0 < draft < 2**63:
        raise ValueError("请在审阅阶段选择本次会议的草稿")
    row = conn.execute("""SELECT topic_id FROM review_drafts
        WHERE id=? AND reply_week=? AND published_floor IS NULL AND published_post_id IS NULL""", (draft, week)).fetchone()
    if not row or row["topic_id"] not in view["review_topics"]:
        raise ValueError("草稿已发布或不属于本次会议")
    session["draft_id"] = draft
    return dict(draft_id=draft)


def action(store, member, week, data):
    """Mutate under BEGIN IMMEDIATE, including cross-process host election."""
    from .storage import ReviewConflict, utcnow

    _check(member, week)
    if not isinstance(data, dict) or any(type(data.get(key, False)) is not bool for key in ("defer", "force")):
        raise ValueError("会议操作格式无效")
    op = data.get("action")
    with store.transaction() as conn:
        from . import review_calendar
        now, at = time.time(), utcnow()
        session, host_seen = _load(conn, week)
        details = {"week": week}
        if op == "start":
            if session:
                raise ReviewConflict("已有主持人，请加入正在进行的会议")
            if conn.execute("SELECT 1 FROM live_meeting WHERE week>?", (week,)).fetchone():
                raise ReviewConflict("请刷新并打开本周议程")
            if data.get("material_week"):
                review_calendar.start(conn, week, at)
                links = review_calendar.routes(conn, data["material_week"])
                for topic in data.get("topics", ()):
                    link = links.get(str(topic), {})
                    if link.get("week", data["material_week"]) != week:
                        raise ReviewConflict("会议材料或评审归属已变化，请刷新")
            session = _start(conn, member, week, data.get("topics"))
            if data.get("material_week"):
                session["scheduled_session"] = True
            details["count"] = len(session["queue"])
        else:
            if (not session or session["session_id"] != data.get("session_id")
                    or type(data.get("revision")) is not int or session["revision"] != data["revision"]):
                raise ReviewConflict("会议进度已变化，请同步后重试")
            if op == "heartbeat":
                _heartbeat(conn, data, member, now)
                if session["host"] == member:
                    conn.execute("UPDATE live_meeting SET host_seen=?", (now,))
                    host_seen = now
                return _view(conn, member, week, session, host_seen, now)
            if op == "takeover":
                if member == session["host"] or now - host_seen < HOST_TTL:
                    raise ReviewConflict("主持人仍在线，请稍后再接管")
                details["previous_host"] = session["host"]
                session["host"] = member
            else:
                if member != session["host"]:
                    raise PermissionError("仅当前主持人可控制会议进度")
                view = _view(conn, member, week, session, host_seen, now)
                if op in ("next", "skip"):
                    details.update(_advance(conn, week, member, session, view, data, at))
                elif op == "scene":
                    if view["stale"] or view["phase"] != "discussion" or view["token"] != data.get("token"):
                        raise ReviewConflict("项目、意见或评审事项已变化，请刷新后重新核对")
                    if view["busy"]:
                        raise ReviewConflict("仍有委员在录入，请先完成或保存意见")
                    card = session["queue"][view["index"]]
                    topic = card["topic_id"]
                    info = agenda_rounds.read(conn, topic, week)
                    scene = data.get("review_scene")
                    number = execution_context.set_scene(conn, topic, week, info, scene, member, at)
                    card["number"] = number
                    details.update(topic_id=topic, review_scene=scene, number=number)
                elif op == "draft":
                    details.update(_select_draft(conn, week, session, view, data))
                elif op == "end":
                    details.update(_end(conn, week, session, view, data))
                    if session.get("scheduled_session"):
                        keep = [card["topic_id"] for card in session["completed"]
                                if card.get("defer") or card.get("skipped")]
                        keep.extend(c["topic_id"] for c in session["queue"][view["index"]:])
                        original = review_calendar.get(conn, review_calendar.EVENT+week)
                        required = set(original.get("due", keep))
                        keep = [t for t in keep if t in required or agenda_rounds.effective(conn, t, week)]
                        review_calendar.finish(conn, week, at, keep)
                else:
                    raise ValueError("无效的会议操作")
            session["revision"] += 1
        conn.execute("INSERT INTO audit_events(actor,action,target,details_json,created_at) VALUES(?,?,?,?,?)",
                     (member, "live_meeting_" + op, session["session_id"],
                      json.dumps(details, ensure_ascii=False), at))
        if op in ("start", "next", "skip", "end"):
            conn.execute("DELETE FROM live_meeting_busy")
        if op == "end":
            conn.execute("DELETE FROM live_meeting")
            session = None
        else:
            conn.execute("INSERT OR REPLACE INTO live_meeting VALUES(1,?,?,?)",
                         (week, now, json.dumps(session, ensure_ascii=False)))
        return _view(conn, member, week, session, now, now)
