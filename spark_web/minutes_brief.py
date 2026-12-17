"""The compact committee copy, shared by the web page and MCP.

Read the unified week in agenda order. Never fetch a project, summarize votes,
or fall back to the full internal export when a decision is missing.
"""
from datetime import date, timedelta
from html import unescape
import re

from .committee_writing import public_text
from .draft_templates import reply_project_name
from .execution_decisions import FUNDING


_HEADINGS = {"in_progress": "In-progress", "pending": "Pending：",
             "pre_review": "预审项目：", "other": "其他纪要："}
_PAYMENT = {"defer": "暂缓拨款", "decline": "本期不予拨款"}
_PREFIX = re.compile(r"(?:spark\s*program|ckb\s*eco\s*fund)(?:\s*(?:proposal|申请|提案))?\s*[|｜:：–—-]\s*", re.I)
_BULLET = re.compile(r"^(?:[-+*]\s+|[•●]|[（(]\d+[）)]|\d{1,3}(?:[、）]|[.)．](?!\d)))\s*")
_LINK = re.compile(r"!?\[((?:[^\[\]]|\[[^\[\]]*\])*)\](?:\((?:[^()]|\([^()]*\))*\)|\[\d+\])")
_URL = re.compile(r"(?i)\(?(?:[a-z][a-z0-9+.-]{0,15}://|www\.|mailto:|(?:github\.com|talk\.nervos\.org)/)"
                  r"""[^\s<>"'`，。；：？！、（）【】《》“”‘’]*""")
_PRIVATE = re.compile(r"(?im)(?:^[\t *#>【\[•●+\d.．、()（）-]*|[【\[])"
                      r"(?:内部备注|内部记录|内部意见|私人备注|仅供?内部|内部讨论|"
                      r"不对外公开|internal only|do not publish|private notes?)|\[\[\s*/?\s*minutes\b")


def public_note(value):
    """Preserve the original wording before the first internal-only heading."""
    return _PRIVATE.split(public_text(str(value or "")), maxsplit=1)[0].strip()


def _plain(value):
    """Keep the words of links, never their targets, including in imported notes."""
    text = public_note(unescape(str(value or "")))
    text = re.sub(r"(?i)</?(?:a|img)\b[^>]*>", "", text)
    text = _LINK.sub(r"\1", text)
    if _URL.search(text):
        text = _URL.sub("", text)
        text = re.sub(r"（\s*）|<>|``", "", text)
    text = re.sub(r"\s+([，。；：？！、])", r"\1", " ".join(text.split()))
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _name(row):
    title = _plain(row.get("project"))
    # Some imported Talk titles have a second prefix and a partial name before it.
    title = _PREFIX.split(title)[-1]
    title = re.sub(r"^(?:[＃#]\d+\s+|\[(?:Spark Program|CKB Eco Fund)\]\s*)", "", title, flags=re.I)
    return reply_project_name(title) or "未命名项目"


def decision_label(row):
    """Mirror the explicit decision displayed by MinutesTable, without a vote fallback."""
    decision = row.get("decision") or ""
    matter = row.get("reply_matter")
    if decision == "未通过评审":
        if matter == "funding":
            return _PAYMENT.get(row.get("funding_action"), "拨款待核对")
        if matter == "completion":
            return "结项待补材料"
    if decision == "提醒更新" and matter == "progress":
        return "回应日常进展"
    return decision


def _outcome(row):
    choice = decision_label(row)
    if not choice:
        return ""
    if choice == "待定" and row.get("phase") != "in_progress":
        choice = "Pending"
    if choice == "关闭":
        choice = {"funding": "终止资助", "project": "终止项目"}.get(row.get("closure_scope"), choice)
    if choice == "提醒更新":
        choice = {"first": "提醒首次更新", "strong": "加强提醒", "final": "最终通知"}.get(
            row.get("reminder_level"), choice)
    if choice == "待补充说明":
        choice = {"final": "结项待补充说明", "milestone": "阶段评审待补充说明"}.get(
            row.get("review_scene"), choice)
    if row.get("milestone_id"):
        choice = _plain(row["milestone_id"]) + " " + choice
    payment = _PAYMENT.get(row.get("funding_action"))
    if payment and row.get("reply_matter") != "funding":
        choice += "，" + payment
    amount = _plain(row.get("budget"))
    if row.get("review_scene") and row.get("funding_action") in ("all", "approve"):
        if proof := row.get("settlement_receipt"):
            choice += "，已发放尾款 " + proof["amount"] + " CKB"
        elif row.get("payout_ckb") == "0":
            choice += "，无新增拨款"
        else:
            if row.get("funding_action") == "all":
                choice += "，批准全部尾款"
            elif row["decision"] == "关停并部分拨款":
                choice += "，酌付"
            else:
                choice += "，批准拨款"
            if amount:
                choice += ("立项总额的 " if amount.endswith(("%", "％")) else " ") + amount
                if re.fullmatch(r"\d+(?:\.\d+)?", amount):
                    choice += " USD"
            if row.get("payout_ckb"):
                value = _plain(row["payout_ckb"]) + " CKB"
                choice += f"（{value}）" if amount else " " + value
    elif amount and row["decision"] in FUNDING | {"通过", "有条件通过"}:
        choice += " " + amount + (" USD" if re.fullmatch(r"\d+(?:\.\d+)?", amount) else "")
    if row.get("source") == "carried":
        choice += "（沿用）"
    return _plain(choice)


def _notes(value):
    notes = []
    for line in public_note(value).splitlines():
        line = _BULLET.sub("", line.strip())
        if re.match(r"^\[[^\]]+\]:\s*\S", line):
            continue
        text = _plain(line)
        if text and not re.fullmatch(r"(?:主帖|原帖|链接|附件|参考链接|Pending|预审项目)\s*[:：]", text, re.I):
            notes.append(text)
    return notes


def _item(number, row):
    marker = f"{number}. "
    line = marker + _name(row) + "："
    if (row.get("reason") or "").startswith("同轮有不同人工决议"):
        return line + "决议待核对"
    choice, notes = _outcome(row), _notes(row.get("note"))
    if row.get("review_scene"):
        notes.extend(note for note in _notes(row.get("follow_up")) if note not in notes)
    if choice == "反馈" and notes:
        choice = ""
    if notes and choice and notes[0] == choice:
        notes.pop(0)
    if not notes:
        status = row.get("status")
        fallback = status if status in {"本周无更新", "已暂缓", "需重新评审", "待核对", "等待补充材料",
                                         "等待更新", "无需回复"} else "未决"
        if status == "待定论 · 需回复":
            fallback = "待定论"
        return line + (choice or fallback)
    if not choice and len(notes) == 1:
        return line + notes[0]
    if not choice and row.get("source") == "manual" and notes[0] in {"Pending", "通过", "有条件通过", "拒绝"}:
        # Old imports sometimes left a standalone label at the top of the text.
        choice = notes.pop(0)
    # Indent to the content column even for two-digit list numbers.
    indent = " " * len(marker)
    if len(notes) == 1:
        return line + choice + "  \n" + indent + notes[0]
    return line + choice + "".join("\n" + indent + "- " + note for note in notes)


def _legacy_sections(rows):
    """Recover a trailing 'Pending ：' once swallowed by the numbered importer.

    Only adjust the display of consecutive, undecided manual items. Never use
    the order across different meetings or reinterpret an explicit decision.
    """
    sections = {}
    manual = [r for r in rows if r.get("source") == "manual" and r.get("meeting_id")
              and isinstance(r.get("resolution_index"), int)]
    for row in sorted(manual, key=lambda r: (r["meeting_id"], r["resolution_index"])):
        key = row["meeting_id"], row["resolution_index"]
        if key in sections and (row.get("decision") or row.get("phase") not in ("", "in_progress")):
            del sections[key]
        heading = re.search(r"(?:^|\n)\s*(Pending|预审项目)\s+[:：]\s*$", public_note(row.get("note")), re.I)
        if heading:
            sections[key[0], key[1] + 1] = "pending" if heading[1].lower() == "pending" else "pre_review"
        elif key in sections:
            sections[key[0], key[1] + 1] = sections[key]
    return sections


def markdown(week, records=()):
    """Render one minutes_view week, with a single final newline."""
    end = week.get("end") or (date.fromisoformat(week["week"]) + timedelta(days=6)).isoformat()
    blocks = [end.replace("-", ".") + " 委员会决议纪要："]
    groups = {phase: [] for phase in _HEADINGS}
    titles = {str(record["topic_id"]): record.get("title") for record in records
              if record.get("week") == week.get("week")}
    rows = [row for row in week["rows"] if not row.get("prior_publication")]
    current = {row["topic_id"] for row in rows if row.get("topic_id") and not row.get("past_round")}
    sections = _legacy_sections(rows)
    for row in rows:
        if row.get("past_round") and row.get("topic_id") in current:
            continue
        if row.get("memo_project") and row.get("source") != "manual":
            topic = str(row.get("topic_id") or "")
            row = dict(row, project=titles.get(topic) or ("#" + topic if topic else ""))
        phase = row.get("phase") or row.get("weekly_phase")
        if row.get("source") == "manual":
            phase = sections.get((row.get("meeting_id"), row.get("resolution_index")), phase)
        if phase == "submitted":
            phase = "pre_review"
        groups.get(phase, groups["other"]).append(row)
    number = 0
    for phase, items in groups.items():
        if items:
            blocks.append(_HEADINGS[phase])
        for row in items:
            number += 1
            blocks.append(_item(number, row))
    if not number:
        blocks.append("本周暂无纪要条目。")
    return "\n\n".join(blocks) + "\n"
