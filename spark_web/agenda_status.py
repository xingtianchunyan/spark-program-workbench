"""Shared presentation hints. Being on the weekly agenda is independent of a vote or reply."""
import json
import re
from datetime import date, timedelta

from . import meeting_agenda, pending_timeout

FIELDS = ("agenda_label", "agenda_hint", "review_optional")
CHECK_GRANT = "请核对资助条件、收款钱包、约定更新时间和首款发放记录。"


def _new_grant(conn, topic, week, execution):
    """Use the publication's actual date, not the date of the decision or the application."""
    if execution.get("paid_ckb") not in ("", "0", None) or execution.get("terminal"):
        return False
    if execution.get("start_basis") == "首款实际发放日期":
        return False
    source = execution.get("grant_source") or ""
    link = re.fullmatch(r"https://talk\.nervos\.org/t/([0-9]+)/([0-9]{1,9})", source)
    if not link or link[1] != topic:
        return False
    floor = int(link[2])
    row = conn.execute("SELECT value FROM meta WHERE key=?", ("execution_history:" + topic,)).fetchone()
    events = json.loads(row[0]).get("events", []) if row else []
    if any(e.get("floor", 0) > floor and not e.get("applicant") and "first_payment" in e for e in events):
        return False
    stamp = next((e["date"] for e in events if e.get("floor") == floor and not e.get("applicant")
                  and e.get("date")), "")
    if not stamp:
        notice = conn.execute("""SELECT published_at FROM review_drafts WHERE topic_id=?
                                 AND published_floor=? AND published_at IS NOT NULL ORDER BY id LIMIT 1""",
                              (topic, floor)).fetchone()
        stamp = notice[0] if notice else ""
    try:
        published = meeting_agenda.week_start(stamp)
    except (TypeError, ValueError, OverflowError):
        return False
    if published == week:
        return True
    # A label can move to In-Progress the week after approval. Cover the first
    # execution meeting as well, without indefinitely flagging old projects.
    return (published == str(date.fromisoformat(week) - timedelta(days=7))
            and not conn.execute("""SELECT 1 FROM agenda_rounds WHERE topic_id=? AND week=?
                                      AND bucket='in_progress'""", (topic, published)).fetchone())


def describe(conn, topic, week, info, opinions, *, execution=None, pending_quiet=None, meetings=None):
    bucket = info.get("bucket")
    item = dict(review_optional=False, agenda_label="", agenda_hint="")
    if bucket == "pending":
        pending = pending_timeout.read(conn, topic)
        if pending.get("state") == "overdue":
            item.update(agenda_label=pending_timeout.ALERT, agenda_hint=pending_timeout.hint(pending))
            prior = next(pending_timeout.recorded(conn, topic, pending, meetings), None)
            if prior:
                period, source, decision = prior
                item.update(review_optional=True, agenda_label="超时关停已记录" if decision == pending_timeout.DECISION
                            else "超时 · 已有决议待核对",
                            agenda_hint=f"{period} 期已有{source}决议「{decision}」，请核对原纪要和发布情况。"
                            + pending_timeout.hint(pending))
            return item
        if pending_quiet is None:
            from . import committee_agenda
            pending_quiet = committee_agenda.is_quiet_pending(conn, topic, week, info, opinions)
        if pending_quiet:
            item.update(review_optional=True, agenda_label="本周无更新",
                        agenda_hint="本周没有新的待评审事项，仍可在会上讨论。")
        if pending.get("state") == "unknown":
            item.update(agenda_label="超时依据待核", agenda_hint="未能完整核实论坛记录，暂不判定超时。")
    elif bucket == "in_progress":
        evidence = execution or {}
        optional = (evidence.get("quiet") and not evidence.get("needs_reply") and not opinions
                    and not evidence.get("manual") and not info.get("warning"))
        if optional:
            item.update(review_optional=True, agenda_label="等待更新" if evidence.get("waiting") else "无需回复",
                        agenda_hint=evidence.get("reason") or "可在会上讨论或由主持人跳过。")
        # A direct question still needs liaison follow-up. Keep the discussion
        # open without requiring an unsolicited three-person ballot.
        if (evidence.get("scene") == "progress" and evidence.get("needs_reply")
                and not evidence.get("manual") and not info.get("warning")
                and not any(row.get("decision") for row in opinions or ())
                and any(r.get("floor") == evidence.get("request_floor") and r.get("kind") == "question"
                        and r.get("matters") == {"question": "open"} for r in evidence.get("review_items", ()))):
            item.update(review_optional=True, agenda_label="待回应", agenda_hint="请跟进申请人问题，可主动发表意见。")
        if _new_grant(conn, topic, week, evidence):
            item.update(agenda_label="立项跟进", agenda_hint=CHECK_GRANT)
    return item
