"""Meeting cycles and validation for each member's pre-meeting opinion."""

from datetime import date, datetime, timedelta, timezone
import re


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
    try:
        start = date.fromisoformat(week)
    except ValueError:
        raise ValueError("无效的周次") from None
    if start.isoformat() != week or start.weekday() != 2:
        raise ValueError("周次须从周三开始")
    return topic_id, week


def validate_opinion(decision: str, note: str) -> tuple[str, str]:
    if not isinstance(decision, str) or (decision and decision not in OPINIONS):
        raise ValueError("请选择通过、待定或拒绝")
    if not isinstance(note, str) or len(note) > OPINION_LIMIT:
        raise ValueError(f"意见最多 {OPINION_LIMIT} 字")
    note = note.strip()
    if not decision and not note:
        raise ValueError("请选择一个决议或填写具体意见")
    return decision, note
