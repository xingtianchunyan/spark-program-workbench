"""Beijing material weeks and committee work have different lifetimes.

Original ballots, resolutions and publications keep their (topic, week, round).
A continuation is a pointer, never a copied vote or a rewritten timestamp.
"""
from datetime import date, datetime, timedelta
import json
import re

from . import agenda_rounds, meeting_agenda
from .storage import ReviewConflict, checksum

DEFAULTS = dict(weekday=2, clock="15:00", lead=30)
RULE = "committee_calendar"
EVENT = "committee_event:"
LINKS = "committee_continuation:"
ZONE = meeting_agenda.BEIJING


def get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def put(conn, key, data):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                 (key, json.dumps(data, ensure_ascii=False, sort_keys=True)))


def earlier(week):
    return str(date.fromisoformat(week) - timedelta(days=7))


def planned(week, rule):
    day = date.fromisoformat(week)
    day += timedelta(days=(rule["weekday"] - day.isoweekday()) % 7)
    return day.isoformat() + "T" + rule["clock"]


def live_week(conn, fallback):
    row = conn.execute("SELECT week FROM live_meeting WHERE singleton=1").fetchone()
    return row[0] if row else fallback


def _cutoff(week, row):
    """An exclusive Beijing deadline. Only cancelled meetings are timed."""
    if row.get("status") != "cancelled":
        return None
    if row.get("window"):
        end = datetime.fromisoformat(row["window"]["end"]) + timedelta(minutes=1)
    else:
        # A postponed meeting can itself be cancelled after the original
        # Wednesday. Never record a closure predating that cancellation.
        start = max(week, meeting_agenda.week_start(row["cancelled_at"])) if row.get("cancelled_at") else week
        end = datetime.fromisoformat(start) + timedelta(days=7)
    return end.replace(tzinfo=ZONE)


def _now(stamp):
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("评审时间缺少时区")
    return value.astimezone(ZONE)


def closed_for(row, topic=None):
    """Ending live discussion can explicitly defer selected agenda topics.

    An asynchronous close only keeps a handoff list. It never reopens an old
    ballot. Only a real meeting's unfinished seats retain their old owner.
    """
    return row.get("status") == "finished" and not (
        topic and row.get("started_at") and not row.get("cancelled_at")
        and topic in row.get("deferred_topics", row.get("keep", ())))


def assert_open(conn, week, now=None, *, topic=None):
    """A timer is not a write barrier. Check again under the writer's lock."""
    row = get(conn, EVENT + week)
    end = _cutoff(week, row)
    if closed_for(row, topic) or (now and end and _now(now) >= end):
        raise ReviewConflict("本期评审已结束，请保留输入，到新一期核对未完成事项")


def _due(conn, now):
    # Old untagged cancellations are eligible only during the adjacent week.
    # A newly scheduled one can be recovered even after a longer outage.
    stamp = _now(now)
    previous = earlier(meeting_agenda.week_start(now))
    live = live_week(conn, "")
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'committee_event:*' ORDER BY key"):
        week, row = key[len(EVENT):], json.loads(raw)
        if week == live or (week < previous and not row.get("auto_close")):
            continue
        end = _cutoff(week, row)
        if end and stamp >= end:
            yield week, end


def close_due(store, now, read):
    """Commit once per period, including after a restart without a web client.

    Computing the preview and writing the event share the same snapshot.
    There is no meeting confirmation, publication, payment or vote write here.
    """
    with store.read_snapshot() as conn:
        if not next(_due(conn, now), None):
            return []
    closed = []
    with store.transaction() as conn:
        for week, end in list(_due(conn, now)):
            work = check_work(conn, week, read(connection=conn))
            finish(conn, week, end.isoformat(), work["keep"], automatic=True)
            store.audit_in(conn, "scheduler", "meeting_calendar_auto_finish", week,
                           dict(week=week, deadline=end.isoformat(), processed_at=now,
                                keep=work["keep"], work_version=work["work_version"]))
            closed.append(week)
    return closed


def event(conn, week, rule=None):
    rule = rule or get(conn, RULE) or DEFAULTS
    data = get(conn, EVENT + week)
    when = data.get("override") or data.get("scheduled") or planned(week, rule)
    cutoff = _cutoff(week, data)
    return dict(week=week, end=str(date.fromisoformat(week)+timedelta(days=6)),
                planned=when, status=data.get("status", "scheduled"),
                auto_finish_at=cutoff.isoformat() if cutoff else "", auto_finished=bool(data.get("auto_finished")),
                changed=bool(data.get("override")), started_at=data.get("started_at", ""),
                finished_at=data.get("finished_at", ""), window=data.get("window"), revision=checksum([week, rule, data]))


def rollover_due(conn, week):
    if get(conn, EVENT+week).get("managed"):
        return False
    previous = get(conn, EVENT+earlier(week))
    return bool(previous.get("managed") or previous.get("override") or previous.get("status"))


def view(conn, week, now):
    rule = get(conn, RULE) or DEFAULTS
    periods = [week, earlier(week)]
    for w in sorted({v["week"] for v in get(conn, LINKS+week).values() if v.get("week")}, reverse=True):
        if w not in periods:
            periods.append(w)
    # A long postponement must remain discoverable after more than one rollover.
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'committee_event:*' ORDER BY key DESC"):
        saved = json.loads(raw)
        w = key[len(EVENT):]
        if (w not in periods and w < week and saved.get("override", "")[:10] >= week
                and saved.get("status") not in ("finished", "cancelled")):
            periods.append(w)
    live = live_week(conn, "")
    if live and live not in periods:
        periods.append(live)
    stamp = datetime.fromisoformat(now.replace("Z", "+00:00")).astimezone(ZONE)
    events = [event(conn, w, rule) for w in periods]
    for e in events:
        if e["week"] == live:
            e["status"] = "live"
        elif e["status"] == "scheduled":
            delta = datetime.fromisoformat(e["planned"]).replace(tzinfo=ZONE) - stamp
            if delta.total_seconds() < 0:
                e["status"] = "overdue"
            elif rule["lead"] and delta <= timedelta(minutes=rule["lead"]):
                e["status"] = "soon"
    previous = [e for e in events[1:] if e["status"] in ("scheduled", "soon", "overdue")
                and e["changed"] and e["planned"][:10] >= week]
    return dict(week=week, rule=rule, periods=events, timezone="Asia/Shanghai", rollover_due=rollover_due(conn, week),
                meeting_week=live or (previous[0]["week"] if previous else week))


def session_summary(data):
    """Keep material dates separate from actual meeting/async timestamps."""
    def local(stamp):
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(ZONE).strftime("%Y-%m-%d %H:%M")
    start, end = data.get("started_at"), data.get("finished_at")
    if start:
        title = "会议开始于 " + local(start)
    elif data.get("cancelled_at"):
        title = "本次会议临时取消 · 异步评审"
    elif end:
        title = "异步评审"
    elif data.get("override"):
        title = "会议调整至 " + data["override"].replace("T", " ")
    else:
        return ""
    if data.get("window"):
        window = data["window"]
        title += " · 补评 " + window["start"].replace("T", " ") + " 至 " + window["end"].replace("T", " ")
    if end:
        title += " · " + ("会议结束于 " if start else "本期结束于 ") + local(end)
    dated = start or end or data.get("window") or (data.get("override") and not data.get("cancelled_at"))
    return title + ("（北京时间）" if dated else "")


def _suspended(conn, week):
    from . import review_materials
    return {topic for topic, in conn.execute("SELECT topic_id FROM agenda_rounds WHERE week=?", (week,))
            if review_materials.suspended(conn, topic, week)}


def finish(conn, week, at, keep, *, automatic=False):
    from . import review_matters
    data = get(conn, EVENT+week)
    if data.get("status") == "finished":
        return
    data.setdefault("scheduled", event(conn, week)["planned"])
    # Unresolved topics are a work list, never permission to write old ballots.
    suspended = _suspended(conn, week)
    retained = set(keep)
    pending = retained | review_matters.unfinished(conn, week) | suspended
    if data.get("started_at") and not data.get("cancelled_at"):
        data["deferred_topics"] = sorted(retained)
    data.update(status="finished", finished_at=at, keep=sorted(pending), suspended=sorted(suspended),
                auto_finished=automatic)
    review_matters.freeze(conn, week, data)
    put(conn, EVENT+week, data)


def change(conn, week, data, at, *, keep=()):
    action, target = data.get("action"), data.get("week")
    current = view(conn, week, at)
    selected = next((x for x in current["periods"] if x["week"] == target), None)
    if not selected or data.get("revision") != selected["revision"]:
        raise ReviewConflict("会议日程已变化，请刷新后核对")
    row = get(conn, EVENT+target)
    if action == "settings":
        weekday, clock, lead = data.get("weekday"), data.get("clock"), data.get("lead")
        if (type(weekday) is not int or not 1 <= weekday <= 7 or type(lead) is not int
                or not 0 <= lead <= 1440 or not isinstance(clock, str)
                or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock)):
            raise ValueError("请核对例会星期、北京时间和提醒分钟数（0 至 1440）")
        put(conn, RULE, dict(weekday=weekday, clock=clock, lead=lead))
        return
    if selected["status"] in ("live", "finished"):
        raise ReviewConflict("会议进行中或本期已结束，不能修改日程")
    assert_open(conn, target, at)
    if action == "finish":
        finish(conn, target, at, keep)
        return
    if action == "reschedule":
        override = data.get("planned")
        if not isinstance(override, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", override):
            raise ValueError("请填写会议日期和北京时间")
        try:
            when = datetime.fromisoformat(override)
        except ValueError:
            raise ValueError("会议时间无效") from None
        if when.date() < date.fromisoformat(target):
            raise ValueError("请核对原评审期和会议日期")
        row.pop("cancelled_at", None)
        row.update(override=override, status="scheduled")
    elif action == "cancel":
        row.setdefault("scheduled", selected["planned"])
        row.update(status="cancelled", cancelled_at=at, auto_close=True)
    elif action == "restore":
        for key in ("status", "scheduled", "override", "cancelled_at", "window", "window_actor", "auto_close"):
            row.pop(key, None)
    else:
        raise ValueError("未知会议安排")
    row["edited_at"] = at
    put(conn, EVENT+target, row)


def material(info):
    # A newly opened pre-review can represent an empty hash as either absent or "".
    return checksum([info.get("bucket"), info.get("floor") or 0, info.get("body") or "",
                     info.get("latest_hash") or "", info.get("execution_materials") or info.get("applicant_materials") or {}])


def same_evidence(first, second):
    """A courtesy changes the displayed floor, not the question under review.

    Never relax the exact version checks for writes. Allow continuity only
    with two complete applicant histories, including the opening post.
    """
    if material(first) == material(second):
        return True
    if first.get("bucket") != second.get("bucket") or first.get("body") != second.get("body"):
        return False
    key = "execution_materials" if first.get("bucket") == "in_progress" else "applicant_materials"
    evidence = first.get(key) or {}
    if key == "applicant_materials" and not evidence and second.get(key):
        # A pre-upgrade pending/pre-review round has only the main and latest
        # hashes. Recording a richer history on the same floors is not a new post.
        return bool(first.get("body") and first.get("latest_hash")
                    and first.get("floor") == second.get("floor")
                    and first.get("latest_hash") == second.get("latest_hash"))
    return bool(evidence.get("1") and evidence == second.get(key))


def opinion_material(info, topic, week, member, items):
    """Existing web and panel clients echo this opaque value when submitting an opinion.

    Keep the shared agenda fingerprint separate from the member-specific revision.
    Another member's ballot must not invalidate this editor.
    """
    own = meeting_agenda.own_opinion(items, member)
    parts = [topic, week, info.get("number", 1), member, own]
    if info.get("question_revision"):
        parts.append(info["question_revision"])
    return material(info) + "." + checksum(parts)


def _check_opinion_material(conn, topic, week, member, info, submitted):
    items = meeting_agenda.opinion_items(agenda_rounds.effective(conn, topic, week))
    if submitted == opinion_material(info, topic, week, member, items):
        return
    # A page already open during upgrade may have only the old material hash.
    # It must never replace an existing ballot or a carried opinion.
    if (not info.get("question_revision") and submitted in (None, "", material(info))
            and not meeting_agenda.own_opinion(items, member)):
        return
    if submitted and (not isinstance(submitted, str) or submitted.partition(".")[0] != material(info)):
        raise ReviewConflict("评审材料已更新，请核对后再提交")
    if submitted is None or submitted == "":
        raise ReviewConflict("缺少意见版本，不能覆盖已保存的意见。请保留输入，更新侧栏或到网页工作台刷新意见后核对。")
    raise ReviewConflict("本人意见或评审版本已变化，本次未提交。请保留输入，刷新意见后核对。")


def eligible(conn, topic, week, info):
    return bool(info and not agenda_rounds.closed(conn, topic, week, info)
                and not agenda_rounds.prior_publication(conn, topic, week))


def open_pre_reviews(conn, week):
    previous = earlier(week)
    period = get(conn, EVENT+previous)
    origins = get(conn, LINKS+previous)
    candidates = set(period.get("due", [])) | set(period.get("keep", [])) | {
        k for k, v in origins.items() if v.get("week")}
    for topic in sorted(candidates):
        source = origins.get(topic, {}).get("week", previous)
        owner = get(conn, EVENT+source)
        if owner.get("status") == "finished" and topic not in owner.get("keep", []):
            continue
        info = agenda_rounds.read(conn, topic, source)
        if info.get("bucket") == "pre_review" and eligible(conn, topic, source, info):
            yield topic, dict(bucket="pre_review", title=info.get("title") or "#"+topic)


def comparisons(conn, week):
    """Only original submissions count as overlap. Never infer a consensus or change the ballots."""
    prior = earlier(week)
    groups = {}
    for row in conn.execute("SELECT * FROM meeting_opinions WHERE week IN (?,?) ORDER BY topic_id,week,username",
                            (prior, week)):
        item = dict(row)
        if item["username"] in meeting_agenda.VOTING_MEMBERS and (item["decision"] or item["note"]):
            groups.setdefault(item["topic_id"], {}).setdefault(item["week"], []).append(item)
    result = []
    for topic, by_week in groups.items():
        if len(by_week) != 2:
            continue
        periods, histories = [], []
        for w in (prior, week):
            info = agenda_rounds.read(conn, topic, w)
            histories.append(info if info and (info.get("body") or info.get("latest_hash")
                             or info.get("execution_materials")) else None)
            votes = []
            for item in by_week[w]:
                if item["updated_at"] < info.get("since", ""):
                    continue
                extras = info.get("execution_ballots", {}).get(item["username"], {})
                votes.append(dict(member=item["username"], at=item["updated_at"], decision=item["decision"],
                                  budget=extras.get("budget", ""), basis=extras.get("budget_basis", "")))
            if votes:
                periods.append(dict(week=w, number=info.get("number"), floor=info.get("floor"), votes=votes))
        if len(periods) == 2:
            same = bool(all(histories) and same_evidence(*histories))
            result.append(dict(topic=topic, title=info.get("title", ""), periods=periods, same_material=same))
    return result


def capture(conn, week, agenda, *, cached_only=False):
    """Update the routing index only during explicit sync. Never backfill a historical week."""
    previous = earlier(week)
    prev = get(conn, EVENT+previous)
    if not prev.get("managed") and not prev.get("status") and not prev.get("override"):
        # Do not reinterpret last week's pre-upgrade actions on installation.
        prev = {}
    old_links = routes(conn, previous)
    current_links = get(conn, LINKS+week)
    current = get(conn, EVENT+week)
    due, roster = [], []
    updated = {}
    live = live_week(conn, "")
    for cards in agenda["items"].values():
        for card in cards:
            topic = str(card["post_id"])
            obj = agenda_rounds.read(conn, topic, week)
            if not obj:
                continue
            roster.append(topic)
            if not card.get("review_optional"):
                due.append(topic)
            prior = current_links.get(topic) or old_links.get(topic, {})
            source = prior.get("week", previous)
            if not prev and not prior.get("week"):
                continue
            if prior.get("separate") and topic in current_links:
                updated[topic] = prior
                continue
            # Preserve optional agenda seats for a delayed meeting, without
            # treating a quiet project as an overdue ballot.
            delayed = topic in prev.get("roster", ()) and (
                previous == live or (prev.get("status") == "scheduled" and prev.get("override", "")[:10] >= week))
            if (not prior.get("week") and not delayed and topic not in prev.get("due", ())
                    and topic not in prev.get("keep", ())
                    and not (not prev.get("managed") and (prev.get("status") or prev.get("override"))
                             and not card.get("review_optional"))):
                continue
            event_data = prev if source == previous else get(conn, EVENT+source)
            if closed_for(event_data, topic):
                if topic in event_data.get("keep", ()):
                    updated[topic] = _handoff(source)
                continue
            before = agenda_rounds.read(conn, topic, source)
            if not before or obj["bucket"] != before["bucket"] or not eligible(conn, topic, source, before):
                continue
            # Just after midnight the new roster may be present without any new
            # evidence. Point at the known original, without populating the new week.
            stale = cached_only and not any(obj.get(k) for k in ("body","floor","latest_hash","execution_materials"))
            if (not stale and not same_evidence(before, obj)) or obj.get("since") or (
                    prior.get("number") and prior["number"] != before["number"]):
                updated[topic] = dict(separate=True, from_week=source, reason="材料或轮次变化，请复核原期意见")
                continue
            if (conn.execute("SELECT 1 FROM meeting_opinions WHERE topic_id=? AND week=?", (topic, week)).fetchone()
                    or conn.execute("SELECT 1 FROM async_minutes WHERE topic_id=? AND week=?", (topic, week)).fetchone()
                    or next(agenda_rounds.decision_drafts(conn, week, topic), None)):
                updated[topic] = dict(separate=True, from_week=source, reason="两期已有记录，请核对，未合并")
                continue
            if event_data.get("window") and (source != previous or not prior.get("week")):
                # Custom windows require full evidence checks, even for apparently identical cards.
                continue
            updated[topic] = dict(week=source, number=before["number"], signature=material(before),
                                  observed=material(obj), cached_only=stale,
                                  optional=bool(card.get("review_optional") and topic not in event_data.get("due", ())))
    if current_links != updated:
        put(conn, LINKS+week, updated)
    if current.get("status") != "finished":
        current.update(managed=True, due=sorted(due), roster=sorted(roster))
        put(conn, EVENT+week, current)


def _handoff(week):
    return dict(from_week=week, separate=True, reason="原期评审已结束，未完成事项转入本期，请核对原意见")


def routes(conn, week):
    """Resolve publication and completion changes even between forum synchronizations."""
    links = get(conn, LINKS+week)
    result = {}
    for topic, link in links.items():
        source = link.get("week")
        if not source:
            result[topic] = link
            continue
        period = get(conn, EVENT+source)
        if closed_for(period, topic):
            if topic in period.get("keep", ()):
                result[topic] = _handoff(source)
            continue
        info = agenda_rounds.read(conn, topic, source)
        latest = agenda_rounds.read(conn, topic, week)
        if (link["signature"] == material(info) and link.get("observed", link["signature"]) == material(latest)
                and not latest.get("since") and eligible(conn, topic, week, latest)
                and info.get("number") == link["number"] and eligible(conn, topic, source, info)):
            result[topic] = link
    from .review_reconcile import apply_routes
    apply_routes(conn,week,result)
    # A manual or windowed association remains in the original minutes.
    # Its linkage cannot turn a finished period back into a ballot target.
    for topic, link in list(result.items()):
        owner = link.get("week")
        if owner and closed_for(get(conn, EVENT+owner), topic):
            result[topic] = _handoff(owner)
    prior = earlier(week)
    period = get(conn, EVENT+prior)
    if period.get("status") == "finished":
        for topic in period.get("keep", ()):
            if closed_for(period, topic):
                result.setdefault(topic, _handoff(prior))
    return result


def input_routes(conn, week, now=None):
    from . import review_window, storage
    return review_window.submission_routes(conn, week, routes(conn, week), now or storage.utcnow())


def attach(conn, agenda, now=None):
    week = agenda["week"]
    links = input_routes(conn, week, now)
    for group in agenda["items"].values():
        for card in group:
            key = str(card["post_id"])
            link = links.get(key, {})
            if link.get("week"):
                card.update(review_week=link["week"], review_optional=link.get("optional", False),
                            agenda_label=("归并待复核" if link.get("review_required") else "已归并至原期") if link.get("reconciled") else "原期可选评审" if link.get("optional") else "上期待补评", agenda_hint=" · ".join(filter(None, (
                                "继续原期事项", link["week"], "本期尚未同步新材料" if link.get("cached_only") else "",
                                card.get("agenda_label"), card.get("agenda_hint")))))
            elif link.get("reason"):
                card.update(review_change=link["reason"], previous_week=link["from_week"])
    return agenda


def validate_target(conn, topic, current, requested, data, now=None, *, member=None):
    """A stale UI must never write through to a different round or end a later one."""
    from . import review_window, storage
    now = now or storage.utcnow()
    assert_open(conn, requested, now, topic=topic)
    link = input_routes(conn, current, now).get(topic, {})
    owner = link.get("week", current)
    info = agenda_rounds.read(conn, topic, requested)
    # Historical pre-round notes have no seat but still require the member's revision.
    pre_round = (requested < current and owner == current and not data.get("number")
                 and (member is not None or not data.get("material")) and not info
                 and not agenda_rounds.read(conn, topic, current)
                 and conn.execute("SELECT 1 FROM meeting_opinions WHERE week=? AND topic_id=?",
                                  (requested, topic)).fetchone())
    if requested != owner and not pre_round:
        raise ReviewConflict("评审归属或材料已变化，请保留输入并重新核对原期")
    if member is not None:
        _check_opinion_material(conn, topic, requested, member, info, data.get("material"))
    elif data.get("material") and data["material"] != material(info):
        raise ReviewConflict("评审材料已更新，请核对后再提交")
    if pre_round:
        return
    if requested != current and (data.get("number") != info.get("number") or not info):
        raise ReviewConflict("原期评审轮次已变化，请刷新")
    if agenda_rounds.prior_publication(conn, topic, requested):
        raise ReviewConflict("申请已公开回复，请刷新后核对")
    if requested == current:
        review_window.begin_independent(conn, current, topic, now)


def start(conn, week, now):
    if live_week(conn, ""):
        raise ReviewConflict("已有进行中的会议，请先结束原会议")
    data = get(conn, EVENT+week)
    if data.get("status") in ("cancelled", "finished"):
        raise ReviewConflict("本期会议已取消或已结束，请先核对日程")
    data.update(started_at=now, scheduled=event(conn, week)["planned"])
    put(conn, EVENT+week, data)


def check_work(conn, week, records):
    from . import minutes_edit, minutes_view, review_matters
    if not isinstance(week, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", week):
        raise ValueError("请指定有效的评审期")
    weeks = records.get("weeks")
    if weeks is None:
        weeks = minutes_view.build(records["meetings"], records["records"], memos=minutes_edit.memos(conn))
        records["weeks"] = weeks
    items = next((w["rows"] for w in weeks if w["week"] == week), [])
    items = [r for r in items if r.get("topic_id") and not r["past_round"] and not r.get("continuation_week")]
    suspended = _suspended(conn, week)
    extra = review_matters.unfinished(conn, week) | suspended
    # A pre-review can be on the roster before anyone has created a minutes
    # row. Carry its topic once, without copying old votes to a new period.
    untallied = set(get(conn, EVENT+week).get("due", ())) - {
        r["topic_id"] for w in weeks if w["week"] == week for r in w["rows"] if not r["past_round"]}
    for topic in untallied:
        info = agenda_rounds.read(conn, topic, week)
        if info.get("bucket") == "pre_review" and eligible(conn, topic, week, info):
            extra.add(topic)
    pending, settled, waiting = set(extra), 0, 0
    for r in items:
        if r["topic_id"] in extra:
            continue
        if r.get("status") in ("等待补充材料", "本周无更新", "无需回复", "等待更新"):
            waiting += 1
        elif (r.get("status") in ("已发布", "此前已发布", "已结项", "已拒绝", "已关闭", "已起草", "已关停")
              or (r.get("decision") and r.get("status") != "待核对")):
            settled += 1
        elif r["status"] != "沿用" or r.get("needs_reply"):
            pending.add(r["topic_id"])
        else:
            waiting += 1
    matters = [tuple(r) for r in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
                                              (review_matters.PREFIX + week + ":*",))]
    titles = {r["topic_id"]: r.get("project", "") for r in items}
    version = checksum([[(r["key"], r["revision"]) for r in items], matters, sorted(pending), sorted(suspended)])
    return dict(total=settled+waiting+len(pending), settled=settled, waiting=waiting, keep=sorted(pending),
                carry_titles=[titles.get(t) or "#" + t for t in sorted(pending)],
                work_version=version)


def meeting_topics(agenda, week):
    return [str(card["post_id"]) for group in agenda["items"].values() for card in group
            if card.get("review_week", agenda["week"]) == week]
