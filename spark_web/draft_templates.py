"""Reply templates, public-thread context, and drafting reference selection."""

from __future__ import annotations

import re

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

# These are instructions for individual sections; decisions and arrangements
# are supplied separately for each draft.
BUILTIN_REPLIES = {
    "Pending (打回待完善)": ("说明进入或保留 Pending。", "逐项列出待澄清问题。",
                           "写明需要补充的材料和验证方式。"),
    "Approved (通过通知)": ("说明获批的是立项、预算还是某期拨款。", "仅在决议记载时说明获批理由。",
                          "列出已确定的收款、周更或提案基线安排。"),
    "Rejection (拒绝通知)": ("明确拒绝的是本次申请。", "说明已确认的理由，最多三条。",
                           "仅在决议明确时加入重提或转向建议。"),
    "打款通知": ("说明已确认的拨款期次和金额。", "列出已核实的比例、币种及交易链接。",
             "写明已约定的收款确认或周更安排。"),
    "周报互动-鼓励": ("回应本次进展。", "提及已确认的进展和待核查点。", "写明本次需跟进的事项。"),
    "周报互动-轻柔提醒": ("温和询问项目进展。", "只提已核实的更新情况。", "邀请分享最新状态和阻碍。"),
    "周报互动-压力提醒": ("提醒尽快沟通项目进展。", "说明已核实的联系记录。", "写明实际商定的期限及后果。"),
    "周报互动-最后通牒": ("说明委员会本次发出的正式通知。", "说明已确认的事实及所依据的政策。",
                    "仅写经确认的回复期限和到期处理。"),
    "里程碑评审": ("说明本次里程碑评审结论或待核事项。", "按已核对的交付物列出证据。", "写明已确认的补证要求。"),
    "提醒结项": ("提醒准备结项评审。", "仅提及已确认的结项日期或范围。", "列出本轮要求提交的材料。"),
    "[zz] 通过通知": ("简洁说明本次批准的具体范围。", "写明已确认的项目价值或金额。",
                    "只列决议确认的联系、收款或分享安排。"),
    "[zz] 待定与澄清": ("说明进入或保留 Pending。", "用简短分点列出具体问题。",
                     "写明需要补充的证据。"),
    "[zz] 预算调整": ("区分待确认预算和已批准预算。", "简述范围调整和对应金额。",
                    "仅在已要求时请申请人确认。"),
    "[zz] 分期打款方案": ("说明本次确认的分期安排。", "逐项列出确认的比例、金额、触发条件。",
                      "只列已确认的执行安排。"),
    "[zz] 拒绝通知": ("明确拒绝的是本次申请。", "用简短标签表述已确认的理由。",
                    "只有本轮记录建议时才写替代方向。"),
    "[zz] 关停通知": ("说明终止的是项目还是资助。", "列出已确认的终止依据。",
                    "写明已确认的资金和帖子处理。"),
    "[zz] 警告与最终机会": ("说明本轮提醒。", "说明目前待解决的验证或交付问题。",
                       "只使用已确认的期限、整改要求和到期处理。"),
    "简洁决议通知": ("简洁复述本次决定。", "最多三条已确认的理由。", "只写已明确要求的下一步。"),
}


def defaults(name: str, *, builtin: bool = False) -> dict:
    kind = ("pre_review" if "预审" in name else
            "report" if name in {"关停通知", "结项报告模板"} else "reply")
    sections = {}
    if builtin and name in BUILTIN_REPLIES:
        decision, reasons, next_steps = BUILTIN_REPLIES[name]
        sections = dict(decision=decision, reasons=reasons, next_steps=next_steps,
                        closing=ZZ_SIGNATURE if name.startswith("[zz]") else LIAISON_SIGNATURE)
        if name == "简洁决议通知":
            sections["closing"] = "Best regards,\nXingtian Chunyan\nSpark Program Liaison"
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


def body_reference(structure: dict, original: str) -> tuple[str, bool]:
    sections = structure["sections"]
    body_sections = {key: sections[key] for key in ("decision", "reasons", "next_steps") if key in sections}
    if structure["kind"] == "reply" and body_sections:
        return section_outline(body_sections), True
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


def opening_text(structure: dict, history: dict, author: str) -> str:
    language = structure["opening"]
    if structure["kind"] == "report" or language == "off":
        return ""
    greeting = f"Hi @{author}," if re.fullmatch(r"[\w.-]+", author) else "Hi,"
    if language == "zh":
        greeting = f"@{author}，你好！" if re.fullmatch(r"[\w.-]+", author) else "你好！"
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
    body = re.sub(r"(?i)^(?:hi|hello|dear)(?:[ \t]+[^\n,，!?。！？]*)?[,，!！]\s*", "",
                  content.strip(), count=1)
    body = re.sub(r"^@[^，\n]+，你好[！!]\s*", "", body, count=1)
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


def format_reply(content: str, opening: str, ending: str = "", signature: str = "") -> str:
    body = without_opening(content) if opening else content.strip()
    if ending:
        body = without_ending(body)
    elif signature:
        body, _ = split_legacy_signature(body)
    if not body:
        raise ValueError("AI 未返回可用的回复正文")
    return "\n\n".join(part for part in (opening, body, ending, signature) if part)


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


def select_knowledge(tracker, mode: str, kind: str, post: dict, notes: str) -> list[dict]:
    """Select short CKB excerpts by specific terms. Generic mentions of CKB are ignored."""
    if mode == "off" or (mode == "auto" and kind != "pre_review" and not EXPLANATION.search(notes)):
        return []
    title = str(post.get("title") or "").casefold()
    if kind == "pre_review" or mode == "topic":
        question = "\n".join([title, *(post.get("headings") or []),
                             str(post.get("content_full") or post.get("content") or ""), notes]).casefold()
    else:
        title = ""
        question = notes.casefold()
    signals = [(term, hints, 2 if _mentions(title, term) else 1)
               for terms, hints in TECH_TERMS for term in terms if _mentions(question, term)]
    if not signals:
        return []
    ranked = []
    for chunk in tracker.load_knowledge_chunks():
        if not chunk["file"].startswith("ckb/") or chunk["heading"] == "文件说明":
            continue
        heading = chunk["heading"].casefold()
        content = chunk["content"].casefold()
        score = sum(weight * (4 if _mentions(heading, term) else
                              2 if _mentions(content, term) and any(hint in heading for hint in hints) else
                              1 if _mentions(content, term) else 0)
                    for term, hints, weight in signals)
        if score:
            ranked.append((score, chunk))
    selected = []
    remaining = 3200
    for _, chunk in sorted(ranked, key=lambda entry: -entry[0])[:3]:
        if remaining <= 0:
            break
        text = chunk["content"][:min(1200, remaining)]
        selected.append({"file": chunk["file"], "heading": chunk["heading"], "content": text})
        remaining -= len(text)
    return selected
