"""Attribute applicant reports to their reporting period without assuming a posting timezone."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .meeting_agenda import BEIJING
from .project_tracking import WEEKDAYS


# Match a report or substantive work in its own sentence. In particular, the
# word "fixed" in a grant amount and "completed" in a payment are not work.
_REPORT = re.compile(
    r"周报|本周(?:工作|开发)?(?:进展|进度|更新)|(?:进度|进展)(?:更新|报告)|"
    r"\b(?:weekly|week\s*#?\d+|this week['’]s|progress)\s+(?:progress\s+)?(?:report|update)\b|"
    r"\breporting period\b|\bweek\s*#?\d+\s*[:.：]|"
    r"\b(?:update|report) for week\s*#?\d+\b", re.I)
_WORK = re.compile(
    r"已(?:经)?(?:完成|提交代码|集成|上线|部署|实现|修复)|(?:完成|上线|部署|实现|发布|修复)了|测试通过|"
    r"\b(?:shipped|implemented|released|deployed|integrated|completed|finished|built|merged|"
    r"added|fixed (?:the |a )?(?:bug|issue|error|crash|regression)|changelog)\b", re.I)
_PROMISE = re.compile(
    r"(?:下周|每周|下次|预计|计划|准备|届时|拟于|将(?:会|于|在|发布|提交|更新)|尚未|暂未|暂无|还没|未能|没有|不会)|"
    r"\b(?:will|shall|plan to|going to|look(?:ing)? forward to|next (?:week|weekly|update)|"
    r"(?:every|next) (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"not yet|not|haven['’]t|hasn['’]t|no progress|due (?:on|by)|intend to)\b|['’]ll\b", re.I)
_REFERENCE = re.compile(
    r"(?:见上|上面|上文|上帖|此前|上一楼|已发过|已经?在.{0,16}(?:发布|提交))|"
    r"\b(?:above|earlier|already (?:posted|shared|submitted)|previously|as (?:mentioned|stated)|"
    r"following my|apologies for the late|(?:in|and|from) (?:our|the|my) (?:week\s*#?\d+|weekly) "
    r"(?:progress )?(?:report|update)|see (?:my|the) "
    r"(?:previous|last)|thanks? for (?:the|your))\b", re.I)
_RECEIPT = re.compile(
    r"收款|到账|已收|确认收到|钱包地址|(?:资金|款项|转账|支付).{0,10}完成|"
    r"\b(?:receipt|wallet address|received.{0,40}(?:payment|installment|funds|transfer)|"
    r"(?:payment|installment|disbursement|transfer).{0,70}(?:received|completed))\b", re.I)
_EXTRA = re.compile(r"补充(?:材料|说明|证据)|补件|附件|做了以下改进|感谢委员会复测|"
                    r"\b(?:additional evidence|supplement(?:al)?|as requested|requested (?:demo|video|evidence)|"
                    r"thanks? for the follow-up|answers to (?:your|the committee)|thank you for the follow-up)\b", re.I)

# Extract dates only from the report heading or an explicit period line.
# Dates in transaction history, a later milestone or a promise must not count.
_PERIOD = re.compile(r"reporting period|week ending|报告周期|汇报周期|报告期间|周报周期|截至日期", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(?:" + "|".join(_MONTHS) + r")[a-z]*\.?"
_DATE = re.compile(
    rf"(?<!\d)(?:20\d\d[-/年]\d{{1,2}}[-/月]\d{{1,2}}日?|20\d\d\s+{_MONTH}\s+\d{{1,2}}|"
    rf"\d{{1,2}}\s+{_MONTH},?\s+20\d\d|{_MONTH}\s+\d{{1,2}},?\s+20\d\d)(?!\d)", re.I)


def _date(text):
    parts = re.findall(r"[a-z]+|\d+", text.lower())
    a, b, c = [(_MONTHS.index(p[:3]) + 1 if p.isalpha() else int(p)) for p in parts]
    if a > 31:
        return date(a, b, c)
    return date(c, a, b) if parts[0].isalpha() else date(c, b, a)


def report_evidence(text, flags, *, supplement=False):
    prose = re.sub(r"https?://\S+|@[\w.-]+|^[ \t]*>.*$", " ", text, flags=re.M)
    work = receipt = promise = reference = explicit = False
    periods, headings = set(), set()
    for clause in re.split(r"[。！？!？；;\n]|(?<=\.)\s+", prose):
        if not clause.strip():
            continue
        if _REFERENCE.search(clause):
            reference = True
            continue
        if _PROMISE.search(clause):
            promise = True
            continue
        if _RECEIPT.search(clause) and not _REPORT.search(clause):
            receipt = True
            continue
        if _REPORT.search(clause):
            explicit = True
            dates = _DATE.findall(clause[:180])
            if dates:
                (periods if _PERIOD.search(clause) else headings).add(dates[-1])
        elif _WORK.search(clause):
            work = True
    if explicit or (work and not flags and not supplement and not _EXTRA.search(prose)):
        report = {"progress": True, "report_kind": "report"}
        try:
            dates = {_date(s) for s in (periods or headings)}
            if len(dates) == 1:
                report["period_end"] = str(dates.pop())
            elif dates:
                report["period_conflict"] = True
        except ValueError:
            report["period_conflict"] = True
        return report
    kind = ("request" if flags else "supplement" if supplement or _EXTRA.search(prose) else
            "reference" if reference else "receipt" if receipt else "promise" if promise else "other")
    return {"progress": False, "report_kind": kind}


def _zone(label):
    fixed = re.fullmatch(r"(?:(?:UTC|GMT))?([+-])(\d{1,2})(?::?(\d{2}))?", label, re.I)
    if fixed:
        minutes = int(fixed[3] or 0)
        hours = int(fixed[2])
        if minutes >= 60 or hours * 60 + minutes > 840:
            raise ValueError
        delta = timedelta(hours=hours, minutes=minutes)
        return timezone(delta if fixed[1] == "+" else -delta)
    if label in ("UTC", "GMT", "Z"):
        return timezone.utc
    if label == "Asia/Shanghai":
        return BEIJING
    if "/" not in label:
        raise ValueError
    return ZoneInfo(label)


@dataclass(frozen=True)
class Schedule:
    # The recurrence lives on the original calendar. Convert each occurrence
    # separately, since the Beijing weekday can change with daylight saving.
    first: date
    clock: time | None = None
    zone: tzinfo = BEIJING

    def deadline(self, cycle):
        at = datetime.combine(self.first + timedelta(weeks=cycle), self.clock or time(), self.zone)
        return at.astimezone(BEIJING)

    def _posted(self, event):
        if self.clock and event.get("posted_at"):
            instant = datetime.fromisoformat(event["posted_at"].replace("Z", "+00:00"))
            if instant.tzinfo:
                return instant.astimezone(self.zone)

    def on_time(self, event, cycle):
        when = self._posted(event)
        due = self.deadline(cycle)
        if when is not None:
            return when <= due
        # A date without a clock cannot prove the hour of delivery.
        posted = date.fromisoformat(event["date"])
        return posted < due.date() if self.clock else posted <= due.date()

    def cycle(self, event):
        when = self._posted(event)
        posted = when.date() if when is not None else date.fromisoformat(event["date"])
        end = date.fromisoformat(event["period_end"]) if event.get("period_end") else posted
        if event.get("period_conflict") or (event.get("period_end") and
                (end > posted + timedelta(days=6) or end < self.first - timedelta(days=6))):
            raise ValueError("周报周期存在冲突，请核对")
        # An explicit reporting period may end a day before the due date.
        # Match it to the nearest deadline; a posting timestamp alone can
        # only cover an elapsed deadline or the initial early report.
        offset = 3 if event.get("period_end") else 0
        return max(0, ((end - self.first).days + offset) // 7)


def weekly_schedule(tracking, start, due):
    """Read explicit structured agreements only. Manual weekdays are already in Beijing."""
    slots = set()
    manual = tracking.get("manual_update_weekdays") or {}
    unconfirmed = False
    for index, item in enumerate(tracking.get("update_schedule") or []):
        if not isinstance(item, dict):
            continue
        key = str(index)
        day = manual.get(key, item.get("weekday"))
        if day not in WEEKDAYS:
            continue
        zone, clock = item.get("timezone"), item.get("time")
        if key in manual:
            zone = clock = None
        elif item.get("confirmed") is not True and (item.get("text") or zone or clock or "confirmed" in item):
            unconfirmed = True
            continue
        slots.add((WEEKDAYS.index(day), str(zone or ""), str(clock or "")))
    if not slots or len(slots) > 1:
        if not due and (slots or unconfirmed):
            raise ValueError("有多个约定更新日或约定尚未确认，请核对首次应更新日期")
        return Schedule(due or start + timedelta(weeks=1))
    weekday, zone, clock = slots.pop()
    if not zone and not clock:
        return Schedule(due or start + timedelta(days=(weekday - start.weekday()) % 7 or 7))
    try:
        if not re.fullmatch(r"\d{2}:\d{2}", clock):
            raise ValueError
        rule = Schedule(due or start, time.fromisoformat(clock), _zone(zone))
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("约定的时区或时间缺失或无效，请核对") from None
    # first_due_date is already a Beijing calendar date. It overrides a
    # disagreeing weekday rather than being converted a second time.
    offset = (weekday - rule.first.weekday() + 3) % 7 - 3
    candidate = Schedule(rule.first + timedelta(days=offset), rule.clock, rule.zone)
    if due:
        return candidate if candidate.deadline(0).date() == due else Schedule(due)
    if candidate.deadline(0).date() <= start:
        return Schedule(candidate.first + timedelta(weeks=1), candidate.clock, candidate.zone)
    return candidate
