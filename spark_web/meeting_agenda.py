"""Meeting cycles and validation for each member's pre-meeting opinion."""

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))
OPINIONS = ("通过", "待定", "拒绝")
OPINION_LIMIT = 4000


def week_start(value: str) -> str:
    timestamp = datetime.fromisoformat(value)
    local = timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).astimezone(BEIJING).date()
    return (local - timedelta(days=(local.weekday() - 2) % 7)).isoformat()


def report_week(report: dict) -> str:
    period = report.get("period", "")
    match = re.search(r"(20\d{2})\s*(?:年|[-/])\s*(\d{1,2})\s*(?:月|[-/])\s*(\d{1,2})", period)
    if match:
        try:
            first = date(*map(int, match.groups()))
            if first.weekday() == 2:
                return first.isoformat()
        except ValueError:
            pass
    return week_start(report["imported_at"])


def opinion_key(topic_id: str, week: str) -> tuple[str, str]:
    if not re.fullmatch(r"[1-9]\d{0,14}", topic_id):
        raise ValueError("无效的提案 Topic ID")
    return topic_id, validate_week(week)


def validate_week(week: str) -> str:
    try:
        start = date.fromisoformat(week)
    except ValueError:
        raise ValueError("无效的周次") from None
    if start.isoformat() != week or start.weekday() != 2:
        raise ValueError("周次须从周三开始")
    return week


def validate_opinion(decision: str, note: str) -> tuple[str, str]:
    if not isinstance(decision, str) or (decision and decision not in OPINIONS):
        raise ValueError("请选择通过、待定或拒绝")
    if not isinstance(note, str) or len(note) > OPINION_LIMIT:
        raise ValueError(f"意见最多 {OPINION_LIMIT} 字")
    note = note.strip()
    if not decision and not note:
        raise ValueError("请选择一个决议或填写具体意见")
    return decision, note


def opinion_snapshot(week: str, rows) -> dict | None:
    if not rows:
        return None
    items = [dict(row) for row in rows]
    votes = {row["decision"] for row in items if row["decision"] in OPINIONS}
    raw = json.dumps([week, items], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"week": week, "items": items, "decision": next(iter(votes)) if len(votes) == 1 else "",
            "conflict": len(votes) > 1, "fingerprint": hashlib.sha256(raw.encode()).hexdigest()}


def opinion_prompt(snapshot: dict, *, recorded_decision: bool = False, formal_review=False) -> str:
    rows = [f"- {item['username']} · {item['decision'] or '仅文字意见'}\n  {item['note'] or '无具体意见'}"
            for item in snapshot["items"]]
    rules = [
        "委员在上会项目保存的表态与具体意见是首要参考。优先采用与本议项有关的理由、问题和下一步，"
        "高于周报、主帖、知识库、模板和人工补充。仅采用明确记录且相容的意见，涉及分歧的理由或安排留待核对。",
        "这些是内部材料。对外正文省略委员姓名、票数、意见原文及内部表决过程。",
    ]
    if formal_review:
        rules.append("这些表态是本项目委员会初次正式立项评审的记录。按已核对的本轮结论起草，"
                     "只使用委员已确认的条件或理由。AI 预审属于内部参考。")
    elif recorded_decision:
        rules.append("正式结论取自同一议项的已关联会议决议。会前表态可补充理由，不改写正式结论。")
    else:
        rules.append("尚无已关联的正式决议。快速表态只提供起草方向，请用拟议或待确认的措辞；"
                     "不得宣布已通过、已拒绝、已变更状态或承诺拨款。表态不一致时只写共同点和待核实的问题。")
    return f"## 委员会会前意见（最高优先级参考 · {snapshot['week']}）\n" + "\n".join(rules + rows)
