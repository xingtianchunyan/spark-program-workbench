"""Notion is never a side effect of a forum refresh.

A preview grants no write access. The second, explicit request must match that
preview, its session and the current source and target. Tickets expire on
restart. Keep only digests, never the business payloads or session credentials.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import secrets
import threading
import time

from . import notion_preview, runtime_control, workflows
from .notion import NotionConflict, assert_properties, property_value, refresh_policy
from .storage import checksum, weekly_span

_TTL = 600
_tickets = {}
_mutex = threading.Lock()
WORKFLOWS = {"weekly": "execute_weekly_update", "completion": "execute_completion",
             "new-project": "execute_new_project"}
_ROLES = {"administrator", "approver", "operator"}


def can_write(session):
    return session["role"] in _ROLES


def permitted(session):
    if not can_write(session):
        raise PermissionError("当前账号不能核对或执行 Notion 写入")


@contextmanager
def exclusive(store):
    """One scan/confirmation/dismissal per local data directory across processes."""
    try:
        with runtime_control.project_operation(store.path.parent / ".notion-sync"):
            yield
    except runtime_control.OperationInProgress:
        raise NotionConflict("同步或扫描正在运行，请稍后重新核对") from None


def _owner(session):
    return checksum([session.get(k) for k in ("username", "forum_username", "role", "csrf_token")])


def issue(session, route, snapshot):
    permitted(session)
    stamp = time.monotonic()
    ticket = secrets.token_urlsafe(30)
    digest = checksum(snapshot)
    with _mutex:
        for key, row in list(_tickets.items()):
            if row[0] <= stamp:
                del _tickets[key]
        if len(_tickets) >= 256:
            del _tickets[next(iter(_tickets))]
        _tickets[ticket] = (stamp + _TTL, _owner(session), route, digest)
    return ticket


def consume(session, route, data):
    permitted(session)
    if data.get("confirm") is not True or not isinstance(data.get("ticket"), str):
        raise ValueError("请先查看差异，再明确确认此次写入")
    with _mutex:
        row = _tickets.get(data["ticket"])
        if not row or row[0] <= time.monotonic() or row[1:3] != (_owner(session), route):
            raise NotionConflict("确认已失效、身份或操作有变，请重新查看差异")
        del _tickets[data["ticket"]]
    return row[3]


def verify(digest, snapshot):
    if digest != checksum(snapshot):
        raise NotionConflict("作业、待写内容或远端记录已变化，请重新查看差异")


def cell_snapshot(config, data):
    """Validate the same rendered cell twice, never trusting a client-supplied schema."""
    for field in ("key", "row_id", "column_key", "column", "column_type", "old", "value"):
        if not isinstance(data.get(field), str) or (field not in {"old", "value"} and not data[field]):
            raise ValueError("单元格信息不完整，请重新加载表格")
    key, row_id, column_key = data["key"], data["row_id"], data["column_key"]
    if not any(tab.get("key") == key for tab in config.get("tabs", [])):
        raise ValueError("未配置此表")
    table = notion_preview.table_json(key, config, refresh=True)
    rows = [r for r in table["rows"] if r.get("_row_id") == row_id]
    cols = [c for c in table["columns"] if c.get("key") == column_key]
    if len(rows) != 1 or len(cols) != 1 or column_key == "_row_id":
        raise NotionConflict("无法唯一定位当前行和列，请刷新后重试")
    col = cols[0]
    if (col.get("name") != data["column"] or col.get("type") != data["column_type"] or
            sum(c.get("name") == data["column"] for c in table["columns"]) != 1):
        raise NotionConflict("列名或类型有变化，请刷新后重试")
    # table_json returns HTML fragments, not normalized visible text.
    old = rows[0].get(column_key)
    if old != data["old"]:
        raise NotionConflict("该单元格已被修改，请刷新并核对新值")
    value = data["value"].strip()
    proposed = notion_preview.build_property_payload(col, value)
    return dict(key=key, row_id=row_id, column_key=column_key, column=col["name"],
                column_type=col["type"], old=old, value=value, proposed=proposed,
                table=table.get("title") or key, page_url=table.get("page_url") or "")


def main_snapshot(result, only):
    """Bind both the hashes and the actual rows shown, not mutable cached records."""
    by_hash = {row["tx_hash"]: row for row in result.get("missing") or []}
    if not only or not isinstance(only, list) or not all(isinstance(h, str) and h for h in only):
        raise ValueError("请先核对需要新增的主钱包交易")
    if not all(h in by_hash for h in only):
        raise NotionConflict("待写交易已变化，请重新检索")
    return [by_hash[h] for h in only]


def inspection(runner, session):
    with refresh_policy(lambda: False):
        overview = runner.reconcile_notion(session["username"], inspect_only=True)
    # The inspection timestamp is intentionally different on every read.
    snapshot = {k: v for k, v in overview.items() if k != "updated_at"}
    snapshot["local_jobs"] = checksum(runner.store.query("SELECT * FROM sync_jobs ORDER BY idempotency_key"))
    return overview, snapshot


def _job(store, workflow, payload, selected):
    topic = str(payload.get("topic_id") or "")
    if not re.fullmatch("[1-9][0-9]{0,14}", topic):
        raise ValueError("需要一个有效的 Talk 主题编号")
    suffix = ":" + payload["update_key"] if workflow == "weekly" else ""
    key = f"nervos:{topic}:{workflow}{suffix}:v1"
    if selected and selected != key:
        raise NotionConflict("主题、作业类型或楼层范围与所选作业不同")
    jobs = store.query("SELECT * FROM sync_jobs WHERE topic_id=? ORDER BY idempotency_key", (topic,))
    job = next((j for j in jobs if j["idempotency_key"] == key), {})
    if selected and not job:
        raise NotionConflict("所选同步作业已不存在")
    if job and job["status"] in ("ignored", "verified", "core_verified"):
        raise NotionConflict("作业已核验或已忽略，未重复执行")
    if workflow == "weekly":
        first, last = weekly_span(payload["update_key"])
        if first != last and not job:
            raise ValueError("新周报请按楼层分别核对")
        for other in store.weekly_jobs(topic):
            if other["idempotency_key"] != key and first <= other["last"] and last >= other["first"]:
                raise NotionConflict("已存在覆盖相同楼层的周报，请先核对历史作业")
    elif any(j["workflow"].replace("-", "_") == workflow and j["idempotency_key"] != key
             and j["status"] in ("verified", "core_verified", "ignored", "conflict") for j in jobs):
        raise NotionConflict("同一项目已有核验、冲突或忽略记录，请核对原作业")
    return key, job, json.loads(job.get("payload_json") or "null") or {}


def _project_targets(runner, workflow, effective):
    targets = {}
    for source in ["ongoing_projects", "fund_allocations", "completed_projects"]:
        if source == "completed_projects" and workflow == "in_progress":
            continue
        matches = runner._find_rows_by_identity(source, effective)
        if len(matches) > 1:
            raise NotionConflict("项目存在多个同名候选，请先核对 Notion 记录")
        fields = runner.props[source]
        row = matches[0] if matches else {}
        current = {key: property_value(row, name) for key, name in fields.items()} if row else {}
        if str(current.get("topic_id") or "").strip() not in ("", str(effective["topic_id"])):
            raise NotionConflict("Notion 项目编号与所选项目不同")
        targets[source] = dict(id=row.get("id"), current=current, modified=row.get("last_edited_time"))
    if hasattr(runner.notion, "retrieve_data_source") and not runner.store.get_meta("notion_identity_schema_v1"):
        targets["missing_columns"] = runner.missing_identity_columns()
    if workflow == "in_progress":
        transactions = {}
        fields = runner.props["transactions"]
        for tx in effective.get("transactions", []):
            key = tx["hash"]
            rows = runner.notion.find_title(runner.ds["transactions"], fields["title"], key)
            if len(rows) > 1 or key in transactions:
                raise NotionConflict("交易哈希重复，请核对后再确认")
            expected = dict(title=key, type=runner._transaction_type(tx, effective),
                            date=tx["date"], amount=tx["amount"], purpose=tx["purpose"])
            if rows:
                assert_properties(rows[0], {fields[k]: v for k, v in expected.items()})
            transactions[key] = dict(id=rows[0]["id"] if rows else None,
                                     action="核对已有交易" if rows else "新增交易", fields=expected)
        targets["transactions"] = transactions
    return targets


def _weekly_target(runner, payload, original, job):
    topic, floor = payload["topic_id"], payload["post_number"]
    project = runner.store.query("SELECT notion_page_id FROM projects WHERE topic_id=?", (topic,))
    if not project or not (page := project[0]["notion_page_id"]):
        raise ValueError("未找到项目对应的 Notion 进行中项目页")
    if original and original.get("source_revision") != payload.get("source_revision"):
        raise NotionConflict("周报来源版本与原作业不同")
    blocks = workflows._weekly_blocks(payload)
    if original.get("progress") and workflows._weekly_blocks(workflows.weekly_payload(original)) != blocks:
        raise NotionConflict("已有周报内容与此作业不同，请核对已登记版本")
    pinned = set()
    if job:
        for step in runner.store.query("SELECT remote_ids_json FROM sync_steps WHERE idempotency_key=?",
                                       (job["idempotency_key"],)):
            pinned.update(json.loads(step["remote_ids_json"]))
    receipt = runner.store.get_external("notion", "weekly_update", f"topic:{topic}:{payload['update_key']}")
    if receipt:
        pinned.add(receipt["remote_id"])
    child = runner._find_weekly_child(page, payload, f"Update {payload['date']} · #{floor}", blocks, pinned)
    return dict(page_id=page, child_id=child, action="核对已有周报" if child else "新建周报")


def plan(runner, route, payload, selected):
    """Read the exact project and verify inputs before even schema changes are allowed."""
    if not isinstance(route, str) or route not in WORKFLOWS or not isinstance(payload, dict):
        raise ValueError("请指定单个有效的 Notion 作业")
    if route == "weekly":
        payload = workflows.weekly_payload(payload)
        workflow = "weekly"
    elif route == "new-project":
        workflow = "in_progress"
    else:
        workflow = "closure" if payload.get("status") == runner.select["shutdown"] else "completion"
    key, job, original = _job(runner.store, workflow, payload, selected)
    if workflow == "weekly":
        targets = _weekly_target(runner, payload, original, job)
        effective = payload
    else:
        if route == "new-project":
            effective = runner._merge_manual_new_project(payload)
            workflows.require_fields(effective, workflows.REQUIRED_NEW_PROJECT)
        else:
            effective = runner._merge_completion_payload(payload, repair_identity=False)
            if (effective.get("status") == runner.select["shutdown"]) != (workflow == "closure"):
                raise NotionConflict("Notion 记录与本次结项或关停类型不一致")
            if not runner.store.query("SELECT 1 FROM projects WHERE topic_id=?", (str(payload["topic_id"]),)):
                raise ValueError("未找到对应项目，不可迁移")
            workflows.require_fields(effective, ("project_name", "team", "status"))
        runner._validate_payload(effective, completion=route == "completion")
        targets = _project_targets(runner, workflow, effective)
    steps = runner.store.query("SELECT * FROM sync_steps WHERE idempotency_key=? ORDER BY step", (key,))
    return dict(workflow=route, key=key, selected=selected, payload=payload, original=original,
                effective=effective, targets=targets, version=checksum([job, steps]))


def preview(runner, session, route, payload, selected):
    with refresh_policy(lambda: False):
        snapshot = plan(runner, route, payload, selected)
    return dict(snapshot, ticket=issue(session, route, snapshot))


def execute(runner, session, route, data, validate_source):
    digest = consume(session, route, data)
    with exclusive(runner.store):
        with refresh_policy(lambda: False):
            snapshot = plan(runner, route, data.get("payload"), data.get("selected"))
            verify(digest, snapshot)
            payload = snapshot["payload"]
            if route == "weekly" and payload.get("source_revision"):
                validate_source(payload)
        return getattr(runner, WORKFLOWS[route])(payload, session["username"])
