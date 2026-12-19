"""Read evidence from a complete topic without persisting any interpretation.

Only explicit start and deadline statements can enter dates. Nothing here is a
confirmed value. Promises and schedules must stay out of the reminder path.
"""
from __future__ import annotations

import datetime as dt
import re

from .tracking_dates import date_string, report_dates


_ACTUAL = re.compile(
    r"实际(?:开工|启动|开始)(?:日期?)?|已(?:经)?(?:于|在)?.{0,25}(?:开工|正式启动|开始(?:项目)?开发)|"
    r"(?:我|我们)?(?:于|在)\s*20\d\d.{4,16}正式(?:开工|启动|开始项目开发)|"
    r"(?:项目|开发工作).{0,22}(?:正式开工|正式启动|已开始)|"
    r"\b(?:actual start(?: date)?|(?:work|development|(?:the )?project) (?:has )?(?:officially )?(?:began|started)|"
    r"(?:i|we) (?:have )?(?:officially )?(?:started|began) "
    r"(?:work(?:ing)?(?: on (?:the |this )?project)?|development|(?:the |this )?project))\b", re.I)
_AGREED = re.compile(
    r"开工|项目启动|启动项目|开始(?:此|本|该)?项目|开始开发|"
    r"\b(?:start date|(?:work|project|development) (?:will )?starts?|(?:will|to) start (?:work|development))\b", re.I)
_END = re.compile(
    r"(?:计划|预计|约定|最终)(?:结项|截止|完工|完成日期|交付日期)|"
    r"项目截止|(?:预计|计划|约定)(?:于|在)?.{0,24}(?:结项|完工|完成项目)|"
    r"\b(?:(?:planned|target|expected|scheduled|agreed) completion(?: date)?|"
    r"project (?:deadline|end date|due date)|final (?:delivery date|deadline)|"
    r"(?:we will complete (?:the |this )?project|project (?:is due|will (?:end|finish))) by)\b", re.I)
_EXTENSION = re.compile(r"延(?:期|长)?[至到]|顺延至|\b(?:extended (?:to|until)|extension (?:to|until))\b", re.I)
_FORMAL = re.compile(r"批准|同意|确认|已延期|已延长|已顺延|\b(?:approve[ds]?|confirm(?:ed)?|granted|has been extended)\b", re.I)
_UNCERTAIN = re.compile(
    r"如果|假如|若|可能|拟申请|尚待|希望|申请延期|待批准|取决于|尚未|并未|没有|并非|"
    r"不(?:是|批准|同意|予|确定)|未(?:批准|同意|能|实际)|拒绝|"
    r"\b(?:if|would|could|may be|might|(?<!extension )request(?:ed|ing)?|tentative|pending|subject to|"
    r"declined|rejected|denied|"
    r"not|never|no longer|didn['’]t|hasn['’]t|haven['’]t)\b|[?？]", re.I)
_FUTURE = re.compile(r"预计|计划|约定|拟于|准备|将于|打算|\b(?:plan|intend|will|proposed|scheduled)\b", re.I)
_OTHER = re.compile(r"里程碑|阶段|审核|评审|周报|首款|尾款|付款|\b(?:milestone|phase|review|report|payment|funds)\b", re.I)
_DATE_GAP = re.compile(
    r"(?:[\s,，:：()（）-]|于|在|为|是|日|期|(?:周|星期)[一二三四五六日天]|"
    r"\b(?:on|by|is|was|as|of|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b)*", re.I)
_RETRACT = re.compile(
    r"(?:撤回|取消|作废|撤销|更正|有误|不再有效)|"
    r"\b(?:retract\w*|withdrawn|cancel(?:l?ed)?|revoke[ds]?|incorrect|disregard|superseded)\b", re.I)
_START_REF = re.compile(r"开工|项目启动|启动项目|开始日期|项目开始|开始项目|"
                        r"\b(?:project start|start date|started work|started development|work started)\b", re.I)
_END_REF = re.compile(r"结项|截止|延期|完工|\b(?:deadline|completion|extension|end date)\b", re.I)

_UPDATE = re.compile(r"周报|首报|汇报|同步|更新|发帖|\b(?:updates?|reports?|weekly posts?|"
                     r"post(?:ing)?(?: here| on this thread)? (?:every|each))\b", re.I)
_DAYS_EN = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_RECURRING = re.compile(rf"每(?:周|星期|礼拜)|\b(?:each|every|{_DAYS_EN}s)\b", re.I)
_FIRST = re.compile(r"首报|首次|第一(?:次|期|份)|开始每周|从(?=\s*\d.{0,17}(?:开始|起))|"
                    r"\b(?:starting|beginning)(?: on)? (?=\d|[a-z]+\.? \d)|"
                    r"\bfirst (?:one|(?:[a-z]+ ){0,3}(?:report|update))\b", re.I)
_ONCE = re.compile(r"下周|(?:这周|本周)(?=改|仅|临时|调整|提前|延期|推迟|的?周报将)|仅本次|下次|临时改|"
                   r"\b(?:next|this week only|rescheduled|just this once)\b", re.I)
_WEEKDAY = re.compile(rf"(?:周|星期|礼拜)\s*[一二三四五六日天]|\b{_DAYS_EN}s?\b", re.I)
_MULTIPLE_DAYS = re.compile(r"(?:周|星期|礼拜)[一二三四五六日天]\s*[、和或]\s*[一二三四五六日天]")
_CALL = re.compile(r"电话|通话|会议|开会|视频会|\b(?:calls?|meetings?|zoom|google meet)\b", re.I)
_PROPOSED = re.compile(r"建议|能否|提议|暂定|拟于|拟定|如果|是否可以|[?？]|"
                        r"\b(?:propose[ds]?|suggest(?:ed)?|tentative(?:ly)?|if|would|could|might|prefer)\b", re.I)
_FOLLOWUP = re.compile(r"^(?:这样|这个时间|是否|可以吗|大家觉得)|"
                       r"^(?:does|would|is|will) (?:that|this|it|the time)\b", re.I)
_NEGATIVE = re.compile(r"不再|暂不|无法|不能|不会|\bno (?:weekly )?(?:updates?|reports?)\b|"
                       r"\b(?:not|no longer|never|won['’]t|cannot|can['’]t)\b", re.I)
_PAST_REPORT = re.compile(r"已(?:经)?(?:经由|发布|发出|提交|同步|更新)|"
                          r"\b(?:posted|submitted|shared|sent) (?:my|our|the) (?:first|weekly)\b|"
                          r"^(?:first (?:weekly )?(?:progress )?(?:report|update)|第一期周报)\s*[—–-]|"
                          r"\b(?:was|were|already|have|has) (?:been )?(?:posted|shared|submitted|sent)\b", re.I)
_TIME = re.compile(r"(?<!\d)(?:(上午|下午|中午|晚上|早上|凌晨)\s*)?(\d{1,2})"
                   r"(?:[:：](\d{2})(?!\d)\s*(am|pm)?|\s*(am|pm)\b|\s*[点时](?:(半)|(\d{1,2})分?)?)", re.I)
_ZONE = re.compile(
    r"北京时间|北京时区|拉各斯时间|西非时间|Beijing time|Lagos time|West Africa(?:n)? time|"
    r"(?:Asia|America|Africa|Europe|Australia|Pacific|Atlantic|Indian)/[a-z_/-]+|"
    r"(?<![a-z])(?:UTC|GMT)(?:\s*[+−-]\s*\d{1,2}(?::?\d{2})?)?(?![a-z])|"
    r"(?<![a-z])(?:WAT|EST|EDT|PST|PDT|CST|IST)(?![a-z])", re.I)
_AROUND = re.compile(r"大约|左右|前后|大概|约(?:在)?\s*(?:上午|下午|中午|晚上|早上|凌晨)?\d|[~～]|"
                     r"\b(?:around|about|approximately|roughly)\b", re.I)
_BY = re.compile(r"截至|截止|最晚|不晚于|之前|以前|[\d点时分半]前|\b(?:by|before|no later than|at the latest)\b", re.I)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_PARTIAL = re.compile(
    rf"\d{{1,2}}月\d{{1,2}}日|(?<![\d/])\d{{1,2}}/\d{{1,2}}(?![\d/])|"
    rf"\b(?:\d{{1,2}}\s+{_MONTH}|{_MONTH}\s+\d{{1,2}})\b", re.I)
_REPO = re.compile(r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)/[\w.-]+/[\w.-]+", re.I)
_DEMO = re.compile(r"(?:\b(?:demo|live preview|try it|beta test)\b|演示|公测|体验|试玩)(?:链接|地址|网址|[:：\-]|\s){0,16}"
                   r"((?:https?://)?[\w.-]+\.[a-z]{2,}(?:/[^\s<>\"']*)?)", re.I)
_GRANT = re.compile(r"(?:总资助|资助总额|资助金额|total grant|funding amount|approved grant)[^\d$]{0,20}"
                    r"(\$\s*\d[\d,.]*|\d[\d,.]*\s*(?:USD|USDC|USDT|CKB|美元))", re.I)


def _zone(token):
    """Keep the source zone. Offsets here only check a second stated clock."""
    key = token.lower()
    if key in {"beijing time", "北京时间", "北京时区", "asia/shanghai"}:
        return ("Asia/Shanghai" if "/" in key else "北京时间"), 480
    if key in {"lagos time", "拉各斯时间", "africa/lagos"}:
        return "Africa/Lagos", 60
    if key in {"wat", "west africa time", "west african time", "西非时间"}:
        return "WAT", 60
    if "/" in key:
        return token, None  # Date-dependent zone. Leave validation to the reviewer.
    name = re.sub(r"\s+", "", token.upper().replace("−", "-"))
    if name in {"UTC", "GMT"}:
        return name, 0
    if match := re.fullmatch(r"(UTC|GMT)([+-])(\d{1,2})(?::?(\d{2}))?", name):
        hours, minutes = int(match[3]), int(match[4] or 0)
        if minutes < 60 and hours * 60 + minutes <= 840:
            return name, (1 if match[2] == "+" else -1) * (hours * 60 + minutes)
    return name, None


def _clock(match):
    hour = int(match[2])
    minute = int(match[3] or match[7] or (30 if match[6] else 0))
    period = (match[1] or match[4] or match[5] or "").lower()
    if minute > 59 or hour > 23 or (period and not 1 <= hour <= 12):
        return None
    if period:
        hour = hour % 12 + (12 if period in {"pm", "下午", "晚上", "中午"} else 0)
    return hour * 60 + minute


def _local_time(line):
    from .project_tracking import _weekday
    days = list(dict.fromkeys(_weekday(m[0].lower().removesuffix("s")) for m in _WEEKDAY.finditer(line)))
    zones = [_zone(m[0]) for m in _ZONE.finditer(line)]
    # Mask offsets so e.g. UTC+05:30 is never taken for the reporting time.
    clocks = [_clock(m) for m in _TIME.finditer(_ZONE.sub(" ", line))]
    multiple = len(days) > 1 or bool(_MULTIPLE_DAYS.search(line))
    details = {"weekday": days[0] if days and not multiple else "", "timing": "day"}
    conflict = multiple or None in clocks
    if zones:
        details["timezone"] = zones[0][0]
        conflict |= any(offset is None and "/" not in name for name, offset in zones)
    if clocks and clocks[0] is not None:
        hour, minute = divmod(clocks[0], 60)
        details["time"] = f"{hour:02d}:{minute:02d}"
        details["timing"] = "around" if _AROUND.search(line) else "by" if _BY.search(line) else "at"
    if len(clocks) > 1 and len(clocks) == len(zones) and not conflict:
        # Two explicitly equivalent times such as 22:00 Lagos (21:00 UTC)
        # describe one deadline. Do not combine alternatives or guess DST.
        offsets = [offset for _, offset in zones]
        conflict = None in offsets or len({clock - offset for clock, offset in zip(clocks, offsets)}) > 1
    elif len(zones) > 1 or len(clocks) > 1:
        conflict |= len(set(clocks)) > 1 or len({offset for _, offset in zones}) > 1
    if conflict or _NEGATIVE.search(line) or _RETRACT.search(line):
        details["conflict"] = True
    if _PROPOSED.search(line):
        details["conditional"] = True
    return details


def _written_parts(line, previous):
    """Keep call times out of written commitments, even in one sentence."""
    if not _UPDATE.search(line):
        if _UPDATE.search(previous) and not _CALL.search(previous) and not _CALL.search(line) and re.match(
                r"^(?:(?:本周|下次|这周|临时)改|(?:the )?first one\b|this week only\b)", line, re.I):
            yield line
        return
    if _CALL.search(line):
        for part in re.split(r"[,，]|\s+(?:and|but|while|then)\s+", line, flags=re.I):
            if _UPDATE.search(part) and not _CALL.search(part):
                yield part.strip()
        return
    if len(_dates(line)) > 1 and "，" in line:
        yield from (part for part in line.split("，") if _UPDATE.search(part))
        return
    yield line


def _schedule(line, previous, following):
    """Extract separate statements. Never infer a first year, zone or later recurrence."""
    from .project_tracking import WEEKDAYS
    from .report_periods import _DATE
    for part in _written_parts(line, previous):
        if _PAST_REPORT.search(part):
            continue
        first, once, recurring = _FIRST.search(part), _ONCE.search(part), _RECURRING.search(part)
        if first and _DATE.match(part):
            continue  # A dated report heading is not a promise.
        single = first or once
        # "Every Tuesday, but just this week on Thursday" gives two
        # independent statements. Do not copy times from one to the other.
        regular = once_text = part
        if single and recurring:
            if single.start() > recurring.start():
                regular, once_text = part[:single.start()], part[single.start():]
            elif re.search(r"[,，]|而后|此后|然后|\bthen\b", part[single.start():recurring.start()], re.I):
                once_text, regular = part[:recurring.start()], part[recurring.start():]
        question = _FOLLOWUP.search(following) and re.search(r"[?？]", following)
        weekly_day = ""
        weekly = recurring or (not single and re.search(r"\bweekly\b", part, re.I) and not _DATE.search(part))
        if weekly and _WEEKDAY.search(regular):
            details = _local_time(regular)
            if question:
                details["conditional"] = True
            weekly_day = details["weekday"]
            value = " ".join(filter(None, (weekly_day, details.get("time"), details.get("timezone"))))
            yield "schedule", "每周更新说法", value or "多个星期待核", part, details
        if not single:
            continue
        details = _local_time(once_text)
        once_text = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", once_text, flags=re.I)
        dates = _dates(once_text)
        partial = _PARTIAL.search(once_text)
        invalid = _DATE.search(once_text) and len(dates) != 1
        day = details["weekday"]
        if question:
            details["conditional"] = True
        if len(dates) == 1:
            value = dates[0]
            stated = day or (weekly_day if first else "")
            if stated and WEEKDAYS[dt.date.fromisoformat(value).weekday()] != stated:
                details["conflict"] = True
        elif invalid:
            value = "日期待核"
            details["conflict"] = True
        else:
            value = partial[0] if partial else day
        if value:
            kind, label = ("first_due", "首报约定") if first else ("one_off", "单次更新说法")
            yield kind, label, value, part, {**details, "partial": len(dates) != 1}


def _dates(line):
    from .report_periods import _DATE, _date
    try:
        return [str(_date(m[0])) for m in _DATE.finditer(line)]
    except ValueError:
        return []


def _reference_links(post):
    from .project_tracking import _post_text
    # Keep linked text and destination together, with the same quote filtering
    # as decision recognition. Bare domain evidence is never fetched.
    cooked = re.sub(r"""<a\b[^>]*href=["'](https?://[^"']+)["'][^>]*>(.*?)</a>""",
                    r"\2 \1 ", post.get("cooked") or "", flags=re.S | re.I)
    text = _post_text({**post, "cooked": cooked})
    text = re.sub(r"github\s+\.\s*com/", "github.com/", text, flags=re.I)
    for pattern, group, kind, label in ((_REPO, 0, "repo", "仓库线索"), (_DEMO, 1, "demo", "演示线索")):
        match = pattern.search(text)
        if match:
            yield kind, label, match[group].rstrip(".，。\x60,)"), match[0]


def _date_claim(line, found, weekday, owner, committee, proposal, posted):
    from .project_tracking import WEEKDAYS
    from .report_periods import _DATE
    if _OTHER.search(line):
        return
    actual, agreed, end, extension = (_ACTUAL.search(line), _AGREED.search(line),
                                     _END.search(line), _EXTENSION.search(line))
    if not (actual or agreed or end or extension):
        return
    start = actual or agreed
    field = "start_date" if start else "planned_completion"
    conflict = len(found) > 1 or bool(start and (extension or end))
    # A date elsewhere in the same sentence may refer to an entirely different
    # event. Only admit dates inside or directly next to the qualifying phrase.
    phrase = start or extension or end
    stamp = _DATE.search(line)
    gap = line[phrase.end():stamp.start()] or line[stamp.end():phrase.start()]
    if (actual or extension or end) and not _DATE_GAP.fullmatch(gap):
        conflict = True
    if weekday and not conflict:
        conflict = WEEKDAYS[dt.date.fromisoformat(found[0]).weekday()] != weekday
    uncertain = bool(_UNCERTAIN.search(line))
    if start:
        eligible = bool(actual and owner and not _FUTURE.search(line))
        kind, label = ("actual_start", "实际开工陈述") if eligible else ("agreed_start", "约定或计划开工")
        if eligible and (not posted or found[0] > posted):
            conflict = True
    elif extension:
        eligible = bool(committee and _FORMAL.search(line))
        kind, label = ("extension", "委员会延期陈述") if eligible else ("extension_request", "延期意向")
    else:
        eligible = True
        kind, label = "planned_end", "计划结项陈述"
    if not proposal or found[0] < proposal:
        conflict = True
    return field, eligible, {"kind": kind, "label": label, "value": " / ".join(found),
                             "conditional": uncertain, "conflict": conflict}


def extract(topic: dict, stages: list[dict], current_status: str) -> dict:
    """The caller checks stage history and current status across all sources."""
    from .project_tracking import COMMITTEE_USERS, _post_text, _proposal_budget, _weekday

    dates = {"start_date": [], "planned_completion": []}
    signals = []
    result = {"dates": dates, "signals": signals}
    posts = sorted(topic.get("post_stream", {}).get("posts", []), key=lambda p: int(p.get("post_number") or 0))
    if topic.get("_fetch_incomplete") or not posts or int(posts[0].get("post_number") or 0) != 1:
        return result
    applicant = str(posts[0].get("username") or "").lower()
    proposal = date_string(posts[0].get("created_at"))
    base = (topic.get("url") or f"https://talk.nervos.org/t/{topic.get('id', '')}").rstrip("/")
    conflicts = set()
    for post in posts:
        number = int(post.get("post_number") or 0)
        username = str(post.get("username") or "").lower()
        owner = username and username == applicant
        committee = username in COMMITTEE_USERS
        if not (owner or committee) or post.get("deleted_at") or post.get("hidden"):
            continue
        source = {"post_number": number, "url": base if number == 1 else f"{base}/{number}"}

        def item(kind, label, value, summary, **details):
            return {**source, "kind": kind, "label": label, "value": value,
                    "summary": re.sub(r"\s+", " ", summary).strip()[:220], **details}

        text = _post_text(post)
        posted = date_string(post.get("created_at"))
        if committee and number > 1:
            signals.extend({**source, **claim} for claim in report_dates(text, posted, proposal))
        if owner:
            for kind, label, link, excerpt in _reference_links(post):
                signals.append(item(kind, label, link, excerpt))
        if number == 1 and (amount := _proposal_budget(text)):
            signals.append(item("grant", "提案申请金额", amount.rstrip(",."), amount))
        grants = set()
        lines = re.split(r"\n+|[。；;]|(?<=\.)\s+(?!\d)|(?<=[!！?？])\s*", text)
        for index, line in enumerate(lines):
            line = line.strip()
            if not line:
                continue
            if committee and (grant := _GRANT.search(line)) and grant[1] not in grants:
                grants.add(grant[1])
                signals.append(item("grant", "委员资助金额说法", grant[1], grant[0]))
            if owner:
                previous = lines[index - 1].strip() if index else ""
                following = lines[index + 1].strip() if index + 1 < len(lines) else ""
                for kind, label, value, excerpt, details in _schedule(line, previous, following):
                    signals.append(item(kind, label, value, excerpt, **details))
            if _RETRACT.search(line):
                for pattern, field in ((_START_REF, "start_date"), (_END_REF, "planned_completion")):
                    if pattern.search(line):
                        conflicts.add(field)
                        label = "开工日" if field == "start_date" else "计划结项日"
                        signals.append(item("retraction", "日期有变更或撤回", label, line, field=field, conflict=True))
                continue
            found = _dates(line)
            if (committee and re.search(r"延期|顺延|\b(?:extension|extended)\b", line, re.I)
                    and _FORMAL.search(line) and not _UNCERTAIN.search(line)
                    and not (found and _EXTENSION.search(line))):
                conflicts.add("planned_completion")
                signals.append(item("extension", "延期未明确新截止日", "日期待核", line,
                                    field="planned_completion", conflict=True))
                continue
            # Separate a start date from a first report in the same sentence,
            # but never remove a condition from the statement it qualifies.
            clauses = line.split("，") if len(found) > 1 and not _UNCERTAIN.search(line) else [line]
            for clause in clauses:
                weekday = _weekday(clause)
                found = _dates(clause) if len(clauses) > 1 else found
                claim = found and _date_claim(clause, found, weekday, owner, committee, proposal, posted)
                if claim:
                    field, eligible, details = claim
                    evidence = item(summary=clause, field=field, **details)
                    if eligible and not (evidence["conflict"] or evidence["conditional"]):
                        dates[field].append(evidence)
                    else:
                        signals.append(evidence)
    for field, entries in dates.items():
        if field in conflicts or len({e["value"] for e in entries}) > 1:
            signals.extend(dict(e, conflict=True) for e in entries)
            entries.clear()
    return result
