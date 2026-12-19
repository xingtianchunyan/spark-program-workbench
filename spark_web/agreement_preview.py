"""Read-only projection of a confirmed agreement and an existing forum snapshot.

No database, network, wall clock, published decisions or reminder queues are
consulted here. A preview can never become an input to the execution engine.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from . import execution_signals as signals, report_periods
from .meeting_agenda import BEIJING
from .project_tracking import WEEKDAYS


class _Pause(Exception):
    """Only these fixed, public explanations may be shown to the committee."""


_INVALID = (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError)
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class _Rule:
    weekday: int | None
    first: date | None
    clock: time | None
    zone: tzinfo

    def in_beijing(self, day):
        local = datetime.combine(day, self.clock or time.min, self.zone)
        if self.clock is None:
            # A foreign calendar date can straddle two days in Beijing.
            if any(local.replace(hour=h).utcoffset() != BEIJING.utcoffset(None) for h in (0, 23)):
                raise _Pause("缺少当地具体时刻，无法确定北京时间。")
            return day
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise _Pause("当地时刻在夏令时切换时重复或不存在，请核对。")
        return local.astimezone(BEIJING)

    def following(self, day):
        if self.weekday is None:
            raise _Pause("已收到首报，后续每周更新日尚未确认。")
        return day + _DAY * ((self.weekday - day.weekday()) % 7 or 7)

    def first_after(self, start):
        # Start dates are Beijing dates. Include a local weekday just before
        # the boundary in case its deadline crosses midnight in Beijing.
        candidate = self.following(start - 2 * _DAY)
        while _calendar(self.in_beijing(candidate)) <= start:
            candidate += 7 * _DAY
        return candidate

    def source_date(self, beijing_day):
        # The existing manually confirmed first_due_date is in Beijing.
        matches = []
        for delta in (-1, 0, 1):
            local = beijing_day + delta * _DAY
            if _calendar(self.in_beijing(local)) == beijing_day:
                matches.append(local)
        if len(matches) != 1:
            raise _Pause("无法唯一确定首报的当地日期，请核对。")
        return matches[0]


def _calendar(value):
    return value.date() if isinstance(value, datetime) else value


def _format(value):
    return value.strftime("%Y-%m-%d %H:%M") if isinstance(value, datetime) else value.isoformat()


def _rule(values):
    first = date.fromisoformat(values["first_due"]) if values.get("first_due") else None
    weekday = WEEKDAYS.index(values["weekday"]) if values.get("weekday") else None
    if first is None and weekday is None:
        raise _Pause("请先确认每周更新日或首报日期。")
    if not values.get("timezone"):
        raise _Pause("未说明时区，无法确定北京时间。")
    try:
        zone = report_periods._zone(values["timezone"])
    except _INVALID:
        raise _Pause("原始时区无法识别，请核对。") from None
    clock = time.fromisoformat(values["time"]) if values.get("time") else None
    timing = values.get("timing", "day")
    if (timing not in ("day", "at", "by", "around") or
            (timing == "day") != (clock is None) or
            (clock and clock.strftime("%H:%M") != values["time"])):
        raise _Pause("更新时刻不完整，请核对。")
    return _Rule(weekday, first, clock, zone)


def beijing_time(values, reference: date) -> str:
    """Display the next occurrence on or after the Beijing reference date."""
    try:
        rule = _rule(values)
        weekly = rule.weekday is not None
        local = rule.first_after(reference - _DAY) if weekly else rule.first
        when = rule.in_beijing(local)
        label = "每" + WEEKDAYS[when.weekday()] if weekly else _calendar(when).isoformat()
        if rule.clock:
            label += (" 约 " if values["timing"] == "around" else " ") + when.strftime("%H:%M")
            if values["timing"] == "by":
                label += " 前"
        return label
    except (_Pause, *_INVALID):
        return ""


def _start(policy, tracking, events, approved):
    for field in ("agreed_start", "first_payment_date"):
        value = policy.get(field) or tracking.get(field)
        if value:
            return date.fromisoformat(value)
    # Match the execution engine's independent evidence requirement. Neither
    # an approval, a payment promise nor an applicant's receipt is a start.
    anchor = next((e["date"] for e in events if e["floor"] == approved), "")
    transfers = {e["first_payment"] for e in events if e.get("explicit_transfer_date")
                 and e.get("first_payment") and e["floor"] >= approved}
    if anchor and len(transfers) == 1 and min(transfers) >= anchor:
        return date.fromisoformat(transfers.pop())


def _check_review(events):
    review = {}
    # Reuse the pure request/response matcher on copies, including supplement
    # handling. None of the resulting summaries, excerpts or hashes are public.
    signals._review([{"summary": "", "digest": "", "updated": "", **e} for e in events], review)
    if review.get("terminal"):
        raise _Pause("已记录结项或关停决定，暂停模拟。")
    if review.get("waiting"):
        raise _Pause("正在等待申请人补充材料，暂停模拟。")
    if review.get("requests") or review.get("warning"):
        raise _Pause("有待处理的评审申请或问题，暂停模拟。")


def _covered(rule, first, event):
    """Return one local deadline covered by this report, never its posting week by default."""
    posted = date.fromisoformat(event["date"])
    stamp = _instant(event.get("posted_at"))
    if stamp:
        posted = stamp.astimezone(rule.zone).date()
    elif not event.get("period_end") and rule.zone != BEIJING:
        raise _Pause("缺少周报发布时刻，无法确定当地周期。")
    end = date.fromisoformat(event["period_end"]) if event.get("period_end") else posted
    if end < first - 6 * _DAY or end > posted + 6 * _DAY:
        raise _Pause("报告周期与首报或发帖日期冲突，请核对。")
    if rule.weekday is None:
        return first
    second = rule.following(first)
    # Explicit periods can end just before the agreed reporting day. Match
    # the nearest deadline; without a period only credit an elapsed one.
    if event.get("period_end"):
        if end < second:
            return min((first, second), key=lambda day: abs(day - end))
        end += 3 * _DAY
    if end < second:
        return first
    return second + timedelta(weeks=(end - second).days // 7)


def _record(result, event):
    result["last_update"] = event["date"]
    result["period"] = event.get("period_end") or ""


def _instant(raw):
    if raw:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if stamp.tzinfo:
            return stamp


def _history(observation, result):
    """Retain verifiable reports even when the snapshot cannot support an estimate."""
    observed = signals._day(observation.get("observed") or observation.get("observed_at"))
    result["as_of"] = str(observed or "")
    instant = _instant(observation.get("observed_at"))
    events = sorted(observation.get("events", ()), key=lambda e: e["floor"])
    approved = max((e["floor"] for e in events if e.get("approval")), default=1)
    reports = []
    incomplete = observation.get("incomplete") or "events" not in observation or not observed
    if observation.get("observed_at") and (not instant or instant.astimezone(BEIJING).date() != observed):
        incomplete = True
    approval_day = None
    for event in events:
        if event["floor"] < approved or event["floor"] == 1:
            continue
        day = signals._day(event.get("date"))
        posted = _instant(event.get("posted_at"))
        edited = _instant(event.get("updated"))
        if (not day or str(day) != event["date"] or (observed and day > observed)
                or (approval_day and day < approval_day)
                or (edited and observed and edited.astimezone(BEIJING).date() > observed)
                or (instant and any(stamp > instant for stamp in (posted, edited) if stamp))):
            incomplete = True
            continue
        if event["floor"] == approved:
            approval_day = day
            continue
        if event.get("applicant") and not event.get("report_kind"):
            incomplete = True
        if not event.get("progress") and event.get("report_kind") != "report":
            continue
        period = event.get("period_end")
        if (not event.get("applicant") or event.get("report_kind") != "report" or not event.get("progress")
                or event.get("period_conflict") or (period and str(signals._day(period) or "") != period)
                or (event.get("posted_at") and signals._day(event["posted_at"]) != day)):
            incomplete = True
            continue
        reports.append(event)
        _record(result, event)
    if incomplete:
        raise _Pause("论坛快照或周报依据不完整，请核对后再模拟。")
    return events, reports, approved, approval_day


def _preview(values, observation, policy, warning, result):
    events, reports, approved, approval_day = _history(observation, result)
    if not values:
        raise _Pause("更新约定尚未确认，暂停模拟。")
    if warning:
        raise _Pause("更新依据待核对，暂停模拟。")
    _check_review(events)
    rule = _rule(values)
    if values.get("timing") == "around":
        raise _Pause("约略时刻仅供参考，不据此推算截止或提醒时间。")
    start = _start(policy, observation.get("tracking", {}), events, approved)
    first = rule.first
    if policy.get("first_due_date"):
        manual = date.fromisoformat(policy["first_due_date"])
        if first and _calendar(rule.in_beijing(first)) != manual:
            raise _Pause("首报日期与原有提醒设置不一致，请核对。")
        first = first or rule.source_date(manual)
    if not first:
        if not start:
            raise _Pause("缺少约定开始日、实际首款日期或明确首报日期。")
        first = rule.first_after(start)
    first_beijing = _calendar(rule.in_beijing(first))
    if start and first_beijing < start:
        raise _Pause("首报早于起算日期，请核对。")
    if approval_day and first_beijing < approval_day:
        raise _Pause("首报早于本次立项日期，请核对。")
    covered = {}
    for event in reports:
        if date.fromisoformat(event["date"]) >= (start or first_beijing - 6 * _DAY):
            covered.setdefault(_covered(rule, first, event), event)
    due = first
    if covered:
        latest = max(covered)
        _record(result, covered[latest])
        due = rule.following(latest)
    deadline = rule.in_beijing(due)
    key = "late_days" if covered else "first_days"
    grace = policy.get(key, signals.defaults()[key])
    if type(grace) is not int or not 1 <= grace <= 365:
        raise _Pause("宽限期设置无效，请核对。")
    result.update(due=_format(deadline), grace_days=grace, remind_at=_format(deadline + grace * _DAY))
    floor = covered[max(covered)]["floor"] if covered else approved
    if any(e.get("decision") == "提醒更新" and e["floor"] > floor
           and e["date"] >= _calendar(deadline).isoformat() for e in events):
        result.update(remind_at="", note="本期已有催更记录，不重复模拟提醒。")


def simulate(values, observation, policy, *, warning=""):
    """Use only supplied facts. Never return raw settings, warnings or forum content."""
    result = dict(last_update="", period="", as_of="", due="", grace_days=None, remind_at="", note="")
    try:
        _preview(values, observation, policy, warning, result)
    except _Pause as exc:
        result["note"] = str(exc)
    except _INVALID:
        result["note"] = "约定或论坛快照格式异常，请核对。"
    return result
