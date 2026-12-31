"""Association of adjacent review periods after explicit item or date selection, without migrating any ballots.

A link freezes only the incoming submissions from the later round. Original rows,
dates, draft references and funding decisions remain at their original addresses.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from . import agenda_rounds, meeting_agenda, notice_scope, review_calendar as calendar
from .storage import ReviewConflict, checksum

_PREFIX = "review_pair:"


def _key(topic, later):
    return _PREFIX + later + ":" + topic


def _entries(conn):
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ?", (_PREFIX + "*",)):
        yield key.split(":")[-1], json.loads(raw)


def _same_round(info, marker):
    return bool(info and marker == [info.get("bucket"), info.get("number"), info.get("since", "")])


def _marker(info):
    return [info.get("bucket"), info.get("number"), info.get("since", "")]


def _stamp(vote):
    return datetime.fromisoformat(vote["updated_at"].replace("Z", "+00:00")).timestamp()


def combine(original, supplement):
    # Deliberately keep the entire latest ballot together. Never supply another
    # member's amount when a later vote has no amount of its own.
    people = {item["username"]: dict(item) for item in original}
    for item in supplement:
        previous = people.get(item["username"])
        if not previous or _stamp(item) > _stamp(previous):
            people[item["username"]] = dict(item)
    return [people[k] for k in sorted(people)]


def projected(conn, topic, week, info, rows):
    if not info:
        return rows
    pair = calendar.get(conn, _key(topic, week))
    if pair.get("active") and _same_round(info, pair["later_round"]):
        return []
    following = str(date.fromisoformat(week) + timedelta(days=7))
    pair = calendar.get(conn, _key(topic, following))
    if pair.get("active") and _same_round(info, pair["owner_round"]):
        return combine(rows, pair["incoming"])
    return rows


def links(conn):
    """Both sides of active associations, keyed by (week, topic) for read models."""
    result = {}
    for topic, data in _entries(conn):
        if not data.get("active"):
            continue
        a, b = data["owner"], data["later"]
        source, target = (agenda_rounds.read(conn, topic, w) for w in (a, b))
        if not _same_round(source, data["owner_round"]):
            continue
        result[a, topic] = data
        if _same_round(target, data["later_round"]):
            result[b, topic] = data
    return result


def apply_routes(conn, week, result):
    # An explicit undo must not be silently undone by the next calendar sync.
    for topic, data in _entries(conn):
        if data["later"] != week:
            continue
        if not data.get("active"):
            if _same_round(agenda_rounds.read(conn,topic,week), data["later_round"]):
                result.pop(topic, None)
            continue
        a = data["owner"]
        info, latest = (agenda_rounds.read(conn, topic, w) for w in (a, week))
        if not _same_round(latest, data["later_round"]):
            continue
        result.pop(topic, None)
        if _same_round(info, data["owner_round"]):
            result[topic] = dict(week=a, number=info["number"], signature=calendar.material(info),
                                 reconciled=True, windowed=bool(data.get("window")), review_required=data["review_required"])
    return result


def guard(conn, topic, week, *, resolution=False, archive=False):
    link = links(conn).get((week, str(topic)))
    if not link:
        return
    if week == link["later"]:
        raise ReviewConflict("该事项已归并，请在原期 " + link["owner"] + " 处理")
    if archive:
        raise ReviewConflict("归并的原期需保留既有轮次，请先核对归并记录。新材料可在后期独立评审")
    if resolution and link["review_required"]:
        raise ReviewConflict("请先到「跨周评审归并」核对补评意见及原决议")


def _originals(conn, topic, week, info):
    rows = [dict(row) for row in conn.execute(
        "SELECT username,decision,note,updated_at FROM meeting_opinions WHERE topic_id=? AND week=? ORDER BY username",
        (topic, week))]
    return meeting_agenda.opinion_items(agenda_rounds.merge(info, rows))


def _drafts(conn, topic, week):
    result = []
    for row in conn.execute("SELECT * FROM review_drafts WHERE topic_id=? AND reply_week=? ORDER BY id",
                            (topic, week)):
        if notice_scope.outside_round(row["basis_json"], row["draft_content"]):
            continue
        comments = [tuple(r) for r in conn.execute(
            "SELECT * FROM review_draft_comments WHERE draft_id=? ORDER BY id", (row["id"],))]
        reviews = [tuple(r) for r in conn.execute(
            "SELECT * FROM review_draft_reviews WHERE draft_id=? ORDER BY rowid", (row["id"],))]
        result.append(dict(id=row["id"], posted=bool(row["published_post_id"]),
                           revision=checksum([tuple(row), comments, reviews])))
    return result


def _period(conn, week, topic, row, info, record, manual):
    if not info and not row and not record and not manual:
        return None, None
    row = row or {}
    raw = _originals(conn, topic, week, info)
    current = [d for d in manual if d.get("decision") and str(d.get("round") or info.get("number")) == str(info.get("number"))]
    decision = current[0] if current else row
    saved = conn.execute("SELECT * FROM async_minutes WHERE topic_id=? AND week=? ORDER BY id DESC LIMIT 1",
                         (topic, week)).fetchone()
    confirmed = bool(saved and json.loads(saved["opinions"]).get("confirmed_by"))
    if confirmed and not current:
        decision = json.loads(saved["opinions"]).get("resolution") or row
    evidence = record.get("execution") or {}
    request = info.get("execution_request") or {}
    phases = {x for x in [info.get("execution_override"), info.get("execution_scene"),
                         decision.get("review_scene"), *[op.get("review_scene") for op in raw]] if x}
    if not phases and evidence.get("has_evidence") and evidence.get("scene"):
        phases.add(evidence["scene"])
    floors = {str(x) for x in (decision.get("request_floor"), request.get("request_floor"),
              evidence.get("request_floor"), *info.get("execution_targets", {}).values()) if x}
    hashes = {str(x) for x in (decision.get("request_hash"), request.get("request_hash"),
                               evidence.get("request_hash")) if x}
    public = dict(week=week, round=info.get("number") or row.get("round", ""), floor=info.get("floor"),
                  phase=info.get("bucket") or row.get("phase"), request_floor=" / ".join(sorted(floors)),
                  scene=" / ".join(sorted(phases)), status=row.get("status", ""), opinions=raw,
                  decision=decision.get("decision", ""), budget=decision.get("budget",""))
    drafts = _drafts(conn, topic, week)
    flags = dict(confirmed=bool(manual or confirmed), drafts=drafts, hashes=sorted(hashes),
                 saved_outcome=bool(saved and saved["outcome"]),
                 terminal=bool(record.get("terminal_stage") or evidence.get("terminal") or
                               row.get("status") in ("已结项","已关停","已关闭","已拒绝")),
                 ambiguous=bool(len(current)>1 or len(phases)>1 or len(floors)>1 or len(hashes)>1),
                 warning=bool(info.get("warning") or info.get("execution_ambiguous") or row.get("past_round")),
                 published=bool(any(d["posted"] for d in drafts) or
                                agenda_rounds.prior_publication(conn,topic,week) or
                                agenda_rounds.closed(conn,topic,week,info)),
                 activity=checksum([info, raw, manual, tuple(saved) if saved else None, drafts,
                                    row.get("memo",""), row.get("memo_budget","")]))
    return public, flags


def _classify(periods, flags, infos, existing, busy, *, pending_seat=False):
    if not all(periods):
        return "仅一期", "仅一期有记录，保留原有归属。"
    a, b = periods
    left, right = flags
    if existing:
        return "已有归属", "已在原期续评或已关联其他评审期，无需重复归并。"
    if busy:
        return "会议中", "请先结束正在进行的会议。"
    if any(x["terminal"] or x["published"] for x in flags):
        return "保留分期", "已有公开决议或项目已结束，保留历史。"
    if not all(infos):
        return "依据不足", "缺少原始轮次记录。"
    if a["phase"] != b["phase"] or a["floor"] != b["floor"]:
        return "分开评审", "项目阶段或申请人最新楼层不同，请分别核对新旧材料。"
    new = [o for o in b["opinions"] if not o.get("origin_week")]
    if not pending_seat and not new and b["opinions"] and all(o.get("origin_week") for o in b["opinions"]):
        return "已沿用", "后一期仅沿用此前表态，不重复计票。"
    if right["confirmed"] or right["drafts"] or b["decision"]:
        return "保留分期", "后期已有决议或草稿，不能将独立事项并回原期。"
    if not pending_seat and not new and (
            b["status"] in ("本周无更新", "无需回复", "等待更新", "等待补充材料")
            or a["phase"] != "in_progress"):
        return "无需归并", "后期没有独立评审意见或重复待办。"
    if any(x["ambiguous"] or x["warning"] for x in flags) or infos[1].get("since"):
        return "分开评审", "有独立轮次变化、冲突或待核实的申请依据。"
    if (a["scene"] and b["scene"] and a["scene"] != b["scene"] or
            a["request_floor"] and b["request_floor"] and a["request_floor"] != b["request_floor"] or
            left["hashes"] and right["hashes"] and left["hashes"] != right["hashes"]):
        return "分开评审", "两期的评审事项、申请楼层或申请内容有变化。"
    if not all(x.get("latest_hash") or x.get("execution_materials") or
               (x.get("body") and (x.get("floor") or 1) <= 1) for x in infos):
        return "依据不足", "缺少可比对的原始材料版本，仅凭相同楼层不能归并。"
    if calendar.material(infos[0]) != calendar.material(infos[1]):
        return "分开评审", "两期材料版本不同，请保留原始表态并重新核对。"
    requested = a["request_floor"] or b["request_floor"]
    if requested and requested != str(a["floor"]) and not (
            left["hashes"] and right["hashes"] or
            all((info.get("execution_materials") or {}).get(requested) for info in infos)):
        return "依据不足", "最新楼层与评审申请不是同一楼，请核对两期申请原文版本。"
    if not pending_seat and a["phase"] == "in_progress" and not new and not (
            a["opinions"] or a["decision"] or a["status"] == "已暂缓" or infos[0].get("deferred_fingerprint") is not None):
        return "无需归并", "原期没有待延续的意见、暂缓或决议。"
    old = {x["username"]:x for x in a["opinions"]}
    for op in new:
        prior = old.get(op["username"])
        if prior and (prior["decision"] and not op["decision"] or
                      _stamp(prior) == _stamp(op) and prior != op):
            return "保留分期", "同一委员有不明确的改票或撤票记录，请单独核实。"
    return "可归并", ("两期依据一致。每位委员只计最近一份意见，原始时间与两期记录均保留。"
                    if new else "后期没有新增意见，继续处理原期事项并保留暂缓状态。")



def _late_material(conn, topic, owner, later, periods, flags, infos, *, evidence_only=False):
    """A Tuesday update first observed on Wednesday needs a separate original-week round."""
    if not all(periods) or any(i.get("bucket") != "in_progress" for i in infos):
        return ""
    a, b = infos
    first, last = a.get("floor") or 0, b.get("floor") or 0
    if not 0 < first < last or not evidence_only and (periods[1]["opinions"] or b.get("past")):
        return ""
    if not evidence_only and any(x["published"] or x["terminal"] or x["confirmed"] or x["drafts"] or x["warning"]
           or x["ambiguous"] or x["saved_outcome"] for x in flags):
        return ""
    if (not evidence_only and any(p["decision"] for p in periods)) or (a.get("body") or "") != (b.get("body") or ""):
        return ""
    before, after = (i.get("execution_materials") or {} for i in infos)
    if not before.get(str(first)) or not after.get(str(last)) or str(last) in before:
        return ""
    if any(after.get(k) != v for k, v in before.items()):
        return ""
    source = calendar.get(conn, "execution_history:" + topic)
    if source.get("incomplete") or source.get("week") != later:
        return ""
    events = {str(e.get("floor")): e for e in source.get("events", ()) if e.get("applicant")}
    try:
        for floor in after.keys() - before.keys():
            event = events.get(floor, {})
            stamp = event.get("posted_at") or event.get("date")
            if (not stamp or event.get("digest") != after[floor] or int(floor) <= first
                    or meeting_agenda.week_start(stamp) != owner
                    or event.get("updated") and meeting_agenda.week_start(event["updated"]) != owner):
                return ""
    except (ValueError, TypeError, OverflowError):
        return ""
    event = events[str(last)]
    return event.get("posted_at") or event["date"]


def _open_late_round(conn, topic, saved, at):
    """Retain the exact old round for undo and keep earlier ballots out of the new tally."""
    owner, later = saved["owner"], saved["later"]
    old = agenda_rounds.read(conn, topic, owner)
    new = agenda_rounds.read(conn, topic, later)
    # Preserve the exact serialization as well as the values. Existing
    # clients use the stored JSON text as a revision for the old round.
    saved["original_json"] = conn.execute(
        "SELECT data FROM agenda_rounds WHERE topic_id=? AND week=?", (topic, owner)).fetchone()[0]
    saved["late_signal"] = calendar.get(conn, f"execution_snapshot:{topic}:{later}")
    info = dict(old)
    agenda_rounds.archive(conn, topic, owner, info, at, "原期新增材料第 " + str(new["floor"]) + " 楼")
    for key in ("floor", "body", "latest_hash", "execution_materials", "execution_scene",
                "execution_request", "execution_reminder"):
        if key in new:
            info[key] = new[key]
    info.pop("skipped_ballot", None)
    info["material_at"] = saved["material_at"]
    conn.execute("UPDATE agenda_rounds SET data=? WHERE topic_id=? AND week=?",
                 (json.dumps(info, ensure_ascii=False), topic, owner))
    saved["owner_round"] = _marker(info)


def _preview(conn, later, current, records, *, window=False):
    from . import business_records, minutes_edit, minutes_view, execution_signals
    owner = calendar.earlier(later)
    periods = (owner, later)
    meetings = records["meetings"]
    weeks = minutes_view.build(meetings, records["records"], memos=minutes_edit.memos(conn))
    available = {w["week"] for w in weeks} | {current}
    available.update(r[0] for r in conn.execute("SELECT DISTINCT week FROM agenda_rounds WHERE week<=?", (current,)))
    choices = sorted((w for w in available if w <= current and calendar.earlier(w) in available), reverse=True)
    if current not in choices:
        choices.insert(0, current)
    if later not in choices:
        raise ValueError("请选择有记录的相邻两期")
    rows = {(w["week"],r["topic_id"]): r for w in weeks if w["week"] in periods
            for r in w["rows"] if r["topic_id"] and not r["past_round"]}
    sources = {(r["week"],r["topic_id"]):r for r in records["records"] if r["week"] in periods}
    originals = {}
    for m in meetings:
        when = business_records.date_week(m.get("date"))
        if m.get("automatic") or when not in periods:
            continue
        for res in m.get("resolutions", ()):
            topic = business_records.meeting_topic(res)
            if topic:
                originals.setdefault((when,topic), []).append(res)
    rounds = {(w,t):json.loads(raw) for w,t,raw in conn.execute(
        "SELECT week,topic_id,data FROM agenda_rounds WHERE week IN (?,?)", periods)}
    active = links(conn)
    live = calendar.live_week(conn, "") in periods
    events = [calendar.get(conn, calendar.EVENT + w) for w in periods]
    routes = calendar.routes(conn, later)
    due = set(calendar.get(conn, calendar.EVENT+owner).get("due", ())) if window else set()
    items, checks = [], {}
    topics = {t for w,t in rows.keys() | rounds.keys() | originals.keys() if t}
    for topic in sorted(topics):
        finished = any(calendar.closed_for(event, topic) for event in events)
        pair = calendar.get(conn, _key(topic, later))
        infos, displayed, flags = [], [], []
        for w in periods:
            key = w,topic
            info = rounds.get(key, {})
            infos.append(info)
            record = sources.get(key,{})
            if info.get("bucket") == "in_progress" and not record.get("execution"):
                signal = execution_signals.describe(conn, topic, w, meetings=meetings)
                if signal:
                    record = dict(record, execution=dict(signal,has_evidence=True))
            view, status = _period(conn, w, topic, rows.get(key), info, record, originals.get(key, []))
            displayed.append(view)
            flags.append(status)
        busy = live or any((w,topic) in active for w in periods)
        linked = bool(pair.get("active"))
        route = routes.get(topic, {}).get("week")
        already_assigned = bool(route and not (window and route == owner)) or (busy and not live)
        quiet = (displayed[1] or {}).get("status") in ("本周无更新", "无需回复", "等待更新", "等待补充材料")
        pending_seat = window and (route == owner or (topic in due and not quiet))
        state, reason = _classify(displayed, flags, infos, already_assigned, live, pending_seat=pending_seat)
        material_at = pair.get("material_at", "") if linked else ""
        if not linked and state == "分开评审":
            material_at = _late_material(conn, topic, owner, later, displayed, flags, infos)
            if material_at:
                state = "可归并"
                reason = "申请人于原期提交新材料。保留原楼层意见，在原期另开一轮，旧票不计入新轮。"
        evidence_at = ""
        if not linked and state == "分开评审" and not material_at:
            evidence_at = _late_material(conn, topic, owner, later, displayed, flags, infos, evidence_only=True)
            if evidence_at:
                reason = ("第 " + str(infos[1]["floor"]) + " 楼属于原期。已有决议、草稿或独立轮次，"
                          "保留两期记录，请分别核对，旧票不计入新材料。")
        context = checksum([topic, periods, flags])
        has_new = [v for v in (displayed[1] or {}).get("opinions",[]) if not v.get("origin_week")]
        mode = pair.get("mode") if linked else (
            "late_round" if material_at else "supplement" if has_new else "continue")
        protected = bool(flags[0] and (flags[0]["confirmed"] or flags[0]["drafts"]
                                     or (displayed[0] or {}).get("decision")))
        required = bool(pair.get("review_required") if linked else has_new and protected and state=="可归并")
        unchanged = linked and context == pair.get("context")
        # A new application/floor can start a fresh later round while the
        # original decision still awaits review of the frozen supplement.
        detached = linked and (later, topic) not in active
        reviewable = bool(linked and required and not live and (owner, topic) in active
                          and not flags[0]["published"] and not flags[0]["terminal"])
        if linked:
            state = "归并待复核" if required else "已归并"
            reason = ("保留原决议和金额。请核对补评意见、付款与回复措辞，复核前暂停起草。"
                      if required else "原期统一处理，后期不再重复计票或起草。")
            if mode == "late_round":
                reason = "原期新增材料已另开一轮，旧意见仅保留在历史轮次。"
            if detached:
                displayed[1] = dict(pair["later_view"], opinions=pair["incoming"])
                reason = "下方显示归并时的补评。后期新一轮材料单独处理。 " + reason
            if not unchanged:
                reason += " 归并后记录已变化，不能直接撤销。"
        elif required:
            reason += " 原决议和金额将保留，复核之前暂停起草。"
        if finished:
            if not linked:
                state, reason = "保留分期", "已结束的评审期不能再归并表态，请从本期继续未完成事项。"
            unchanged = False
        revision = checksum([context, state, pair, displayed, live, finished, material_at, mode])
        title = next((r.get("title") for r in reversed(infos) if r.get("title")),None) or next(
            (rows[(w,topic)]["project"] for w in periods if (w,topic) in rows), "#"+topic)
        item = dict(topic_id=topic,title=title,revision=revision,state=state,reason=reason,
                    mode=mode, material_at=material_at, evidence_at=evidence_at, can_merge=not linked and state=="可归并",can_undo=unchanged and not live,can_review=reviewable,
                    periods=displayed,review_required=required,affected_drafts=sum(
                        not d["posted"] for f in flags if f for d in f["drafts"]))
        items.append(item)
        checks[topic] = dict(row=item,initial=pair,context=context,markers=list(map(_marker,infos)),
                             has_decision=bool(flags[0] and (flags[0]["confirmed"] or displayed[0].get("decision"))),
                             incoming=has_new)
    items.sort(key=lambda r:(not r["can_review"],not r["can_merge"],not r["can_undo"],r["topic_id"]))
    return dict(week=later,previous=owner,weeks=choices,items=items), checks


def preview(conn, later, current, records):
    return _preview(conn,later,current,records)[0]


def change(conn, current, data, records, actor, at):
    if not isinstance(data,dict) or not isinstance(data.get("action"),str) or data["action"] not in ("merge","review","undo"):
        raise ValueError("未知归并操作")
    topic, later = meeting_agenda.opinion_key(str(data.get("topic_id","")),str(data.get("week","")))
    response, checks = _preview(conn,later,current,records)
    check = checks.get(topic)
    action, owner = data["action"], response["previous"]
    if (not check or check["row"]["revision"] != data.get("revision")
            or not check["row"]["can_"+action]):
        raise ReviewConflict("两期材料、意见或决议已变化，或不允许此操作，请刷新后核对")
    _apply(conn, current, records, actor, at, owner, later, topic, action, check)


def _apply(conn, current, records, actor, at, owner, later, topic, action, check, *, window=None):
    """Apply a check computed in the same write transaction, once per topic."""
    old = check["initial"]
    audit = dict(owner=owner,later=later,action=action,version=old.get("version",0)+1,actor=actor,at=at)
    if window:
        audit["window"] = window
    if action=="merge":
        incoming = [dict(v,submitted_week=later) for v in check["incoming"]]
        saved = dict(audit, active=True, mode=check["row"]["mode"], material_at=check["row"]["material_at"],
                     owner_round=check["markers"][0],later_round=check["markers"][1],
                     later_view={k:v for k,v in check["row"]["periods"][1].items() if k!="opinions"},
                     incoming=incoming,has_new_votes=bool(incoming),has_decision=check["has_decision"],
                     review_required=check["row"]["review_required"],context=check["context"])
        if saved["mode"] == "late_round":
            _open_late_round(conn, topic, saved, at)
            calendar.put(conn, _key(topic, later), saved)
            # The new owner marker, archived history and original-week evidence
            # are part of the guard. A later edit will invalidate it.
            saved["context"] = _preview(conn, later, current, records)[1][topic]["context"]
    elif action=="review":
        votes = agenda_rounds.effective(conn, topic, owner)
        stamp = (meeting_agenda.opinion_snapshot(owner,votes) or {}).get("fingerprint","")
        saved = dict(old,**audit,review_required=False,reviewed_fingerprint=stamp)
    else:
        if old.get("mode") == "late_round":
            conn.execute("UPDATE agenda_rounds SET data=? WHERE topic_id=? AND week=?",
                         (old["original_json"], topic, owner))
        saved = dict(audit,active=False,later_round=old["later_round"])
    calendar.put(conn,_key(topic,later),saved)
    conn.execute("INSERT INTO audit_events(actor,action,target,details_json,created_at) VALUES(?,?,?,?,?)",
                 (actor, "review_reconcile_"+action, topic, json.dumps(dict(audit,revision=check["row"]["revision"])),at))


def changed_vote(conn,topic,week):
    """Any later change to an approved item's basis needs a fresh check."""
    pair = links(conn).get((week,topic))
    if not pair or week != pair["owner"]:
        return
    from . import business_records, legacy
    decided = conn.execute("SELECT outcome FROM async_minutes WHERE week=? AND topic_id=? ORDER BY id DESC LIMIT 1",
                           (week,topic)).fetchone()
    manual = any(business_records.meeting_topic(r) == topic and r.get("decision")
                 for meeting in legacy.decision_meetings(conn)
                 if business_records.date_week(meeting.get("date")) == week
                 for r in meeting.get("resolutions", ()))
    if (manual or decided and decided[0] or pair["has_decision"] or pair.get("reviewed_fingerprint")
            or _drafts(conn, topic, week)):
        pair.update(review_required=True,reviewed_fingerprint="")
        calendar.put(conn, _key(topic,pair["later"]),pair)
