"""Keep draft paragraph references separate from the publishable reply."""

import datetime as dt
import re
from collections import Counter

from . import applicant_update, clarification, execution_echo, proposal_prose, decision_guard, execution_replies, reply_quality, settlement
from .committee_writing import public_text
from .execution_decisions import FUNDING
from .draft_templates import (
    PROPOSAL_PENDING_AGAIN, PROPOSAL_PENDING_FIRST, PROPOSAL_PENDING_UNCERTAIN, PROPOSAL_PENDING_LEGACY,
    PROPOSAL_REJECTION_DECISION, PROPOSAL_REJECTION_FIRST, format_reply, reply_display_title, reply_project_name,
)
from .meeting_agenda import OPINION_GROUP


_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)*")
_SOURCE_BREAK = re.compile(r"\n[ \t]*\n|\n(?=[ \t]*(?:[-*]\s|\d+[.)、]\s*|#{1,6}\s))")
_MARKER = re.compile(r"\[\[[ \t]*(?:/[ \t]*basis|basis(?:[ \t]*[:：]([^\[\]\r\n]*))?)[ \t]*\]\]", re.I)
_MARKER_RUN = re.compile(_MARKER.pattern + r"(?:[ \t]*" + _MARKER.pattern + r")*", re.I)
_SETTLEMENT_FUNDS = "结项资金核对"
_REPORT_HEADINGS = ("Project Overview", "Deliverables Checklist", "Verification & Testing",
                    "Issues & Solutions", "Budget Utilization", "Next Steps / Future Plans",
                    "Committee Assessment", "Spark Committee Insights")
_REPORT_NAMES = {h.casefold(): h for h in _REPORT_HEADINGS}
_PENDING_HEADINGS = re.compile(
    r"^[ \t]*(?:#{1,6} +)?(?:\*\*)?(?:Committee Decision|Reason\s*/\s*Review|"
    r"Main Revision Recommendations|Next Steps?)[ \t]*:?(?:\*\*)?:?[ \t]*(?:\n|$)", re.I | re.M,
)
_PENDING_BOILERPLATE = re.compile(
    r"^(?:Following the initial review, the committee has decided to (?:\*\*)?"
    r"hold the grant approval pending additional information(?:\*\*)?[.]\s*|"
    r"This is not a rejection[.]\s*|We appreciate your interest in the Spark Program[.]\s*)+", re.I,
)


_REJECTION_REASON_LEAD = re.compile(
    r"^\s*(?:\*\*)?(?:(?:the|this|our) decision is based on (?:the )?following (?:reasons|points)|"
    r"(?:the )?(?:main |key )?reasons (?:are as follows|are)|for the following reasons)"
    r"\s*[:.]\s*(?:\*\*)?\s*", re.I,
)
_REOPEN = re.compile(
    r"\b(?:resubmit\w*|reapply\w*|re-apply|re-submit\w*|resubmission|reapplication)\b|"
    r"\b(?:updated|revised|next|new) (?:version of (?:your |the )?)?(?:proposal|application)\b|"
    r"\b(?:review (?:it|this|your proposal) again|reopen (?:this|the) application)\b|"
    r"重提|重新(?:申请|提交|评审)|再次(?:提交|申请|审核)|下一版提案", re.I)
_INVITE = re.compile(r"please|we (?:would |will )?(?:invite|welcome|encourage|look forward|review)|"
                     r"you (?:may|can|could|wish|want|are welcome)|should you|"
                     r"(?:suggest|recommend|invite|encourage)s?|欢迎|请|可以|期待|鼓励|建议", re.I)
_UNCLEAR = re.compile(r"if you (?:wish|want)|should you wish|please (?:provide|revise|submit)|"
                      r"reconsider|revisit|复审|补件|继续推进", re.I)


def clean_basis_markers(text: str, *, removed=None) -> str:
    """Remove private tokens. Optionally record deleted [start, end) code-point spans in the original."""
    if not _MARKER.search(text):
        return text
    spans = []

    def cut(start, end):
        if start < end:
            if spans and spans[-1][1] == start:
                start = spans.pop()[0]
            spans.append((start, end))

    # Only collapse blank lines around marker-only rows. Leave unrelated spacing,
    # Markdown indentation, line endings and hard breaks exactly as authored.
    offset = last_end = after_line = 0
    blank = None
    marker_rows = False
    for raw in text.splitlines(keepends=True):
        start = offset
        offset += len(raw)
        line = raw.rstrip("\r\n")
        if not line.strip():
            if blank is None:
                blank = (start, offset)
            continue
        if not _MARKER.sub("", line).strip():
            marker_rows = True
            continue
        if marker_rows:
            if after_line and blank:
                cut(after_line, blank[0])
                cut(blank[1], start)
            else:
                cut(after_line, start)
        last_end, after_line = start + len(line), offset
        blank, marker_rows = None, False
        for token in _MARKER_RUN.finditer(line):
            left, right = token.span()
            if right < len(line) and line[right] == " " and (not left or line[left-1].isspace()):
                right += 1
            elif left and line[left-1] == " " and (right == len(line) or line[right] in ".,;:!?，。；：！？"):
                left -= 1
            cut(start + left, start + right)
    if marker_rows:
        cut(last_end, len(text))

    if removed is not None:
        removed.extend(spans)
    parts = []
    cursor = 0
    for left, right in spans:
        parts.append(text[cursor:left])
        cursor = right
    return "".join(parts) + text[cursor:]


def _postfix_paired_sources(content):
    """Interpret [[basis:C1]]…[[/basis]] only when the opener starts a paragraph.

    The normal format is a trailing citation. An orphan closer later on must
    never move that citation to a different paragraph.
    """
    blocks = _PARAGRAPH_BREAK.split(content)
    opener = None
    for index, block in enumerate(blocks):
        for marker in _MARKER.finditer(block):
            if opener and "/" in marker[0] and not marker[1] and not block[marker.end():].strip():
                first, citation = opener
                texts = [clean_basis_markers(part) for part in blocks[first:index+1]]
                if any(text.strip() for text in texts):
                    blocks[first:index+1] = [text + "\n" + citation if text.strip() else "" for text in texts]
            opener = (index, marker[0]) if marker[1] and not block[:marker.start()].strip() else None
    return "\n\n".join(blocks)


def _check_sentences(block, writing):
    parts = []
    for sentence in re.split(r"(?<=[.!?])(?=\s)|(?<=[。！？])|\n(?=\[\[basis:)", block):
        reopen = _REOPEN.search(sentence)
        if reopen and proposal_prose.external_submission(
                proposal_prose.SECTION.sub("", clean_basis_markers(sentence).strip())):
            # Keep it for the same committee source check as all other advice.
            parts.append(sentence)
            continue
        if reopen and _INVITE.search(sentence) and not re.search(
                r"\b(?:not|cannot|never|no)\b|不(?:再|会|建议|邀请)", sentence, re.I):
            if not re.search(r"contribut|upstream|贡献", sentence, re.I):
                continue
        if (reopen or _UNCLEAR.search(sentence)) and writing is not None:
            warning = "请核对后续建议是否暗示重开本案"
            if warning not in writing["warnings"]:
                writing["warnings"].append(warning)
        parts.append(sentence)
    return "".join(parts).strip()


def generation_sources(plan, analysis=""):
    """Expose only the inputs used for this draft, in citable units."""
    basis = plan.get("draft_basis") or {}
    context = basis.get("draft_context") or {}
    decision = basis.get("resolution") or {}
    materials = context.get("materials") or {}
    sources = {}

    def add(key, label, text, url=""):
        text = str(text or "").strip()
        if text:
            sources[key] = {"label": label, "text": text, "url": url}

    def add_parts(prefix, label, text):
        parts = [part.strip() for part in _SOURCE_BREAK.split(str(text or "")) if part.strip()]
        # The final entry retains the tail when someone supplies lengthy notes.
        if len(parts) > 16:
            parts[15:] = ["\n\n".join(parts[15:])]
        for number, part in enumerate(parts, 1):
            add(f"{prefix}{number}", label, part)

    opinion_material = plan.get("opinion_material", basis.get("committee_opinions")) or {}
    for number, opinion in enumerate(opinion_material.get("items", []), 1):
        add(f"C{number}", f"会前意见 · {opinion['username']}",
            "\n".join(part for part in (opinion["decision"], opinion["note"]) if part))

    if plan["is_pre_review"]:
        add_parts("A", "预审分析", analysis)
    else:
        if payment := materials.get("payment"):
            amount = f"{payment['amount']} {payment['currency']}"
            if payment["percent"]:
                amount += f" · {payment['percent']}%"
            add("PAY", "本次提供的打款记录",
                "\n".join(filter(None, (amount, payment["wallet"], payment["tx_hash"], payment.get("update_date")))),
                f"https://explorer.nervos.org/en/transaction/{payment['tx_hash']}")
        if decision:
            closing = settlement.applicable(decision)
            situation = context.get("draft_situation") or {}
            if situation.get("reply_options") and situation.get("recorded_decision"):
                decision = {**decision, "decision": execution_replies.decision_summary(situation)}
            options = situation.get("reply_options") or {}
            budget_label = ("本期批准拨款" if options.get("review_scene") or
                            (situation.get("recorded_decision") or decision.get("decision")) in FUNDING else "预算")
            add("D", "会议决议", "\n".join(
                f"{label}：{decision[key]}" for key, label in
                (("decision", "结论"), ("round", "轮次"), ("budget", budget_label)) if decision.get(key)),
                decision.get("talk_url") or "")
            note = str(decision.get("note") or "")
            add_parts("N", "本轮决议备注", settlement.public_evidence(note) if closing else public_text(note))
            if options.get("review_scene"):
                add_parts("R", "本次申请", options.get("request_summary"))
                add_parts("V", "交付及核验记录", options.get("checklist"))
                add_parts("T", "后续要求", public_text(options.get("follow_up") or ""))
                if options.get("payout_ckb"):
                    funds = ("立项 {grant_usd} USD / {grant_ckb} CKB，此前已付 {paid_ckb} CKB，"
                             "此前已批未付 {reserved_ckb} CKB，本次批准 {payout_ckb} CKB").format(**options)
                    url = ""
                    if closing and (receipt := context.get("settlement_receipt")):
                        funds += f"\n本次已支付 {receipt['amount']} CKB · 交易哈希 {receipt['tx_hash']}"
                        url = f"https://explorer.nervos.org/en/transaction/{receipt['tx_hash']}"
                    add("G", _SETTLEMENT_FUNDS if closing else "立项锁定总额与拨款核对", funds, url)
        if price := materials.get("ckb_price_usd"):
            if grant := context.get("approval"):
                stamp = dt.datetime.fromtimestamp(grant["rate_as_of"], dt.timezone.utc)
                add("FX", "立项折算依据", f"{grant['rate_source']} · {stamp:%Y-%m-%d %H:%M:%S} UTC\n"
                    f"{grant['amount']} USD ÷ {price} USD/CKB ≈ {int(grant['ckb_total']):,} CKB（四舍五入）")
            else:
                add("FX", "起草时换算参考", f"1 CKB = {price} USD")
        post = plan.get("post") or {}
        add("P", "提案主帖", materials.get("proposal_excerpt") or reply_display_title(post.get("title") or ""),
            post.get("full_url") or "")
        if applicant_reply := materials.get("applicant_reply"):
            floor = applicant_reply["floor"]
            add("F", f"申请人跟帖 #{floor}", applicant_reply["text"],
                f"https://talk.nervos.org/t/{plan['topic_id']}/{floor}")
        for number, item in enumerate(context.get("sources") or [], 1):
            add(f"K{number}", "技术参考 · " + (item.get("heading") or "知识库"),
                item.get("content"))
        add_parts("S", "起草人补充", materials.get("supplement"))
        weekly = materials.get("forum_weekly") or {}
        for number, item in enumerate(weekly.get("entries") or [], 1):
            add(f"W{number}", f"巡查周报 · {item['title']}", item["summary"], item["links"][0]["url"])
    return sources


def annotate_prompt(prompt, sources):
    if not sources:
        return prompt
    # The reviewer needs the amounts and transaction, the model only needs
    # citation IDs for facts that the workbench inserts after generation.
    fixed = {"D", "G"} if sources.get("G", {}).get("label") == _SETTLEMENT_FUNDS else set()
    index = "\n".join(
        f"- {key} {item['label']}" if key.startswith("C") or key in fixed
        else f"- {key} {item['label']} · {' '.join(item['text'].split())[:100]}"
        for key, item in sources.items())
    return (
        prompt + "\n\n## 草稿段落与依据标记\n"
        "保持规定的正文格式，用空行分隔段落。每个实质段落末另起一行写 "
        "[[basis:编号1,编号2]]，用实际支撑该段的编号。标记只写一次，不要另写结束标签。只标注直接相关的依据。"
        "仅作过渡、没有对应依据的段落省略标记。工作台会移除标记，对外正文不得解释编号。\n"
        + index
    )


def _completion_prose(content):
    """Drop only the model's title and system-owned budget before checking claims."""
    kept = []
    budget = False
    for line in content.splitlines():
        # Match an entire heading, never an incidental mention in the body.
        raw = _MARKER.sub("", line).strip()
        heading = re.match(r"^(#{1,6})\s+(.+)$", raw)
        if heading and heading[1] == "#" and not kept:
            continue
        title = heading[2] if heading else raw
        number = re.match(r"^(?:\*\*|__)?\d+[.)、]\s+", title)
        if heading or number or "**" in title or "__" in title:
            value = title.replace("[[review]]", "").strip("*_ :：")
            value = re.sub(r"^\d+[.)、]?\s*", "", value).strip("*_ :：")
            name = _REPORT_NAMES.get(value.casefold())
            if name:
                budget = name == "Budget Utilization"
                if not budget:
                    # Leave any conflict marker on retained sections for the usual guard.
                    kept.extend(("", "## " + name + (" [[review]]" if "[[review]]" in raw else ""), ""))
                continue
            if ((heading and (budget or len(heading[1]) <= 2)) or
                    (budget and number and title.rstrip(":：").endswith(("**", "__")))):
                raise ValueError("草稿待核对，结项报告章节与公开模板不一致")
        if not budget and (kept or line.strip()):
            kept.append(line)
    return "\n".join(kept).strip("\n")


def _completion_report(title, body, context):
    """Assemble the checked sections around trusted funding and decision paragraphs."""
    sections = {}
    current = "Committee Assessment"
    for line in body.splitlines():
        if line.startswith("## "):
            current = line[3:]
            if current not in _REPORT_HEADINGS:
                raise ValueError("草稿待核对，结项报告章节与公开模板不一致")
        elif current != "Budget Utilization":
            sections.setdefault(current, []).append(line)
    if not any("".join(lines).strip() for lines in sections.values()):
        raise ValueError("草稿待核对，未生成结项报告正文")
    options = context["draft_situation"]["reply_options"]
    context["fixed_funding"] = execution_replies.settlement_balance(options, context.get("settlement_receipt"))
    name = reply_project_name(" ".join(title.split()))
    blocks = [f"# Spark Program | {name} Completion Report"]
    number = 0
    for heading in _REPORT_HEADINGS:
        prose = "\n".join(sections.get(heading, [])).strip()
        if heading == "Budget Utilization":
            prose = context["fixed_funding"]
        elif heading == "Committee Assessment":
            prose = "\n\n".join(filter(None, (context["fixed_decision"], prose)))
        if prose:
            number += 1
            blocks.extend((f"## {number}. {heading}", prose))
    return "\n\n".join(blocks)


def verify_assembled(formatted, context, resolution, project=""):
    """Recheck the application-visible output, even if a template supplied extra prose."""
    fixed = context["fixed_decision"].strip()
    if re.search(r"\[\[\s*/?\s*(?:reason|ask|suggestion|decision|thanks|closing|point|offer|arrangement)\b", formatted, re.I):
        raise ValueError("草稿待核对，正文仍有内部段落标记。")
    if not fixed or formatted.count(fixed) != 1:
        raise ValueError("草稿待核对，组装后未保留唯一的正式决定。")
    outside = formatted.replace(fixed, "", 1)
    if funding := context.get("fixed_funding"):
        outside = outside.replace(funding, "", 1)
    for part in _PARAGRAPH_BREAK.split(outside):
        decision_guard.validate_prose(part, context, resolution, project)


def finish_draft(plan, content, sources):
    """Strip internal markings and attach only exact, unambiguous paragraph matches."""
    if (plan.get("draft_context") or {}).get("approval"):
        from .approval_notice import render
        context = plan["draft_context"]
        resolution = (plan.get("draft_basis") or {}).get("resolution") or {}
        result = clean_basis_markers(render(plan, clean_basis_markers(content), sources))
        verify_assembled(result, context, resolution)
        return result
    context = plan.get("draft_context") or {}
    resolution = (plan.get("draft_basis") or {}).get("resolution") or {}
    closing = settlement.applicable(resolution)
    content = content.replace("\r\n", "\n").replace("\r", "\n")
    if closing and context.get("kind") == "report":
        content = _completion_prose(content)
    content = _postfix_paired_sources(content)
    writing = plan.get("writing")
    check_prose = reply_quality.applies(context, writing) and not closing
    if "[[review]]" in content:
        if (plan.get("draft_context") or {}).get("draft_situation", {}).get("recorded_decision"):
            raise ValueError("草稿待核对，生成内容存在冲突或公开范围不清，请核对周纪要")
        if writing:
            writing["warnings"].append("有冲突或公开范围不明，请核对原始意见")
        content = content.replace("[[review]]", "")
    rejection = plan.get("proposal_rejection") or {}
    pending = plan.get("proposal_pending", "")
    situation = context.get("draft_situation") or {}
    execution_line = context.get("fixed_decision", "")
    if closing and context.get("kind") == "reply":
        # Only the confirmed outcome and funds belong in the short notice.
        content = ""
    fixed_decision = execution_line or pending or rejection.get("decision", "")
    if execution_line:
        content = content.replace("[[decision_only]]", "")
    outcome = "拒绝" if rejection else "待定" if pending else ""
    if outcome:
        context["proposal_outcome"] = outcome
    elif "[[decision]]" in content:
        raise ValueError("草稿待核对，正文另含未确认的决议段。")
    if fixed_decision:
        lines = (execution_line,) if execution_line else tuple(rejection.values())
        if pending:
            content = _PENDING_HEADINGS.sub("", content)
            notices = (PROPOSAL_PENDING_FIRST, PROPOSAL_PENDING_AGAIN, PROPOSAL_PENDING_UNCERTAIN, PROPOSAL_PENDING_LEGACY)
            lines = (*notices, *(line.replace("**", "") for line in notices))
        patterns = [r"(?:\*\*)?" + r"\s+".join(map(re.escape, line.split())) + r"(?:\*\*)?"
                    for line in lines]
        if rejection:
            # Never wildcard across sentences: a submitted title can contain
            # punctuation and an unbounded match can swallow a whole reason.
            title = (plan.get("post") or {}).get("title")
            if title:
                patterns.extend(re.escape(line.replace("[project name]", title))
                                for line in (PROPOSAL_REJECTION_FIRST, PROPOSAL_REJECTION_DECISION))
        echoes = re.compile("|".join(patterns), re.I)
        blocks = []
        dropped = False
        for original in _PARAGRAPH_BREAK.split(content):
            if dropped and not _MARKER.sub("", original).strip():
                continue
            block = echoes.sub("", original)
            if pending:
                block = _PENDING_BOILERPLATE.sub("", block.lstrip())
            elif rejection:
                block = _REJECTION_REASON_LEAD.sub("", block.lstrip())
            if plan.get("rejection_reasons_only"):
                block = _check_sentences(block, writing)
            if block == original or _MARKER.sub("", block).strip():
                blocks.append(block)
                dropped = False
            else:
                dropped = True
        content = "\n\n".join(blocks)
    body_parts = []
    extras = {}
    has_basis = any(re.fullmatch(r"[NC]\d+", key) for key in sources)
    structured = False
    kept = []
    project = ""
    if execution_line:
        project = reply_project_name((plan.get("post") or {}).get("title") or resolution.get("project") or "")
    seen = {}
    citation_target = None
    collected = []
    for block in _PARAGRAPH_BREAK.split(content):
        special = re.match(r"^\s*\[\[(thanks|closing)\]\]\s*", block) if writing else None
        if special:
            block = block[special.end():]
        cited = dict.fromkeys(
            key.strip().upper() for marker in _MARKER.findall(block) for key in re.split("[,，、]", marker)
        )
        ids = [key for key in cited if key in sources]
        text = clean_basis_markers(block).strip("\n")
        if text.strip() and fixed_decision:
            if outcome:
                structured = structured or bool(proposal_prose.SECTION.search(text))
                text = proposal_prose.SECTION.sub("", text)
                text = proposal_prose.clean(text, outcome, fixed=fixed_decision)
                if rejection:
                    text = _REJECTION_REASON_LEAD.sub("", text)
                text = applicant_update.shape(text, context)
                ids = [k for k in ids if k != "D"]
                if context.get("applicant_revision", {}).get("thanks") and special and special[1] == "thanks":
                    # The verified revision replaces a generic or stale acknowledgement.
                    if re.fullmatch(r"(?:thank you|thanks) for (?:your (?:reply|revision|update)|"
                                    r"(?:revising|updating) (?:the|your) proposal)[.!]?", text, re.I):
                        text = ""
            elif execution_line:
                if check_prose:
                    text = reply_quality.without_echo(text, situation, project)
                if text and not closing:
                    decision_guard.validate_body(text, resolution)
                    text = execution_echo.clean(text, context, resolution)
            if not text.strip():
                citation_target = None
                continue
        if (check_prose or outcome) and text.strip():
            key = (special[1] if special else "", text.strip())
            if key in seen:
                citation_target = seen[key]
                citation_target.extend(ids)
                continue
            seen[key] = ids
        if text.strip():
            collected.append((text, ids, special[1] if special else ""))
            citation_target = ids
        elif ids and citation_target is not None:
            citation_target.extend(k for k in ids if not (outcome and k == "D"))

    if check_prose and execution_line:
        if context.get("clarification_body"):
            collected = clarification.shape(collected, context, sources)
        if any(reply_quality.has_review_echo(text, situation, project) for text, _, _ in collected):
            raise ValueError("草稿待核对，正文仍在重复本轮评审决定，请核对具体问题。")
    recommendations = set()
    for text, ids, special in collected:
        if outcome:
            # Verify each recommendation against the public meeting sources,
            # including closings. A citation to the applicant cannot authorize it.
            support = proposal_prose.check_referral(text, sources)
            if support:
                sentences = proposal_prose.referral_sentences(text)
                if text.strip() in recommendations:
                    continue
                recommendations.update(sentences)
                # Preserve other citations on paragraphs with facts or reasons.
                if sentences == [text.strip()] and re.match(
                        r"(?:we (?:suggest|recommend|encourage)|consider|please|建议|推荐|鼓励)", text, re.I):
                    ids[:] = support
                else:
                    ids[:] = list(dict.fromkeys([*support, *ids]))
        if special:
            extras[special] = text.strip()
        else:
            kept.append(text)
        body_parts.append((text, ids))
    clean_body = "\n\n".join(kept)
    if outcome:
        if structured and has_basis and not any(
                re.fullmatch(r"[NC]\d+", key) for _, keys, role in collected if not role for key in keys):
            raise ValueError("草稿待核对，评审正文未引用本轮决议备注或委员意见。")
        if not clean_body.strip() and (any(re.fullmatch(r"N\d+", k) for k in sources)
                                      or (writing or {}).get("candidates")):
            raise ValueError("草稿待核对，正文缺少独立的评审理由或具体问题。")
    if writing and writing["candidates"] and not clean_body.strip() and not extras:
        raise ValueError("未生成可用的委员评审正文，请核对意见后再生成")
    opening, ending = plan["opening"], plan["ending"]
    if extras.get("thanks"):
        opening = "\n\n".join(filter(None, (opening.split("\n\n")[0], extras["thanks"])))
    if extras.get("closing"):
        ending = extras["closing"]
    elif writing and re.search(r"(?i)(?:encourage|contribut|建议|贡献).{0,180}$", clean_body.strip()):
        ending = ""
    if fixed_decision:
        context["fixed_decision"] = fixed_decision
    if situation.get("recorded_decision") or pending or rejection:
        # Check generated prose before adding any trusted decision or signature.
        verified = {"decision": "待定" if pending else "拒绝"} if pending or rejection else resolution
        decision_guard.validate_body("\n".join([clean_body, *extras.values()]), verified)
    if check_prose and body_parts:
        reply_quality.inspect(body_parts, context, sources, writing)
    if execution_line and context.get("kind") == "report" and clean_body.startswith("# "):
        # Keep the Markdown title first without moving the decision into a generated section.
        opening, _, clean_body = clean_body.partition("\n")
        clean_body = clean_body.strip()
    if execution_replies.requires_explanation(situation) and not clean_body.strip():
        raise ValueError("草稿待核对，缺少本次决定的公开理由或核验材料")
    last = writing and writing["position"] == "last"
    if closing and context.get("kind") == "report":
        formatted = _completion_report(resolution.get("project") or plan["post"]["title"], clean_body, context)
    else:
        formatted = clean_basis_markers(format_reply(clean_body, opening, ending, plan["signature"],
                                                    fixed_decision=fixed_decision, decision_last=last))
        # Greetings or sign-offs removed during formatting aren't an explanation.
        if (check_prose and execution_line and execution_replies.requires_explanation(situation)
                and formatted == format_reply("", opening, ending, plan["signature"], fixed_decision=fixed_decision)):
            raise ValueError("草稿待核对，缺少本次决定的公开理由或核验材料")
    if fixed_decision:
        verify_assembled(formatted, context, resolution, project)
        if outcome:
            proposal_prose.check_referral(formatted, sources)
        if (outcome and clean_body and formatted == format_reply("", opening, ending, plan["signature"],
                                                                  fixed_decision=fixed_decision, decision_last=last)):
            raise ValueError("草稿待核对，去掉称呼和署名后未保留评审理由或问题。")
    if writing:
        context = (plan.get("draft_basis") or {}).get("draft_context", {})
        context.update(opening=opening, ending=ending)
        if len(writing["candidates"]) > 1:
            cited_users = {sources[key]["label"].split(" · ")[-1] for _, keys in body_parts
                           for key in keys if key.startswith("C")}
            missing = set(writing["candidates"]) - cited_users
            if missing:
                writing["warnings"].append("未标注以下意见的正文依据，请检查是否遗漏：" + "、".join(sorted(missing)))
    counts = Counter(part.strip() for part in _PARAGRAPH_BREAK.split(formatted))
    input_counts = Counter(part.strip() for part, _ in body_parts)
    paragraphs = [
        {"text": text.strip(), "source_ids": list(dict.fromkeys(ids))}
        for text, ids in body_parts
        if ids and counts[text.strip()] == 1 and input_counts[text.strip()] == 1
    ]
    thanks = (context.get("applicant_revision") or {}).get("thanks")
    if thanks and "F" in sources and counts[thanks] == 1 and not input_counts[thanks]:
        paragraphs.insert(0, {"text": thanks, "source_ids": ["F"]})
    if context.get("fixed_funding") and "G" in sources:
        paragraphs.insert(0, {"text": context["fixed_funding"], "source_ids": ["G"]})
    if fixed_decision:
        vote = "待定" if pending else "拒绝"
        decision_sources = ["D"] if "D" in sources else [
            key for key, source in sources.items()
            if key.startswith("C") and OPINION_GROUP.get(source["text"].splitlines()[0]) == vote
        ]
        if decision_sources:
            if "G" in sources:
                decision_sources.append("G")
            # The editor matches one paragraph at a time. Keep the whole notice
            # protected as a single block in the context and published ledger.
            paragraphs[:0] = [{"text": part, "source_ids": decision_sources}
                              for part in _PARAGRAPH_BREAK.split(fixed_decision) if part.strip()]
    used = {key for item in paragraphs for key in item["source_ids"]}
    basis = plan.get("draft_basis")
    if basis is not None:
        basis["paragraph_evidence"] = {
            "sources": {key: item for key, item in sources.items() if key in used},
            "paragraphs": paragraphs,
        }
    return formatted
