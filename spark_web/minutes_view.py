"""Read-only weekly index over original meetings and business_records.project.

Every draftable row refers back to its unmodified source resolution.  A majority,
a historical snapshot or an inherited vote is not in itself a new resolution.
"""
from collections import defaultdict, namedtuple
from datetime import date, timedelta
import hashlib
import json

from . import agenda_rounds, approval_notice, business_records, committee_writing, meeting_agenda, meeting_drafts
from . import execution_decisions, weekly_roster, settlement
from .business_records import round_number
from .execution_scenes import COMMUNICATION, SCENES
from .topic_titles import usable_title

_Source = namedtuple("_Source", "meeting_id index resolution automatic")
_ENDED = {"completion": "已结项", "closure": "已关停", "rejection": "已拒绝"}


def _ended(row, record):
    row.update(reopen_required=True, terminal_stage=record["terminal_stage"],
               needs_reply=False, selectable=False, confirmable=False)
    return _ENDED[row["terminal_stage"]], "项目已结束，仅保留本周记录和备注。"


def prepare_legacy_round(conn, record, week):
    """Only on explicit confirmation, inside the host's write transaction."""
    topic, week = meeting_agenda.opinion_key(record["topic_id"], week)
    if (not record.get("legacy_pre_review") or record.get("week", week) != week
            or agenda_rounds.read(conn, topic, week)):
        raise ValueError("预审记录或评审轮次已变化，请刷新周纪要")
    agenda_rounds.write(conn, topic, week, dict(
        bucket="pre_review", number=1, title=record.get("title") or record.get("project") or "#" + topic,
        pre_week=week, inherited=[], past=[], warning=""))


def _status(row, record, duplicate):
    if row["past_round"]:
        if row.get("reconcile_mode") == "late_round" and row.get("material_floor"):
            return "历史轮次", f"第 {row['material_floor']} 楼对应的意见仅保留在本轮，不计入后续材料的评审"
        return "历史轮次", "已有新一轮评审，请查看当前轮次"
    if not row["topic_id"]:
        return "待关联", "请点击「编辑」关联有效的 Nervos Talk 主帖"
    if record.get("reconcile_required"):
        return "待核对", business_records.RECONCILE_WARNING
    if duplicate:
        return "待核对", "同轮有不同人工决议，请在原纪要中核对"
    drafts = business_records.decision_drafts(record)
    if record.get("publication_warning"):
        row["publication_warning"] = record["publication_warning"]
        row["published_floors"] = [d["floor"] for d in drafts if d.get("floor")]
        return "待核对", row["publication_warning"]
    if (any(d.get("notice_format") == "report" for d in drafts)
            and any(d.get("notice_format") == "short" for d in drafts)):
        posted = [d for d in drafts if d.get("floor")]
        if len(posted) < len(drafts):
            return "已起草", ("简短回复和公开报告中仍有内容未发布，请到审阅队列查看" if posted
                              else "简短回复和公开报告已分别起草，请到审阅队列核对")
    if any(d.get("floor") for d in drafts):
        return "已发布", "本期决议已发布，请到审阅队列查看实际发帖时间"
    if drafts:
        return "已起草", "本期已有草稿，请到审阅队列查看"
    if record.get("timeout_invalid"):
        return "待核对", record["timeout_invalid"]
    if record.get("prior_publication"):
        post = row["prior_publication"] = record["prior_publication"]
        return "此前已发布", f"{post['reply_week']} 周的回复已发布在第 {post['floor']} 楼，本周不重复起草"
    if record.get("terminal_stage") and row["source"] == "pending":
        return _ended(row, record)
    if record.get("live_pending"):
        return "会议中", "本项正等待会议主持人确认"
    if record.get("earlier_request") and row.get("decision") != "暂无沟通":
        previous = record["earlier_request"]
        state = "已发布" if previous["published"] else "已起草"
        return state, f"同一申请在 {previous['week']} 周{state}，请核对原回复 #{previous['number']}"
    active = row["phase"] == "in_progress"
    interim = active and row["majority"] in ("", "待定") and row["needs_reply"]
    row["confirmable"] = bool(row["source"] not in ("carried", "manual") and row["round"]
                              and row["phase"] and (row["majority"] or interim))
    if record.get("warning"):
        return "待核对", record["warning"]
    evidence = row.get("execution") or {}
    if (row.get("request_hash") and row.get("request_floor") == evidence.get("request_floor")
            and evidence.get("request_hash") and row["request_hash"] != evidence["request_hash"]):
        return "待核对", "申请人已修改本次申请，请重新核对申请内容和评审结论"
    if row.get("pending_timeout") and row["source"] in ("pending", "carried") and not row.get("decision"):
        row["confirmable"] = bool(row["round"] and row.get("can_close_timeout"))
        return "待核对", row["timeout_hint"]
    if row["source"] == "carried":
        return "沿用", "沿用此前意见，本周未重新评审"
    # The host explicitly retained this resolution against these exact merged
    # ballots. Its original saved fingerprint and amount are never rewritten.
    retained = row["source"] == "host" and record.get("reconciled_opinions_confirmed")
    if row["source"] != "manual" and not retained:
        if record.get("deferred"):
            return "已暂缓", "会议暂缓本项，请核对后再确认"
        if active and row["source"] == "pending" and evidence.get("budget_conflict"):
            return "待核对", "多数意见中的拨款建议不一致，请核对金额或占立项总额的比例"
        if row.get("reconcile_mode") == "late_round" and row["source"] == "pending" and not row["majority"]:
            reason = f"第 {row['material_floor']} 楼为本期新增材料，请重新评审。之前轮次的意见仅供查阅。"
            if interim:
                return "待定论 · 需回复", reason + "可先回复已收悉。"
            return "待表决", reason
        if (active and row["source"] == "pending" and not row["majority"]
                and evidence.get("recommendation") in ("提醒更新", "肯定与鼓励")):
            return "待核对", "建议" + evidence["recommendation"] + "，请核对后确认或编辑"
        if (active and row["source"] == "pending" and not record.get("opinions")
                and evidence.get("has_evidence") and not row["needs_reply"]):
            if evidence.get("waiting"):
                if evidence.get("requests") or evidence.get("request_floor"):
                    return "等待补充材料", evidence.get("reason") or "已提出补充要求，申请人提交后再评审"
                return "等待更新", evidence.get("reason") or "已提醒申请人，等待更新"
            if not evidence.get("quiet") and evidence.get("request_floor"):
                return "待表决", evidence.get("reason") or "请核对最新申请并评审"
            if evidence.get("quiet") and not evidence.get("manual") and (
                    evidence.get("request_floor") or evidence.get("last_update") or record.get("since")
                    or record.get("new_floors")):
                return "无需回复", evidence.get("reason") or "本次进展无需回复，可手动补录决议"
        if (record.get("roster") and row["source"] == "pending" and not row["needs_reply"]
                and not record.get("opinions") and not row["majority"] and not record.get("since")):
            return "本周无更新", "可编辑本周备注或补录决议"
        if not row["round"] or not row["phase"]:
            return "历史记录", "缺少原评审轮次或阶段，可点击「编辑」补录决议"
        if row["source"] == "pending" and interim:
            return "待定论 · 需回复", "可核对后起草阶段性回复，或点击「编辑」记录本周决议"
        communication = row["decision"] in (execution_decisions.INTERIM, "因超时关停") or row["decision"] in COMMUNICATION
        if not row["majority"] and not (row["source"] == "host" and communication):
            return "待表决", "尚未形成多数，请委员确认表态"
        if record.get("requires_discussion") or row["source"] == "pending":
            if row["majority"] == "通过" and row["phase"] != "in_progress":
                return "待核对", "请确认立项条件及批准的美元金额"
            return "待核对", "已有多数表态，请核对意见并确认正式决议"
        if record.get("saved_opinion_fingerprint", "") != row["opinion_fingerprint"]:
            return "待核对", "委员意见已变化，请重新确认决议"
    if (row["decision"] == "提醒更新" and evidence.get("suggested_scene") in ("final", "milestone")
            and evidence.get("request_floor") and evidence.get("has_evidence") and not evidence.get("waiting")):
        row["reminder_conflict"] = True
        return "待核对", (f"第 {evidence['request_floor']} 楼有验收申请，与催更不符。"
                       "请编辑并核对评审事项，或先用历史意见拟补件稿。")
    action, _, reason = meeting_drafts._template_choice(row)
    if action != "generate":
        return ("无需回复" if action == "skip" else "待核对"), reason
    if row["decision"] == "反馈" and not committee_writing.public_text(row["note"]):
        return "待核对", "请点击「编辑」补充进展反馈，若本轮不回复可填「暂无沟通」"
    if row["phase"] == "in_progress" and row["decision"] in ("通过", "有条件通过", "拒绝", "待定"):
        return "待核对", "请点击「编辑」核对评审结果，单独确认是否同意拨款"
    if row["decision"] in ("通过", "有条件通过") and not approval_notice._usd(row["budget"]):
        return "待核对", "请先核对批准的美元金额"
    row["selectable"] = True
    return "可起草", reason if row["decision"] == execution_decisions.INTERIM else ""


def _row(week, topic, number, record, source, current, duplicate):
    mid, index, resolution, automatic = source or ("", None, {}, False)
    fingerprint = meeting_drafts.resolution_fingerprint(mid, index, resolution) if source else ""
    past = next((p for p in record.get("past_rounds", []) if str(p["number"]) == number), None)
    legacy = bool(record.get("legacy_pre_review"))
    phase = "pre_review" if legacy else record.get("phase", "")
    majority = record.get("majority", "")
    opinion = record.get("opinion_fingerprint", "")
    if number != current:
        phase = past.get("bucket", "") if past else ""
        snapshot = meeting_agenda.opinion_snapshot(week, past["items"]) if past else None
        majority = snapshot["decision"] if snapshot and snapshot["confirmed_majority"] else ""
        opinion = snapshot["fingerprint"] if snapshot else ""
    if automatic:
        kind = "host" if record.get("confirmed_by") else "async"
    elif source:
        kind = "manual"
    elif number == current and record.get("opinions") and all(o.get("origin_week") for o in record["opinions"]):
        kind = "carried"
        resolution = record.get("carried_resolution") or {}
    else:
        kind = "pending"
    if not phase and resolution.get("weekly_phase") in ("in_progress", "pending", "pre_review", "submitted"):
        phase = resolution["weekly_phase"]
    identity = ["topic", topic, number] if topic else ["unlinked", mid, index]
    key = json.dumps([week, *identity], ensure_ascii=False, separators=(",", ":"))
    row = dict(key=key, topic_id=topic, round=number, source=kind, meeting_id=mid,
               resolution_index=index, resolution_fingerprint=fingerprint, phase=phase,
               past_round=number != current, legacy_pre_review=legacy and number == current,
               selectable=False, confirmable=False, majority=majority, opinion_fingerprint=opinion,
               needs_reply=number == current and bool(record.get("needs_reply")),
               project=usable_title(resolution.get("project"), topic) or record.get("title") or "未命名项目",
               talk_url=str(resolution.get("talk_url") or ""),
               original_round=str(resolution.get("round") or ""),
               main_post_url=str(resolution.get("main_post_url") or ("https://talk.nervos.org/t/" + topic if topic else "")))
    for name in ("decision", "budget", "note"):
        row[name] = str(resolution.get(name) or "")
    if record.get("reconcile_mode") == "late_round":
        floor = record.get("current_floor") if number == current else (past or {}).get("floor")
        if floor:
            row.update(reconcile_mode="late_round", material_floor=floor)
            if number == current:
                row["material_at"] = record["material_at"]
    row.update({k: resolution[k] for k in execution_decisions.REPLY_FIELDS if k in resolution})
    if number == current and row["decision"]:
        stamp = record.get("manual_saved_at" if kind == "manual" else "confirmed_at")
        if stamp and kind in ("manual", "host"):
            row["decision_saved_at"] = stamp
    if proof := settlement.recorded(resolution):
        row["settlement_receipt"] = proof
    if phase == "in_progress":
        evidence = record.get("execution") if number == current else None
        info = dict(evidence or {}, scenes=SCENES)
        if number == current:
            tally = meeting_agenda.ballot_summary(record.get("opinions", ()))
            if "budget_conflict" in tally:
                info.update(budget_conflict=tally["budget_conflict"], suggested_budget=tally["suggested_budget"])
                if "suggested_budget_basis" in tally:
                    info["suggested_budget_basis"] = tally["suggested_budget_basis"]
        if row.get("review_scene"):
            info.update(scene=row["review_scene"], choices=SCENES.get(row["review_scene"], []))
            if not evidence:
                info.update({k: row[k] for k in execution_decisions.REPLY_FIELDS
                             if k in row and k not in ("internal_note", "request_hash")})
        elif row["decision"] or majority in ("通过", "拒绝", "待定") or not info.get("has_evidence"):
            info["legacy"] = True
        row["execution"] = info
    if number == current:
        if record.get("reconciled_week"):
            row.update(reconciled_week=record["reconciled_week"], reconcile_required=record["reconcile_required"])
        if resolution.get("timeout_basis"):
            row["timeout_basis"] = resolution["timeout_basis"]
        if phase == "pending" and record.get("pending_timeout"):
            from . import pending_timeout
            item = record["pending_timeout"]
            row.update(pending_timeout=item["key"], timeout_hint=record["agenda_hint"],
                       can_close_timeout=record.get("agenda_label") == pending_timeout.ALERT
                       and majority in ("", "待定"))
        first = [dict(d["first_notice"], floor=d["floor"], number=d["number"])
                 for d in record.get("drafts", ()) if d.get("first_notice")]
        if first:
            row["first_notices"] = first
    if number == current and record.get("continuation_week") and (not source or automatic):
        target = record["continuation_week"]
        row.update(status="上期续评", continuation_week=target, reason=f"请在 {target} 期核对原议项",
                   decision="", budget="", majority="", opinion_fingerprint="",
                   selectable=False, confirmable=False, needs_reply=False)
    else:
        row["status"], row["reason"] = _status(row, record, duplicate)
    if number == current and record.get("followup_required") and not row.get("reopen_required"):
        row.update({k: record[k] for k in ("followup_floor", "followup_reason", "followup_deferred")})
    raw = json.dumps([row, record.get("agenda_revision")], sort_keys=True)
    row["revision"] = hashlib.sha256(raw.encode()).hexdigest()
    if (number == current and topic and phase == "in_progress" and not row.get("continuation_week")
            and not row.get("reconcile_required") and not row.get("reopen_required")
            and row["decision"] in ("", "提醒更新", "待补充说明", "待定论")
            and (row.get("reminder_conflict") or row["status"] in
                 ("可起草", "待表决", "待定论 · 需回复", "待核对", "历史记录"))
            and any(i.get("note") and not i.get("origin_week") for r in record.get("past_rounds", ())
                    for i in r.get("items", ()))):
        row["history_available"] = True
    return row


def _rows(week, meetings, records):
    # Older imports sometimes have only a written round label and no agenda.
    # Prefer the active agenda number. Otherwise map blank labels to the latest.
    current = {topic: str(r.get("round_number") or "") for topic, r in records.items()}
    entries = []
    labels = defaultdict(list)
    for meeting in sorted(meetings, key=lambda m: m["date"], reverse=True):
        mid = str(meeting["id"])
        for index, res in enumerate(meeting.get("resolutions") or []):
            topic, number = business_records.meeting_topic(res), round_number(res.get("round"))
            if topic and number:
                labels[topic].append(number)
            entries.append((topic, number, _Source(mid, index, res, bool(meeting.get("automatic")))))
    for topic, choices in labels.items():
        if not current.get(topic):
            numeric = all(n.isdecimal() for n in choices)
            current[topic] = max(choices, key=lambda n: (len(n), n)) if numeric else choices[0]
    for topic, record in records.items():
        if record.get("legacy_pre_review") and not current[topic]:
            current[topic] = "1"

    sources, duplicates = {}, set()
    for topic, number, source in entries:
        number = number or current.get(topic, "")
        # Never deduplicate unlinked manual entries by title or by position alone.
        key = (topic, number, None if topic else source[:2])
        prior = sources.get(key)
        if not prior or (prior.automatic and not source.automatic):
            sources[key] = source
        elif not prior.automatic and not source.automatic:
            # Equivalent round labels are already grouped by the normalized key.
            left, right = prior.resolution, source.resolution
            if business_records.decision_fields(dict(left, round=number)) != business_records.decision_fields(
                    dict(right, round=number)):
                duplicates.add(key)
    for topic, record in records.items():
        if (any(record.get(k) for k in ("roster", "prior_publication", "history", "opinions", "past_rounds",
                                        "since", "warning", "live_pending", "continuation_week", "reconciled_week"))
                or any(not draft.get("standalone") for draft in record.get("drafts", ()))):
            sources.setdefault((topic, current[topic], None), None)
        for past in record.get("past_rounds", []):
            sources.setdefault((topic, str(past["number"]), None), None)
    rows = [_row(week, key[0], key[1], records.get(key[0], {}), source,
                 current.get(key[0], key[1]), key in duplicates) for key, source in sources.items()]
    # Stable ordering preserves imported resolution indices and the relative
    # order of older entries for which no weekly panel order survives.
    return sorted(rows, key=lambda row: weekly_roster.order_key(row, records))


def build(meetings, records, *, memos=None):
    """One Wednesday–Tuesday group per week, preserving every original meeting id."""
    originals, reviews = defaultdict(list), defaultdict(dict)
    for meeting in meetings:
        week = business_records.date_week(meeting.get("date"))
        if week:
            originals[week].append(meeting)
    for record in records:
        if record.get("week") and business_records.date_week(record["week"]) == record["week"]:
            reviews[record["week"]][str(record["topic_id"])] = record
    result = []
    for week in sorted(originals.keys() | reviews.keys(), reverse=True):
        rows = []
        entries = _rows(week, originals[week], reviews[week])
        occupied = {row["key"] for row in entries}
        for row in entries:
            topic = row["topic_id"]
            record = reviews[week].get(topic, {})
            if row.get("prior_publication") and record.get("roster"):
                # A late publication closes the inherited round. Keep a distinct
                # memo-only seat; never attach an obsolete supplement to it.
                bare = dict(phase=row["phase"], title=record.get("title"), roster=True,
                            agenda_revision=record.get("agenda_revision"))
                seat = _row(week, topic, row["round"], bare, None, row["round"], False)
                # Reserve a private memo for the next actual round. An imported
                # future resolution, if present, keeps its own identity and memo.
                next_round = str(int(row["round"]) + 1)
                memo_key = json.dumps([week, "topic", topic, next_round], separators=(",", ":"))
                if memo_key in occupied:
                    memo_key = json.dumps([week, "roster", topic, row["round"]], separators=(",", ":"))
                seat.update(key=memo_key,
                            reopen_required=True, selectable=False, confirmable=False, status="需重新评审",
                            reason="此前回复已发布，可保存本周备注。如需新决议，请先在上会项目开启新一轮评审")
                if record.get("terminal_stage"):
                    seat["status"], seat["reason"] = _ended(seat, record)
                seat["revision"] = hashlib.sha256(json.dumps(seat, sort_keys=True).encode()).hexdigest()
                rows.append(seat)
            memo = (memos or {}).get(row["key"])
            # A late link can invalidate a frozen row without another agenda sync.
            # Keep only genuine edits in the collapsed appendix.
            if row.get("prior_publication") and row["source"] != "manual" and not memo:
                continue
            rows.append(row)
        for row in rows:
            memo = (memos or {}).get(row["key"])
            if memo:
                row.update(memo=memo["note"], memo_budget=memo["budget"], memo_talk_url=memo["talk_url"],
                           memo_project=memo.get("project", ""))
                if row["memo_project"] and row["source"] != "manual":
                    row["project"] = row["memo_project"]
                row["revision"] = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
        if rows or originals[week]:
            end = (date.fromisoformat(week) + timedelta(days=6)).isoformat()
            value = dict(week=week, end=end, meeting_ids=[str(m["id"]) for m in originals[week]], rows=rows)
            summary = next((r["session_summary"] for r in reviews[week].values() if r.get("session_summary")), "")
            if summary:
                value["session_summary"] = summary
            result.append(value)
    return result
