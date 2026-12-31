"""Read-only committee cards. Browsing a topic never joins or moves a meeting."""
from __future__ import annotations

import json
import re

from . import (agenda_rounds, committee_contract, execution_context, execution_funds, legacy,
               live_meeting, meeting_agenda, project_focus, topic_titles)

_TOPIC = re.compile(r"[1-9][0-9]{0,14}")
_BUCKETS = live_meeting.BUCKETS


def topic_key(query):
    values = query.get("topic_id", [])
    if len(values) != 1 or not _TOPIC.fullmatch(values[0]):
        raise ValueError("请指定一个有效的 Talk 主题编号")
    return values[0]


def choices(topics, rounds, cached, weekly):
    """Meeting order first, then the non-voting and quiet cards within each column."""
    rows = {}
    def offer(value, data, phase):
        topic = str(value)
        if not _TOPIC.fullmatch(topic):
            return
        info = rounds.get(topic, {})
        bucket = info.get("bucket") or phase
        if bucket not in _BUCKETS:
            return
        title = (topic_titles.usable_title(data.get("title"), topic) or
                 topic_titles.usable_title(info.get("title"), topic))
        if topic not in rows:
            rows[topic] = dict(topic_id=topic, bucket=bucket, title=title or "#" + topic)
        elif title and not topic_titles.usable_title(rows[topic]["title"], topic):
            rows[topic]["title"] = title

    for topic in topics:
        offer(topic, {}, "")
    for bucket in _BUCKETS:
        for item in (cached.get("items") or {}).get(bucket) or ():
            offer(item.get("post_id"), item, bucket)
    for row in weekly:
        offer(row.get("topic_id"), row, row.get("bucket"))
    for topic, info in rounds.items():
        offer(topic, info, info.get("bucket"))
    return [row for bucket in _BUCKETS for row in rows.values() if row["bucket"] == bucket]


def remember_posts(conn, refreshed, *, snapshots=None):
    """Keep at most the main post and last applicant post per topic across restarts."""
    stamp = refreshed.get("updated_at")
    if not stamp:
        return
    if snapshots is None:
        snapshots = legacy.applicant_snapshot()
    # A failed topic can be represented by its previous card so that the page
    # stays usable. Never stamp that old card as a newer observation.
    from . import forum_intake, review_calendar
    failed = set(refreshed.get("failed_topics", ()))
    for topic in failed:
        review_calendar.put(conn, forum_intake.REVIEW_FAILURE + topic,
                            dict(at=stamp, reason="跟帖未完整获取，请更新本项目重试"))
    for topic, signal in (refreshed.get("applicant_updates") or {}).items():
        if topic in failed or signal.get("bucket") not in _BUCKETS or not _TOPIC.fullmatch(topic):
            continue
        floor = signal.get("latest_op_floor")
        posts = {post["floor"]: post["text"][:24000] for post in snapshots.get(topic, ())
                 if post.get("floor") in (1, floor)}
        if not posts.get(1) or floor not in posts:
            continue
        observed = refreshed.get("topic_at", {}).get(topic, stamp)
        value = dict(at=observed, floor=floor, body=posts[1], update=posts[floor] if floor != 1 else "",
                     body_hash=signal.get("body_hash"), latest_hash=signal.get("latest_hash"))
        conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)",
                     ("panel_posts:" + topic, json.dumps(value, ensure_ascii=False)))


def _cached_posts(conn, topic, info, floor):
    row = conn.execute("SELECT value FROM meta WHERE key=?", ("panel_posts:" + topic,)).fetchone()
    if not row:
        return {}
    data = json.loads(row[0])
    if (floor and data["floor"] != floor or
            info.get("body") and info["body"] != data.get("body_hash") or
            info.get("latest_hash") and info["latest_hash"] != data.get("latest_hash")):
        return {}
    return data


def _opinions(items):
    return [{key: item[key] for key in ("username", "decision", "note", "updated_at", "origin_week",
                                         "review_scene", "budget", "budget_basis", "counted_as") if key in item}
            for item in meeting_agenda.opinion_items(items)]


def _history(row):
    # Project only what is displayed. Do not ship draft bodies, private memos,
    # prompts, approval evidence, raw tracking data or other projects' records.
    def join(*values):
        return " · ".join(str(v) for v in values if v not in (None, ""))

    def notes(items):
        return "\n".join(join(o.get("username"), o.get("decision"), o.get("budget"), o.get("note"))
                         for o in items or ())

    project = row.get("project") or {}
    lines = [project.get("current_status")]
    for key, label in (("proposed_amount", "拟资助金额"), ("actual_amount", "实际资助金额")):
        if project.get(key) is not None:
            lines.append(join(label, project[key], project.get(key + "_source")))
    if row.get("origin_week"):
        lines.append(join("沿用", row["origin_week"]))
    lines.extend(row.get("alerts") or ())
    lines.append(row.get("warning"))
    for previous in row.get("past_rounds") or ():
        lines.extend((join("第 " + str(previous.get("number", "")) + " 轮", previous.get("reason")),
                      notes(previous.get("items"))))
    for entry in reversed(row.get("history") or []):
        lines.append(join("线上评审", entry.get("outcome"), entry.get("summary")))
        lines.append(notes(entry.get("opinions")))
    lines.append(notes(row.get("opinions")))
    formal = row.get("formal") or []
    for res in formal:
        lines.append(join(res.get("date"), "会议决议", res.get("outcome"), res.get("budget"),
                          res.get("note") if res.get("outcome") != "暂无沟通" else ""))
    for draft in row.get("drafts") or ():
        lines.append(join("回复 #" + str(draft.get("number", "")),
                          f"已发布至第 {draft['floor']} 楼" if draft.get("floor") else "已起草"))
    for item in row.get("publications") or ():
        lines.append(join(item.get("date"), f"第 {item['floor']} 楼已发布"))
    decision = "、".join(dict.fromkeys(v["outcome"] for v in formal if v.get("outcome")))
    return dict(week=row["week"], outcome=decision or row.get("outcome") or "",
                text="\n\n".join(dict.fromkeys(line for line in lines if line)))


def _weekly(row, topic):
    entries = []
    for entry in row.get("entries") or ():
        if str(entry.get("topic_id") or topic) != topic:
            continue
        links = []
        for link in entry.get("links") or ():
            if str(link.get("topic_id") or topic) != topic:
                continue
            floor = str(link.get("floor") or "1")
            if _TOPIC.fullmatch(floor):
                links.append(dict(floor=int(floor)))
        entries.append(dict(summary=entry.get("summary") or "", links=links))
    return dict(entries=entries)


def detail(conn, *, topic, member, week, cached, board, weekly, pre_reviews, records, meetings, structured=False):
    """Use exact Talk IDs and cached committee evidence only. Never fetch arbitrary URLs."""
    current = [(phase, c) for phase, cards in (cached.get("items") or {}).items()
               if phase in _BUCKETS for c in cards if str(c.get("post_id")) == topic]
    phase, card = current[0] if current else ("", {})
    project = next((p for p in legacy._all_cached_posts(board) if str(p.get("id")) == topic), {})
    weekly_row = next((r for r in weekly if str(r.get("topic_id")) == topic and r.get("bucket") in _BUCKETS), {})
    record_rows = [row for row in records if row["topic_id"] == topic and row["week"] <= week]
    reviews = {r["week"]: r for r in pre_reviews if str(r["topic_id"]) == topic and r["week"] <= week}
    info = agenda_rounds.read(conn, topic, week) or {}
    latest = record_rows[0] if record_rows else {}
    historical = conn.execute("SELECT week FROM agenda_rounds WHERE topic_id=? AND week<=? "
                              "ORDER BY week DESC LIMIT 1", (topic, week)).fetchone()
    if not (current or project or weekly_row or reviews or record_rows or historical):
        return None
    is_current = bool(current or weekly_row or info.get("bucket") in _BUCKETS
                      or latest.get("week") == week and latest.get("roster"))
    when = week if is_current else max(latest.get("week", ""), max(reviews, default=""),
                                       historical[0] if historical else "") or week
    cached_only = False
    if is_current:
        from . import review_calendar
        route = review_calendar.input_routes(conn, week).get(topic, {})
        when = route.get("week", week)
        cached_only = structured and when != week and route.get("cached_only", False)
    if when != week:
        info = agenda_rounds.read(conn, topic, when) or {}
    pre = reviews.get(when) or reviews.get(info.get("pre_week"))
    if pre and pre.get("created_at", "") < info.get("since", ""):
        pre = None
    if pre:
        pre = {k: pre.get(k) or "" for k in ("outcome", "reason", "analysis", "week", "source")}
        pre["archived"] = True
    bucket = (info.get("bucket") or phase or weekly_row.get("bucket") or latest.get("phase")
              or ("pre_review" if pre else ""))
    signal = (cached.get("applicant_updates") or {}).get(topic) or {}
    post = ((board.get("topic_text_cache") or {}).get(topic) or {}).get("value") or {}
    if not isinstance(post, dict) or str(post.get("id", topic)) != topic:
        post = {}
    sources = (card, project, signal, weekly_row, info, post, latest, reviews.get(when) or {})
    title = next((t for s in sources if (t := topic_titles.usable_title(s.get("title"), topic))), "#" + topic)
    author = next((s.get("author") or s.get("original_poster_username") for s in sources
                   if s.get("author") or s.get("original_poster_username")), "")
    # The regular card contains only a short preview. Never mix two topic revisions.
    # Before the first sync of a new week, use only the owner's matching revision.
    if cached_only:
        card, signal, post, project = {}, {}, {}, {}
    snapshot = [] if cached_only else legacy.applicant_snapshot().get(topic) or []
    by_floor = {item["floor"]: item["text"] for item in snapshot}
    floor = card.get("latest_op_floor") or signal.get("latest_op_floor") or info.get("floor")
    saved = {} if by_floor else _cached_posts(conn, topic, info, floor)
    floor = floor or saved.get("floor")
    body = by_floor.get(1) or saved.get("body") or post.get("content") or project.get("content") or ""
    update = by_floor.get(floor) or saved.get("update") or card.get("latest_op_content") or ""
    warning = info.get("warning", "")
    if saved:
        warning = " · ".join(filter(None, (warning, "上次同步 " + saved["at"].replace("T", " "))))
    opinions = _opinions(agenda_rounds.effective(conn, topic, when))
    report = _weekly(weekly_row, topic)
    summary = "\n".join(item["summary"] for item in report["entries"] if item["summary"])
    result = dict(topic_id=topic, title=title, member=member, week=when, archived=not is_current,
                  bucket=bucket, author=author, body=body, floor=floor, update=update,
                  number=info.get("number") or latest.get("round_number") or 1,
                  summary=summary or card.get("ai_summary") or "", weekly=report, pre_review=pre,
                  overdue_7d=bool(card.get("overdue_7d")), warning=warning,
                  opinions=opinions, history=[_history(row) for row in record_rows],
                  closed=bool(info and agenda_rounds.closed(conn, topic, when, info)),
                  **meeting_agenda.ballot_summary(opinions))
    if is_current and when != week:
        result["material_week"] = week
    ledger = None
    if bucket == "in_progress" and is_current:
        ledger = execution_funds.overview(conn, topic, week=when, round_number=result["number"], meetings=meetings)
        result["execution"] = execution_context.describe(
            conn, topic, when, meetings=meetings, overview=ledger, current_week=week)
    if structured:
        # The legacy number falls back to 1 even without a synchronized round.
        result["round_number"] = info.get("number")
        if ledger and not result["round_number"]:
            ledger = dict(ledger, approved_ckb="")
        result["funds"] = committee_contract.funding(ledger)
    result["focus"] = project_focus.build(conn, result, ledger, stale=cached_only or card.get("stale"),
                                          structured=structured)
    return result


with_agreement = project_focus.with_agreement
