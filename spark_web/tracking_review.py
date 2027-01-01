"""Project date review. Projection is pure. decide() persists a decision. apply_decision() only edits its input."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid

from . import project_tracking as tracking
from .tracking_dates import BEIJING, FIELDS, date_string

LABELS = dict(zip(FIELDS, ("实际开工", "计划结项", "实际结项")))
ACTIONS = {"accept": "accepted", "keep": "kept", "defer": "deferred", "manual": "manual"}
STAGES = {"In-Progress": "立项", "Completion": "结项", "Closure": "关停",
          "Pending": "待定", "Rejection": "拒绝", "Submitted": "提案发布"}


class Conflict(ValueError):
    """The user no longer sees the latest version of the field."""


def _key(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _invalid(row, field, value, board_status):
    if not value:
        return ""
    if date_string(value) != value:
        return "日期无效，请按 YYYY-MM-DD 填写"
    if value < date_string(row.get("proposal_date")):
        return "日期早于提案发布日"
    if field != "planned_completion" and value > dt.datetime.now(BEIJING).date().isoformat():
        return "实际日期不能在未来"
    if field == "actual_completion" and (row.get("current_status") != "Completion"
                                          or board_status not in ("", "Completion")):
        return "当前阶段与实际结项日冲突，须核对正式结项决定"
    if field == "start_date":
        if any(date_string(row.get(f)) and date_string(row[f]) < value for f in FIELDS[1:]):
            return "开工日晚于已有结项日期，请先核对结项日期"
    elif value < date_string(row.get("start_date")):
        return "结项日早于开工日"
    return ""


def _events(row):
    return sorted((event for event in row.get("stages") or [] if isinstance(event, dict)
                   and str(event.get("post_number") or "").isdigit() and int(event["post_number"]) > 1),
                  key=lambda event: int(event["post_number"]))


def _stage_item(event):
    status = event.get("status")
    label = "有条件通过" if event.get("conditional") else STAGES.get(status, status)
    return dict(kind="committee", label=label, value=event.get("date") or "",
                post_number=event.get("post_number"), url=event.get("url", ""),
                summary=event.get("summary", ""), conflict=bool(event.get("disputed")))


def _round(events):
    result, approved, terminal = 1, False, False
    for event in events:
        status = event.get("status")
        if (terminal and status in {"Pending", "In-Progress"}) or (approved and status == "In-Progress"):
            result += 1
            approved = terminal = False
        approved |= status == "In-Progress"
        terminal |= status in {"Completion", "Closure", "Rejection"}
    return result


def _context(row, board, events, cycle):
    issues = []
    current = row.get("current_status")
    if board and current != board:
        issues.append("跟踪阶段与看板分类不一致")
    if row.get("evidence_complete") is False:
        issues.append("楼层抓取失败或不完整，旧证据仅供参考")
    if cycle > 1:
        issues.append("存在多轮立项或重启，须分轮核对")
    if events:
        dates = [date_string(row.get("proposal_date")), *(date_string(e.get("date")) for e in events)]
        if not all(dates) or dates != sorted(dates):
            issues.append("阶段日期缺失或先后矛盾")
        if events[-1].get("status") != current:
            issues.append("历史阶段识别结果与跟踪阶段不一致")
        if any(e.get("disputed") for e in events) or any(
                e.get("status") in {"Completion", "Closure", "Rejection"} for e in events[:-1]):
            issues.append("历史阶段可能存在误判，需核对后续回帖")
    return issues


def _basis(row, field, board):
    # The optimistic lock sees every edit. A completed review only needs
    # revisiting if the relevant evidence changes, not on every new reply.
    evidence = row.get("date_evidence") or {}
    signals = [s for s in evidence.get("signals") or [] if s.get("field") == field]
    return _key([board, row.get("current_status"), row.get("proposal_date"), row.get("stages"),
                 signals, (evidence.get("dates") or {}).get(field),
                 (row.get("import_candidates") or {}).get(field)])


def _field(row, field, board, events, blocked):
    status = row.get("current_status", "")
    current = row.get(field) or ""
    proof = row.get("date_evidence") or {}
    evidence = [_stage_item(e) for e in events if e.get("status") != "Pending"]
    sources = (row.get("date_sources") or {}).get(field) or {}
    trusted = sources.get("value") == current and sources.get("kind") in ("import", "manual", "reviewed", "committee")
    if trusted:
        evidence.append(dict(kind=sources["kind"], value=current, post_number=sources.get("post_number"),
                             label={"manual": "人工修订", "reviewed": "人工采纳", "committee": "旧版决定",
                                    "import": "原表导入"}[sources["kind"]], summary=sources.get("user") or ""))
    imported = (row.get("import_candidates") or {}).get(field) or []
    evidence.extend(dict(kind="import", value=value, label="另表导入", summary="保留原值，单独核对")
                    for value in imported)
    matches = list((proof.get("dates") or {}).get(field) or [])
    if field == "actual_completion" and events and events[-1].get("status") == "Completion":
        matches = [_stage_item(events[-1])]
    else:
        evidence.extend(matches)
    if field == "planned_completion" and row.get("planned_estimate") and row.get("evidence_complete"):
        estimate = row["planned_estimate"]
        evidence.append(dict(kind="estimate", label="工期估算", value=estimate.get("value"),
                             post_number=estimate.get("post_number"),
                             summary=f"批准日 {estimate.get('anchor')} 起算 {estimate.get('duration')}，仅供对照"))
    signals = [item for item in proof.get("signals") or [] if item.get("field") == field]
    evidence.extend(signals)
    conflict = any(item.get("conflict") for item in signals)
    full = row.get("evidence_complete") is True and bool(row.get("evidence_revision"))
    allowed = status in {"In-Progress", "Closure", "Completion"} and not blocked
    potential = set(imported)
    if full:
        potential.update(item["value"] for item in matches if item.get("value"))
    reasons = []
    invalid = _invalid(row, field, current, board)
    if invalid:
        reasons.append(invalid)
    if current and not trusted:
        reasons.append("原值缺少可核验来源")
    if current and sources.get("kind") == "committee" and (
            not full or blocked or field != "actual_completion" or not matches or
            sources.get("post_number") != matches[-1].get("post_number") or current != matches[-1].get("value")):
        reasons.append("旧决定楼层尚未核实")
    candidate = None
    reports = {e["value"] for e in signals if e.get("kind") == "completion_report"}
    if reports and (len(reports | potential) > 1 or status != "Completion" or (current and current not in reports)):
        conflict = True
    if reports and not matches:
        reasons.append("结项报告日期供核对，不使用报告发布日补填")
    if conflict:
        reasons.append("日期出现冲突、撤回或未定的延期，暂停采用旧日期")
    elif len(potential) > 1:
        reasons.append("不同来源给出多个日期，需人工核对")
    elif potential and allowed:
        value = next(iter(potential))
        error = _invalid(row, field, value, board)
        if error:
            reasons.append(error)
        elif field == "actual_completion" and not (matches and full):
            reasons.append("缺少本轮完整的委员会结项决定")
        elif value != current or not trusted:
            candidate = value
            reasons.append("取自委员会正式结项回帖的北京时间" if field == "actual_completion" else
                           "有明确日期依据，需逐项确认")
    elif matches or imported:
        reasons.append("阶段或抓取结果待核，暂不推荐日期")
    if (field == "actual_completion" and current and status in {"In-Progress", "Closure"}
            and full and not blocked and events and not potential and not conflict):
        candidate = ""
        reasons.append("有立项或关停决定，未见正式结项，建议清空并留痕")
    if field == "start_date" and current and not trusted and current == row.get("proposal_date"):
        reasons.append("原值与发帖日相同，需核实开工依据")
    if field == "planned_completion" and not current and row.get("planned_estimate"):
        reasons.append("估算仅供对照，不作为截止日")
    needs_review = conflict or (reports and not matches and not current) or (reasons and current) or candidate is not None or imported or (matches and blocked)
    state = "pending" if needs_review else ("verified" if trusted and current else "unknown")
    decision = (row.get("date_reviews") or {}).get(field)
    if decision:
        if decision.get("value") != current or decision.get("basis") != _basis(row, field, board):
            reasons.append("上次复核后原值或证据有变化，请重新核对")
            state = "pending"
        elif not invalid or decision.get("status") in {"kept", "deferred"}:
            state = decision["status"]
            if state in {"kept", "manual", "accepted"}:
                candidate = None
                reasons = ["已人工处理，保留核对记录"]
    return dict(field=field, label=LABELS[field], current=current, candidate=candidate, status=state,
                reason="；".join(reasons) or ("来源与记录一致" if current else "暂无充分依据"),
                impact="仅在确认后修改这一列，不改变项目状态或发送提醒。", evidence=evidence)


def _previous(row, field):
    return {"value": row.get(field) or "", "source": (row.get("date_sources") or {}).get(field),
            "decision": (row.get("date_reviews") or {}).get(field)}


def _can_undo(row, entry, board):
    field = entry["field"]
    now = _previous(row, field)
    return (entry["action"] != "undo" and (now["decision"] or {}).get("id") == entry["id"]
            and _key(now) == entry.get("after_key") and entry["basis"] == _basis(row, field, board)
            and (not entry["before"] or entry["before"] == entry["after"]
                 or entry.get("related") == [row.get(k) or "" for k in FIELDS if k != field]))


def _review(row, board, can_review):
    events = _events(row)
    cycle = _round(events)
    issues = _context(row, board, events, cycle)
    fields = [_field(row, f, board, events, bool(issues)) for f in FIELDS]
    if not row.get("evidence_revision"):
        issues.append("尚无完整的新规则楼层证据，旧阶段仅供参考")
    signals = list((row.get("date_evidence") or {}).get("signals") or [])
    if any(signal.get("conflict") for signal in signals):
        issues.append("其他字段存在相互矛盾的证据")
    history = []
    seen = set()
    for entry in reversed(row.get("date_review_log") or []):
        field = entry["field"]
        public = {key: entry[key] for key in
                  ("id", "field", "action", "before", "after", "user", "at", "reason", "round")}
        public["can_undo"] = can_review and field not in seen and _can_undo(row, entry, board)
        history.append(public)
        seen.add(field)
    return dict(version=_key([row, board]), round=cycle, issues=issues, fields=fields, signals=signals,
                board_status=board, history=history, last_reviewed_at=history[0]["at"] if history else None)


def preview(snapshot: dict, board=None, *, can_review=False, conn=None, week=None, include_funds=False):
    from . import legacy, timeline_history, tracking_funding, update_agreements
    meetings = legacy.decision_meetings(conn) if conn is not None else ()
    statuses = tracking._board_posts(board)[1] if board else {}
    from .stage_consistency import Checks
    checks = Checks(conn, meetings, statuses)
    if include_funds:
        from .funds_summary import Index
        summary = Index(conn, meetings, snapshot.get("projects", []))
    projects = []
    for row in snapshot.get("projects") or []:
        view = {k: v for k, v in row.items() if k not in
                {"funds_summary", "date_review_log", "date_reviews", "date_evidence", "evidence_revision", "import_candidates",
                 "historical", *tracking_funding.PRIVATE, *update_agreements.PRIVATE}}
        if row.get("evidence_complete") is False:
            view.pop("planned_estimate", None)
        stage = statuses.get(str(row.get("topic_id")), "")
        if not stage or stage == row.get("current_status"):
            facts = timeline_history.facts(str(row.get("topic_id")), row.get("current_status"))
            if facts:
                view["historical"] = facts
        view["stage_check"] = checks.check(str(row.get("topic_id")), row)
        view["review"] = _review(row, stage, can_review)
        if row.get("current_status") == "In-Progress" and row.get("topic_id"):
            view.update(update_agreements.presentation(row, stage, conn=conn, week=week,
                        can_review=can_review and stage in ("", "In-Progress")))
            log = row.get("agreement_log")
            if log:
                view["review"]["last_reviewed_at"] = max(view["review"]["last_reviewed_at"] or "", log[-1]["at"])
        funding = tracking_funding.presentation(row, stage, conn=conn, meetings=meetings,
                                                can_review=can_review, projects=snapshot["projects"])
        if funding:
            view["funding"] = funding
        if include_funds and (detail := summary.project(row, view["stage_check"], funding)):
            view["funds_summary"] = detail
        projects.append(view)
    return {**snapshot, "projects": projects, "can_review": can_review,
            "last_reviewed_at": snapshot.get("last_reviewed_at"),
            "forum_refreshed_at": snapshot.get("forum_refreshed_at"),
            "funding_synced_at": snapshot.get("funding_synced_at")}


@tracking._serial
def decide(data: dict, actor: str, board=None, *, project_result=True):
    state = tracking.load(for_update=True)
    if callable(board):
        board = board()
    apply_decision(state, data, actor, board)
    tracking.save(state)
    return preview(state, board, can_review=True) if project_result else state


def apply_decision(state, data: dict, actor: str, board=None) -> None:
    """Validate and audit one field on an isolated snapshot. No persistence."""
    if not isinstance(data, dict):
        raise ValueError("请提交单个字段")
    field, action = data.get("field"), data.get("action")
    topic = str(data.get("topic_id") or "")
    reason = data.get("reason", "")
    if not actor or field not in FIELDS or action not in (*ACTIONS, "undo"):
        raise ValueError("无效的核对操作")
    if not isinstance(reason, str) or len(reason) > 500:
        raise ValueError("核对依据限 500 字")
    reason = reason.strip()
    row = next((r for r in state["projects"] if str(r["topic_id"]) == topic), None)
    if not row or row.get("current_status") == tracking.RELATED_STATUS:
        raise ValueError("未找到可复核的独立提案")
    stage = tracking._board_posts(board)[1].get(topic, "") if board else ""
    review = _review(row, stage, True)
    if data.get("version") != review["version"]:
        raise Conflict("项目或证据已变化，请重新载入后核对")
    item = next(f for f in review["fields"] if f["field"] == field)
    prior = _previous(row, field)
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    event = dict(id=uuid.uuid4().hex, at=now, user=actor, field=field, action=action,
                 before=prior["value"], reason=reason, round=review["round"], prior=prior,
                 basis=_basis(row, field, stage), related=[row.get(k) or "" for k in FIELDS if k != field])
    if action == "undo":
        last = next((e for e in reversed(row.get("date_review_log") or []) if e["field"] == field), None)
        if not last or last["id"] != data.get("history_id") or not _can_undo(row, last, stage):
            raise Conflict("该字段已变更或已撤销，不能覆盖后续操作")
        row[field] = last["before"]
        for name, key in (("date_sources", "source"), ("date_reviews", "decision")):
            old = last["prior"][key]
            if old is None:
                row.get(name, {}).pop(field, None)
            else:
                row.setdefault(name, {})[field] = old
        event["undo_of"] = last["id"]
    else:
        value = prior["value"]
        if action in {"accept", "manual"}:
            value = item["candidate"] if action == "accept" else data.get("value")
            if not isinstance(value, str):
                raise ValueError("缺少日期或可采纳的候选")
            if not reason and (action == "manual" or not value):
                raise ValueError("手动修订或清空日期时须填写依据")
            error = _invalid(row, field, value, stage)
            if error:
                raise ValueError(error)
            row[field] = value
            source = dict(kind="manual" if action == "manual" else "reviewed", value=value, user=actor, at=now)
            if action == "accept" and value:
                dates = (row.get("date_evidence") or {}).get("dates") or {}
                proof = ([_stage_item(_events(row)[-1])] if field == "actual_completion" else dates.get(field, []))
                matching = [e for e in proof if e.get("value") == value and e.get("post_number")]
                if matching:
                    source["post_number"] = matching[-1]["post_number"]
            row.setdefault("date_sources", {})[field] = source
        row.setdefault("date_reviews", {})[field] = dict(id=event["id"], value=value, status=ACTIONS[action],
                                                         basis=event["basis"], at=now, user=actor)
        event["candidate"] = item["candidate"]
        event["evidence"] = item["evidence"]
    event.update(after=row.get(field) or "", after_key=_key(_previous(row, field)))
    row.setdefault("date_review_log", []).append(event)
    state.update(updated_at=now, last_reviewed_at=now)
