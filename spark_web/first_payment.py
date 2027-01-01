"""Fill disbursement notices from explicit payment records."""

import re
from datetime import date
from decimal import Decimal

from . import settlement
from .chain import ADDRESS_RE, ChainError, decode_address


NAME = "首次打款通知"
GENERAL_NAME = "打款通知"
BODY = (
    "The first installment ({percent}%, {amount} CKB) has been disbursed.\n\n"
    "Project multi-signature wallet: `{wallet}`.\n\n"
    "Transaction hash [{tx_hash}](https://explorer.nervos.org/en/transaction/{tx_hash}).\n\n"
    "Please confirm receipt of the funds and we look forward to your first update."
)
_FIRST = re.compile(r"\b(?:first|1st)\s+(?:installment|payment|disbursement|tranche)\b|"
                    r"(?:首次|首笔|首期|第[一1](?:次|笔|期))\s*(?:资助|打款|付款|拨款|发放|已)", re.I)
_PAID = re.compile(r"\b(?:has been|was|have been)\s+(?:disbursed|transferred|sent|paid)\b|"
                   r"已(?:经)?(?:完成)?(?:发放|打款|拨款|拨付|付款|转账|转入|支付)", re.I)
_UNCONFIRMED = re.compile(r"未(?:能)?确认.{0,20}(?:打款|付款|转账|发放|拨付)|"
                          r"(?:尚未|还未|暂未).{0,15}(?:打款|付款|转账|发放|拨付)|"
                          r"\b(?:not yet|not been)\s+(?:disbursed|transferred|sent|paid)\b", re.I)
_PERCENT = re.compile(r"(?<![\d.-])(\d+(?:\.\d+)?)\s*[%％]")
_AMOUNT = re.compile(r"(?<![\d.,-])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,8})?)\s*CKB\b", re.I)
_HASH = re.compile(r"\b0x[0-9a-f]{64}\b", re.I)
_PAID_AMOUNT = re.compile(r"(?<![\d.,-])((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,8})?)"
                          r"\s*(CKB|USDI|USDT|USDC)\b", re.I)
_LATER_NAMES = {"二": "second", "三": "third", "四": "fourth", "五": "fifth", "六": "sixth",
                "七": "seventh", "八": "eighth", "九": "ninth", "中期款": "midterm", "尾款": "final",
                "最后一期款项": "final", "最后一笔款项": "final"}
_LATER_NAMES.update({str(number): name for number, name in enumerate(
    ("second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth"), 2)})
_ZH_INSTALLMENTS = {_LATER_NAMES[number]: f"第{number}笔资助" for number in "二三四五六七八九"}
_ZH_INSTALLMENTS.update(midterm="中期款", final="尾款")
_NUMBERED = re.compile(r"第([二三四五六七八九2-9])\s*(?:次|笔|期)|中期款|尾款|最后一[期笔]款项|"
                       r"\b(?:(second|third|fourth|fifth|sixth|seventh|eighth|ninth|final|midterm)|([2-9])(?:nd|rd|th))"
                       r"\s+(?:installment|payment|disbursement|tranche)\b", re.I)
_PAID_CLAUSES = re.compile(r"[。！？；\n]|(?<=[.!?;])\s+|(?<=[，,])\s*(?=第[二三四五六七八九2-9]|(?:the\s+)?(?:second|third|final)\s)", re.I)
_UPDATE_DATE = re.compile(r"(?im)^\s*(?:下次更新(?:日期|时间)|next update(?: date)?)\s*[：:]\s*"
                          r"(\d{4}-\d{2}-\d{2})\s*$")
_FIRST_LABEL = re.compile(r"首款|首笔款项|(?:首期|首笔|首次|第[一1](?:次|笔|期))\s*(?:支付|拨付|转账)")
_NOT_PAID = re.compile(
    r"计划(?!委员会)|拟(?:于|在|首|打款|付款|拨款|拨付|发放|支付|转账)|预计|准备|尚未|还未|未(?:能|经|曾|实际|完成)?"
    r"(?:确认|打款|付款|拨款|拨付|发放|支付|转账|付清|付|到账)|待(?:打款|付款|拨款|拨付|发放|支付|转账|核实|确认)"
    r"|是否|请问|吗|并非|并未|不是已|不确定|如果|假设|示例|失败|撤回|退回|取消|测试网|仅批准|待审批|仅供内部|[?？]"
    r"|(?:无法|不能|不|未能?)(?:确认|证明|代表|意味着|核实|核验)|(?:若|如|一旦)已|已拨付(?:完毕)?后才"
    r"|\b(?:planned|pending|proposed|failed|reversed|unconfirmed|not|never|testnet|example|if|will)\b", re.I)


class FirstPaymentError(ValueError):
    pass


class ConfirmFirstPayment(FirstPaymentError):
    def __init__(self, details):
        super().__init__("请核对首次打款记录，并确认款项已实际发放。")
        self.details = details


def _wording(note):
    return re.sub(r"https?://[^\s，。；？]+", "", note, flags=re.I)


def _uncertain(text):
    return _UNCONFIRMED.search(text) or _NOT_PAID.search(text)


def single_record(note, topic_id, confirmation=None):
    """Only the operator's own single-post input can prompt for a missing payment assertion."""
    if not (_FIRST.search(note) or _FIRST_LABEL.search(note)):
        if confirmation is not None:
            raise FirstPaymentError("首款材料已变化，请重新核对。")
        return None
    if _NUMBERED.search(note):
        raise FirstPaymentError("补充内容中包含多个期次，请单独填写本次首次打款记录。")
    wording = _wording(note)
    if (_uncertain(wording)
            or (not _PAID.search(wording) and re.search(r"批准|审批|同意拨款|\bapproved\b", wording, re.I))):
        raise FirstPaymentError("首款记录含计划、未付款或不确定信息。仅在实际打款后填写本次付款凭据。")
    payment = _parse(note, preview=True)
    if _PAID.search(wording) and payment["wallet"] and confirmation is None:
        return payment
    # A receipt link alone is not proof that a transfer succeeded. Bind the
    # explicit confirmation to the same project and re-parsed payment details.
    details = dict(topic_id=str(topic_id), **payment)
    if confirmation is None:
        raise ConfirmFirstPayment(details)
    if not isinstance(confirmation, dict) or confirmation.get("confirmed") is not True:
        raise FirstPaymentError("请先确认首款已实际发放。")
    wallet = confirmation.get("wallet")
    if (not isinstance(wallet, str) or not wallet.startswith("ckb1") or not ADDRESS_RE.fullmatch(wallet)):
        raise FirstPaymentError("请填写项目的完整 CKB 主网多签地址。")
    _check_wallet(wallet)
    if confirmation != dict(details, wallet=payment["wallet"] or wallet, confirmed=True):
        raise FirstPaymentError("项目、金额、比例、交易或多签地址已变化，请重新核对。")
    return dict(payment, wallet=wallet)


def facts(notes, *, required=False, manual=None) -> dict | None:
    scoped = [(note, _wording(note)) for note in notes if _FIRST.search(note) and not _NUMBERED.search(note)]
    candidates = [note for note, text in scoped if _PAID.search(text) and not _uncertain(text)]
    if not candidates and not manual:
        if required:
            raise FirstPaymentError("请明确记录本次是已完成的首次打款，并附上比例、CKB 金额、多签地址和交易哈希。")
        return None
    if any(_uncertain(text) for _, text in scoped):
        raise FirstPaymentError("首次打款材料互相冲突，请核对是否已实际发放。")
    parsed = ([manual] if manual else []) + [_parse(note) for note in candidates]
    if any(fields != parsed[0] for fields in parsed[1:]):
        raise FirstPaymentError("首次打款材料互相冲突，请核对后再生成。")
    return parsed[0]


def _parse(note: str, *, preview=False) -> dict:
    percent = _one((Decimal(value) for value in _PERCENT.findall(note)), "比例")
    if preview and any(unit.upper() != "CKB" for _, unit in _PAID_AMOUNT.findall(note)):
        raise FirstPaymentError("请单独填写本次首款的实际 CKB 金额。")
    amount = _one((Decimal(value.replace(",", "")) for value in _AMOUNT.findall(note)), "CKB 金额")
    if not 0 < percent <= 100 or amount <= 0:
        raise FirstPaymentError("首次打款比例或 CKB 金额无效。")
    wallet = _one(ADDRESS_RE.findall(note), "主网多签地址", optional=preview) or ""
    if wallet:
        if not wallet.startswith("ckb1"):
            raise FirstPaymentError("请使用项目的 CKB 主网多签地址。")
        _check_wallet(wallet)
    if preview and not wallet and re.search(r"(?:ckb|ckt)1[a-z0-9]+", note, re.I):
        raise FirstPaymentError("请核对补充内容中的 CKB 主网多签地址。")
    try:
        hashes = settlement._note_hashes(note)
    except ValueError as exc:
        raise FirstPaymentError("请提供完整的首款交易哈希（0x 加 64 位）或 Nervos 主网交易链接。") from exc
    tx_hash = _one(hashes, "交易哈希")
    return {"percent": _number(percent), "amount": _number(amount, ",f"), "currency": "CKB",
            "wallet": wallet, "tx_hash": tx_hash, "first": True}


def _one(values, label, *, optional=False):
    unique = set(values)
    if not unique and optional:
        return None
    if len(unique) != 1:
        raise FirstPaymentError(f"打款材料中的{label}缺失或有多项，请在同一条记录中写清本次付款。")
    return unique.pop()


def _number(value, spec="f"):
    text = format(value, spec)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _check_wallet(wallet: str) -> None:
    try:
        decode_address(wallet)
    except ChainError as exc:
        raise FirstPaymentError("打款材料的 CKB 地址校验未通过。") from exc


def _installments(text):
    return {m[2].lower() if m[2] else _LATER_NAMES[m[1] or m[3] or m[0]] for m in _NUMBERED.finditer(text)}


def later_facts(notes, *, required=False) -> dict | None:
    records = []
    uncertain = set()
    for note in notes:
        wording = _wording(note)
        if _uncertain(wording):
            uncertain.update(_installments(wording))
            continue
        paid = (clause for clause in _PAID_CLAUSES.split(wording) if _PAID.search(clause))
        numbered = {label for clause in paid for label in _installments(clause)}
        if not numbered or _FIRST.search(wording):
            continue
        installment = _one(numbered, "期次")
        amount, currency = _one(
            ((Decimal(amount.replace(",", "")), currency.upper()) for amount, currency in _PAID_AMOUNT.findall(note)),
            "实际金额与币种")
        if amount <= 0 or (currency != "CKB" and "https://explorer.nervos.org/" not in note):
            raise FirstPaymentError("请核对实际付款金额；非 CKB 币种请提供 Nervos Explorer 交易链接。")
        percent = _one((Decimal(value) for value in _PERCENT.findall(note)), "比例", optional=True)
        if percent is not None and not 0 < percent <= 100:
            raise FirstPaymentError("打款比例必须在 0% 和 100% 之间（可为 100%）。")
        wallet = _one(ADDRESS_RE.findall(note), "收款地址", optional=True) or ""
        if wallet:
            if not wallet.startswith("ckb1"):
                raise FirstPaymentError("请核对主网收款地址。")
            _check_wallet(wallet)
        tx_hash = _one((value.lower() for value in _HASH.findall(note)), "交易哈希")
        update = _one(_UPDATE_DATE.findall(note), "下次更新日期", optional=True) or ""
        if update:
            try:
                date.fromisoformat(update)
            except ValueError as exc:
                raise FirstPaymentError("下次更新日期无效。") from exc
        records.append({"installment": installment, "amount": _number(amount, ",f"), "currency": currency,
                        "percent": "" if percent is None else _number(percent), "wallet": wallet, "tx_hash": tx_hash,
                        "update_date": update, "first": False})
    if records and (records[0]["installment"] in uncertain or any(record != records[0] for record in records[1:])):
        raise FirstPaymentError("打款材料互相冲突，请核对本次交易。")
    if records:
        return records[0]
    if required:
        raise FirstPaymentError("请明确本次已打款的期次，并在同一条记录中提供实际金额、币种和交易哈希。")
    return None


def later_body(payment: dict, language: str = "en") -> str:
    if language == "zh":
        label = _ZH_INSTALLMENTS.get(payment.get("installment"))
        if not label or payment.get("first"):
            raise FirstPaymentError("请核对后续打款通知的期次。")
        ratio = "，{percent}%" if payment["percent"] else ""
        paragraphs = [
            f"{label}（{{amount}} {{currency}}{ratio}）已发放。",
            "收款地址：`{wallet}`。" if payment["wallet"] else "",
            "交易哈希：[{tx_hash}](https://explorer.nervos.org/en/transaction/{tx_hash})。",
            "请及时查收。",
            "下次更新日期：{update_date}" if payment["update_date"] else "",
        ]
        return format_body("\n\n".join(filter(None, paragraphs)), payment)
    ratio = f", {payment['percent']}%" if payment["percent"] else ""
    paragraphs = [
        f"The {{installment}} installment ({{amount}} {{currency}}{ratio}) has been disbursed.",
        "Recipient wallet address: `{wallet}`." if payment["wallet"] else "",
        "Transaction hash [{tx_hash}](https://explorer.nervos.org/en/transaction/{tx_hash}).",
        "Please confirm receipt." + (" We look forward to your next progress update on {update_date}."
                                      if payment["update_date"] else ""),
    ]
    return format_body("\n\n".join(filter(None, paragraphs)), payment)


def greeting(username: str, language: str = "en") -> str:
    username = username.strip().removeprefix("@")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", username):
        raise FirstPaymentError("原帖缺少有效的申请人 Talk 用户名。")
    opening = f"Hi [@{username}](https://talk.nervos.org/u/{username})"
    return opening if language == "zh" else opening + ","


def format_body(pattern: str, payment: dict) -> str:
    paragraphs = []
    try:
        for segment in pattern.split("\n\n"):
            paragraph = segment.format_map(payment)
            if paragraph != segment:
                paragraph += "\n[[basis:PAY]]"
            paragraphs.append(paragraph)
    except (AttributeError, IndexError, KeyError, ValueError) as exc:
        raise FirstPaymentError("首次打款模板字段无效，请核对比例、金额、多签地址和交易哈希占位符。") from exc
    return "\n\n".join(paragraphs)
