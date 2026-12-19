"""Evidence for In-progress reviews. Suggestions never create votes or authorize funds."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import hashlib
import re

from . import first_payment, funding_notices, lifecycle, project_tracking, report_periods
from .forum import clean_html
from .meeting_agenda import BEIJING

_DEFAULTS = dict(first_days=7, late_days=7, strong_cycles=2, final_reminders=2,
                 encourage_cycles=4, encourage_cooldown=4)
_DATES = ("agreed_start", "first_payment_date", "first_due_date")


def _day(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        day = (stamp.astimezone(BEIJING) if stamp.tzinfo else stamp).date()
        return day if 2000 <= day.year <= 2100 else None
    except (ValueError, OverflowError):
        return None


def _read(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def _save(conn, key, data):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                 (key, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))


def defaults():
    return dict(_DEFAULTS)


def settings(conn, topic=""):
    base = {**_DEFAULTS, **_read(conn, "execution_settings:")}
    return {**base, **_read(conn, "execution_settings:" + str(topic))} if topic else base


def save_settings(conn, data, topic=""):
    """Apply a partial override. Empty values remove the override."""
    if not isinstance(data, dict) or topic and not re.fullmatch(r"[1-9]\d{0,14}", str(topic)):
        raise ValueError("请核对项目和提醒设置")
    key = "execution_settings:" + str(topic or "")
    values = _read(conn, key)
    for field, value in data.items():
        if field in _DATES and topic:
            if value not in (None, "") and (not _day(value) or str(_day(value)) != value or not "2000" <= value[:4] <= "2100"):
                raise ValueError("请按 YYYY-MM-DD 填写约定日期")
        elif field in _DEFAULTS:
            if value not in (None, ""):
                if not re.fullmatch(r"[0-9]{1,3}", str(value)) or not 1 <= int(value) <= 365:
                    raise ValueError("天数、周期和提醒次数均须为 1 至 365 的整数")
                value = int(value)
        else:
            raise ValueError("未知的执行跟进设置")
        if value in (None, ""):
            values.pop(field, None)
        else:
            values[field] = value
    _save(conn, key, values)
    return settings(conn, topic)


# Match action requests, not mentions of funding in a progress update. Quoted
# instructions from other people and code blocks are removed before matching.
_ASK = re.compile(r"请|申请|希望|请求|能否|提交|恳请|烦请|要求|可否|想要|待评审|"
                  r"\b(?:request(?:ing)?|please|apply(?:ing)?|would like|ask(?:ing)?|"
                  r"can you|can (?:the )?committee|could you|could (?:the )?committee|submit(?:ting)?|for review|ready for|seek(?:ing)?|kindly)\b", re.I)
_NEGATED = re.compile(r"(?:暂不|无需|暂未|未曾|并非|不必|不再|没有申请|不用|不申请|未到|下周再|计划将|将来|之后再|后会申请|将申请)|"
                      r"\b(?:no|not|without|won't|don't|plan to|will request|next week I will)\b", re.I)
_FINAL = re.compile(r"结项|尾款|最终验收|最终评审|剩余(?:全部)?(?:资金|款项|拨款)|"
                    r"\b(?:final (?:review|acceptance|delivery|deliverables?|payment|payout|installment|disbursement|funds?|tranche)|"
                    r"project (?:completion|closure|closeout)|(?:remaining|outstanding) (?:grant|funds?|funding|balance|payment)|request(?:ing)? (?:the )?balance)\b", re.I)
_REVIEW = re.compile(r"评审|审查|验收|审核|复核|\breview\b|\bacceptance\b|\bapproval\b", re.I)
_PAY = re.compile(r"拨款|拨付|发放|放款|打款|资金|付款|支付|款项|尾款|\b(?:payment|payout|funds?|funding|"
                  r"disburs(?:e|ement)|installment|tranche|(?:remaining|outstanding) (?:grant|balance))\b|"
                  r"\brelease\s+(?:(?:the|next|remaining|final|another)\s+){0,2}\d+(?:\.\d+)?\s*[%％]", re.I)
_QUESTION = re.compile(r"能否|如何|请问|是否可以|[?？]|\b(?:could you|can the committee|please (?:confirm|advise))\b", re.I)
_EVIDENCE = re.compile(r"交付|阶段目标|验收|里程碑|补充|演示|测试|报告|录屏|仓库|提交记录|"
                       r"\b(?:M\d+|milestones?|deliverables?|scope|checklist|demo|tests?|video|evidence|documentation|"
                       r"repository|report|recording|walkthrough|release notes|proof|logs?|clarification|results?)\b", re.I)
_RECEIPT = re.compile(r"收款地址|钱包地址|已收(?:款|到)|确认收到|确认收款|(?:payment|funds?) received|"
                      r"received (?:the |your )?(?:payment|funds?|transfer)|wallet address|ckb1[a-z0-9]{20,}", re.I)
_COURTESY = re.compile(r"(?:thanks?|thank you|great|got it|noted|ok(?:ay)?|谢谢|感谢|好的|收到|明白|了解)"
                       r"(?: (?:so much|very much|again|all|everyone|team|for (?:the |your )?(?:update|reply|feedback|support))|"
                       r"(?:大家|各位|委员会)?(?:支持|回复|了|明白了|知道了)?)?", re.I)
_ASK_INFO = re.compile(r"补充(?:说明|材料|证据)|请.{0,16}(?:澄清|提供|说明)|"
                       r"\b(?:please|could you|need you to).{0,32}(?:clarify|provide|share|explain|submit)\b", re.I)
_REMIND = re.compile(r"提醒.{0,20}更新|催更|请.{0,18}(?:更新|汇报进度)|"
                     r"\b(?:(?:update|progress report) reminder|(?:reminder|overdue|please|could you).{0,50}(?:update|progress report))\b", re.I)
_ENCOURAGE = re.compile(r"感谢.{0,20}(?:持续|稳定|定期)更新|继续加油|"
                        r"\b(?:keep up the good work|great progress|thanks? for (?:the |your )?(?:regular|consistent) updates)\b", re.I)
_TRANSFER_DATE = re.compile(rf"(?:{first_payment._PAID.pattern})\s*(?:on|于|日期[：:]?)\s*(20\d\d-\d\d-\d\d)(?!\d)", re.I)
_PAID_ON = re.compile(r"已于\s*(20\d\d-\d\d-\d\d)\s*(?:发放|支付|转账|拨付|打款)")
_SCOPE = re.compile(r"同意.{0,12}(?:调整|变更|缩减|新增)|确认.{0,10}交付范围|"
                    r"(?:approv(?:e|ed)|agreed?).{0,24}(?:adjustment|change|revised scope|reduction)", re.I)


def _intent(text):
    flags = set()
    excerpts = []
    # URL query strings, GitHub issue titles and PR shorthand are not questions
    # or requests for payment.
    prose = re.sub(r"https?://\S+|\bpull requests?\b", "", text, flags=re.I)
    for clause in re.split(r"[。！!；;，,\n]|(?<=\.)\s+", prose):
        if not clause.strip() or _NEGATED.search(clause):
            continue
        before = len(flags)
        if _ASK.search(clause) or re.search(r"\b(?:review|payout|payment|disbursement) request\b", clause, re.I):
            if _FINAL.search(clause):
                flags.add("final")
            if _PAY.search(clause):
                flags.add("payment")
            if _REVIEW.search(clause):
                flags.add("review")
        if _QUESTION.search(clause):
            flags.add("question")
        if len(flags) > before:
            excerpts.append(clause.strip())
    if "payment" in flags and re.search(r"(?:已完成(?:了)?(?:全部|所有)(?:项目|交付)|"
                                        r"completed (?:the project|all (?:the )?(?:milestones|deliverables)))", prose, re.I):
        flags.add("final")
    return sorted(flags), " · ".join(excerpts)[:320]


def applicant_text(post):
    """Discard quotes; include hyperlink targets so an edited demo link invalidates old evidence."""
    cooked = post.get("cooked") or post.get("raw") or ""
    cleaned = re.sub(r"<(aside|blockquote|pre)\b[^>]*>.*?</\1>|^>[^\n]*", "", cooked, flags=re.I | re.S | re.M)
    text = clean_html(cleaned)
    links = re.findall(r"""\bhref=["'](https?://[^"'<>\s]+)["']""", cleaned, re.I)
    return "\n".join([text, *(link for link in dict.fromkeys(links) if link not in text)]).strip()


def request_digest(text):
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def _first_transfer_date(text, posted):
    """A payment notice alone is not a dated start for follow-up."""
    dates = set()
    for clause in re.split(r"[。！!；;\n]|(?<=[.?？])\s+", text):
        if not (first_payment._FIRST.search(clause) or "首款" in clause):
            continue
        if first_payment._NUMBERED.search(clause) or first_payment._NOT_PAID.search(clause):
            continue
        transfer = _PAID_ON.search(clause) or _TRANSFER_DATE.search(clause)
        if transfer and posted and (paid := _day(transfer[1])) and paid <= posted:
            dates.add(transfer[1])
    return dates.pop() if len(dates) == 1 else ""


def observe(posts, author, project, *, incomplete=False):
    """Keep compact facts from *all* floors so replies beyond the last five survive."""
    events = []
    for post in sorted(posts, key=lambda p: p["post_number"]):
        floor = post["post_number"]
        user = (post.get("username") or "").lower()
        if user != author and user not in project_tracking.COMMITTEE_USERS:
            continue
        text = applicant_text(post)
        day = _day(post.get("created_at"))
        event = dict(floor=floor, date=str(day or ""), applicant=user == author)
        if user == author:
            event["digest"] = request_digest(text)
        if floor != 1 and user == author:
            flags, excerpt = _intent(text)
            event.update(report_periods.report_evidence(text, flags))
            progress = event["progress"]
            if progress:
                event["posted_at"] = str(post.get("created_at") or "")
            plain = " ".join(re.sub(r"@[.\w-]+|[\W_]+", " ", text).split())
            supplement = (event["report_kind"] not in ("reference", "receipt", "promise") and
                          bool(progress or _EVIDENCE.search(text) or ("https://" in text and not _RECEIPT.search(text))))
            event.update(flags=flags, updated=post.get("updated_at") or post.get("created_at") or "",
                         courtesy=bool(not flags and not progress and _COURTESY.fullmatch(plain)),
                         summary=excerpt or " ".join(text.split())[:230], supplement=supplement)
        elif user != author:
            # Retain compact, topic-scoped committee evidence for notices which
            # predate draft tracking. Never scan an applicant's confirmation.
            if floor > 1 and (notice := funding_notices.extract(text)):
                event["funding_notice"] = notice
            first = bool((first_payment._FIRST.search(text) or "首款" in text) and
                         (_PAID_ON.search(text) or first_payment._PAID.search(text))
                         and not first_payment._UNCONFIRMED.search(text))
            if first:
                event["first_payment"] = _first_transfer_date(text, day)
                if event["first_payment"]:
                    event["explicit_transfer_date"] = True
            if _SCOPE.search(text):
                event["scope"] = True
            if lifecycle.event_status(text) == "In-Progress":
                event["approval"] = True
            elif not first:
                if _REMIND.search(text):
                    event["decision"] = "提醒更新"
                elif _ENCOURAGE.search(text):
                    event["decision"] = "肯定与鼓励"
                elif _ASK_INFO.search(text):
                    event.update(decision="待补充说明", follow_up=" ".join(text.split())[:360])
                elif re.search(r"(?:里程碑|M\d+).{0,12}(?:已通过|验收通过)|"
                               r"\bapproved (?:the |this )?(?:deliverables|milestone|installment)\b", text, re.I):
                    event["decision"] = "通过评审"
        if floor == 1 or event.get("approval") or event.get("scope") or event.get("supplement") or event.get("flags"):
            lines = [" ".join(line.split())[:200] for line in text.splitlines()
                     if _EVIDENCE.search(line) or _SCOPE.search(line)]
            links = re.findall(r'https?://[^\s"<>]{1,240}', text)
            event["materials"] = list(dict.fromkeys(lines[:4] + links[:3]))
        events.append(event)
    fields = ("agreed_start", "first_payment_date", "update_date", "update_schedule", "manual_update_weekdays",
              "repository_url", "demo_url", "acceptance_criteria")
    tracking = {key: project[key] for key in fields if project.get(key)}
    now = datetime.now(BEIJING)
    source = dict(events=events, tracking=tracking, incomplete=incomplete, observed=now.date().isoformat())
    if any(isinstance(s, dict) and s.get("confirmed") is True and s.get("time")
           for s in tracking.get("update_schedule", [])):
        source["observed_at"] = now.isoformat(timespec="seconds")
    return source


def _timing(events, tracking, policy, now, result, observed_at=None):
    # Old execution_history may contain a synthetic start_date. Correcting a
    # stage can make the dates differ, but cannot turn it into an agreement.
    start = _day(policy.get("agreed_start") or tracking.get("agreed_start"))
    basis = "约定开始日期"
    approved = max((e["floor"] for e in events if e.get("approval")), default=1)
    if not start:
        start = _day(policy.get("first_payment_date") or tracking.get("first_payment_date"))
        basis = "首款实际发放日期"
    if not start:
        # A legacy observation contains only the extracted date, not enough
        # text to distinguish a first transfer from a later payment or a plan.
        anchor = next((e.get("date") for e in events if e["floor"] == approved), "")
        transfers = {e["first_payment"] for e in events if e.get("explicit_transfer_date")
                     and e.get("first_payment") and e["floor"] >= approved}
        if len(transfers) == 1 and anchor and min(transfers) >= anchor:
            start = _day(transfers.pop())
    if not start:
        result["warning"] = "缺少约定开始日和实际首款日期，暂不推断逾期"
        return
    result.update(start_date=str(start), start_basis=basis)
    due = _day(policy.get("first_due_date") or tracking.get("update_date"))
    if policy.get("first_due_date") and due and due < start:
        result.update(warning="首次应更新日早于开始日，请核对", quiet=False, recommendation="")
        return
    valid = [e for e in events if e["floor"] > approved and e.get("date") and str(start) <= e["date"] <= str(now)]
    if any((e.get("applicant") or e.get("progress")) and not e.get("report_kind") for e in valid):
        result.update(warning="旧记录缺少周报归属依据，请刷新后核对", recommendation="")
        return
    cycles = {}
    try:
        schedule = report_periods.weekly_schedule(tracking, start, due if due and due >= start else None)
        for event in valid:
            if event.get("progress") and event.get("report_kind") == "report":
                cycles.setdefault(schedule.cycle(event), event)
    except ValueError as exc:
        result.update(warning=str(exc), recommendation="")
        return
    current = max(cycles, default=-1)
    last = cycles.get(current, {})
    result["last_update"] = last.get("date", "")
    deadline = schedule.deadline(current + 1)
    next_due = deadline.date()
    if schedule.clock:
        result["due_at"] = deadline.isoformat(timespec="minutes")
    result["due_date"] = str(next_due)
    gap = (now - next_due).days
    if schedule.clock:
        # Do not start the next full day of grace at Beijing midnight when
        # the agreement specifies a later hour. Never read the live clock.
        instant = datetime.combine(now, datetime.min.time(), BEIJING)
        if _day(observed_at) == now:
            observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
            if observed.tzinfo:
                instant = observed
        gap = (instant - deadline).days
    reminders = [e for e in valid if e.get("decision") == "提醒更新"
                 and e["floor"] > last.get("floor", 1)]
    if gap >= policy["late_days" if last else "first_days"]:
        if reminders and (now - _day(reminders[-1]["date"])).days < policy["late_days"]:
            result.update(reason="本周期已提醒，等待更新", waiting=True)
            return
        level = "gentle" if last else "first"
        if len(reminders) >= policy["final_reminders"]:
            if reminders[-1].get("reminder_level") == "final":
                result.update(reason="最终通知后仍无更新，请讨论后续处理", quiet=False, recommendation="")
                return
            level = "final"
        elif reminders and gap // 7 + 1 >= policy["strong_cycles"]:
            level = "strong"
        result.update(quiet=False, needs_reply=True, recommendation="提醒更新", reminder_level=level,
                      reason=("未按期恢复更新" if last else "尚未收到首次更新") + f" · 约定日 {next_due}")
        return
    if not last:
        result["reason"] = "等待首次更新"
        return
    previous = next((e for e in reversed(valid) if e.get("decision") == "肯定与鼓励"), None)
    if (gap < 0 and all(i in cycles and schedule.on_time(cycles[i], i)
                        for i in range(current, current - policy["encourage_cycles"], -1)) and
            (not previous or (previous["floor"] < last["floor"] and
                              (now - _day(previous["date"])).days >= 7 * policy["encourage_cooldown"]))):
        result.update(quiet=False, needs_reply=True, recommendation="肯定与鼓励", reason="已连续按期更新",
                      request_floor=str(last["floor"]), request_summary=last["summary"],
                      request_hash=last["digest"], request_updated_at=last["updated"])


def _review(events, result):
    """Follow requests independently of the week. Only explicit answers close one."""
    requests, evidence, agreed = {}, [], []
    approval_floor = max((e["floor"] for e in events if e.get("approval")), default=1)
    finished = ""
    for event in events:
        floor = event["floor"]
        if floor < approval_floor and floor != 1:
            continue
        if event.get("materials"):
            source = ("原提案，须核对最终约定" if floor == 1 else "申请人提交，待核验" if event.get("applicant")
                      else "委员会范围调整，待核对" if event.get("scope") else "委员会立项通知")
            target = evidence if event.get("applicant") else agreed
            target.extend(f"#{floor} {source} · {v}" for v in event["materials"])
        if floor <= approval_floor:
            continue
        if event.get("applicant"):
            flags = event.get("flags", [])
            scene = ("final" if "final" in flags else "milestone" if set(flags) & {"payment", "review"}
                     else "progress")
            carried = next((r for r in reversed(list(requests.values())) if r.get("waiting")), None)
            if carried and event.get("supplement") and (scene == "progress" or scene == carried["scene"]):
                requests.pop(carried["floor"])
                scene = carried["scene"]
            elif not flags:
                continue
            else:
                carried = None
            requests[floor] = dict(floor=floor, scene=scene, summary=event["summary"],
                                   payment_requested="payment" in flags or bool((carried or {}).get("payment_requested")),
                                   follow_up=(carried or {}).get("follow_up", ""), waiting=False,
                                   digest=event["digest"], updated=event["updated"])
            continue
        choice = event.get("decision")
        if choice in ("通过并结项", "部分通过并结项", "关停项目", "关停并部分拨款", "关停且不再拨款", "完成", "关闭"):
            finished = choice
        if choice not in ("待补充说明", "通过评审", "同意拨款", "通过评审 + 同意拨款", "回应问题", "待定论"):
            continue
        target = int(event.get("request_floor") or 0)
        if not target and len(requests) == 1:
            target = next(iter(requests))
        prior = requests.get(target)
        if not prior and choice == "待补充说明" and event.get("review_scene") and target:
            prior = requests[target] = dict(floor=target, scene=event["review_scene"],
                                            summary=event.get("request_summary", ""), digest="", updated="")
        if not prior:
            continue
        if event.get("request_hash") and prior.get("digest") and prior["digest"] != event["request_hash"]:
            result["warning"] = f"申请人修订了第 {target} 楼，请重新核对"
            continue
        if choice == "待补充说明":
            prior.update(waiting=True, follow_up=event.get("follow_up") or event.get("public_note", ""))
        elif choice == "待定论":
            # A courtesy acknowledgement is not a decision. Keep on the agenda
            # but do not suggest drafting the same interim reply twice.
            prior["acknowledged"] = True
        elif choice != "回应问题" or prior["scene"] == "progress":
            requests.pop(target)
    result["evidence"] = "\n".join(agreed[-8:] + evidence[:4] + evidence[4:][-12:])
    if finished:
        result.update(reason="此前已发布 · " + finished, quiet=True, waiting=False, terminal=True,
                      recommendation="", needs_reply=False, request_floor="", request_summary="",
                      request_hash="", request_updated_at="", reminder_level="")
        return
    if not requests:
        return
    order = {"final": 0, "milestone": 1, "progress": 2}
    outstanding = sorted(requests.values(), key=lambda r: (r["waiting"], order[r["scene"]], -r["floor"]))
    req = outstanding[0]
    waiting, scene = req["waiting"], req["scene"]
    reason = ("等待申请人补充材料" if waiting else "已发送阶段性回复，待正式评审" if req.get("acknowledged") else
              "收到补充材料，请复核" if req.get("follow_up") else
              {"final": "申请最终验收或尾款", "milestone": "申请阶段评审或拨款", "progress": "申请人提出问题"}[scene])
    result.update(scene=scene, suggested_scene=scene, reason=reason, request_floor=str(req["floor"]),
                  request_summary="\n".join(f"#{r['floor']} {r['summary']}" for r in outstanding
                                            if r["waiting"] == waiting)[:1000],
                  request_updated_at=req["updated"], request_hash=req["digest"],
                  follow_up=req.get("follow_up", ""), payment_requested=req.get("payment_requested", False),
                  requests=[dict(floor=str(r["floor"]), summary=r["summary"], scene=r["scene"],
                                 waiting=r["waiting"]) for r in outstanding[:10]],
                  waiting=waiting, quiet=waiting, needs_reply=not waiting and not req.get("acknowledged"),
                  reminder_level="", recommendation="回应问题" if scene == "progress" and not waiting else "")


def evaluate(source, policy, *, now, publications=()):
    """Evaluate only as of a successful fetch. No reminder based on stale cache."""
    result = dict(scene="progress", suggested_scene="progress", reason="本周无需主动回复",
                  recommendation="暂无沟通", reminder_level="", request_floor="", request_summary="",
                  request_hash="", request_updated_at="", checklist="", follow_up="", requests=[],
                  needs_reply=False, waiting=False, quiet=True, warning="", evidence="")
    lookup = {e["floor"]: e for e in source.get("events", [])}
    for notice in publications:
        floor = notice["floor"]
        lookup[floor] = {**lookup.get(floor, {}), **notice}
    events = [lookup[n] for n in sorted(lookup)]
    tracking = source.get("tracking", {})
    if source.get("incomplete") or any(not e.get("date") for e in events if e.get("progress")):
        result.update(warning="论坛记录不完整，请核对更新和申请", quiet=False, recommendation="")
    else:
        _timing(events, tracking, policy, now, result, source.get("observed_at"))
    if result["quiet"] and result["reason"] == "本周无需主动回复":
        week = now - timedelta(days=(now.weekday() - 2) % 7)
        ordinary = next((e for e in reversed(events) if e.get("report_kind") == "report"
                         and str(week) <= e["date"] <= str(now)), None)
        if ordinary:
            result.update(reason="普通进展，未申请评审或拨款", request_floor=str(ordinary["floor"]),
                          request_summary=ordinary["summary"], request_hash=ordinary["digest"],
                          request_updated_at=ordinary["updated"])
    _review(events, result)
    for key, label in (("acceptance_criteria", "验收约定"), ("repository_url", "仓库"), ("demo_url", "演示")):
        if tracking.get(key):
            result["evidence"] = (result["evidence"] + f"\n{label} · {str(tracking[key])[:420]}").strip()
    return result


def _history(conn, topic, week):
    """Linked published resolutions take precedence over language heuristics."""
    for floor, stamp, basis in conn.execute(
            """SELECT published_floor,published_at,basis_json FROM review_drafts
               WHERE topic_id=? AND published_floor IS NOT NULL AND reply_week<=?""", (topic, week)):
        try:
            document = json.loads(basis or "{}")
        except ValueError:
            continue
        row = document.get("resolution") if isinstance(document, dict) else None
        if not isinstance(row, dict) or not row.get("decision"):
            continue
        target = str(row.get("request_floor") or "")
        if target and (not re.fullmatch(r"[1-9][0-9]{0,8}", target) or int(target) >= floor):
            continue
        fields = {k: row[k] for k in ("decision", "request_hash", "review_scene", "request_summary",
                                      "follow_up", "reminder_level") if isinstance(row.get(k), str)}
        if row.get("decision") == "待补充说明":
            from .committee_writing import public_text
            fields["public_note"] = public_text(str(row.get("note", "")))
        yield dict(floor=floor, date=str(_day(stamp) or ""), request_floor=target, **fields)


def _current(conn, topic, week, source, meetings):
    from .execution_funds import confirmed_records
    publications = list(_history(conn, topic, week))
    result = evaluate(source, settings(conn, topic), now=_day(source["observed"]), publications=publications)
    if result["requests"]:
        # Reuse the previously confirmed verification basis. A saved resolution
        # alone cannot stand in for actually asking the applicant for materials.
        confirmed = confirmed_records(conn, topic, meetings)
        for (when, _), previous in sorted(confirmed.items(), reverse=True):
            if when >= week or previous.get("request_floor") != result["request_floor"]:
                continue
            if previous.get("request_hash") and previous["request_hash"] != result["request_hash"]:
                continue
            result.update(checklist=previous.get("checklist", ""), prior_decision=previous.get("decision", ""),
                          prior_week=when)
            if not result["waiting"] and previous.get("decision") not in ("待定论", "暂无沟通"):
                result["warning"] = " · ".join(filter(None, [result["warning"], "上周已有决议，请核对原草稿及发布情况"]))
            break
    return result


def describe(conn, topic, week, *, meetings=None):
    topic = str(topic)
    source = _read(conn, "execution_history:" + topic)
    if not source:
        return {}
    if source["week"] > week:
        return _read(conn, f"execution_snapshot:{topic}:{week}")
    if source["week"] < week:
        source["incomplete"] = True
    return _current(conn, topic, week, source, meetings)


def capture(conn, week, refreshed, *, cards=None):
    """Retain quiet projects in the meeting, without reopening finished work."""
    from . import legacy
    observations = legacy.execution_snapshot(refreshed)
    if not observations:
        return
    meetings = legacy.load_data().get("meetings") or []
    active = []
    summaries = {str(r.get("post_id")): r.get("ai_summary") for r in refreshed["items"].get("in_progress", [])}
    for topic, (card, observation) in observations.items():
        key = "execution_history:" + topic
        previous = _read(conn, key)
        if previous and previous["week"] > week:
            continue
        source = dict(observation, week=week)
        if previous and source["incomplete"]:
            # An incomplete stream must not erase an earlier missed request.
            events = {e["floor"]: e for e in previous["events"]}
            events.update({e["floor"]: e for e in source["events"]})
            source["events"] = list(events.values())
        summary = _current(conn, topic, week, source, meetings)
        if cards is not None and topic in cards and cards[topic].get("bucket") == "in_progress":
            # Keep every substantive applicant floor in the comparison, including
            # links on older request floors. A courtesy may advance latest_op_floor
            # without changing the evidence on which members actually voted.
            if source["incomplete"]:
                cards[topic].update(latest_op_floor=0, body_hash="", latest_hash="")
            else:
                cards[topic].update(execution_materials={
                    str(e["floor"]): e["digest"] for e in source["events"]
                    if e.get("applicant") and not e.get("courtesy")},
                    execution_terminal=bool(summary.get("terminal")))
        if source != previous:
            _save(conn, key, source)
        summary_key = f"execution_snapshot:{topic}:{week}"
        if summary != _read(conn, summary_key):
            _save(conn, summary_key, summary)
        if not summary.get("terminal"):
            active.append(dict(card, execution=summary, ai_summary=summaries.get(topic) or "",
                               overdue_7d=summary["recommendation"] == "提醒更新"))
    active.sort(key=lambda x: x.get("last_op_time") or "")
    refreshed["items"]["in_progress"] = active
