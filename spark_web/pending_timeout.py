"""Pending applications: an outstanding public request, never an execution deadline."""
from calendar import monthrange
from datetime import datetime, timezone
import hashlib
import json
import re

from .meeting_agenda import BEIJING

DECISION = "因超时关停"
TEMPLATE = "立项 · 因超时关停"
ALERT = "Pending 状态提案申请人超两个月无回复"
NOTE = "委员会提出补充要求后超过两个月未收到申请人回复，决定关闭本次申请。"
BODY = ("The committee has not received a response to its request for more information "
        "for over two months. We have therefore decided to close this application.")
_PREFIX = "pending_response:"
_MENTION = re.compile(r"(?<![\w.])@([\w.-]*[\w-])")
_ASK = re.compile(
    r"\b(?:please|kindly|could you|can you|would you|we ask (?:that )?you (?:to )?)"
    r"\s+(?:also |further |briefly |help (?:us )?)?(?:revise|resubmit|clarify|provide|respond|reply|"
    r"address|explain|share|update|submit|confirm|answer|elaborate|include|add|specify|supplement)\b"
    r"|\b(?:look(?:ing)? forward to|await(?:ing)?|waiting for) your (?:reply|response|revision|update)\b"
    r"|(?:请|麻烦|希望|需要|期待|等待)(?:您|你|贵方|申请人|团队|进一步|在本帖中|尽快|的|再|能|继续|明确|详细|一下)*"
    r"(?:回复|回应|答复|补充|提供|提交|更新|解释|修改|修订|确认|说明|澄清|完善|回答|优化)"
    r"|请在.{1,48}(?:回复|提交|告知|@)", re.I)
_STOP = re.compile(
    r"\b(?:no (?:further )?(?:response|reply|action|revision|updates?) (?:is )?(?:required|needed)|"
    r"do not (?:reply|resubmit)|(?:we|committee) (?:has |have )?"
    r"(?:decided to )?(?:reject(?:ed)?|close[ds]?|decline[ds]?|approve[ds]?) (?:your|the|this) (?:proposal|application|grant)|"
    r"(?:proposal|application) (?:has been|is) (?:conditionally )?(?:approved|rejected|closed))\b"
    r"|(?:不必|无需|不用|不需要|不要)(?:再|继续)?(?:回复|回应|补充|提交)"
    r"|(?:立项|提案|申请)(?:已|已经|有条件)?(?:批准|通过|拒绝|关闭)|决定(?:关闭|拒绝|关停)", re.I)


def _local(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(BEIJING) if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def deadline(start):
    """Two calendar months, same Beijing wall time, capped at month end."""
    year, month = divmod(start.month - 1 + 2, 12)
    year += start.year
    return start.replace(year=year, month=month+1, day=min(start.day, monthrange(year, month+1)[1]))


def observe(posts, members, *, incomplete=False, now=None):
    """Process full forum history, never the weekly report or private drafts."""
    from .execution_signals import applicant_text

    now = (now or datetime.now(timezone.utc)).astimezone(BEIJING)
    result = dict(state="unknown", checked_at=now.isoformat())
    if incomplete:
        return result
    rows = [p for p in posts if not p.get("deleted_at") and p.get("post_type", 1) == 1]
    if not rows or any(not isinstance(p.get("username"), str) or not p["username"].strip()
                       or not isinstance(p.get("post_number"), int) for p in rows):
        return result
    rows.sort(key=lambda p: p["post_number"])
    authors = {p["post_number"]: p["username"].casefold() for p in rows}
    applicant = rows[0]["username"].casefold()
    if rows[0]["post_number"] != 1 or applicant in members or len(authors) != len(rows):
        return result
    request = None
    # The response clock resets on any applicant post. Keep the *last* public
    # question separately for comparison after a reply, never for the deadline.
    last_question = None
    for p in rows:
        user = p["username"].casefold()
        if user not in members and user != applicant:
            continue
        at = _local(p.get("created_at"))
        if not at or at > now:
            return result
        if user == applicant:
            latest, last = p["post_number"], at
            request = None
            continue
        text = re.sub(r"(?m)^https?://\S+$", "", applicant_text(p)).strip()
        mentions = {name.casefold() for name in _MENTION.findall(text)}
        target = p.get("reply_to_post_number")
        if applicant not in mentions and (mentions or target and authors.get(target) != applicant):
            continue
        if _STOP.search(text):
            request = last_question = None
        elif match := _ASK.search(text):
            last_question = dict(floor=p["post_number"], text=text[match.start():match.start()+320])
            if request is None:
                if at < last:
                    return result
                request = (p, at, text)
    result.update(state="none", latest_floor=latest, latest_at=last.isoformat())
    if last_question:
        result["last_question"] = last_question
    if request:
        p, start, text = request
        due = deadline(start)
        key = json.dumps([applicant, latest, last.isoformat(), p["post_number"], start.isoformat(), text])
        result.update(state="overdue" if now > due else "waiting", request_floor=p["post_number"],
                      requested_at=start.isoformat(), due_at=due.isoformat(),
                      key=hashlib.sha256(key.encode()).hexdigest())
    return result


def capture(conn, refreshed, *, partial=False):
    if "pending_observations" not in refreshed:
        return
    # A complete refresh also withdraws evidence for topics that left Pending.
    observed = {str(topic) for topic in refreshed["pending_observations"]}
    previous = () if partial else conn.execute("SELECT key FROM meta WHERE key GLOB ?", (_PREFIX + "*",)).fetchall()
    for row in previous:
        if row[0][len(_PREFIX):] not in observed:
            conn.execute("DELETE FROM meta WHERE key=?", (row[0],))
    for topic, data in refreshed.get("pending_observations", {}).items():
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                     (_PREFIX + str(topic), json.dumps(data)))


def read(conn, topic):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_PREFIX + str(topic),)).fetchone()
    return json.loads(row[0]) if row else {}


def hint(data):
    return (f"申请人最后发言 #{data['latest_floor']} · {data['latest_at'][:10]}，"
            f"委员会要求回复 #{data['request_floor']} · {data['requested_at'][:10]}，"
            f"两个月期满 {data['due_at'][:16].replace('T', ' ')}（北京时间）。"
            "请核对最新回复和已有决议。")


def check_draft(conn, topic, resolution=None):
    data = read(conn, topic)
    if (data.get("state") != "overdue" or
            resolution is not None and resolution.get("timeout_basis") != data.get("key")):
        return "申请人可能已回复或论坛记录不完整，请刷新并复核超时关停依据"
    return ""


def verify_topic(topic, resolution):
    """Check the freshly loaded thread, even when the draft was planned earlier."""
    from .legacy import COMMITTEE_MEMBERS
    from .draft_situations import stage_tags
    from .meeting_drafts import topic_tags
    data = observe((topic.get("post_stream") or {}).get("posts", []), COMMITTEE_MEMBERS,
                   incomplete=topic.get("_fetch_error") or topic.get("_fetch_incomplete"))
    if (stage_tags(topic_tags(topic)) != {"pending"} or data.get("state") != "overdue"
            or data["key"] != resolution.get("timeout_basis")):
        raise ValueError("Pending 阶段、补充要求或申请人回复已变化，或证据不完整，请刷新后重新核对")


def recorded(conn, topic, data, meetings=None):
    """Only compare decisions during this period of waiting, not earlier applications."""
    from . import business_records, legacy
    if meetings is None:
        meetings = legacy.decision_meetings(conn)
    after = business_records.date_week(data["requested_at"])
    final = ("通过", "有条件通过", "拒绝", DECISION)
    for m in meetings:
        period = business_records.date_week(m.get("date"))
        if period < after or m.get("automatic"):
            continue
        for r in m.get("resolutions") or ():
            if business_records.meeting_topic(r) == str(topic) and r.get("decision") in final:
                yield period, "手动", r["decision"]
    for row in conn.execute("""SELECT week,outcome,opinions FROM async_minutes a WHERE topic_id=?
            AND week>=? AND id=(SELECT MAX(id) FROM async_minutes WHERE topic_id=a.topic_id AND week=a.week)""",
                            (topic, after)):
        if row["outcome"] in final and json.loads(row["opinions"]).get("confirmed_by"):
            yield row["week"], "主持人", row["outcome"]


def bind(conn, topic, week, resolution, majority, *, meetings=None, editing=False):
    """Bind an explicit human decision to one wait. Do not add or transfer votes."""
    data = read(conn, topic)
    if resolution.get("weekly_phase") != "pending" or data.get("state") != "overdue":
        raise ValueError("请先刷新上会项目，核对 Pending 提案确已超两个月未回复")
    if majority not in ("", "待定"):
        raise ValueError("已有明确多数意见，请先核对本轮决议")
    if resolution.get("budget"):
        raise ValueError("超时关停申请无需填写金额")
    if conn.execute("SELECT 1 FROM review_drafts WHERE topic_id=? AND published_floor IS NULL LIMIT 1",
                    (topic,)).fetchone():
        raise ValueError("已有未发布草稿，请先到审阅队列核对，避免重复关停")
    for period, source, decision in recorded(conn, topic, data, meetings):
        if period != week or (not editing and source == "手动"):
            raise ValueError(f"{period} 期已有{source}决议「{decision}」，请在原纪要核对或更正")
    resolution["timeout_basis"] = data["key"]
    resolution["note"] = resolution.get("note") or NOTE
