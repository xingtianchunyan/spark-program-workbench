"""An explicit Beijing supplement interval, separate from material and publication dates."""
from datetime import date, datetime, timedelta
import re

from . import agenda_rounds, review_calendar as cal, review_reconcile as pairs
from .storage import ReviewConflict, checksum


def interval(owner, data):
    """Only collect adjacent-week supplements. The original seven days never shrink."""
    first = date.fromisoformat(owner) + timedelta(days=7)
    last = first + timedelta(days=6)
    values = {}
    for key in ("start", "end"):
        value = data.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
            raise ValueError("请填写补评起止日期与北京时间，精确到分钟")
        if not first <= datetime.fromisoformat(value).date() <= last:
            raise ValueError(f"补评范围须在相邻一期内（{first} 至 {last}）")
        values[key] = value
    if values["start"] > values["end"]:
        raise ValueError("补评结束时间不能早于开始时间")
    return values


def contains(window, stamp):
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if when.tzinfo is None:
            return False
        minute = when.astimezone(cal.ZONE).strftime("%Y-%m-%dT%H:%M")
        return window["start"] <= minute <= window["end"]
    except (AttributeError, ValueError, OverflowError):
        return False


def _plan(conn, owner, current, window, records):
    rows, allowed, versions = [], {}, []
    if owner == cal.earlier(current):
        result, checks = pairs._preview(conn, current, current, records, window=True)
        for item in result["items"]:
            topic = item["topic_id"]
            check = checks[topic]
            incoming = check["incoming"]
            state, reason = item["state"], item["reason"]
            if item["can_merge"]:
                if check["initial"]:
                    state, reason = "保留分期", "有过人工撤销，需手动选择是否再次归并。"
                elif not all(contains(window, v["updated_at"]) for v in incoming):
                    state, reason = "保留分期", "存在时段之外或时间未明确的意见，整项保留待核对。"
                else:
                    allowed[topic] = check
                    state = {"supplement": "归入补评", "late_round": "原期另开一轮",
                             "continue": "继续原期"}[item["mode"]]
            if state in ("仅一期", "无需归并", "已沿用"):
                continue
            versions.append([topic, item["revision"], state, item["evidence_at"]])
            rows.append(dict(topic_id=topic, title=item["title"], state=state, reason=reason,
                             review_required=bool(item["review_required"] and (topic in allowed or item["can_review"])),
                             material_at=item["material_at"] or item["evidence_at"],
                             material_floor=(item["periods"][1] or {}).get("floor") if item["evidence_at"] else None,
                             automatic=topic in allowed, count=len(incoming)))
    return dict(week=owner, window=window, items=rows, total=len(allowed), future=owner==current,
                fingerprint=checksum([owner, current, window, versions])), allowed


def summary(conn, current, period, records):
    return _plan(conn, period["week"], current, period["window"], records)[0]["items"]


def _apply(conn, owner, current, records, actor, now, window, checks):
    for topic, check in checks.items():
        pairs._apply(conn, current, records, actor, now, owner, current, topic, "merge", check, window=window)


def configure(conn, current, data, records, actor, now):
    owner = data.get("week")
    selected = next((e for e in cal.view(conn, current, now)["periods"][:2] if e["week"] == owner), None)
    if not selected or selected["revision"] != data.get("revision"):
        raise ReviewConflict("会议日程已变化，请刷新后核对")
    if selected["status"] in ("finished", "live") or cal.live_week(conn, "") == current:
        raise ReviewConflict("会议进行中或本期已结束，不能修改补评时段")
    cal.assert_open(conn, owner, now)
    if selected["status"] != "cancelled" and not selected["changed"]:
        raise ReviewConflict("请先临时取消本期会议或调整会议时间")
    window = interval(owner, data)
    plan, checks = _plan(conn, owner, current, window, records)
    if data["action"] == "preview_window":
        return plan
    if plan["fingerprint"] != data.get("fingerprint"):
        raise ReviewConflict("两期材料、意见或决议已变化，请重新预览补评范围")
    row = cal.get(conn, cal.EVENT+owner)
    row.update(window=window, edited_at=now, window_actor=actor)
    cal.put(conn, cal.EVENT+owner, row)
    _apply(conn, owner, current, records, actor, now, window, checks)
    return plan


def on_sync(conn, current, read, now):
    # A schedule may be set on Tuesday, before either Wednesday's roster or
    # the forum's late Tuesday material has arrived. Never run on a GET.
    owner = cal.earlier(current)
    row = cal.get(conn, cal.EVENT+owner)
    end = cal._cutoff(owner, row)
    if (not row.get("window") or row.get("status") == "finished" or cal.live_week(conn, "")
            or (end and cal._now(now) >= end)):
        return
    records = read(connection=conn)
    _, checks = _plan(conn, owner, current, row["window"], records)
    _apply(conn, owner, current, records, row["window_actor"], now, row["window"], checks)


def submission_routes(conn, current, links, now):
    """Window changes never undo saved associations or affect manual ones."""
    if not links:
        return links
    owner = cal.earlier(current)
    event = cal.get(conn, cal.EVENT+owner)
    window = event.get("window")
    end = cal._cutoff(owner, event)
    if end and cal._now(now) >= end:
        return {topic: cal._handoff(owner) if link.get("week") == owner else link
                for topic, link in links.items()}
    if window and contains(window, now) and event.get("status") != "finished":
        return links
    result = dict(links)
    for topic, link in links.items():
        if link.get("week") != owner or (link.get("reconciled") and not link.get("windowed")):
            continue
        if window or link.get("windowed"):
            result[topic] = dict(from_week=owner, separate=True,
                                 reason="当前不在补评时段，已有归并保留，新意见计入本期。")
    return result


def begin_independent(conn, current, topic, now):
    """First new ballot outside the interval starts an independent later seat.

    Keep prior ballots in the original pair. Reset just the later seat's vote
    boundary. Its number was reserved by the weekly rollover and never used as
    an independent round. A concurrent change invalidates the client's material.
    """
    owner = cal.earlier(current)
    finished = cal.closed_for(cal.get(conn, cal.EVENT+owner), topic)
    if not cal.get(conn, pairs._key(topic, current)).get("window") and not finished:
        # A pre-window continuation may still be in the old routing index.
        # Retire that pointer as soon as a separate later submission is accepted.
        links = cal.get(conn, cal.LINKS+current)
        previous = cal.earlier(current)
        if (links.get(topic, {}).get("week") == previous and cal.get(conn, cal.EVENT+previous).get("window")
                and not cal.input_routes(conn, current, now).get(topic, {}).get("week")):
            links[topic] = dict(from_week=previous, separate=True, reason="时段外已有本期意见，保留分期。")
            cal.put(conn, cal.LINKS+current, links)
        return
    pair = pairs.links(conn).get((current, topic))
    if not pair or pair["later"] != current or not (pair.get("window") or finished):
        return
    if cal.input_routes(conn, current, now).get(topic, {}).get("week"):
        raise ReviewConflict("补评归属刚刚变化，请刷新后再提交")
    if cal.live_week(conn, ""):
        raise ReviewConflict("会议进行中，请刷新后再提交")
    info = agenda_rounds.read(conn, topic, current)
    number = info["number"]
    agenda_rounds.archive(conn, topic, current, info, now, "原期已结束，本期独立评审" if finished else "补评时段外的新意见")
    info.update(number=number, separate_since=now)
    agenda_rounds.write(conn, topic, current, info)
