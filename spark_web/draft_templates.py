"""Reply templates, public-thread context, and drafting reference selection."""

from __future__ import annotations

import re

from . import execution_replies
from .committee_writing import public_text
from .forum import clean_html


SECTIONS = {
    "format": "正文格式",
    "decision": "本次结论",
    "reasons": "理由 / 核查",
    "next_steps": "下一步",
    "closing": "署名",
}
KINDS = ("reply", "pre_review", "report")
KNOWLEDGE_MODES = ("auto", "off", "topic")
OPENINGS = {
    "en": {
        "first": "Thank you for submitting your proposal.",
        "reply": "Thank you for your reply.",
        "follow_up": "We are following up on your proposal.",
        "neutral": "Thank you for sharing your work with us.",
    },
    "zh": {
        "first": "感谢你提交这份提案。",
        "reply": "感谢你的回复。",
        "follow_up": "委员会就这份提案补充回复。",
        "neutral": "感谢你分享这项工作。",
    },
}
ENDINGS = {
    "en": {
        "first": "We appreciate your interest in the Spark Program.",
        "reply": "We appreciate your time throughout this review.",
        "follow_up": "We appreciate the time you’ve put into this proposal.",
        "neutral": "We appreciate the work you’ve shared.",
    },
    "zh": {
        "first": "感谢你对星火计划的关注。",
        "reply": "感谢你在这次评审中投入的时间。",
        "follow_up": "感谢你为这份提案投入的时间。",
        "neutral": "感谢你分享这项工作。",
    },
}
PRE_REVIEW_ENDINGS = {
    "en": {
        "first": "I appreciate your interest in the Spark Program.",
        "reply": "I appreciate the time you’ve taken to discuss the proposal.",
        "follow_up": "I appreciate your time in considering this feedback.",
        "neutral": "I appreciate the work you’ve shared.",
    },
    "zh": {
        "first": "感谢你关注星火计划。",
        "reply": "感谢你花时间讨论这份提案。",
        "follow_up": "感谢你抽时间阅读这些反馈。",
        "neutral": "感谢你分享这项工作。",
    },
}
LANGUAGES = ("en", "zh", "off")
ZZ_SIGNATURE = "Best,\nHongzhou\nOn behalf of Spark committee\ncc @Hanssen @yixiu.ckbfans.bit @xingtianchunyan"
LIAISON_SIGNATURE = "Best,\nxingtian\nOn behalf of the Spark Program Committee"
PROPOSAL_REJECTION_FIRST = "Thank you for your continued interest in the Spark Program and for submitting the [project name] proposal."
PROPOSAL_REJECTION_DECISION = (
    "The committee has completed its review and, after careful discussion, regrets to reject the [project name] proposal at this time."
)
PROPOSAL_REJECTION_RULE = (
    "正式拒绝提案时，工作台自动填入项目名和以下固定英文句。\n"
    f"首次委员会公开回复时插入：{PROPOSAL_REJECTION_FIRST}\n"
    f"每份提案拒绝稿均插入：{PROPOSAL_REJECTION_DECISION}\n"
    "模型只写已确认的拒绝理由和后续安排。"
)
PROPOSAL_REJECTION_TEMPLATES = {"立项 · 拒绝", "Rejection (拒绝通知)", "[zz] 拒绝通知"}
PROPOSAL_PENDING_FIRST = (
    "After review by the Spark Program committee, your proposal has been assigned a status of **Pending**."
)
PROPOSAL_PENDING_AGAIN = "Your proposal remains **Pending**."
PROPOSAL_PENDING_LEGACY = (
    "After review by the Spark Program committee, your proposal still assigned a status of **Pending**."
)
PROPOSAL_PENDING_UNCERTAIN = "The status of your proposal is **Pending**."
PROPOSAL_PENDING_RULE = (
    "工作台插入称呼和立项决定。有公开待定记录时用续轮句，首次设为待定时用首轮句。\n"
    f"首轮：{PROPOSAL_PENDING_FIRST}\n续轮：{PROPOSAL_PENDING_AGAIN}"
)
PROPOSAL_PENDING_BODY = (
    "修订后先回应已解决的具体问题，只问本轮仍影响判断的事项。"
    "一个问题直接问，多项去重后再编号。每项说明为什么需要补充、要提供什么或如何核验。"
    "不重复已交材料，不承诺未确认的复审安排。"
)
PROPOSAL_REJECTION_BODY = (
    "有修订时先说明已解决的问题，再解释仍影响决定的具体差距和后果。"
    "合并重复意见，保留独立理由、技术细节和限定条件。"
)
_LETTER_OR_POLICY = re.compile(
    r"抄送|重提|重投|(?:再|再次|重新)(?:申报|提交|申请)|复审|转介|"
    r"\b(?:cc|re-?submit\w*|re-?appl\w*|re-?submission\w*|apply again|submit again|"
    r"on behalf of|review again|reopen)\b|^(?:hi|hello|dear|best)\b|^你好|^此致|谨代表", re.I | re.M)


def application_body_guide(structure: dict, *, pending: bool) -> str:
    """Reuse body guidance, never old letters, verdicts or invitations as authority."""
    lines = [PROPOSAL_PENDING_BODY if pending else PROPOSAL_REJECTION_BODY]
    sections = structure["sections"]
    for key in ("reasons", "next_steps"):
        text = public_text(sections.get(key, ""))
        if text and not _LETTER_OR_POLICY.search(text):
            lines.append(text)
    return "\n".join(dict.fromkeys(lines))


_PUBLIC_PENDING = re.compile(
    r"\b(?:your|the|this) proposal(?:['’]s status)?\s+"
    r"(?:has been assigned (?:a )?status of|still assigned (?:a )?status of|has been (?:classified|rated|marked) as|"
    r"(?:is|remains|will remain)(?: (?:currently|still|classified as|rated as|marked as))*)\s+pending\b"
    r"|\bkeep (?:your|the|this) proposal(?: (?:in|at|as))? pending\b"
    r"|(?:提案|立项)[^。；\n]{0,24}(?:设为|设定为|标记为|维持|仍为|仍是|处于)[“”\"\s]*(?:pending|待定)", re.I
)


def proposal_rejection_template(name: str, role: dict | None = None) -> bool:
    return name in PROPOSAL_REJECTION_TEMPLATES or bool(
        role and role["matter"] == "application" and role["outcomes"] == ["rejected"])


_PROGRAM = r"(?:spark\s*program|ckb\s*eco\s*fund)(?:\s*(?:proposal|申请|提案))?"
_PROGRAM_PREFIX = re.compile(
    rf"(?:\[\s*{_PROGRAM}\s*\]\s*(?:[|｜:：–—-]\s*)?|{_PROGRAM}\s*[|｜:：–—-]\s*)", re.I)
_TITLE_HEADER = re.compile(rf"^title\s*[:：]\s*(?=\[?{_PROGRAM})", re.I)
_SEPARATOR = re.compile(r"[:：|｜–—]|\s+-\s+")


def _project_subject(title):
    """Extract only a leading label or a clearly duplicated label, never a mention in a subtitle."""
    value = re.sub(r"^[＃#]\d+\s+", "", " ".join(str(title or "").split()))
    value = _TITLE_HEADER.sub("", value)
    consumed, damaged = 0, False
    for label in _PROGRAM_PREFIX.finditer(value):
        fragment = value[consumed:label.start()]
        # Imported titles can restart the program header partway through the name.
        # Only discard a fragment if the complete name starts with that same text.
        if fragment and value[label.end():label.end()+len(fragment)].casefold() != fragment.casefold():
            break
        if fragment or consumed:
            damaged = True
        consumed = label.end()
    return value[consumed:], damaged


def reply_project_name(title: str) -> str:
    subject, _ = _project_subject(title)
    name = _SEPARATOR.split(subject, maxsplit=1)[0].strip() or subject
    return "" if re.fullmatch(_PROGRAM, name, re.I) else name


def reply_display_title(title: str) -> str:
    """Keep normal Talk titles verbatim. Show the recovered name for broken imports only."""
    _, damaged = _project_subject(title)
    return (reply_project_name(title) or title) if damaged else title


def proposal_rejection_lines(title: str) -> dict:
    project = reply_project_name(title) or "【项目名称】"
    return {"first": PROPOSAL_REJECTION_FIRST.replace("[project name]", project),
            "decision": PROPOSAL_REJECTION_DECISION.replace("[project name]", project)}

# These are instructions for individual sections; decisions and arrangements
# are supplied separately for each draft.
BUILTIN_REPLIES = {
    **execution_replies.TEMPLATES,
    "Pending (打回待完善)": (
        "只交代本轮仍待确认的对象。仅有明确立项决定时才写项目状态。",
        "回应已有改进，逐项说明尚缺的材料与核验方式。",
        "有明确安排才请对方修订或说明评审时间。"),
    "Approved (通过通知)": (
        "先写获批的对象（立项、预算或某期拨款）、项目名称及已批准的金额、币种。正式立项可用 “The Spark Program Committee has approved [proposal]”；有条件时接上已确认的条件。",
        "仅在决议记载时用一句话说明项目价值。拨款比例、分期金额、换算或时间只用本轮确认的数据。",
        "首段列出批准的 USD 金额、起草时 USD/CKB 单价及 CKB 总额。如仅调整金额，省去范围段，只请申请人确认调整后的金额。接着依次写资金与钱包、每周文字更新和提案锁定（Proposal Content Lock）。更新只在本帖以文字进行，已确认时间则不再询问。对额外安排，省略未约定整项。"),
    "Rejection (拒绝通知)": (
        "写明拒绝的具体申请或本轮事项；只有确有决定时才说维持旧结论。",
        PROPOSAL_REJECTION_BODY,
        "没有已授权的下一步，就在理由后结束。"),
    "打款通知": (
        "仅确认已执行的付款，写清当期、实际金额及币种；比例须有本次付款记录。",
        "用本次交易哈希构建浏览器链接；如已提供收款多签地址则原样列出。",
        "请确认收款。首次与后续更新按实际期次区分；仅在本轮明确约定时列出更新日期。"),
    "拨款审批": (
        "明确本轮审核的是哪一期拨款，以及批准、暂缓或拒绝的结果。",
        "按实际记录列明比例、金额、币种和验收条件。付款状态单独核对。",
        "只在本轮已明确时写待补材料、发放条件或下一步。"),
    "预算、范围或工期变更": (
        "回应本次变更申请，未有决定时只确认收到。",
        "区分原约定、申请值和实际批准的金额、日期或范围。",
        "有明确要求才请申请人确认变更。"),
    "周报互动-鼓励": (
        "从本周一项已提交的实际进展开始，具体指出值得肯定之处。",
        "有记录的更新频率、完成项或进入下一阶段前的对齐问题才写；计划成果单独说明。",
        "如有沟通依据，可提出一项具体问题或提供对应帮助；没有事项时以简短认可收尾。"),
    "周报互动-轻柔提醒": (
        "从上次明确提到的下一步问起，没有可核对的更新就直接问近况。",
        "可问是否遇到困难，不猜测延误原因和健康状况。",
        "邀请简短回复，不设期限或处罚。"),
    "周报互动-压力提醒": (
        "仅在已有联系及未获回复的记录时说明先前催过。请对方明确回复当前进度。",
        "有依据时提示资金责任；如对方提出阻碍或需要调整，再说明可讨论的已知范围。",
        "期限和停止资助后果只有本次明确决定时才写；无依据时省略升级和惩罚。"),
    "周报互动-最后通牒": (
        "正式通知只在本次记录授权发出时使用，点明本轮所针对的情况。",
        "联系次数、最后更新与所适用的政策仅按已核对材料写；只在本轮明确援引 §3.3 时附政策链接 https://talk.nervos.org/t/spark-program-mini-grant-initiative/8752#h-33-12。",
        "明确已定的截止日（或天数）、应提供的正式更新和已定的逾期后果。缺失时省略对应事项，示例中的两周、关停或停止拨款不得自动写入。"),
    "里程碑评审": (
        "区分申请人自述和实际核验。按本轮记录说明评审结果。",
        "写清实际操作、卡点及其影响。保留每个请求中的动作、环境、前提和凭据。",
        "只提已确认的补证要求与支持安排。验收和拨款分别核对。"),
    "提醒结项": (
        "提醒准备结项。收到结项申请后只回应仍需核实的事项。",
        "对照约定交付列出尚缺材料及核验方式，不重复索取已交报告。",
        "只提已约定的时间和提交方式，不宣布验收或付款。"),
    "[zz] 通过通知": (
        "先写本次批准的对象和范围，已确认的金额带原币种。",
        "用一句具体价值或验收事实解释时须有记录。仅在已确认预算、报价和换算口径时才列 USD 与 CKB 换算。",
        "按实际缺项请求 CKB 地址、邮箱、Discord；已收到的略过。CKB Ecosystem Monthly Call 仅在本轮明确发出邀请时写。"),
    "[zz] 待定与澄清": (
        "准确说明立项或本次事项仍须澄清；仅在决议明确时写调整 Pending 标签。",
        "按条列出需要回答的问题和对应证据；可选建议单列一句，只在本轮有记录时保留。",
        "请回应实际需要补的事项；复审安排仅在已经商定时写。"),
    "[zz] 预算调整": (
        "说明本轮调整是否确认、调整后的金额和币种；只有记录明确时才说折合为 CKB。",
        "点明被认定超范围的具体部分；调整理由有记录才写。",
        "本轮明确需要申请人确认的，问是否接受修订后预算；否则省略确认段。"),
    "[zz] 分期打款方案": (
        "说明本轮是否已批准分期，逐期说明记录里的期次、金额、比例和确认状态。",
        "列交付或验收触发条件。技术阶段、结项阶段和 20% 示例均须本项目记录支持；已批准和已付款分开写。",
        "仅按本轮安排请对方确认分期方案，及补交尚缺的 CKB 地址、邮箱、Discord。"),
    "[zz] 拒绝通知": (
        "简明说明不支持的具体申请或当前范围。",
        "每项已确认的实质理由用短标签加一句说明。",
        "重提、转向和改投 Community Fund DAO 按本轮实际商定选用，未明确就省略。"),
    "[zz] 关停通知": (
        "准确说明本轮终止的是整个项目、某期资助还是剩余拨款。",
        "只列出已经核实的理由，用短列表，涉及复审时注明实际结果。",
        "仅在明确决定时交代已付与待付、关闭主题、归档或允许重提。"),
    "[zz] 警告与最终机会": (
        "点明本轮确证的关键缺口；只有明确给出最后机会时才称为最终通知。",
        "已同意的调整方向写一两句，具体可验收的要求按本轮记录表达。",
        "只有已确定时才写期限与未达标后果；省略示例中的技术方案及关停承诺。"),
    "简洁决议通知": (
        "一句话写清本轮决定及其对象；会前快速表态用拟议措辞。",
        "简述每项已确认的独立理由；没有理由就省去。",
        "只保留明确要求的下一步；没有安排就结束正文。"),
}

# xingtianchunyan's public reports at 10338/33, 10562/34 and 10448/32.
# The funding block is deliberately absent from the writer's outline.
ZH_REPORT_HEADINGS = (
    "结项评价 / Final Evaluation", "评审过程 / Review Process", "资金发放详情 / Funding Details",
    "委员会复盘 / Spark Committee Reflection", "总结 / Conclusion", "交付物链接",
)
ZH_REPORT_FORMAT = (
    "用中文写正文，以下四个二级标题逐一独立成行，段间空行。第 3 节由工作台填入，无需生成。\n"
    f"## 1. {ZH_REPORT_HEADINGS[0]}\n按最后确认的范围说明实际交付、证据和限制。\n"
    f"## 2. {ZH_REPORT_HEADINGS[1]}\n按已知顺序写关键修改、提交与复核，区分申请人自述和实测。\n"
    f"## 4. {ZH_REPORT_HEADINGS[3]}\n只写这个项目能说明的一点经验，不套用其他项目。\n"
    f"## 5. {ZH_REPORT_HEADINGS[4]}\n简述实际价值与仍存在的限制。\n"
    f"有已核实的交付物地址时才追加「## {ZH_REPORT_HEADINGS[5]}」。"
    "材料不足的事实不要推断，不自行编造日期、链接或承诺。"
)


REPORT_FORMATS = {
    "结项报告模板": (
        "沿用英文结构 # Spark Program | [项目] Completion Report。二级标题独立成行，正文另起一段。"
        "按顺序组织 ## 1. Project Overview、## 2. Deliverables Checklist、## 3. Verification & Testing、"
        "## 4. Issues & Solutions、## 5. Budget Utilization、## 6. Next Steps / Future Plans、"
        "## 7. Committee Assessment。按双方最后确认的交付范围逐项标注已完成、部分完成、未完成或待核实。"
        "区分可复验结果和申请人自述。正式结项时第 5 节由工作台填入。没有正式结项决定时只整理材料，不声明已通过验收或已付款。"
        "顶格或首次类型且有材料时加入 ## 8. Spark Committee Insights，聚焦该项目真实经历。"
        "其它可选章节无材料时省略，沿用实际确认的后续计划。"),
    "关停通知": (
        "使用中文 Markdown，标题为「星火计划：[项目名称] 处理通知」。"
        "按「项目基本信息」「终止决定及原因」「具体情况梳理」「后续安排」组织。"
        "写清实际终止的范围；只有实际发生的中期审核、整改或复审才列时间线。"
        "后续按决议分别写已付、待付和其他确认安排。未明确时整项省略，包括追款、资产归属、锁帖和重新申请。"),
}


def defaults(name: str, *, builtin: bool = False) -> dict:
    kind = ("pre_review" if "预审" in name else
            "report" if name in {"关停通知", "结项报告模板"} else "reply")
    sections = {}
    if builtin and name in REPORT_FORMATS:
        sections["format"] = REPORT_FORMATS[name]
    if builtin and name in BUILTIN_REPLIES:
        decision, reasons, next_steps = BUILTIN_REPLIES[name]
        sections = dict(decision=decision, reasons=reasons, next_steps=next_steps,
                        closing=ZZ_SIGNATURE if name.startswith("[zz]") else LIAISON_SIGNATURE)
        if name == "简洁决议通知":
            sections["closing"] = "Best regards,\nXingtian Chunyan\nSpark Program Liaison"
        if proposal_rejection_template(name):
            sections["decision"] += "\n\n" + PROPOSAL_REJECTION_RULE
    return {"kind": kind, "opening": "en", "knowledge": "auto", "sections": sections}


def validate_structure(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("模板结构必须为对象")
    kind = value.get("kind")
    opening = value.get("opening")
    knowledge = value.get("knowledge")
    sections = value.get("sections", {})
    if kind not in KINDS or opening not in LANGUAGES or knowledge not in KNOWLEDGE_MODES:
        raise ValueError("模板类型、开场语言或知识检索方式无效")
    if not isinstance(sections, dict) or any(key not in SECTIONS for key in sections):
        raise ValueError("模板包含未知段落")
    if any(not isinstance(text, str) or len(text) > (100_000 if key == "format" else 10_000)
           for key, text in sections.items()):
        raise ValueError("正文格式最多 100000 字，其他模板段落最多 10000 字")
    result = {"kind": kind, "opening": opening, "knowledge": knowledge,
              "sections": {key: text.strip() for key, text in sections.items() if text.strip()}}
    if "ending_language" in value:
        if value["ending_language"] not in LANGUAGES:
            raise ValueError("收尾语言无效")
        result["ending_language"] = value["ending_language"]
    endings = value.get("endings", {})
    if (not isinstance(endings, dict) or any(key not in ENDINGS["en"] for key in endings)
            or any(not isinstance(text, str) or len(text) > 500 or len(text.splitlines()) > 1
                   for text in endings.values())):
        raise ValueError("每种收尾最多填写一行、500 字")
    if endings:
        result["endings"] = {key: text.strip() for key, text in endings.items() if text.strip()}
    return result


def section_outline(sections: dict) -> str:
    return "\n\n".join(f"【{label}】\n{sections[key]}" for key, label in SECTIONS.items() if sections.get(key))


_THREE = r"(?:最多|至多|不超过)[ \t]*[三3][ \t]*[条项个点]"
_REASON_LIMIT = re.compile(rf"(理由|原因)[，,:： \t]*{_THREE}(?=[。；;，,\n]|$)")
_REASON_SECTION_LIMIT = re.compile(rf"(【{SECTIONS['reasons']}】\n){_THREE}(?=[。；;，,\n]|$)")
_LIMITED_REASONS = re.compile(rf"{_THREE}(?=(?:已确认的?)?(?:独立|实质|主要)?(?:理由|原因))")


def reason_guidance(text: str) -> str:
    """Relax legacy caps in reply instructions only, never in saved text or decision material."""
    text = text.replace("需要说明理由时最多三条", "逐项说明已确认的独立理由")
    text = text.replace("优先列影响资助决定的两三项", "逐项保留影响资助决定的独立问题")
    text = _LIMITED_REASONS.sub("全部", text)
    text = _REASON_LIMIT.sub(r"\1逐项保留", text)
    return _REASON_SECTION_LIMIT.sub(r"\1保留全部独立理由", text)


def body_reference(structure: dict, original: str) -> tuple[str, bool]:
    sections = structure["sections"]
    body_sections = {key: sections[key] for key in ("decision", "reasons", "next_steps") if key in sections}
    if structure["kind"] == "reply" and body_sections:
        return section_outline({**body_sections, "format": sections.get("format", "")}), True
    return sections.get("format") or original, False


def reply_history(topic: dict, members: set[str]) -> dict:
    """Classify the opening from visible public posts, independent of the decision."""
    stream = topic.get("post_stream") or {}
    posts = {}
    for post in stream.get("posts") or []:
        try:
            number = int(post.get("post_number") or 0)
        except (TypeError, ValueError):
            continue
        if number > 0 and post.get("post_type", 1) == 1 and not post.get("deleted_at"):
            posts[number] = post

    applicant = str(posts.get(1, {}).get("username") or "").casefold()
    raw_posts = stream.get("posts") or []
    received = {post.get("id") for post in raw_posts}
    expected = stream.get("stream") or []
    count = topic.get("posts_count")
    incomplete = (topic.get("_fetch_error") or topic.get("_fetch_incomplete")
                  or (isinstance(count, int) and count > len(raw_posts))
                  or any(post_id not in received for post_id in expected))
    complete = bool(applicant and not incomplete)
    committee = []
    liaison = []
    pending_posts = []
    applicant_replies = []
    for number, post in sorted(posts.items()):
        author = str(post.get("username") or "").casefold()
        text = clean_html(post.get("cooked") or post.get("raw") or "")
        if number == 1 or not author or not text:
            continue
        if author == applicant:
            applicant_replies.append(number)
        elif author in members:
            if re.search(r"personal pre.review feedback|not a committee decision|联络员个人预审|个人预审意见", text, re.I):
                liaison.append(number)
            else:
                committee.append(number)
                if _PUBLIC_PENDING.search(re.sub(r'[\x22“”「」*`]', "", text)):
                    pending_posts.append(number)

    last_contact = max(committee + liaison, default=0)
    applicant_reply = next((number for number in reversed(applicant_replies) if number > last_contact), None)
    if not complete:
        opening_key = "neutral"
    elif last_contact and applicant_reply:
        opening_key = "reply"
    elif committee or liaison:
        opening_key = "follow_up"
    else:
        opening_key = "first"
    return {"committee_replies": len(committee), "committee_posts": committee, "liaison_posts": liaison,
            "pending_posts": pending_posts,
            "history_complete": complete, "applicant_reply": applicant_reply if last_contact else None,
            "latest_applicant_floor": applicant_reply if complete else None,
            "opening_key": opening_key}


def latest_applicant_reply(topic: dict, history: dict) -> dict | None:
    floor = history.get("latest_applicant_floor")
    if not floor:
        return None
    post = next((item for item in (topic.get("post_stream") or {}).get("posts", [])
                 if str(item.get("post_number")) == str(floor)), None)
    if post:
        return {"floor": floor, "text": clean_html(post.get("cooked") or post.get("raw") or "")[:1800]}
    return None


def check_opening_history(history: dict, stages: list[dict]) -> dict:
    """Corroborate public replies by floor number with the project's cached stages."""
    committee_posts = set(history["committee_posts"])
    stage_statuses: dict[int, set[str]] = {}
    tag_only = False
    for stage in stages:
        if not isinstance(stage, dict):
            continue
        status = stage.get("status")
        if status not in ("Pending", "In-Progress", "Rejection", "Completion", "Closure"):
            continue
        floor = stage.get("post_number")
        if floor is None and stage.get("summary") == "当前 Talk 分类标签":
            tag_only = True
        elif type(floor) is int and floor > 1:
            stage_statuses.setdefault(floor, set()).add(status)

    matched = [{"post_number": floor, "statuses": sorted(stage_statuses[floor])}
               for floor in sorted(stage_statuses.keys() & committee_posts)]
    unconfirmed = sorted(stage_statuses.keys() - committee_posts)
    history = {**history, "tracking_check": {
        "matched": matched, "unconfirmed": unconfirmed, "tag_only": tag_only,
    }}
    if unconfirmed or (tag_only and history["opening_key"] == "first"):
        history["opening_key"] = "neutral"
    return history


def opening_text(structure: dict, history: dict, author: str, *, greeting_only=False) -> str:
    language = structure["opening"]
    if structure["kind"] == "report" or language == "off":
        return ""
    greeting = f"Hi @{author}," if re.fullmatch(r"[\w.-]+", author) else "Hi,"
    if language == "zh":
        greeting = f"@{author}，你好！" if re.fullmatch(r"[\w.-]+", author) else "你好！"
    if greeting_only:
        return greeting
    line = OPENINGS[language][history["opening_key"]]
    if structure["kind"] == "pre_review" and history["opening_key"] == "follow_up":
        line = "I’m following up on your proposal." if language == "en" else "我想就这份提案补充反馈。"
    return f"{greeting}\n\n{line}"


def reply_ending(structure: dict, history: dict) -> tuple[str, str]:
    language = structure.get("ending_language", structure["opening"] if structure["opening"] != "off" else "en")
    if structure["kind"] == "report" or language == "off":
        return "", ""
    tracking = history.get("tracking_check") or {}
    if structure["kind"] == "pre_review":
        key = history["opening_key"]
        return key, structure.get("endings", {}).get(key) or PRE_REVIEW_ENDINGS[language][key]
    if not history["history_complete"] or tracking.get("unconfirmed") or (
            tracking.get("tag_only") and not history["committee_replies"]):
        key = "neutral"
    elif not history["committee_replies"]:
        key = "first"
    else:
        key = "reply" if history["applicant_reply"] else "follow_up"
    return key, structure.get("endings", {}).get(key) or ENDINGS[language][key]


def without_opening(content: str) -> str:
    """Remove a greeting and an opening acknowledgement, keeping the substantive body."""
    body = content.strip()
    while (trimmed := _without_single_opening(body)) != body:
        body = trimmed
    return body


def _without_single_opening(content: str) -> str:
    body = re.sub(r"(?i)^(?:hi|hello|dear)(?:[ \t]+[^\n,，!?。！？]*)?[,，!！]\s*", "",
                  content.strip(), count=1)
    body = re.sub(r"^@[^，\n]+，你好[！!]\s*", "", body, count=1)
    if re.match(r"(?i)^thank you for (?:the |your )(?:latest |detailed )?update on\s", body):
        return body
    return re.sub(r"(?i)^(?:\*\*)?(?:(?:thank you|thanks)\b|感谢|谢谢)[^\n.!?。！？]*"
                  r"(?:[.!?。！？]|\n|$)(?:\*\*)?\s*", "", body, count=1)


_SIGN_OFF = re.compile(
    r"(?:^|\n)[ \t]*(?:best(?: regards| wishes)?|kind regards|warm regards|regards|sincerely|cheers|thanks|此致|祝好)"
    r"[,，！!：:]?[ \t]*\n(?:[ \t]*[^\n]+\n?){1,5}\s*\Z", re.I)
_COURTESY = re.compile(
    r"(?:^|(?<=[.!?。！？])\s+|\n)[ \t]*(?:(?:thank you|thanks|we appreciate|i appreciate|"
    r"(?:we |i )?look(?:ing)? forward|keep building|feel free to reach out)\b|(?:再次)?(?:感谢|谢谢)|期待)"
    r"[^\n.!?。！？]*(?:[.!?。！？]|\Z)\s*\Z", re.I)


def split_legacy_signature(content: str) -> tuple[str, str]:
    match = _SIGN_OFF.search(content)
    if not match:
        return content.strip(), ""
    return content[:match.start()].strip(), match[0].strip()


def without_ending(content: str) -> str:
    body, _ = split_legacy_signature(content)
    while match := _COURTESY.search(body):
        body = body[:match.start()].strip()
    return body


def format_reply(content: str, opening: str, ending: str = "", signature: str = "", *,
                 fixed_decision: str = "", decision_last=False) -> str:
    body = without_opening(content) if opening else content.strip()
    if ending:
        body = without_ending(body)
    elif signature:
        body, _ = split_legacy_signature(body)
    if not body and not fixed_decision:
        raise ValueError("AI 未返回可用的回复正文")
    middle = (body, fixed_decision) if decision_last else (fixed_decision, body)
    return "\n\n".join(part for part in (opening, *middle, ending, signature) if part)


TECH_TERMS = (
    (("fiber", "支付通道", "流量计量"), ("fiber",)),
    (("rgb++", "rgbpp", "leap"), ("rgb++",)),
    (("spore", "dob", "omiga"), ("spore", "dob", "omiga")),
    (("joyid", "passkey", "omnilock", "omni lock"), ("签名", "钱包", "joyid", "passkey")),
    (("xudt", "sudt", "cota"), ("xudt", "sudt", "cota")),
    (("ccc", "lumos", "offckb", "ckb-cli", "ckb-testtool"), ("sdk", "开发工具", "测试", "脚手架")),
    (("capacity", "cell model", "cell 模型", "lock script", "type script", "type id"),
     ("cell 模型", "cell模型", "script", "type id")),
    (("ckb-vm", "risc-v"), ("ckb-vm", "risc-v")),
    (("ckb-light-client", "light client", "轻客户端", "indexer"), ("轻客户端", "索引器", "节点")),
    (("nervos dao", "二级发行"), ("nervos dao", "经济")),
    (("force bridge", "rosen bridge", "跨链桥"), ("跨链桥",)),
    (("usdi", "稳定币"), ("稳定币",)),
)
EXPLANATION = re.compile(r"对比|差异|重叠|解释|说明.{0,12}(?:区别|原理|兼容)|比较|补充.{0,10}背景|"
                         r"\b(?:compare|overlap|differentiat\w*|explain|compatibility)\b", re.I)


def _mentions(text: str, term: str) -> bool:
    if term.isascii():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text))
    return term in text


# Unknown files require an explicit opt-in before their contents leave the workbench.
def knowledge_scope(path):
    if path in ("ckb/core-concepts.md", "ckb/asset-protocols.md", "ckb/dev-stack.md",
                "ckb/existing-projects.md"):
        return "both"
    if path in ("ckb/review-playbook.md", "spark/precedents.md", "spark/rules.md"):
        return "pre_review"
    return "manual"


def safe_scope(path, scope):
    if scope not in ("manual", "both", "pre_review", "reply"):
        return "manual"
    if path.startswith("style/") or path.startswith("@"):
        return "manual"
    if knowledge_scope(path) == "pre_review" and scope != "manual":
        return "pre_review"
    return scope


_LOOKUP = re.compile(r"核对|查证|验证|类似|重[复合]|已有|已支持|已覆盖|区别|可复用|现有|上游|"
                     r"\b(?:verify|existing|duplicate|already|similar|upstream|support[s]?)\b", re.I)
_STOP = set("spark program proposal project application the for and based with from via using new "
            "ckb nervos this have their will does tool only use can test build please about "
            "team review committee work already existing compare verify more explain".split())


def _specific(text):
    return set(t for t in re.findall(r"[a-z][a-z0-9_-]{2,}", text.casefold()) if t not in _STOP)


def select_knowledge(tracker, mode: str, kind: str, post: dict, notes: str, *, scopes=None) -> list[dict]:
    """Rank direct topic evidence. Historical and review materials stay in pre-review."""
    internal = kind == "pre_review"
    if mode == "off" or (mode == "auto" and not internal and not (
            EXPLANATION.search(notes) or _LOOKUP.search(notes))):
        return []
    title = str(post.get("title") or "").casefold()
    full = "\n".join([title, *(post.get("headings") or []),
                      str(post.get("content_full") or post.get("content") or "")]).casefold()
    notes = notes.casefold()
    terms = {term for group, _ in TECH_TERMS for term in group}
    direct = {term for term in terms if _mentions(notes, term)}
    prefer_notes = mode == "auto" and not internal and direct
    query = notes if prefer_notes else full + "\n" + notes
    signals = {term for term in terms if _mentions(query, term)}
    names = _specific(notes if prefer_notes else title + " " + notes)
    if not signals and not names:
        return []
    ranked = []
    for chunk in tracker.load_knowledge_chunks():
        path, heading = chunk["file"], chunk["heading"]
        scope = safe_scope(path, (scopes or {}).get(path, knowledge_scope(path)))
        if scope not in ("both", "pre_review" if internal else "reply"):
            continue
        if heading in ("文件说明", "使用注意", "资金档位标准"):
            continue
        if not internal and re.search("判例|预审|红旗|评审|拒绝|资助标准", heading):
            continue
        body, head = chunk["content"], heading.casefold()
        text = body.casefold()
        found = {t for t in signals if _mentions(head, t) or _mentions(text, t)}
        exact = names & _specific(head + " " + text)
        if not found and not exact:
            continue
        if not found and len(exact) < 2 and not any(_mentions(head,t) for t in exact):
            continue
        score = sum((6 if _mentions(head,t) else 1) * (3 if t in direct else 2 if _mentions(title,t) else 1)
                    for t in found)
        score += sum(5 if _mentions(head,t) else 2 for t in exact - found)
        if path == "spark/precedents.md" and re.search(r"相似|类似|已有|重复|重叠|同类",query):
            score += 6
        ranked.append((score, chunk, exact | found))
    selected, seen = [], set()
    remaining = 3200
    for score, chunk, matches in sorted(ranked, key=lambda entry: -entry[0]):
        if len(selected) == 3 or remaining <= 0:
            break
        if chunk["file"] == "spark/precedents.md" and any(
                item["file"] == chunk["file"] for item in selected):
            continue
        if selected and score < ranked_max / 4 and not matches - seen:
            continue
        if not selected:
            ranked_max = score
        text = chunk["content"]
        length = min(1200, remaining)
        if len(text) > length:
            focus = max(matches, key=lambda t: (int(t in names and t not in terms),len(t),t))
            pos = text.casefold().find(focus)
            start = min(max(0,pos-length//3),len(text)-length)
            text = text[start:start+length]
        selected.append({"file": chunk["file"], "heading": chunk["heading"], "content": text})
        seen.update(matches)
        remaining -= len(text)
    return selected
