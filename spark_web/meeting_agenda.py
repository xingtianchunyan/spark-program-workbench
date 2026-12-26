"""Meeting cycles and validation for each member's pre-meeting opinion."""

import hashlib
import json
import re
from collections import Counter
from . import execution_scenes
from datetime import date, datetime, timedelta, timezone


BEIJING = timezone(timedelta(hours=8))
VOTING_MEMBERS = frozenset({"hanssen", "yixiu.ckbfans.bit", "zz_tovarishch"})
PRIMARY_OPINIONS = ("通过", "待定", "拒绝")
# Store the member's exact choice. Only the server maps it to a single counted vote.
LEANINGS = {"待定": ("偏拒绝", "拒绝"), "拒绝": ("偏 Pending", "待定")}
BALLOTS = {value: value for value in PRIMARY_OPINIONS}
BALLOTS.update({f"{base} · {label}": vote for base, (label, vote) in LEANINGS.items()})
LEGACY_BALLOTS = {"待定 · 需补证": "待定", "拒绝 · 可重提": "拒绝"}
OPINION_GROUP = {**BALLOTS, **LEGACY_BALLOTS, **execution_scenes.BALLOTS}


def ballot_rules():
    return {"execution": execution_scenes.SCENES, "primary": PRIMARY_OPINIONS, "counted_as": OPINION_GROUP,
            "options": {base: {"label": label, "choice": f"{base} · {label}"}
                        for base, (label, _) in LEANINGS.items()}}


def tally(items):
    votes = Counter()
    leaning = Counter()
    for item in items:
        choice = item["decision"]
        if item["username"] in VOTING_MEMBERS and choice in OPINION_GROUP:
            vote = OPINION_GROUP[choice]
            votes[vote] += 1
            if choice in BALLOTS and choice != vote:
                leaning[vote] += 1
    return votes, leaning


def ballot_summary(items):
    votes, leaning = tally(items)
    majority = next((name for name, count in votes.items() if count >= 2), "")
    result = dict(votes=dict(votes), leaning_votes=dict(leaning), majority=majority)
    if any(i.get("review_scene") for i in items):
        amounts = {(i.get("budget_basis", ""), i["budget"]) for i in items
                   if i.get("budget") and i.get("decision") == majority}
        basis, amount = next(iter(amounts)) if len(amounts) == 1 else ("", "")
        result.update(budget_conflict=len(amounts) > 1, suggested_budget=amount)
        if amount and majority == "部分通过并结项":
            result["suggested_budget_basis"] = basis or "legacy"
    return result


_NOTE_LEANING = re.compile(
    r"^\s*(?:[-*]\s*)?(?:我\s*)?(?:个人\s*)?(?:倾向(?:于)?|偏向|建议)\s*[「“\"']?"
    r"(待定|pending\b|拒绝|reject(?:ion|ed)?\b|(?:有条件)?通过|approv(?:e|ed|al)\b)", re.I)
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
    if not isinstance(decision, str) or (decision and decision not in OPINION_GROUP):
        raise ValueError("请选择有效的委员表态")
    if not isinstance(note, str) or len(note) > OPINION_LIMIT:
        raise ValueError(f"意见最多 {OPINION_LIMIT} 字")
    note = note.strip()
    if not decision and not note:
        raise ValueError("请选择一个决议或填写具体意见")
    return decision, note


def _note_leaning(note: str) -> str:
    match = _NOTE_LEANING.match(note)
    if not match:
        return ""
    value = match[1].casefold()
    if value in PRIMARY_OPINIONS:
        return value
    if value == "pending":
        return "待定"
    return "拒绝" if value.startswith("reject") else "通过"


def _majority(tally) -> str:
    return next((decision for decision, count in tally.items() if count * 2 > tally.total()), "")


def opinion_items(rows) -> list[dict]:
    items = [dict(row) for row in rows]
    for row in items:
        if row["username"] not in VOTING_MEMBERS:
            row["decision"] = ""
        row.pop("counted_as", None)
        if row["decision"] in BALLOTS and BALLOTS[row["decision"]] != row["decision"]:
            row["counted_as"] = BALLOTS[row["decision"]]
    return [row for row in items if row["decision"] or row["note"]]


def own_opinion(items, member):
    """One member's effective ballot on screen, including inherited and execution terms."""
    own = next((item for item in items if item["username"] == member), None)
    if not own:
        return None
    snapshot = {key: own.get(key) or "" for key in ("decision", "note", "origin_week", "updated_at")}
    if own.get("review_scene"):
        snapshot.update(review_scene=own["review_scene"], budget=own.get("budget", ""))
        if own.get("budget_basis"):
            snapshot["budget_basis"] = own["budget_basis"]
    return snapshot


def opinion_snapshot(week: str, rows) -> dict | None:
    items = opinion_items(rows)
    if not items:
        return None
    votes, leaning = tally(items)
    signals = votes + Counter(hint for row in items if row["username"] in VOTING_MEMBERS and not row["decision"]
                              if (hint := _note_leaning(row["note"])))
    decision = _majority(votes)
    raw = json.dumps([week, items], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"week": week, "items": items, "decision": decision, "votes": dict(votes),
            "leaning_votes": dict(leaning), "confirmed_majority": bool(decision and votes[decision] >= 2),
            "suggested_decision": _majority(signals), "conflict": len(votes) > 1 and not decision,
            "fingerprint": hashlib.sha256(raw.encode()).hexdigest()}


def opinion_prompt(snapshot: dict, *, recorded_decision: bool = False, formal_decision="", wording="") -> str:
    # Keep the raw choice for internal evidence, give the writer only its effective direction.
    rows = [f"- C{index} {item['username']} · {BALLOTS.get(item['decision'], item['decision']) or '仅文字意见'}\n  {item['note'] or '无具体意见'}"
            for index, item in enumerate(snapshot["items"], 1)]
    rules = [
        "委员在上会项目保存的表态与具体意见是首要参考。优先采用与本议项有关的理由、问题和下一步，"
        "高于周报、主帖、知识库、模板和人工补充。仅采用明确记录且相容的意见，涉及分歧的理由或安排留待核对。",
        "这些是内部材料。对外正文省略委员姓名、票数及内部表决过程。",
    ]
    if any(i.get("counted_as") for i in snapshot["items"]):
        rules.append("票向已折算。仅依具体意见和正式决议写下一步，不能由表态推断补件、复审或重提许可。")
    if any(i.get("origin_week") for i in snapshot["items"]):
        rules.append("沿用意见属于同轮历史判断，不声称本周重新投票。核对申请人后续补充，避免重复要求已提供的材料。")
    if snapshot.get("review_warning"):
        rules.append("申请材料有更新。对没有重新确认的事实或条件保留限定，不推断委员已同意新方案。")
    if formal_decision:
        guidance = {
            "拒绝 · 可重提": "本轮拒绝。如赞成拒绝的委员有明确的重提建议，简要写出，避免暗示本案仍待补件。",
            "拒绝": "禁止邀请补件、重提或复审。保留有明确依据且与重开本案无关的建设性建议。",
            "待定 · 需补证": "本轮暂缓。列出当前提案需补的证据，避免承诺补齐即通过。",
        }.get(wording or formal_decision, "按本轮结论和已有依据起草。")
        rules.append(f"初次正式立项评审结论为「{formal_decision}」。{guidance}"
                     "不同的表态只用于提取相容理由，不改写结论。AI 预审属于内部参考。")
    elif recorded_decision:
        rules.append("正式结论取自同一议项的已关联会议决议。会前表态可补充理由，不改写正式结论。")
    else:
        rules.append("尚无已关联的正式决议。快速表态只提供起草方向，请用拟议或待确认的措辞；"
                     "不得宣布已通过、已拒绝、已变更状态或承诺拨款。表态不一致时只写共同点和待核实的问题。")
    return f"## 委员会会前意见（最高优先级参考 · {snapshot['week']}）\n" + "\n".join(rules + rows)
