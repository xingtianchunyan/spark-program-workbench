"""Read-only review coordinates. No shared per-user cursor and no mutation tokens."""
from urllib.parse import parse_qsl
import re

from . import (agenda_rounds, execution_context, forum_intake, live_meeting, meeting_agenda,
               review_calendar as calendar, review_materials, review_matters)
from .storage import checksum


def _meeting(conn):
    # The shared room can be in a different period. Merely looking up a topic
    # must never join a room, issue a heartbeat, or change anyone's local tab.
    row = conn.execute("SELECT week FROM live_meeting WHERE singleton=1").fetchone()
    session, _ = live_meeting._load(conn, row[0]) if row else (None, 0)
    idle = dict(active=False, week="", topic_id="", host="", revision=0, floor=0, phase="idle")
    if not session:
        return idle
    week = row[0]
    view = dict(idle, active=True, week=week, host=session["host"], revision=session["revision"], phase="review")
    index = len(session["completed"])
    if index < len(session["queue"]):
        card = session["queue"][index]
        tid = card["topic_id"]
        info = agenda_rounds.read(conn, tid, week)
        execution = (execution_context.describe(conn, tid, week)
                     if card["bucket"] == "in_progress" else None)
        view.update(topic_id=tid, phase="discussion", floor=live_meeting.focus_floor(info, execution))
    return view


def locate(conn, topic, week, *, member, floor=None, subject=""):
    if not isinstance(member, str) or member not in live_meeting.MEMBERS:
        raise PermissionError("仅限委员会成员")
    if not isinstance(topic, str) or not isinstance(week, str) or not topic.isascii():
        raise ValueError("项目或评审期无效")
    meeting_agenda.opinion_key(topic, week)
    if floor is not None and (type(floor) is not int or not 0 < floor < 10**15):
        raise ValueError("请指定有效楼层")
    if not isinstance(subject, str) or len(subject) > 40:
        raise ValueError("请指定有效事项")
    info = agenda_rounds.read(conn, topic, week)
    source = forum_intake.read(conn, topic)
    if not info and not source and not conn.execute(
            "SELECT 1 FROM projects WHERE topic_id=?", (topic,)).fetchone():
        raise LookupError("项目尚未收录")
    materials = review_materials.status(conn, topic, week)
    execution = {}
    subjects = {}
    if info.get("bucket") == "in_progress":
        execution = execution_context.describe(conn, topic, week)
        saved = review_matters._read(conn, week, topic)
        subjects = review_matters._issued(saved, execution, info)
    subject = subject or "primary"
    primary = live_meeting.focus_floor(info, execution)
    if subject != "primary":
        target = subjects.get(subject)
        if not target or not target["floor"] or floor is not None and floor != target["floor"]:
            raise ValueError("事项与项目、评审期或楼层不一致，请重新核对")
        floor = target["floor"]
    floor = floor or primary
    post = source.get("posts", {}).get(str(floor))
    known = bool(post and not post["restricted"])
    closed = bool(info and (calendar.closed_for(calendar.get(conn, calendar.EVENT + week), topic)
                            or agenda_rounds.closed(conn, topic, week, info)))
    reason = ""
    if not info:
        reason = "本期暂无评审记录"
    elif closed:
        reason = "原期或本轮已结束"
    elif materials["pending"]:
        reason = ("本期材料待同步" if materials["awaiting_sync"] else
                  "材料变化待复核" if materials["complete"] else "采集未完成")
    elif not known:
        reason = "浏览楼层尚未核实"
    scene = execution.get("scene") or info.get("bucket") or ""
    choices = [{k: item[k] for k in ("id", "floor", "kind", "label")}
               for item in subjects.values() if item["floor"]]
    # Unlike a ballot token this digest is identical for all members. A host
    # heartbeat, scroll in another window or change of login cannot edit it.
    version = checksum([topic, week, floor, subject, info.get("number"), scene, primary,
                        execution.get("request_hash"), materials["version"], choices, closed,
                        post.get("revision") if known else None, reason])
    return dict(schema="spark.review.focus.v1", topic_id=topic, week=week, floor=floor, subject=subject,
                subjects=choices, primary_floor=primary, floor_verified=known, version=version,
                material_version=materials["version"], updated_at=materials["observed_at"],
                role="voter" if member in meeting_agenda.VOTING_MEMBERS else "liaison",
                can_vote=member in meeting_agenda.VOTING_MEMBERS, number=info.get("number", 0),
                scene=scene, period_closed=closed, meeting=_meeting(conn), pause_reason=reason,
                url=f"https://talk.nervos.org/t/{topic}/{floor}",
                **{k: materials[k] for k in ("basis_floor", "latest_floor", "pending", "complete")})


class Changed(Exception):
    pass


def query(conn, raw, member):
    if len(raw) > 256:
        raise ValueError("定位参数过长")
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=5, errors="strict")
    except ValueError:
        raise ValueError("定位参数错误") from None
    args = dict(pairs)
    if (len(args) != len(pairs) or set(args) - {"topic_id", "week", "subject", "floor", "version"}
            or not all(args.values()) or not {"topic_id", "week"} <= args.keys()
            or "floor" in args and not re.fullmatch("[1-9][0-9]{0,14}", args["floor"])
            or "version" in args and not re.fullmatch("[a-f0-9]{64}", args["version"])):
        raise ValueError("定位参数错误")
    result = locate(conn, args["topic_id"], args["week"], member=member,
                    floor=int(args["floor"]) if "floor" in args else None, subject=args.get("subject", ""))
    if "version" in args and args["version"] != result["version"]:
        raise Changed
    return result
