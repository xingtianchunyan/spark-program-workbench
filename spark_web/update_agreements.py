"""Source-local posting agreements. Never write to the legacy execution policy.

The project-tracking file owns the operator's decision. All committee views
are computed from it and a read-only execution snapshot. Only the timeline
editor sees review history, actor identities and mutation tokens.
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from zoneinfo import ZoneInfoNotFoundError

from . import execution_signals, project_tracking as tracking, report_periods, tracking_review
from .tracking_dates import BEIJING, date_string

LABELS = {"confirmed": "已确认", "proposed": "待确认", "legacy": "旧记录待核",
          "conflict": "有冲突", "deferred": "已暂缓", "unknown": "未记录"}
SOURCES = {"schedule": "每周更新", "first_due": "首次更新", "one_off": "单次安排"}
FIELDS = ("weekday", "time", "timezone", "first_due", "timing", "post_numbers")
PRIVATE = {"agreement_state", "agreement_log", "agreement_review", "update_agreement"}
_ZONES = {"北京时间": "Asia/Shanghai", "beijing time": "Asia/Shanghai", "china standard time": "Asia/Shanghai",
          "asia/shanghai": "Asia/Shanghai", "wat": "UTC+01:00", "lagos time": "UTC+01:00",
          "africa/lagos": "UTC+01:00", "utc": "UTC", "gmt": "UTC", "z": "UTC"}


def _zone(label):
    if not label:
        return ""
    if label.lower() in _ZONES:
        return _ZONES[label.lower()]
    fixed = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", label, re.I)
    if fixed:
        label = f"UTC{fixed[1]}{int(fixed[2]):02d}:{fixed[3] or '00'}"
    elif not re.fullmatch(r"[A-Za-z][A-Za-z_+-]*(?:/[A-Za-z0-9_+-]+){1,3}", label):
        raise ValueError("请填写 UTC 偏移量或地区时区，如 Asia/Shanghai")
    try:
        report_periods._zone(label)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("时区无效或本机缺少该地区时区数据，请核对") from exc
    return label


def _claims(row):
    signals = (row.get("date_evidence") or {}).get("signals") or []
    return [s for s in signals if isinstance(s, dict) and s.get("kind") in SOURCES
            and type(s.get("post_number")) is int and s["post_number"] > 0]


def _basis(row, claims):
    # React to changes to the cited agreement, not an unrelated discussion or
    # a new grant amount. Never silently transfer it across a new approval.
    stages = [(e.get("post_number"), e.get("status"), e.get("date"))
              for e in tracking_review._events(row) if e.get("status") != "Pending"]
    return tracking_review._key([row.get("topic_id"), row.get("proposal_date"), stages,
                                 row.get("manual_update_weekdays"), row.get("update_schedule"),
                                 row.get("update_date"), claims])


def _version(row, board_status):
    return tracking_review._key(["update_agreement", row, board_status])


def _validate(raw, row, claims):
    if not isinstance(raw, dict) or set(raw).difference(FIELDS):
        raise ValueError("请核对更新约定的字段")
    values = {}
    for key in FIELDS[:-1]:
        value = raw.get(key, "")
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError("更新约定格式不正确")
        values[key] = value.strip()
    weekday, first = values["weekday"], values["first_due"]
    if weekday not in ("", *tracking.WEEKDAYS) or not (weekday or first):
        raise ValueError("请至少确认更新星期或首次更新日期")
    if first and (date_string(first) != first or not "2000" <= first[:4] <= "2100"
                  or first < date_string(row.get("proposal_date"))):
        raise ValueError("首报日应为有效的 YYYY-MM-DD 日期，且不早于提案日")
    clock = values["time"]
    if clock and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
        raise ValueError("请按 24 小时制填写 HH:MM")
    if values["timing"] not in (("at", "by", "around") if clock else ("day",)):
        raise ValueError("请核对时刻与约定类型")
    _zone(values["timezone"])
    floors = raw.get("post_numbers", [])
    known = {s["post_number"] for s in claims}
    if not isinstance(floors, list) or any(type(n) is not int or n not in known for n in floors):
        raise ValueError("依据楼层不在本项目的更新约定中")
    values["post_numbers"] = sorted(set(floors))
    return values


def _schedule(item):
    day = item.get("weekday")
    clock = item.get("time") or ""
    return dict(weekday=day if day in tracking.WEEKDAYS else "", time=clock,
                timezone=item.get("timezone") or "", timing=item.get("timing") or ("at" if clock else "day"))


def _compatible(full, other):
    if other["weekday"] and other["weekday"] != full["weekday"]:
        return False
    if other["time"] and (other["time"], other["timing"]) != (full["time"], full["timing"]):
        return False
    return not other["timezone"] or _zone(other["timezone"]) == _zone(full["timezone"])


def _one_slot(slots):
    # One actual statement must contain all details. Never stitch a clock
    # from one reply to a timezone mentioned only in a separate reply.
    if not slots:
        return _schedule({})
    try:
        return next((s for s in slots if all(_compatible(s, other) for other in slots)), None)
    except ValueError:
        return None


def _candidate(row, claims):
    # A first date or a single exception is never a weekday recurrence.
    slots = [_schedule(c) for c in claims if c["kind"] == "schedule" and c.get("weekday") in tracking.WEEKDAYS]
    starts = [c for c in claims if c["kind"] == "first_due" and c.get("value")]
    first = list(dict.fromkeys(str(c["value"]) for c in starts))
    local = row.get("manual_update_weekdays") or {}
    old = []
    for i, entry in enumerate(row.get("update_schedule") or []):
        if not isinstance(entry, dict):
            continue
        if str(i) not in local and entry.get("weekday") in tracking.WEEKDAYS:
            old.append(_schedule(entry))
    for value in local.values():
        if value in tracking.WEEKDAYS:
            old.append(_schedule(dict(weekday=value, timezone="北京时间")))
    if not claims and date_string(row.get("update_date")):
        first = [date_string(row["update_date"])]
    weekly = _one_slot(slots if claims else old)
    initial = _one_slot([_schedule(c) for c in starts])
    conflict = (len(first) > 1 or weekly is None or initial is None or
                any(s.get("conflict") for s in claims if s["kind"] != "one_off"))
    raw_first = first[0] if len(first) == 1 else ""
    iso = date_string(raw_first) if date_string(raw_first) == raw_first else ""
    if not conflict and slots and starts:
        if iso:
            initial["weekday"] = tracking.WEEKDAYS[dt.date.fromisoformat(iso).weekday()]
        conflict = not _compatible(weekly, initial)
    values = weekly or _schedule({})
    if starts and not slots and initial:
        values = dict(initial, weekday="")
    if conflict:
        values = _schedule({})
    values["first_due"] = "" if conflict else iso
    values["post_numbers"] = [] if conflict else sorted({c["post_number"] for c in claims if c["kind"] != "one_off"})
    state = "proposed" if claims else "legacy" if old or first else "unknown"
    return values, raw_first, "conflict" if conflict else state, old


def _original(values):
    if not values:
        return ""
    mark = values["timing"]
    day = "每" + values["weekday"] if values["weekday"] else "仅首报" if values["first_due"] else ""
    clock = ("约 " if mark == "around" else "") + values["time"]
    return " ".join(filter(None, (day, clock, values["timezone"], "前" if mark == "by" else "")))


def _summary(state):
    if not state:
        return "未人工核对"
    values = state["values"]
    return " · ".join(filter(None, (LABELS[state["status"]], _original(values), values.get("first_due"))))


def _can_undo(row, last, basis):
    state = row.get("agreement_state")
    return bool(last and state and last["action"] != "undo" and last["id"] == state.get("id")
                and last["after_key"] == tracking_review._key(state) and last["basis"] == basis)


def _editor(row, board_status, values, basis):
    history = []
    for entry in reversed(row.get("agreement_log") or []):
        record = {k: entry[k] for k in ("id", "action", "user", "at", "reason", "before", "after")}
        history.append({**record, "can_undo": not history and _can_undo(row, entry, basis)})
    return dict(version=_version(row, board_status), values=values, history=history,
                locked=bool(row.get("agreement_state")))


def _context(conn, topic, week):
    if conn is None:
        return {}, execution_signals.defaults()
    observed = execution_signals._read(conn, "execution_history:" + topic)
    if week and observed and observed.get("week") != week:
        observed = {**observed, "incomplete": True}
    return observed, execution_signals.settings(conn, topic)


def presentation(row, board_status="", *, conn=None, week=None, can_review=False):
    """Construct one public view for all clients and an optional editor projection."""
    from .agreement_preview import beijing_time, simulate

    claims = _claims(row)
    basis = _basis(row, claims)
    values, first, status, old = _candidate(row, claims)
    decision = row.get("agreement_state")
    notices = []
    if decision:
        values = decision["values"]
        first = values["first_due"]
        status = decision["status"]
        if decision.get("basis") != basis:
            status = "conflict"
            notices.append("复核后约定依据发生变化，保留上次记录，需重新确认")
    elif status == "conflict":
        notices.append("多个说法不一致，请核对原帖")
    elif status == "proposed":
        if any(c.get("conditional") for c in claims):
            notices.append("包含申请人提出的备选安排，尚未人工确认")
        else:
            notices.append("来自申请人发言，尚未人工确认")
    elif status == "legacy":
        notices.append("沿用时间线旧记录，请核对原始约定")
    if row.get("evidence_complete") is False:
        notices.append("上次抓取不完整，请重新核对楼层")
        status = "conflict"
    if board_status not in ("", "In-Progress"):
        status = "conflict"
        notices.append("看板阶段已变化，请先核实项目状态")
    if status == "deferred":
        notices.append("已暂缓核对，未启用约定")
    try:
        zone = _zone(values["timezone"])
    except ValueError:
        status, zone = "conflict", ""
        notices.append("时区不明确，请核对原文")
    if (values["weekday"] or first) and not zone:
        notices.append("时区未注明")
    if values["timing"] == "around":
        notices.append("约定为大致时间，不作硬截止")
    if not decision and claims and old:
        notices.append("时间线旧记录为" + "、".join(dict.fromkeys(_original(v) for v in old)))
    if first and not values["first_due"]:
        notices.append("首报具体日期待核")
    if not decision and any(c["kind"] == "one_off" for c in claims):
        notices.append("单次安排另列，未改变固定周期")
    topic = str(row["topic_id"])
    observation, policy = _context(conn, topic, week)
    reference = execution_signals._day(observation.get("observed")) or dt.datetime.now(BEIJING).date()
    normalized = dict(values, timezone=zone, zone_label=values["timezone"])
    beijing = beijing_time(normalized, reference) if zone and (values["weekday"] or values["first_due"]) else ""
    if not decision and status == "conflict":
        beijing = ""
    if first and values["first_due"] and zone and zone != "Asia/Shanghai":
        converted = beijing_time(dict(normalized, weekday=""), reference)
        first += "（当地）" + ("，北京 " + converted if converted else "")
    evidence = [dict(post_number=e["post_number"], label=SOURCES[e["kind"]],
                     summary=str(e.get("summary") or e.get("value") or "")[:220],
                     selected=e["post_number"] in values["post_numbers"] and status == "confirmed")
                for e in claims]
    simulation = simulate(normalized if status == "confirmed" else {}, observation, policy,
                          warning="" if status == "confirmed" else LABELS[status])
    public = dict(status=status, status_label=LABELS[status], original=_original(values), timezone=values["timezone"],
                  beijing=beijing, first_due=first, evidence=evidence, notice="；".join(notices),
                  simulation=simulation)
    result = {"update_agreement": public}
    if can_review:
        result["agreement_review"] = _editor(row, board_status, values, basis)
    return result


@tracking._serial
def decide(data, actor, board):
    """Re-resolve every reference and check the project version under the tracking writer lock."""
    if not actor or not isinstance(data, dict) or data.get("action") not in ("confirm", "defer", "undo"):
        raise ValueError("不支持的约定核对操作")
    action = data["action"]
    topic = str(data.get("topic_id") or "")
    reason = data.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 500 or (action != "undo" and not reason.strip()):
        raise ValueError("请填写 500 字以内的核对依据")
    current = tracking.load(for_update=True)
    row = next((r for r in current["projects"] if str(r["topic_id"]) == topic), None)
    if not row or not re.fullmatch(r"[1-9]\d{0,14}", topic):
        raise ValueError("未找到核对项目")
    source = board() if callable(board) else board
    stage = tracking._board_posts(source)[1].get(topic, "") if source else ""
    if (_version(row, stage) != data.get("version") or stage not in ("", "In-Progress")
            or row.get("current_status") != "In-Progress"):
        raise tracking_review.Conflict("项目、阶段或依据发生变化，请重新载入")
    claims = _claims(row)
    basis = _basis(row, claims)
    prior = row.get("agreement_state")
    log = row.setdefault("agreement_log", [])
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    event = dict(id=uuid.uuid4().hex, at=now, action=action, user=actor, reason=reason.strip(),
                 before=_summary(prior), prior=prior, basis=basis)
    if action == "undo":
        if not log or log[-1]["id"] != data.get("history_id") or not _can_undo(row, log[-1], basis):
            raise tracking_review.Conflict("约定已变动，无法覆盖后续复核记录")
        event["undo_of"] = log[-1]["id"]
        restored = log[-1]["prior"]
        if restored:
            row["agreement_state"] = restored
        else:
            row.pop("agreement_state", None)
    else:
        if action == "confirm":
            if row.get("evidence_complete") is False:
                raise ValueError("抓取不完整，请先核对原帖后刷新")
            values = _validate(data.get("values"), row, claims)
        else:
            values = prior["values"] if prior else _candidate(row, claims)[0]
        row["agreement_state"] = dict(id=event["id"], values=values, basis=basis,
                                      status="confirmed" if action == "confirm" else "deferred")
        event["evidence"] = [c for c in claims if c["post_number"] in values["post_numbers"]]
    event.update(after=_summary(row.get("agreement_state")), after_key=tracking_review._key(row.get("agreement_state")))
    log.append(event)
    current.update(last_reviewed_at=now, updated_at=now)
    tracking.save(current)
    return current
