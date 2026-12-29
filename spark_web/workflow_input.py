"""Validation shared by the workbench and optional integration workflows."""
from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from .review_publication import reply_coordinates, reply_url
from .storage import weekly_span


REQUIRED_NEW_PROJECT = (
    "topic_id", "project_name", "team", "proposal_url", "wallet", "start_date",
    "expected_completion", "total_funding", "allocated_amount", "distributed",
)


class WorkflowInputError(ValueError):
    pass


def weekly_payload(payload: dict) -> dict:
    """A missing legacy link is reconstructible. A contradictory one is not."""
    require_fields(payload, ("topic_id", "project_name", "update_key", "date", "progress"))
    topic_id = str(payload["topic_id"])
    _, floor = weekly_span(payload["update_key"])
    source = payload.get("source_url") or reply_url(topic_id, floor)
    if (str(payload.get("post_number", floor)) != str(floor)
            or reply_coordinates(source) != (topic_id, floor)):
        raise WorkflowInputError("周报来源与项目或楼层不符")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(payload["date"])):
        raise WorkflowInputError("周报日期须为 YYYY-MM-DD")
    dt.date.fromisoformat(payload["date"])
    if not isinstance(payload["progress"], str) or not payload["progress"].strip():
        raise WorkflowInputError("周报进度不能为空")
    return dict(payload, topic_id=topic_id, post_number=floor, source_url=source)


def require_fields(payload: dict, names: tuple[str, ...]) -> None:
    missing = [name for name in names if not payload.get(name)]
    if missing:
        raise WorkflowInputError("缺少必填字段: " + ", ".join(missing))


def payload_from_json(raw: str | bytes) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise WorkflowInputError("请求体必须是 JSON 对象")
    return value
