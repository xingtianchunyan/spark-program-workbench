"""Edits to one revision-checked item. Votes and generated snapshots stay immutable."""
from datetime import date, timedelta
import json
import os

from . import approval_notice, business_records, execution_decisions, execution_funds, legacy, meeting_drafts, pending_timeout
from .storage import ReviewConflict, checksum

_FIELDS = ("project", "decision", "round", "budget", "note", "main_post_url", "talk_url")
_PREFIX = "minute_memo:"


def revisions(meetings):
    """Version the original documents before projecting votes and automatic minutes."""
    return {"meetings_revision": checksum(meetings), "meeting_revisions": {
        str(m["id"]): checksum(m) for m in meetings if m.get("id") and not m.get("automatic")}}


def checked_meeting(meetings, meeting_id, revision):
    matches = [m for m in meetings if str(m.get("id")) == meeting_id and not m.get("automatic")]
    if len(matches) != 1 or not revision or checksum(matches[0]) != revision:
        raise ReviewConflict("原纪要已更新或缺少版本，未写入。请保留手头修改，再刷新核对最新版。")
    return matches[0]


def memos(conn):
    return {item["key"][len(_PREFIX):]: json.loads(item["value"])
            for item in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'minute_memo:*'")}


def _fields(row, payload):
    values = {}
    for key in _FIELDS:
        value = payload.get(key, row.get(key, ""))
        if not isinstance(value, str):
            raise ValueError("请核对纪要字段格式")
        values[key] = value.strip()
    if not values["project"]:
        raise ValueError("请填写项目名称")
    decision, budget = values["decision"], values["budget"]
    phase = row.get("phase") or ""
    changed = decision != row["decision"] or budget != row["budget"]
    # An old, imported decision can still be annotated without reclassifying it.
    if decision and decision != row["decision"] and (
            decision == execution_decisions.INTERIM or not execution_decisions.allowed(
                phase or ("in_progress" if payload.get("review_scene") else ""), decision)):
        raise ValueError("请选择与当前项目阶段相符的决议")
    # Older clients submit only the note and other original fields. Retain
    # options on such edits but never carry them to a different decision.
    same = decision == row["decision"] and all(
        key not in payload or payload[key] == row.get(key, "")
        for key in ("reply_matter", "review_scene"))
    previous = row if same else {}
    options = {k: payload.get(k, previous.get(k, "")) for k in execution_decisions.REPLY_FIELDS}
    # Never transfer an invitation across topics or rounds.
    if decision == "拒绝" and (business_records.meeting_topic(values) != row["topic_id"]
                             or business_records.round_number(values["round"]) != row["round"]):
        if payload.get("resubmission") == "allow":
            raise ValueError("请先保存主帖和轮次变更，再确认是否邀请重提")
        options["resubmission"] = "unspecified"
    if options.get("review_scene") and decision:
        from . import execution_context

        # Always compute the amount again. An old amount included by an
        # editor cannot survive a change of funding action or percentage.
        options.pop("payout_ckb", None)
        options.pop("request_hash", None)
        if ("request_floor" not in payload and options.get("request_floor")
                and options["request_floor"] == row.get("request_floor") and row.get("request_hash")):
            options["request_hash"] = row["request_hash"]
        else:
            options = execution_context.with_request(options, row.get("execution") or {})
            if (options.get("request_floor") == row.get("request_floor")
                    and row.get("request_hash") and not options.get("request_hash")):
                options["request_hash"] = row["request_hash"]
        if payload.get("funding_action") != row.get("funding_action") and "funding_action" in payload:
            for key in ("grant_usd", "grant_ckb", "paid_ckb", "reserved_ckb", "grant_source"):
                if key not in payload:
                    options.pop(key, None)
        checked = execution_decisions.check_record(dict(values, phase=phase or "in_progress", **options))
        values.update({k: checked[k] for k in execution_decisions.REPLY_FIELDS if checked.get(k)})
        values["weekly_phase"] = "in_progress"
    elif decision or not options.get("review_scene"):
        if decision in execution_decisions.FUNDING or decision == "未通过评审" or (
                changed and execution_decisions.allowed("in_progress", decision)):
            execution_decisions.check_execution(decision, budget, values["note"])
        values.update(execution_decisions.recorded_options(dict(values, phase=phase, **options)))
    if decision in ("通过", "有条件通过") and budget and changed and not approval_notice._usd(budget):
        raise ValueError("请填写有效的美元金额，最多两位小数")
    for name in ("main_post_url", "talk_url"):
        url = values[name]
        if url and url != row.get(name) and not meeting_drafts._topic_id(url):
            raise ValueError("请填写有效的 Nervos Talk 帖子链接")
    if row["source"] != "manual" and (
            business_records.meeting_topic(values) != row["topic_id"]
            or business_records.round_number(values["round"]) != row["round"]):
        raise ValueError("请保留原评审的主帖和轮次")
    return values


def _replace(meetings, row, fields):
    source = next((m for m in meetings if str(m.get("id")) == row["meeting_id"]
                   and not m.get("automatic")), None)
    if not source:
        raise ReviewConflict("原纪要已变化，请刷新后重试")
    item = meeting_drafts.validated_resolution(source, row["meeting_id"], row["resolution_index"],
                                              row["resolution_fingerprint"], row["topic_id"])
    # An inferred round or resolved title is not a change to the imported source.
    if fields["round"] == row["original_round"] or (
            not row["original_round"] and fields["round"] == row["round"]
            and (row.get("review_scene") or not fields.get("review_scene"))):
        fields.pop("round")
    if fields["project"] == row["project"] and item.get("project"):
        fields.pop("project")
    if fields["talk_url"] != (item.get("talk_url") or ""):
        item.pop("talk_file", None)
    if business_records.meeting_topic(fields) != row["topic_id"]:
        item.pop("weekly_phase", None)
    elif row.get("phase") and fields["decision"] and fields["decision"] != row["decision"]:
        # A newly selected decision belongs to the verified agenda phase. Keep
        # unedited historical imports intact, including absent metadata.
        item["weekly_phase"] = row["phase"]
    for key in execution_decisions.REPLY_FIELDS:
        item.pop(key, None)
    item.pop("timeout_basis", None)
    item.update(fields)
    return source


def _supplement(meetings, week, row, fields):
    # Share a single supplemental document in this week. Never clone other rows.
    source = next((m for m in meetings if m.get("supplement_week") == week and not m.get("automatic")
                   and business_records.date_week(m.get("date")) == week), None)
    if not source:
        end = (date.fromisoformat(week) + timedelta(days=6)).isoformat()
        source = dict(id=os.urandom(4).hex(), date=end, title="周纪要 · 手动补充",
                      supplement_week=week, created=date.today().isoformat(), resolutions=[])
        meetings.append(source)
    if row.get("phase"):
        fields["weekly_phase"] = row["phase"]
    source["resolutions"].append(fields)
    return source


def save(conn, week, row, payload, *, team=False):
    from . import review_reconcile
    if row.get("reconcile_mode") == "late_round" and row.get("past_round"):
        raise ReviewConflict("旧材料评审仅供查阅，请在原期当前轮次记录决议")
    fields = _fields(row, payload)
    for target in {row.get("topic_id"), business_records.meeting_topic(fields)}:
        if target:
            review_reconcile.guard(conn, target, week, resolution=True)
    if row.get("reopen_required") and fields["decision"]:
        raise ReviewConflict("此前已发布，请先开启新一轮评审，当前可先保存备注")
    manual = row["source"] == "manual"
    memo_key = _PREFIX + row["key"]
    memo_only = payload.get("memo_only") is True
    if memo_only and ("memo" not in row or fields["decision"]):
        raise ValueError("请打开已有备注进行编辑")
    if memo_only or (not manual and not fields["decision"]):
        # A private working note must not displace a future automatic decision,
        # authorize a draft, or change the committee's tally.
        memo = {key: fields[key] for key in ("note", "budget", "talk_url")}
        if "ai_suggestion" in payload and row.get("memo"):
            memo["note"] = row["memo"] + "\n" + memo["note"]
        if fields["project"] != row["project"] or row.get("memo_project"):
            memo["project"] = fields["project"]
        if any(memo.values()):
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                         (memo_key, json.dumps(memo, ensure_ascii=False)))
        else:
            conn.execute("DELETE FROM meta WHERE key=?", (memo_key,))
        return {"memo": True}
    if not manual and row["status"] == "会议中":
        raise ReviewConflict("会议中的决议请由主持人确认，当前可先保存备注")
    data = legacy.load_data()
    meetings = data.setdefault("meetings", [])
    if fields["decision"] == pending_timeout.DECISION:
        if (not row.get("pending_timeout") or business_records.meeting_topic(fields) != row["topic_id"] or
                business_records.round_number(fields["round"] or row["round"]) != row["round"]
                or row.get("past_round") or row.get("terminal_stage") or row.get("status") == "已发布"):
            raise ValueError("请在当前 Pending 提案的有效轮次中核对超时关停")
        fields["weekly_phase"] = row["phase"]
        pending_timeout.bind(conn, row["topic_id"], week, fields, row.get("majority", ""),
                             meetings=meetings, editing=manual)
    old_approval = row.get("review_scene") and row.get("funding_action") in ("approve", "all")
    if old_approval or fields.get("review_scene") and fields.get("funding_action") in ("approve", "all"):
        topic = business_records.meeting_topic(fields)
        if not topic:
            raise ValueError("请先关联立项主帖，再核对拨款")
        if old_approval and (topic != row["topic_id"]
                or business_records.round_number(fields["round"]) != row["round"]):
            raise ValueError("请保留原拨款决议的主帖和轮次")
        original = row["original_round"] if manual and row.get("review_scene") else fields["round"]
        execution_funds.validate_snapshot(conn, topic, dict(fields, round=original),
                                          week=week, meetings=meetings)
    proof = {}
    if team:
        from . import minutes_authority
        proof = minutes_authority.verify_edit(conn, week, row, fields, payload)
    source = _replace(meetings, row, fields) if manual else _supplement(meetings, week, row, fields)
    legacy.save_data(data)
    if not manual and not row["meeting_id"] and "memo" in row and "ai_suggestion" not in payload:
        conn.execute("DELETE FROM meta WHERE key=?", (memo_key,))
    return {"meeting_id": source["id"], "memo": False, "audit_details": proof}
