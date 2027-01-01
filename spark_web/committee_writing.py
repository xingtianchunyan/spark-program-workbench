"""Plan public committee replies without a separate model classification call."""
import re
import unicodedata
from .meeting_agenda import OPINION_GROUP, VOTING_MEMBERS

MODES = {
    "edit": "原稿润色。逐段忠实翻译或轻润色底稿，保留论证层次、例子、技术细节和限定词。仅为决议位置、去重或融入相容的独立理由调整顺序。不要压缩成摘要。",
    "compose": "综合整理。按实质理由分段，不按委员分段。相同理由合并，不同理由分别解释，写成自然完整的回复。",
    "brief": "简短起草。将已有判断写成简洁、礼貌的完整回复，无理由就不补理由。",
}
PRIVATE = re.compile(
    r"(?im)(?:^[\t *#>【\[•●+\d.．、()（）-]*|[【\[]\s*|(?<=[。；;，,！？!?：:—|.])[\s*#>]*|"
    r"(?<=\s)(?=内部备注|内部记录|内部意见|私人备注|仅供?内部|不对外公开|internal only\b|do not publish\b|private notes?\s*[:：]))"
    r"(?:内部备注|内部记录|内部意见|私人备注|仅供?内部|内部讨论|不对外公开|不公开[:：]|"
    r"internal only|do not publish|private notes?)|\[\[\s*/?\s*minutes\b")
ADDRESS = re.compile(r"感谢你|贵方|你[们的]|我们|委员会认为|\b(?:we|your?|thank you|the committee)\b", re.I)
LOGIC = re.compile(r"但|因此|不过|然而|鉴于|基于|目前|由于|相比|however|because|therefore|given|although|instead", re.I)
CONFLICT = re.compile(r"^(?:我(?:个人)?(?:倾向于?|建议|认为)?|建议|结论[:：]?)?\s*(通过|待定|拒绝|pending|reject|approve)", re.I)


def public_text(text):
    # A private heading protects the rest of the note, including following paragraphs.
    return PRIVATE.split(text, maxsplit=1)[0].strip()


def public_opinions(snapshot):
    """Keep the original vote snapshot intact for audit and stale-data checks."""
    if not snapshot:
        return snapshot
    return {**snapshot, "items": [{**row, "note": public_text(row["note"])}
                                  for row in snapshot["items"]]}


def supplement_guard(text):
    """Check verbatim echoes in this request only, without retaining notes in the saved draft."""
    def normalized(value):
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())

    public, private = PRIVATE.split(text, maxsplit=1)
    visible = normalized(public)
    fragments = {normalized(part) for part in private.splitlines()}
    # Extremely short words can also occur in ordinary prose or the instructions.
    protected = {part for part in fragments if len(part) >= 4 and part not in visible}

    def check(value):
        candidate = normalized(value)
        if any(fragment in candidate for fragment in protected):
            raise ValueError("草稿待核对，内容与人工补充中的内部材料重合，请检查公开范围")

    return check


# A linked execution draft can take wording preferences, never extra facts.
# Only emit constant labels, not free-form text from the single-post form.
_STYLE = {
    "更亲切": ("亲切", "友好", "友善", "温暖", "温和", "柔和", "friendly", "friendlier", "warmer"),
    "更简洁": ("简短", "简洁", "简练", "精简", "短", "简明", "concise", "shorter", "brief"),
    "更正式": ("正式", "严谨", "formal"),
    "更自然": ("自然", "口语化", "口语", "轻松", "conversational", "natural"),
    "更直接": ("直接", "直白", "明确", "direct"),
    "更委婉": ("委婉", "礼貌", "客气", "polite", "gentle"),
}
_WORDING = re.compile(
    r"(?:请|希望|尽量|尝试|把|让|将|用|使用|保持|改成|写得|写的|变得|一点|一些|些|点|再|更|更加|稍微|"
    r"语气|语调|表达|措辞|语言|文字|行文|正文|回复|文风|风格|个|的|地|要|得|和|且|并|、|偏|一|"
    r"\b(?:please|make|it|the|tone|sound|more|a|bit|and|keep|use|reply|style|slightly)\b|[\s:：])+",
    re.I)


def wording_preferences(text):
    """Allow complete style clauses only. Never guess intent from a substring."""
    labels, ignored = [], False
    for clause in re.split(r"[。.!！?？;；,，\n]+", text.casefold()):
        if not clause.strip():
            continue
        found = []
        for label, forms in _STYLE.items():
            for form in forms:
                if form in clause:
                    found.append(label)
                    clause = clause.replace(form, " ")
        if not found or _WORDING.sub("", clause).strip():
            ignored = True
            continue
        labels.extend(found)
    return "、".join(dict.fromkeys(labels)), ignored


def quality(note):
    paragraphs = [line for line in note.splitlines() if line.strip()]
    sentences = [s for s in re.split(r"[。！？!?]|\.(?:\s|$)", note) if len(s.strip()) >= 8]
    return (int(bool(ADDRESS.search(note))) + int(bool(LOGIC.search(note)))
            + int(len(paragraphs) >= 2) + int(len(sentences) >= 3)
            + int(len(paragraphs) >= 3 and len(sentences) >= 4))


def prepare(snapshot, outcome, payload, signer, profile, wording, recorded=False):
    requested = payload.get("writing_mode") or "auto"
    base = payload.get("writing_base") or ""
    if not isinstance(base, str) or requested not in ("auto", *MODES) or (base and requested != "edit"):
        raise ValueError("请重新选择起草方式和底稿")
    rows, excluded, warnings, reference = [], [], [], []
    for row in snapshot["items"]:
        user = row["username"]
        group = OPINION_GROUP.get(row["decision"])
        note = public_text(row["note"])
        if note != row["note"].strip():
            warnings.append(f"{user} 的内部内容已排除")
        hint = CONFLICT.match(note)
        stance = {"reject": "拒绝", "approve": "通过", "pending": "待定"}.get(
            hint[1].lower(), hint[1]) if hint else ""
        if recorded and user in VOTING_MEMBERS and group and group != outcome and outcome != "拒绝":
            reference.append(user)
            rows.append({**row, "note": "仅供核对，不得转化为本轮要求：" + note})
            continue
        if user not in VOTING_MEMBERS or (group and group != outcome) or (
                not group and outcome == "拒绝" and not recorded):
            excluded.append(user)
            continue
        if stance and stance != outcome:
            warnings.append(f"{user} 的文字与决议可能冲突，请核对")
            note = ""
        rows.append({**row, "note": note})
    notes = {r["username"]: r["note"] for r in rows if r["note"] and r["username"] not in reference}
    if base and base not in notes:
        raise ValueError("底稿与当前决议不相容或已变更，请核对委员意见")
    scores = {key: quality(text) for key, text in notes.items()}
    complete = [k for k in notes if scores[k] >= 4]
    if recorded and not notes and requested == "auto":
        requested = "compose"
    if requested == "auto":
        if complete:
            requested = "edit"
        elif len(notes) > 1 or any(re.search(r"[。！？\n;；] *\S|\.\s+\w", n) or len(n) > 85 for n in notes.values()):
            requested = "compose"
        else:
            requested = "brief"
    if requested == "edit" and not base:
        own = (signer or {}).get("account")
        if not notes:
            raise ValueError("没有可用于润色的委员原稿")
        base = own if own in complete else max(notes, key=scores.get)
    info = dict(mode=requested, base=base, candidates=list(notes), excluded=excluded, warnings=warnings,
                outcome=outcome, votes=snapshot["votes"], role=profile["id"],
                position=profile["decision_position"], invitation=wording == "拒绝 · 可重提",
                recorded=recorded, reference=reference, manual=bool(payload.get("writing_mode") not in (None, "", "auto")))
    return {**snapshot, "items": rows}, info


def instructions(info, *, fixed=False, progress=False):
    where = "理由之后、收尾之前" if info["position"] == "last" else "感谢之后、理由之前"
    placement = ("工作台插入正式决定，正文不另写决定。" if fixed else "决议位置：" + where + "。决议仅一次。")
    if progress:
        placement = "这是日常沟通。只回应本次事项，省去评审结论、泛泛感谢和例行追问。"
    courtesy = "原稿有针对项目的感谢或自然收尾时，分别用独立段落 [[thanks]] 和 [[closing]] 开头。没有则省略。"
    if info.get("role") == "xingtianchunyan" and info["mode"] != "edit":
        courtesy = ("对本次具体提交或已核实的工作，可在独立首段用 [[thanks]] 简短回应，下一段直接写实质内容。"
                    "不照搬标题，不增加泛泛感谢。确有依据的自然收尾才用 [[closing]]，不另加请处理上述所有问题等笼统要求。")
    return "\n".join(filter(None, [
        MODES[info["mode"]], "正文底稿：" + info["base"] if info["base"] else "",
        placement + "省去称呼和署名。以正式决议为准，保留相容的独立理由、强度、时间、否定和证据状态。"
        "不泄露内部材料、身份或票数。矛盾或公开性存疑时另起一行写 [[review]]，不公开争议内容。",
        courtesy if not progress or info["mode"] == "edit" else "",
        "把重复或重叠的委员意见合成清晰的问题清单，区分本次所需材料与未授权的新要求。" if info["outcome"] == "待定" and info["mode"] != "edit" else "",
        "有依据的贡献上游或联系团队等建议可以保留，不能暗示本案继续审核。" if info["outcome"] == "拒绝" else "",
    ]))
