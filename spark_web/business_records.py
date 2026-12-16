"""Weekly records. Keep async decisions separate from manually edited resolutions."""
from collections import defaultdict
from contextlib import nullcontext
import hashlib
import json
import re

from . import agenda_rounds, live_meeting, weekly_minutes
from .meeting_agenda import opinion_snapshot, week_start, VOTING_MEMBERS
from .meeting_drafts import _topic_id
from .review_basis import clean_basis_markers


def snapshot(conn, topic, week):
    rows = agenda_rounds.effective(conn,topic,week)
    return opinion_snapshot(week, rows)


def record(conn, topic, week, at, title="", basis=None):
    """Append on actual changes, in the same transaction as the vote or draft."""
    info = agenda_rounds.read(conn, topic, week)
    title = info.get("title") or title
    previous = weekly_minutes.latest(conn, topic, week)
    context = (basis or {}).get("draft_context") or {}
    formal = (context.get("committee_opinions") or {}).get("formal_review")
    if not (previous or title or formal):
        return
    current = snapshot(conn, topic, week)
    if not current or all(i.get("origin_week") for i in current["items"]):
        return
    outcome = current["decision"] if current["confirmed_majority"] else ""
    if formal:
        outcome = context["committee_opinions"]["decision"]
    summary = clean_basis_markers(context.get("minutes_summary") or "")
    resolution = None if live_meeting.pending(conn, topic, week) else weekly_minutes.automatic(topic, info, current)
    if resolution and outcome == current["decision"]:
        current["resolution"] = resolution
        outcome = resolution["decision"]
        summary = summary or resolution["note"]
    elif info and outcome and not formal:
        current["requires_discussion"] = True
        summary = "仅记录委员表态方向，待会议核对具体结论。"
    if previous and previous["fingerprint"] == current["fingerprint"]:
        earlier = json.loads(previous["opinions"])
        # A draft's internal summary must never override a host confirmation.
        if earlier.get("confirmed_by"):
            return
        if not formal and earlier.get("resolution") == current.get("resolution"):
            return
        if not formal:
            summary = previous["summary"] or summary
        if (previous["outcome"] == outcome and (not summary or previous["summary"] == summary)
                and earlier.get("resolution") == current.get("resolution")):
            return
    if not outcome and not previous:
        return
    conn.execute("""INSERT INTO async_minutes
        (topic_id,week,title,at,fingerprint,outcome,summary,opinions) VALUES(?,?,?,?,?,?,?,?)""",
        (topic, week, title or (previous["title"] if previous else topic), at, current["fingerprint"],
         outcome, summary, json.dumps(current, ensure_ascii=False)))


def take_minutes(plan, content):
    """Only explicitly delimited internal notes may be archived. Never publish a broken block."""
    if not re.search(r"\[+\s*/?\s*minutes\b", content, re.I):
        return content
    if not (plan.get("writing") or {}).get("archive"):
        raise ValueError("意外的内部纪要标记，未保存到草稿")
    match = re.search(r"(?is)\[\[minutes\]\](.*?)\[\[/minutes\]\]", content)
    if not match:
        raise ValueError("内部纪要标记不完整，未保存到草稿")
    body = (content[:match.start()] + content[match.end():]).strip()
    if not body or re.search(r"\[+\s*/?\s*minutes\b", body, re.I):
        raise ValueError("纪要与公开回复未正确分隔")
    note = clean_basis_markers(match[1]).strip()
    if note:
        plan["draft_basis"]["draft_context"]["minutes_summary"] = note[:1200]
    return body


def meeting_topic(resolution):
    return _topic_id(resolution.get("main_post_url"))


def date_week(value):
    try:
        return week_start(str(value))
    except (ValueError, TypeError, OverflowError):
        return ""


def decision_fields(res):
    # Links, titles and presentation edits do not change the actual resolution.
    return tuple(" ".join(str(res.get(k) or "").split()) for k in ("decision","round","budget","note"))


def project(store, meetings, pre_reviews=(), tracking=None, *, connection=None):
    """One read snapshot, no writes on page load. Historical records need no data rewrite."""
    groups = {}
    def group(week, topic, title=""):
        key = (week, str(topic))
        if key not in groups:
            groups[key] = dict(week=week, topic_id=str(topic), title="", history=[], drafts=[],
                               publications=[], alerts=[], tasks=[], formal=[], outcome="", votes={})
        row = groups[key]
        row["title"] = row["title"] or title
        return row

    titles = {(p["week"], str(p["topic_id"])): p.get("title") for p in pre_reviews}
    by_week = defaultdict(list)
    resolutions = {}
    meetings[:] = [m for m in meetings if not m.get("automatic")]
    for meeting in meetings:
        meeting.pop("async_entries", None)
        week = date_week(meeting.get("date"))
        if not week:
            continue
        by_week[week].append(meeting)
        for index, res in enumerate(meeting.get("resolutions") or []):
            topic = meeting_topic(res)
            if not topic:
                continue
            row = group(week, topic, res.get("project"))
            row["formal"].append(dict(date=meeting["date"], outcome=res.get("decision"), note=res.get("note"),
                                      budget=res.get("budget"), meeting_id=meeting["id"]))
            resolutions[(str(meeting["id"]), index)] = decision_fields(res)
    with (nullcontext(connection) if connection is not None else store.read_snapshot()) as conn:
        generated = {}
        for when, entries in weekly_minutes.by_week(conn).items():
            generated[when] = weekly_minutes.build(when, entries)
            meetings.append(generated[when])
            by_week[when].append(generated[when])
            for res in entries:
                row = group(when, meeting_topic(res), res["project"])
                row["weekly_resolution"] = res
        done = {r["key"] for r in conn.execute("SELECT key FROM meta WHERE key GLOB 'record_done:*'")}
        opinions = defaultdict(list)
        for r in conn.execute("SELECT * FROM meeting_opinions ORDER BY username"):
            item = dict(r)
            opinions[(item.pop("week"), item.pop("topic_id"))].append(item)
        for cycle in conn.execute("SELECT * FROM agenda_rounds"):
            key = (cycle["week"],cycle["topic_id"])
            info = json.loads(cycle["data"])
            effective = agenda_rounds.merge(info,opinions.get(key,[]))
            if effective or info.get("since") or info["past"] or info.get("warning") or info.get("pre_week"):
                row = group(*key,info["title"])
                row.update(phase=info["bucket"],current_floor=info.get("floor"),past_rounds=info["past"],round_number=info["number"],
                           pre_week=info.get("pre_week",""),warning=info.get("warning",""),
                           since=info.get("since",""))
                opinions[key] = effective
                if (info.get("carried_resolution") and not info.get("warning") and effective
                        and all(i.get("origin_week") for i in effective)):
                    row["origin_week"] = info["parent"]
                    row["carried_resolution"] = info["carried_resolution"]
        for r in conn.execute("SELECT * FROM async_minutes ORDER BY id"):
            row = group(r["week"], r["topic_id"], r["title"])
            saved = json.loads(r["opinions"])
            row["requires_discussion"] = bool(saved.get("requires_discussion"))
            row["history"].append(dict(at=r["at"], outcome=r["outcome"], summary=clean_basis_markers(r["summary"] or ""),
                                       opinions=saved["items"]))
            row["outcome"] = r["outcome"]
        latest, outcomes = {}, {}
        for key, items in opinions.items():
            op = opinion_snapshot(key[0], items)
            if not op:
                continue
            outcomes[key] = op["decision"] if op["confirmed_majority"] else ""
            latest[key] = op["fingerprint"]
            row = group(*key, titles.get(key))
            row.update(votes=op["votes"], leaning_votes=op["leaning_votes"], opinions=op["items"],
                       majority=outcomes[key])
            if row.get("carried_resolution") and not row["history"]:
                prior = row["carried_resolution"]
                row["outcome"] = row["carried_outcome"] = prior["decision"]
                detail = " · ".join(filter(None, [prior.get("budget") and prior["budget"]+" USD", prior.get("note")]))
                row["history"].append(dict(at=max(i["updated_at"] for i in items),
                    outcome=prior["decision"], opinions=op["items"],
                    summary=f"沿用 {row['origin_week']} 周决议" + (" · "+detail if detail else "")))
            if (key in titles or row.get("phase")) and any(not i.get("origin_week") for i in items) and op["confirmed_majority"] and not row["history"]:
                row["outcome"] = op["decision"]
                row["history"].append(dict(at=max(i["updated_at"] for i in items),
                                           outcome=op["decision"], opinions=op["items"], summary=""))
        pending = defaultdict(list)
        for c in conn.execute("""SELECT draft_id,id,updated_at,handled_at FROM review_draft_comments
                WHERE deleted_at IS NULL AND applied_text IS NULL AND superseded_by IS NULL
                AND COALESCE(disposition,'') NOT IN ('不采纳','已被替代')"""):
            pending[c["draft_id"]].append(tuple(c))
        completed = defaultdict(set)
        for r in conn.execute("""SELECT r.draft_id,lower(CASE WHEN u.username IS NULL THEN r.username
                ELSE u.forum_username END) AS member FROM review_draft_reviews r
                LEFT JOIN users u ON u.username=r.username WHERE r.decision IS NOT NULL"""):
            if r["member"] in VOTING_MEMBERS:
                completed[r["draft_id"]].add(r["member"])
        for draft in conn.execute("""SELECT id,topic_id,title,reply_week,reply_number,basis_json,
                published_floor,published_at,decision_ack,edited_at,created_at,
                round_base IS NOT NULL AND round_base<>draft_content AS modified FROM review_drafts ORDER BY id"""):
            topic, week = draft["topic_id"], draft["reply_week"]
            if not topic.isdigit() or not week:
                continue
            row = group(week, topic, draft["title"])
            try:
                basis = json.loads(draft["basis_json"] or "{}")
            except ValueError:
                basis = {}
            if not isinstance(basis, dict):
                basis = {}
            op = basis.get("committee_opinions") or {}
            ctx = basis.get("draft_context") or {}
            formal = (ctx.get("committee_opinions") or {}).get("formal_review")
            if formal and not row["history"] and op and row.get("phase","pre_review")=="pre_review":
                old = ctx["committee_opinions"]["decision"]
                row["history"].append(dict(at=max((i.get("updated_at","") for i in op["items"]),default=""),
                                           outcome=old, summary=clean_basis_markers(ctx.get("minutes_summary") or ""), opinions=op["items"]))
                row["outcome"] = old if op.get("fingerprint") == latest.get((week,topic)) else ""
            reasons, notices = [], []
            outcome = outcomes.get((week, topic), "")
            original = op.get("decision") or (ctx.get("committee_opinions") or {}).get("decision")
            if op and op.get("fingerprint") != latest.get((week,topic)):
                if outcome and outcome == original:
                    notices.append("评审意见有更新，决议方向未变")
                else:
                    reasons.append("评审决议已变化")
            linked = None
            if basis.get("resolution") and basis.get("meeting_id"):
                key = (str(basis["meeting_id"]), basis.get("resolution_index"))
                # Other topics may be withdrawn and shift a weekly list index.
                if key[0] == "async-" + week:
                    res = row.get("weekly_resolution")
                    linked = decision_fields(res) if res else None
                else:
                    linked = resolutions.get(key)
                if linked != decision_fields(basis["resolution"]):
                    reasons.append("会议决议已变化")
            automatic = basis.get("meeting_id") == "async-" + week
            formal_state = [decision_fields({"decision":f["outcome"],"budget":f["budget"],"note":f["note"]})
                            for f in row["formal"]] if formal or automatic else []
            if any(f[0]!=original or f[2] or f[3] for f in formal_state):
                reasons.append("已有正式会议记录，请核对")
            stamp = hashlib.sha256(json.dumps([outcome if op else None,linked,formal_state]).encode()).hexdigest()
            if draft["decision_ack"]:
                reasons = [] if draft["decision_ack"] == stamp else ["决议与本轮提交时不一致"]
            floor = draft["published_floor"]
            if reasons:
                row["alerts"].append("回复 #{} · {}{}".format(draft["reply_number"],"、".join(reasons),
                                     "，已发布请检查是否需更正" if floor else "，发布前请复核"))
            comments = pending[draft["id"]]
            entry = dict(id=draft["id"], created_at=draft["created_at"], number=draft["reply_number"], floor=floor, reasons=reasons,
                         notices=notices, decision_stamp=stamp, count=len(completed[draft["id"]]),
                         modified=bool(draft["modified"]), unresolved=len(comments),
                         activity=hashlib.sha256(str((comments,draft["edited_at"])).encode()).hexdigest())
            row["drafts"].append(entry)
            if floor:
                actual = date_week(draft["published_at"]) or week
                pub = dict(floor=floor, date=draft["published_at"], reply_week=week)
                row["publications"].append(pub)
                if actual != week:
                    group(actual, topic, draft["title"])["publications"].append(pub)
        floors = {r["topic_id"]:json.loads(r["floors"]) for r in conn.execute("SELECT * FROM applicant_floors")}
    last = {}
    for row in groups.values():
        topic = row["topic_id"]
        for pub in row["publications"]:
            if topic not in last or (pub["floor"], row["week"]) > (last[topic][0],last[topic][1]["week"]):
                last[topic] = (pub["floor"], row)
    for topic, (floor, row) in last.items():
        row["new_floors"] = [n for n in floors.get(topic,[]) if n > floor]
    for row in groups.values():
        row["title"] = row["title"] or "#" + row["topic_id"]
        if row["history"]:
            if not row["outcome"] and not row.get("past_rounds"):
                row["alerts"].append("原决议已失效，待复核")
            if row.get("requires_discussion") and not row["formal"]:
                row["alerts"].append("本轮表态待会议确认")
            if not row.get("origin_week") and not row.get("weekly_resolution") and row["outcome"] == "通过" and any(re.search(r"条件|预算|比例|分期|金额", i["note"])
                                               for i in row.get("opinions", [])):
                row["alerts"].append("请核对资助条件及预算，表态不代表付款")
            row["summary"] = row["history"][-1]["summary"]
            if not by_week[row["week"]] or row.get("origin_week") and row["week"] not in generated:
                auto = weekly_minutes.build(row["week"], [])
                meetings.append(auto)
                by_week[row["week"]].append(auto)
                generated[row["week"]] = auto
            target = generated.get(row["week"]) or next((m for m in by_week[row["week"]] if any(meeting_topic(r)==row["topic_id"]
                           for r in (m.get("resolutions") or []))), by_week[row["week"]][0])
            target.setdefault("async_entries", []).append(row)
        # Do not generate retrospective follow-ups from imported meeting minutes.
        active = row["week"] >= "2026-12-09"
        if row["alerts"] and (active or row["drafts"]):
            row["tasks"].append("复核决议与回复")
        if row.get("new_floors"):
            row["tasks"].append("核对申请人新增回复")
        for item in (row["formal"] if active else []):
            note = str(item["note"] or "")
            if item["outcome"] == "完成":
                row["tasks"].append("核对结项记录及 Notion")
            if re.search(r"(批准|同意|安排).{0,12}(拨付|打款|支付|拨款)", note) and not re.search("已付|已打款|已支付|暂不|不同意", note):
                row["tasks"].append("跟进付款并核对交易")
            if re.search(r"(请|要求|等待).{0,12}(提交|补充|提供)", note) and not row.get("new_floors"):
                row["tasks"].append("跟踪申请人补充材料")
        no_reply = any(re.search(r"无需回复|不回复|暂无沟通|暂不回复", str(f.get("note") or ""))
                       for f in [*row["formal"], row.get("weekly_resolution") or {}])
        if (active and not row.get("origin_week") and (row["formal"] or
                row["outcome"] and not row.get("requires_discussion") and not row.get("warning"))
                and not row["drafts"] and not no_reply):
            row["tasks"].append("起草正式回复")
        for draft in row["drafts"]:
            if draft["floor"]:
                continue
            label = "回复 #"+str(draft["number"])
            if draft["unresolved"]:
                row["tasks"].append(f"{label} · {draft['unresolved']} 条批注待处理")
            if draft["modified"]:
                row["tasks"].append(label+" · 修改待提交新一轮审阅")
    projects = {str(p.get("topic_id")):p for p in (tracking or {}).get("projects",[]) if isinstance(p,dict)}
    for row in groups.values():
        info = projects.get(row["topic_id"], {})
        row["project"] = {k: info[k] for k in ("current_status","proposed_amount","actual_amount",
                          "proposed_amount_source","actual_amount_source") if info.get(k) not in (None,"")}
        row["tasks"] = list(dict.fromkeys(row["tasks"]))
        row["task_keys"] = {}
        for task in row["tasks"]:
            payload = [row["topic_id"],row["week"],task,row["formal"],row.get("new_floors"),
                       latest.get((row["week"],row["topic_id"])),row["drafts"]]
            key = "record_done:" + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            if key not in done:
                row["task_keys"][task] = key
        row["tasks"] = list(row["task_keys"])
    return sorted(groups.values(), key=lambda x:x["week"], reverse=True)
