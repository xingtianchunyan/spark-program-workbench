"""Audit the coverage of a weekly decision without changing its publication links."""
from typing import NamedTuple
import re

from .business_records import decision_fields, round_number
from .execution_scenes import COMMUNICATION
from .funding_notices import payment_notice
from .meeting_drafts import NO_REPLY


_COMMUNICATION = (COMMUNICATION - {"暂无沟通"}) | {"待补充说明", "未通过评审", "待定", "拒绝"}
# A payment notice can also contain an actual question or feedback. A stock
# receipt request and "look forward to your first update" alone are not those.
_OTHER_MESSAGE = re.compile(
    r"[?？]|请(?:说明|解释|补充|提交|更新|介绍)|能否|如何|进展不错|感谢.{0,10}更新|继续加油|"
    r"\b(?:how|why|could you (?!confirm receipt)|please (?:explain|clarify|provide|share|post|submit)|"
    r"thank(?:s| you) for|great work|good job|keep it up|congratulations|reviewed|approved|rejected)\b",
    re.I)


class Evidence(NamedTuple):
    floor: int
    linked: tuple | None
    payment_only: bool


def evidence(floor, body, basis, linked):
    """Keep only the purpose and link. Never expose the notice or wallet in an alert."""
    original = basis.get("resolution") or {}
    if not original or (linked and linked != decision_fields(original)):
        linked = None
    payment_only = payment_notice(body) and not _OTHER_MESSAGE.search(body)
    return Evidence(floor, linked, payment_only)


def warning(record, manual, published):
    """Only flag demonstrable mismatches. Unknown or mixed wording is inconclusive."""
    number = str(record.get("round_number") or "")
    decisions = [d for d in manual or [] if not number or round_number(d.get("round")) in ("", number)]
    if not decisions and record.get("weekly_resolution"):
        decisions = [record["weekly_resolution"]]
    if not published or len(decisions) != 1:
        return ""
    current = decisions[0]
    choice = current.get("decision")
    if (choice not in _COMMUNICATION or current.get("funding_action") in ("approve", "all")
            or NO_REPLY.search(str(current.get("note") or ""))):
        return ""
    floors = "、".join(f"#{post.floor}" for post in published)
    target = str(current.get("request_floor") or "")
    if re.fullmatch(r"[1-9][0-9]{0,8}", target) and all(post.floor <= int(target) for post in published):
        return f"已发布的 {floors} 未晚于本轮申请 #{target}，请核对是否另有回复"
    if any(post.linked and post.linked == decision_fields(current) for post in published):
        return ""
    if all(post.payment_only for post in published):
        return f"已发布的 {floors} 仅见打款通知，请核对是否另有回复落实「{choice}」"
    return ""
