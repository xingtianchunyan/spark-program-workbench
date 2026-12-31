"""Change the shared review subject of an open asynchronous execution round."""
import json

from . import agenda_rounds, business_records, committee_agenda, execution_context, execution_scenes
from . import review_calendar as calendar, weekly_minutes, weekly_roster
from .storage import ReviewConflict, checksum


def _has_resolution(conn, topic, week, number, meetings, *, refresh=False):
    latest = weekly_minutes.latest(conn, topic, week)
    if latest:
        saved = json.loads(latest["opinions"])
        # An automatic, unconfirmed reminder cannot veto the applicant's new evidence.
        automatic_notice = refresh and (saved.get("resolution") or {}).get("decision") in execution_scenes.COMMUNICATION
        if saved.get("confirmed_by") or (saved.get("resolution") and not automatic_notice):
            return True
    return any(
        row.get("decision") and business_records.meeting_topic(row) == topic
        and business_records.round_number(row.get("round")) in ("", str(number))
        for meeting in meetings
        if not meeting.get("automatic") and business_records.date_week(meeting.get("date")) == week
        for row in meeting.get("resolutions", ())
    )


def control(conn, topic, week, current, now, info, execution, meetings, classified):
    """Use one snapshot for the labels, existing opinions and optimistic write guard."""
    if calendar.live_week(conn, ""):
        return {"blocked": "会议进行中，请由主持人在会议内调整。"}
    route = calendar.input_routes(conn, current, now).get(topic, {})
    if week != route.get("week", current):
        return {"blocked": "当前评审归属已变化，请从上会项目重新打开。"}
    if info["closed"] or info.get("prior_publication") or execution.get("terminal"):
        return {"blocked": "本轮已结束，不能调整评审事项。"}
    event = calendar.get(conn, calendar.EVENT + week)
    if event.get("status") == "finished" and topic not in event.get("keep", ()):
        return {"blocked": "本期评审已结束，请核对会议纪要。"}
    roster = calendar.get(conn, calendar.EVENT + current).get("roster")
    stage = committee_agenda.stages(classified).get(topic)
    member = weekly_roster.snapshot(conn, current).get("members", {}).get(topic, {})
    if ((roster is not None and topic not in roster) or member.get("terminal_stage")
            or (stage or member.get("phase") or info.get("bucket")) != "in_progress"
            or agenda_rounds.read(conn, topic, current).get("bucket") != "in_progress"):
        return {"blocked": "项目阶段或名册已变化，请刷新上会项目。"}
    if route.get("reconciled"):
        return {"blocked": "本轮已跨周归并，请先在原期纪要核对。"}
    if _has_resolution(conn, topic, week, info["number"], meetings):
        return {"blocked": "本轮已有决议，请在会议纪要中核对或修改。"}
    if next(agenda_rounds.decision_drafts(conn, week, topic), None):
        return {"blocked": "本轮已有回复草稿，请先核对审阅队列。"}
    # Include the source week even when both weeks happen to have the same round number.
    token = checksum([topic, week, current, info["token"], route, calendar.event(conn, week)["revision"],
                      execution["scene"], execution.get("legacy"), execution.get("request_floor"),
                      execution.get("request_hash")])
    return {"token": token, "has_opinions": bool(info["items"])}


def switch(conn, topic, week, current, now, actor, data, info, execution, edit):
    scene = data.get("review_scene")
    if not isinstance(scene, str) or scene not in execution_scenes.SCENES:
        raise ValueError("请选择日常项目跟进、阶段性交付评审或最终交付评审")
    if edit.get("blocked"):
        raise ReviewConflict(edit["blocked"])
    if (type(data.get("number")) is not int or data["number"] != info["number"]
            or not edit.get("token") or data.get("token") != edit["token"]):
        raise ReviewConflict("材料、轮次或委员意见已变化，请刷新后重新核对")
    if scene == execution["scene"] and not execution.get("legacy"):
        raise ReviewConflict("当前已是该评审事项，无需切换")
    # The same boundary as a ballot. After an expired window the new seat
    # belongs to this week, and previously merged opinions must stay frozen.
    calendar.validate_target(conn, topic, current, week, data, now)
    raw = agenda_rounds.read(conn, topic, week)
    number = execution_context.set_scene(conn, topic, week, raw, scene, actor, now, asynchronous=True)
    if week != current:
        # A normal continuation points to a specific original round. Keep the
        # pointer in step so that the change cannot silently reroute voters.
        links = calendar.get(conn, calendar.LINKS + current)
        links[topic]["number"] = number
        calendar.put(conn, calendar.LINKS + current, links)
    audit = dict(week=week, previous_number=info["number"], number=number,
                 previous_scene=execution["scene"], review_scene=scene, archived=len(info["items"]))
    conn.execute("INSERT INTO audit_events(actor,action,target,details_json,created_at) VALUES(?,?,?,?,?)",
                 (actor, "async_scene_changed", topic, json.dumps(audit), now))
