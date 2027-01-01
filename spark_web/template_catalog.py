"""One editable writing profile per task, separate from the immutable routing keys."""

from copy import deepcopy
import re
from string import Formatter

from . import draft_templates, drafting_characters, execution_replies, first_payment

# Each representative is also an existing route. A historical name remains a
# first-class lookup key for saved drafts, even when absent from the picker.
APPROVAL = "立项 · 通过"
PAYMENT = "打款通知"
_LIAISON_PAYMENT = "角色 · xingtianchunyan · 执行 · 已打款与查收"
CONFIRMATION = "结项 · 确认完成"
REPORT = "结项报告模板"
GROUPS = {
    APPROVAL: ("立项前", "立项通过通知", ("立项 · 有条件通过", "Approved (通过通知)", "[zz] 通过通知")),
    "立项 · 待补材料": ("立项前", "待定及补充说明", ("Pending (打回待完善)", "[zz] 待定与澄清")),
    "立项 · 拒绝": ("立项前", "拒绝通知", ("Rejection (拒绝通知)", "[zz] 拒绝通知")),
    "进展 · 日常回应": ("日常跟进", "进展回应与鼓励", ("周报互动-鼓励",)),
    "周报互动-轻柔提醒": ("日常跟进", "更新提醒",
                  ("进展 · 首次更新提醒", "周报互动-压力提醒", "周报互动-最后通牒", "[zz] 警告与最终机会")),
    "里程碑评审": ("交付评审", "交付评审回复",
               ("里程碑 · 通过评审", "里程碑 · 待补材料", "里程碑 · 未通过评审", "结项 · 待补材料",
                "拨款审批", "拨款 · 同意", "拨款 · 暂缓", "拨款 · 本期不批准", "[zz] 分期打款方案")),
    PAYMENT: ("资金", "实际拨款通知", ("首次打款通知",)),
    CONFIRMATION: ("项目结束", "结项确认通知", ("结项 · 部分验收",)),
    REPORT: ("项目结束", "正式结项报告", ()),
    "关闭 · 简短通知": ("项目结束", "项目关停通知",
                  ("关停 · 酌情拨款", "关停 · 不再拨款", "关停通知", "[zz] 关停通知")),
}
FAMILY = {name: key for key, (_, _, variants) in GROUPS.items() for name in (key, *variants)}
_ARCHIVED = {"[zz] 预算调整", "简洁决议通知"}
_HINTS = {
    APPROVAL: "普通通过和有条件通过共用。每行一个标题。范围转写提示仅在已确认的范围需要翻译时使用。金额、条件和付款安排按确认记录填入。",
    "立项 · 待补材料": "用于立项待定。系统区分首次与再次待定，正文说明待核问题和需要补充的材料。",
    "立项 · 拒绝": "系统填入拒绝决定。仅整理已确认的理由和建议，有明确授权时才邀请重提。",
    "进展 · 日常回应": "日常回应和鼓励共用。没有沟通事项时跳过起草。",
    "周报互动-轻柔提醒": "首次、普通、加强和最终提醒共用措辞设置。强度、期限和后果以本轮决议为准。",
    "里程碑评审": "评审通过、暂缓、待补材料共用说明。拨款决定按纪要另行填入，无需写入正文。",
    PAYMENT: "首款与后续付款共用确认收款短句。保留交易信息和原有的进度提醒，仅填写一句英文查收请求。",
    CONFIRMATION: "完整验收时祝贺项目完成。部分通过时按已验收部分结项，未获批准的余款不再发放。仅在尾款已付时附上交易哈希并请申请人确认收款。正式报告另行起草。",
    REPORT: ("联络员 xingtianchunyan 的默认结项报告采用中文正文、双语标题，其他账号沿用英文。"
             "在撰写要求首行填写「报告语言：英文」或「报告语言：中文」可统一指定，影响所有使用者。"
             "标题、资金明细和结论由工作台填入。"),
    "关闭 · 简短通知": "关停、关停并部分拨款或不再拨款共用公开说明。是否拨款和终止范围由决议决定。",
}
_HEADINGS = "Funding & Wallet Address\nWeekly Sync\nProposal Content Lock"
_RECEIPT = "Please confirm receipt of the funds."
_RECEIPT_REQUEST = re.compile(
    r"(?:(?:please|kindly) |(?:can|would|could) you (?:please )?)"
    r"(?:confirm (?:receipt(?: of (?:the |this )?(?:funds|payment|installment))?|"
    r"(?:that )?you (?:have )?received (?:the )?(?:funds|payment))"
    r"|let us know (?:when|once) (?:it arrives|you receive (?:the )?(?:funds|payment)))[.!?]?", re.I)
_FIXED = ["name", "kind", "source_text", "closing", "ending_language", "endings", "decision"]
_FIELDS = ("opening", "knowledge", "format", "reasons", "next_steps")
_EDITABLE = {
    APPROVAL: ("opening", "format", "reasons"),
    "立项 · 待补材料": ("knowledge", "format", "reasons", "next_steps"),
    "立项 · 拒绝": ("knowledge", "format", "reasons", "next_steps"),
    PAYMENT: ("format",),
    CONFIRMATION: ("opening",),
    REPORT: ("knowledge", "format"),
}


def _base(key, structure):
    """Expose the same controls for all scenarios in a family."""
    result = deepcopy(structure)
    sections = result["sections"]
    if key == APPROVAL:
        sections["format"] = _HEADINGS
        sections["reasons"] = "按确认顺序简要说明交付范围及条件，保留原有限定。"
    elif key == PAYMENT:
        sections["format"] = _RECEIPT
    elif key == REPORT:
        sections["format"] = "以便于公开核验的方式简述实际交付、证据、差距和后续安排。"
    return result


def _completion_preview(structure):
    """Use the same renderer for a read-only example, never a saved decision."""
    lang = structure["opening"]
    amount = "{金额} CKB（占立项总额的 {比例}）" if lang == "zh" else "{金额} CKB ({比例} of the total grant)"
    body = execution_replies.completion_notice("{项目简称}", amount, "{交易哈希}", zh=lang == "zh")
    greeting = draft_templates.opening_text(structure, {}, "申请人", greeting_only=True)
    signature = drafting_characters.reply_signature(
        {"account": "", "name": "{署名}"}, lang, draft_templates.LIAISON_SIGNATURE, "reply")
    return draft_templates.format_reply("", greeting, signature=signature, fixed_decision=body)


def retired_review(name, item):
    """Old overrides may have changed the template kind, but a retired route stays read-only."""
    return (name == "预审反馈" or (item.get("structure") or {}).get("kind") == "pre_review"
            or (item.get("role_template") or {}).get("matter") == "pre_review")


def catalog(items, data):
    """Annotate an in-memory catalog; never rewrite the user's older overrides."""
    profiles = data.get("core_templates") or {}
    for name, item in items.items():
        key = FAMILY.get(name, "")
        if retired_review(name, item):
            group = "archive"
        elif name == _LIAISON_PAYMENT and item.get("role_template") and name not in (data.get("templates") or {}):
            # Keep the role key and its sources for matching and saved drafts.
            group, key = "archive", PAYMENT
        elif item.get("role_template"):
            group = "personal"
        elif name in GROUPS:
            group = "core"
        elif key or name in _ARCHIVED:
            group = "archive"
        else:
            group = "other"
        personal = item.get("role_template") or {}
        category, title, variants = GROUPS.get(key, ("", name, ()))
        editable = group != "archive"
        selectable = editable and bool(item.get("template", "").strip())
        item.update(template_group=group, core_key=key, category=category, can_edit=editable,
                    order=list(GROUPS).index(key) + 1 if key else 99,
                    display_name=title if group == "core" else personal.get("title", name),
                    can_select=selectable, can_batch_select=selectable and item["structure"]["kind"] != "pre_review",
                    locked_fields=["name"] if personal else [], variants=[], hints="", section_labels={})
        if group == "archive":
            item["hints"] = ("保留旧稿、历史决议和原有自定义内容。共用设置请编辑「" + title + "」。"
                             if key else "保留历史草稿及旧决议的模板引用。")
            if retired_review(name, item):
                item["hints"] = "预审决议模板已归档，仅供查看。新提案通过上会项目进行委员会立项评审。"
            elif name == _LIAISON_PAYMENT:
                item["hints"] = "手动起草请选「实际拨款通知」。自动匹配和历史草稿继续使用原模板名。"
        if group != "core":
            continue
        fields = _EDITABLE.get(key, _FIELDS)
        item.update(variants=[name, *variants], hints=_HINTS[key],
                    locked_fields=_FIXED + [field for field in _FIELDS if field not in fields])
        if name == APPROVAL:
            item["section_labels"] = {"format": "通知三个小标题（依次为资金、周更、提案锁定）", "reasons": "范围转写提示"}
        elif name == PAYMENT:
            item["section_labels"] = {"format": "确认收款短句"}
        elif name == REPORT:
            item["section_labels"] = {"format": "公开报告撰写要求"}
        # Do not replace raw desktop content with a synthesized group template.
        item["route_structure"] = item["structure"]
        editor = _base(key, item["structure"])
        profile = profiles.get(key, {})
        if profile:
            item["desc"] = profile.get("desc", item["desc"])
            changes = {k: v for k, v in (profile.get("fields") or {}).items() if k in fields}
            for field in fields:
                if field in changes:
                    target = editor if field in ("opening", "knowledge") else editor["sections"]
                    target[field] = changes[field]
            item["shared_fields"] = dict(changes)
        item["structure"] = editor
        if key == CONFIRMATION:
            item["preview_text"] = _completion_preview(editor)
    return items


def _read(structure, field):
    return (structure if field in ("opening", "knowledge") else structure["sections"]).get(field, "")


def _validate_text(name, fields):
    if "opening" in fields and fields["opening"] not in ("zh", "en"):
        raise ValueError("核心回复模板请选择中文或英文")
    text = fields.get("format")
    if text is None:
        return
    if name == APPROVAL:
        labels = text.splitlines()
        if len(labels) != 3 or any(not re.fullmatch(r"[A-Za-z\u4e00-\u9fff &/、（）()「」-]{1,60}", label)
                                   or not label.strip() for label in labels):
            raise ValueError("请逐行填写三个简短标题，不能写入金额或交易信息")
        if re.search(r"拒绝|批准|待定|关停|已付|已发|已打款|已拨|结项|通过|\b(?:paid|approved|rejected|disbursed|terminated)\b", text, re.I):
            raise ValueError("标题不能包含付款状态或决议")
    if name == PAYMENT and not _RECEIPT_REQUEST.fullmatch(text):
        raise ValueError("请仅填写英文确认收款短句，如 Please confirm receipt. 金额与交易信息由系统填写。")
    if name == REPORT and not text:
        raise ValueError("请填写公开报告撰写要求")


def save(data, name, item, desc, content, structure):
    """Write just the edited fields; do not copy reminder scenarios into one another."""
    if not structure:
        raise ValueError("请通过核心模板编辑器保存可调整的段落")
    original = item["structure"]
    if (structure["kind"] != original["kind"] or
            content.strip() not in ("", item["source_text"].strip(), item["template"].strip())):
        raise ValueError("核心模板类型和原始参考不可更改，请编辑共用段落")
    for field in item["locked_fields"]:
        if field in draft_templates.SECTIONS and _read(structure, field) != _read(original, field).strip():
            raise ValueError("不能修改此模板的固定段落")
        if field in ("knowledge", "opening") and _read(structure, field) != _read(original, field):
            raise ValueError("不能修改此模板的固定设置")
        if field in ("endings", "ending_language") and structure.get(field) != original.get(field):
            raise ValueError("不能修改此模板的固定收尾")
    allowed = _EDITABLE.get(name, _FIELDS)
    # Compare against the initial editor, not the previous save, so reverting a
    # field restores the original per-route value rather than copying a sibling.
    base = _base(name, item["route_structure"])
    changes = {field: _read(structure, field) for field in allowed
               if _read(structure, field) != _read(base, field).strip()}
    _validate_text(name, changes)
    data.setdefault("core_templates", {})[name] = {"desc": desc, "fields": changes}


def family(item, basis, payment):
    """A personal writing style can use the same task rules as a named route."""
    if payment:
        return PAYMENT
    if item.get("core_key"):
        return item["core_key"]
    matter = item.get("role_template", {}).get("matter")
    outcome = basis["conclusion"]["id"]
    if matter == "application":
        return {"approved": APPROVAL, "rejected": "立项 · 拒绝", "deferred": "立项 · 待补材料"}.get(outcome, "")
    if matter == "completion":
        if item["structure"]["kind"] == "report":
            return REPORT
        return CONFIRMATION if outcome in ("approved", "completed") else "里程碑评审"
    return {"milestone": "里程碑评审", "funding": "里程碑评审", "progress": "进展 · 日常回应",
            "closure": "关闭 · 简短通知"}.get(matter, "")


def _report_profile(structure, changes, author):
    """The existing report editor exposes a shared writing guide, no language selector."""
    first, _, rest = changes.get("format", "").strip().partition("\n")
    explicit = re.fullmatch(r"报告语言\s*[:：]\s*(中文|英文)", first.strip())
    builtin = structure["sections"].get("format") == draft_templates.REPORT_FORMATS[REPORT]
    if explicit:
        language = "zh" if explicit[1] == "中文" else "en"
        changes = {**changes, "format": rest.strip()}
    elif builtin and author == "xingtianchunyan" and not changes.get("format"):
        language = "zh"
    else:
        # Respect old saved formats and the selected author's existing role template.
        return structure, changes
    outline = draft_templates.ZH_REPORT_FORMAT if language == "zh" else draft_templates.REPORT_FORMATS[REPORT]
    sections = {**structure["sections"], "format": outline}
    return {**structure, "opening": language, "sections": sections}, changes


def resolve(items, name, key, *, author="", settlement_report=False):
    """Use the selected scenario and only layer explicit family-wide edits on it."""
    item = items[name]
    structure = item.get("route_structure", item["structure"])
    changes = items.get(key, {}).get("shared_fields", {})
    _validate_text(key, changes)
    if settlement_report and key == REPORT and structure["kind"] == "report":
        structure, changes = _report_profile(structure, changes, author)
    if not changes:
        return structure, {}
    structure = deepcopy(structure)
    if "opening" in changes and structure["kind"] == "reply":
        structure["opening"] = structure["ending_language"] = changes["opening"]
    if "knowledge" in changes:
        structure["knowledge"] = changes["knowledge"]
    # Shared wording is inserted once, after any decision-specific prompt
    # rewriting. Keep scenario constraints, role style and report layout.
    if key not in (APPROVAL, PAYMENT, REPORT) and structure["kind"] == "reply" and not item.get("role_template"):
        for field in ("format", "reasons", "next_steps"):
            if field in changes:
                structure["sections"].pop(field, None)
        if "format" in changes and not structure["sections"].get("decision"):
            # A text-only override would otherwise fall back to its raw, superseded example.
            defaults = draft_templates.defaults(name, builtin=True)["sections"]
            structure["sections"]["decision"] = defaults.get("decision", "仅传达本次已确认的决定。")
    return structure, changes


def first_payment_format(pattern):
    """Retain compatible earlier formats, never reuse another transaction's facts."""
    if not pattern or pattern == first_payment.BODY:
        return first_payment.BODY
    required = {"tx_hash", "wallet", "amount", "percent"}
    try:
        fields = set()
        for literal, field, spec, conversion in Formatter().parse(pattern):
            if spec or conversion or re.search(
                    r"(?:ck[bt]1|0x)[a-z0-9]{20,}|\d[\d,.]*\s*(?:[%％]|CKB|USD)|(?:[$]|CKB|USD)\s*\d",
                    literal, re.I):
                return first_payment.BODY
            if field is not None:
                fields.add(field)
    except ValueError:
        return first_payment.BODY
    return pattern if required <= fields <= required | {"currency", "first"} else first_payment.BODY


def payment_wording(body, first, sentence):
    """Replace just the receipt request without reformatting transaction facts."""
    if first:
        default = "Please confirm receipt of the funds and we look forward to your first update."
        if default not in body:  # Earlier user-supplied first-payment format.
            match = _RECEIPT_REQUEST.search(body)
            if match:
                return body[:match.start()] + sentence + body[match.end():]
            return body + "\n\n" + sentence
        if not sentence.endswith((".", "!", "?")):
            sentence += "."
        return body.replace(default, sentence + " We look forward to your first update.", 1)
    return body.replace("Please confirm receipt.", sentence, 1)


def writing_guide(key, changes):
    if key in (APPROVAL, PAYMENT, CONFIRMATION):
        return ""
    parts = {k: v for k, v in changes.items() if k in ("format", "reasons", "next_steps") and v}
    if not parts:
        return ""
    guide = draft_templates.section_outline(parts)
    if key != REPORT:
        guide = draft_templates.reason_guidance(guide)
    return ("以下共用要求仅调整措辞和段落格式。具体场景、结论、金额、付款状态和署名均以系统规则为准。\n"
            + guide)
