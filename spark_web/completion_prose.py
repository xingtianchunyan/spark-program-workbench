"""Controlled wording for short completion notices, independent of the ledger."""
import re

from .committee_writing import public_text

# Match only prefixes emitted by execution_replies.completion_notice. Everything
# after the prefix (including project, scope and receipt) remains byte-for-byte.
_OPENINGS = (
    ("The committee has completed its final review. We have approved the completion of ",
     "Following its final review, the committee has approved the completion of "),
    ("The committee has completed its final review. Congratulations on the successful completion of ",
     "The committee has concluded its final review. Congratulations on the successful completion of "),
    ("We have approved the completion of ", "The committee has approved the completion of "),
    ("委员会已完成最终评审，同意按已验收的部分为", "经最终评审，委员会同意按已验收的部分为"),
    ("委员会已完成最终评审，恭喜", "最终评审已完成，委员会祝贺"),
    ("委员会已同意按已验收的部分为", "委员会同意按已验收的部分为"),
)


def equivalents(fixed: str) -> tuple[str, ...]:
    """Offer a reversible alternative to a short notice, never free-form edits."""
    for original, alternate in _OPENINGS:
        for old, new in ((original, alternate), (alternate, original)):
            if fixed.startswith(old):
                return (new + fixed[len(old):],)
    return ()


# A historical note may contain a *requirement* even though the timing
# selector didn't exist. Recognise a small set of complete instructions, not
# a keyword anywhere in an opinion, checklist, or quoted example.
_ITEM = (r"(?:修正|补正|更正|修改|更新)(?:报告中)?(?P<item>H[1-9][0-9]{0,2})的?"
         r"(?:验收结论|验收记录|结论|记录|(?P<limits>测试(?:环境|条件)(?:和|与|及)局限(?:性)?))?")
_SPENDING = (r"(?:(?:补充|补齐|列出|提供)(?:项目)?(?:资金|经费)使用明细|"
             r"(?:列明|列出|补充)(?:资助|经费|资金)用途和每项金额)")
_TASKS = re.compile(
    rf"(?:委员会)?(?P<required>要求|请|须|需|必须)?(?:申请人)?(?:在?结项后)?"
    rf"(?:(?:{_ITEM}|(?:修正|补正|更正|修改)(?:结项)?报告)(?:[，,]?并且?(?={_SPENDING}))?)?"
    rf"(?P<spending>{_SPENDING})?")
_SENTENCE = re.compile(r"[。；;\n]|(?<=[.!?])\s+")
_PRIOR = r"(?:交齐|补|修正|提交|更正|修改|纠正|完善)"
_OUTCOME = r"(?:付(?:款|清)?|拨款|发放|尾款|支付|结项|放款)"
_PREREQUISITE = re.compile(
    rf"{_PRIOR}.{{0,60}}?(?:后|才|再|方可|然后|才能)[，, ]*(?:再|才能|才|方可|予以|批准|安排|决定|是否){{0,3}}{_OUTCOME}"
    rf"|(?:不|未){_PRIOR}.{{0,25}}?(?:不|不能|不予|不得|无法){_OUTCOME}"
    rf"|{_OUTCOME}(?:之?前|取决于|须等|需等).{{0,28}}?(?:{_PRIOR}|报告)"
    rf"|(?:{_PRIOR}|报告).{{0,24}}?(?<!不)(?<!非)(?:是|作为|(?<!作)为){_OUTCOME}的?(?:前提|条件)"
    r"|\b(?:payment|disbursement|closure|completion|paid|disbursed|pay)\b.{0,24}\b(?:after|once|subject to|conditional on|requires?)\b"
    r"|\b(?:before|prior to)\s+(?:(?:the|final) )*(?:payment|disbursement|closure|completion|paying)\b"
    r"|\b(?:once|after)\b.{0,70}\b(?:pay|paid|payment|disburse|disbursed)\b"
    r"|\b(?:report|revision|corrections?)\b.{0,24}\b(?:prerequisite|condition) (?:of|for) (?:final )?payment\b", re.I)


def validate_timing(text):
    """Do not turn a possible prerequisite into a post-completion request."""
    for clause in _SENTENCE.split(text):
        if _PREREQUISITE.search(clause):
            raise ValueError("请核对结项与付款条件。若须先补件，请改选「待补充说明」。"
                             "若已结项，请明确选择「结项后补正报告」，并单独填写后续要求。")


def _tasks(text, *, explicit):
    for sentence in _SENTENCE.split(text):
        clause = re.sub(r"\s+", "", sentence).rstrip(".")
        # Some minutes record a recommendation about scope and a separate
        # mandatory instruction. The recommendation itself is not an order.
        clause = re.sub(r"^(?:建议)?仅?(?:认可|接受|通过)[\u4e00-\u9fff]{1,20}[，,](?=(?:委员会)?要求)", "", clause)
        task = _TASKS.fullmatch(clause)
        if task and (explicit or task["required"]) and (task["item"] or task["spending"] or "报告" in clause):
            yield task



# A passed final review may still require verification before the transfer.
# Accept a single, public instruction. Never infer a prerequisite from a test
# result, a note about a previous payment, or a proposed condition.
_RELEASE_TIMING = re.compile(
    r"后(?:再|方可|才可|才能|才|将|启动|开始|尽快){0,3}(?:发放|支付|拨付|打款|放款|启动尾款)"
    r"|(?:尾款|付款|拨款)(?:发放|支付)?前|(?:支付|发放|拨付)尾款前"
    r"|\b(?:before (?:the )?final payment|(?:payment|funds?) (?:only )?(?:once|after|when))\b", re.I)
_RELEASE_INSTRUCTION = re.compile(
    r"请(?:先)?(?:将|把)?(?:提交|上传|补齐|补充|同步|更新|提供|[\w ]{1,60}(?:同步|更新|上传))"
    r"[\w ]{1,80}[，,](?:经)?委员会(?:核实|确认|核验)后(?:再|方可|才能|才)(?:发放|支付|拨付)"
    r"(?:尾款|剩余(?:资助|款项|资金))[。.]?"
    r"|Please (?:upload|provide|submit|update|sync) [\w ]{1,120} before (?:the )?final payment[.]?", re.I)


def release_condition(row, *, zh):
    if row.get("decision") != "通过并结项":
        return ""
    conditions = {line.strip() for field in ("follow_up", "checklist")
                  for line in public_text(row.get(field) or "").splitlines() if _RELEASE_TIMING.search(line)}
    if not conditions:
        return ""
    line = next(iter(conditions))
    if (len(conditions) != 1 or not _RELEASE_INSTRUCTION.fullmatch(line)
            or re.search(r"不|未|无须|无需|是否|建议|例如|假设|如果|可能|付款|打款|退款|批准|已付|转账|关闭|终止"
                         r"|美元|USD|0x[0-9a-f]{8,}|\d\s*CKB|\b(?:if|not|never|no|whether|paid|approved)\b",
                         line, re.I)):
        raise ValueError("请核对尾款发放条件，单独填写已确认的公开请求和发放前提。")
    if zh != line.startswith("请"):
        raise ValueError("请使用与结项通知相同的语言填写尾款发放条件。")
    return line


def correction_required(row):
    if row.get("decision") != "部分通过并结项":
        return False
    note = public_text(row.get("note") or "")
    follow_up = public_text(row.get("follow_up") or "")
    validate_timing(note)
    validate_timing(follow_up)
    timing = row.get("settlement_condition")
    if timing == "after":
        if not follow_up or re.match(r"^(?:建议|可选|无需|不必|暂不|是否|如需|如有|如能|可以)", follow_up):
            raise ValueError("请在后续要求中明确填写已确认的结项后报告补正事项")
        return True
    required = any(_tasks(note, explicit=False)) or any(_tasks(follow_up, explicit=False))
    if timing == "before" or (timing == "none" and required):
        raise ValueError("请核对补件时间，确认是否需要结项后补正报告")
    return required


def requires_regeneration(resolution, fixed):
    """Old notices with a blanket waiver need the original decision re-rendered."""
    try:
        return correction_required(resolution) and not (
            "Please submit the report corrections after closure." in fixed or "请在结项后补正报告。" in fixed)
    except ValueError:
        return True


def repair_options(resolution, fixed):
    """Upgrade only the old blanket waiver on explicit operator selection."""
    try:
        if not correction_required(resolution) or not equivalents(fixed):
            return ()
    except ValueError:
        return ()
    for old, new in (
        ("No further work is required. The unapproved balance of the grant will not be disbursed.",
         "No further development is required. The unapproved balance of the grant will not be disbursed. "
         "Please submit the report corrections after closure."),
        ("未完成的部分无需继续交付，未获批准的剩余资助不再发放。",
         "无需继续开发，未获批准的剩余资助不再发放。请在结项后补正报告。"),
    ):
        if fixed.partition("\n\n")[0].endswith(old) and fixed.count(old) == 1:
            return (fixed.replace(old, new, 1),)
    return ()


def short_content(row, sources, *, zh):
    """Use reviewed public instructions only. Never splice raw text into a reply."""
    if not correction_required(row):
        return ""
    explicit = row.get("settlement_condition") == "after"
    tasks = {}
    # Evidence indexing splits at commas and can lose a qualifier such as
    # "if needed". Always parse the original public field, then locate its ID.
    fields = (("T", "follow_up"),) if explicit else (("N", "note"), ("T", "follow_up"))
    for prefix, field in fields:
        for task in _tasks(public_text(row.get(field) or ""), explicit=explicit):
            key = next((k for k, v in sources.items() if re.fullmatch(prefix + r"\d+", k)
                        and task[0] in re.sub(r"\s+", "", v["text"])), None)
            if not key:
                continue
            if item := task["item"]:
                if task["limits"]:
                    tasks.setdefault(f"修正 {item} 的测试条件和局限说明" if zh else
                                     f"clarify the testing conditions and limitations for {item}", key)
                else:
                    tasks.setdefault(f"修正 {item} 的验收结论" if zh else f"revise the assessment of {item}", key)
            if task["spending"] and "每项金额" in task["spending"]:
                tasks.setdefault("列明资助用途和每项金额" if zh else
                                 "list each use of the grant and the amount spent", key)
            elif task["spending"]:
                tasks.setdefault("补充资金使用明细" if zh else "include a breakdown of how the funds were used", key)
    if not tasks:
        return ""
    detail = "请在报告中" + "，并".join(tasks) + "。" if zh else "In the report, please " + " and ".join(tasks) + "."
    return detail + "\n[[basis:" + ",".join(dict.fromkeys(tasks.values())) + "]]"
