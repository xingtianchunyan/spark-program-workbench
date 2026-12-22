"""Read explicit committee notices published before structured funding records.

Callers establish the topic, publication and committee author. This parser never
uses a proposal, a rate, the post date or an installment percentage as a fact.
"""
import re
from decimal import Decimal

from . import settlement

_GRANT = re.compile(
    r"\b(?:spark program )?committee (?:has )?(?:conditionally )?approved "
    r"[^\n]{0,145}?\b(?:proposal|project|grant)\b|"
    r"委员会已(?:有条件)?(?:通过|批准)(?:立项|提案|《|本提案|该提案)", re.I)
_TOTAL = re.compile(
    r"\b(?:funding amount|(?:total |agreed )?grant (?:is|of)|(?:proposal|project) for)\b|"
    r"资助金额|资助总额|本次资助共|发放总量固定", re.I)
_INSTALLMENT = re.compile(
    r"\b(?P<part>first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|midterm|final)\s+"
    r"(?:installment|instalment|tranche|payment|disbursement)\b|"
    r"(?P<cn>首款|首期款?|首笔|首次|中期款|尾款|第[一二三四五六七八九1-9](?:笔|期|次))", re.I)
_DISBURSED = re.compile(
    r"\b(?:has been|was|have been|we have) (?:disbursed|paid)\b|"
    r"已(?:经)?(?:完成)?(?:发放|打款|付款|拨付|支付|拨款)", re.I)
_MULTISIG = re.compile(r"多签|multi[ -]?sig(?:nature)?", re.I)
_TX_CONTEXT = re.compile(
    r"\b(?:transaction(?: hash| id)?|tx(?:id| hash)?)\s*[:：]?\s*\[?0x|"
    r"交易(?:哈希|编号|链接)?\s*[:：]?\s*\[?0x|https://explorer\.nervos\.org/", re.I)
_USD = re.compile(
    r"(?<![\d.,+\-])([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,9})(\.\d{1,2})?"
    r"\s*(?:USD|美元)(?![a-z]|\s*(?:/|per\b))", re.I)
_QUOTES = re.compile(r"```.*?```|\[quote[^\]]*\].*?\[/quote\]|^\s*>[^\n]*", re.S | re.M | re.I)


def _plain(text):
    return _QUOTES.sub("", text).replace("*", "").replace("`", "").replace("\u00a0", " ")


def installment_name(part):
    """Use the same installment identifiers for applicants and payment notices."""
    if part["part"]:
        return part["part"].lower()
    cn = part["cn"]
    if cn in ("中期款", "尾款"):
        return "midterm" if cn == "中期款" else "final"
    digit = cn[1] if cn.startswith("第") else "一"
    index = int(digit) - 1 if digit.isdigit() else "一二三四五六七八九".index(digit)
    return ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth")[index]


def _disbursement(text):
    for clause in re.split(r"[。；;\n]|(?<=[.!?])\s+", text):
        part = _INSTALLMENT.search(clause)
        if (part and _DISBURSED.search(clause) and not _MULTISIG.search(clause)
                and not settlement._UNCERTAIN.search(clause)):
            return installment_name(part), clause
    return None


def payment_notice(body):
    """Recognize a disbursement announcement, independently of receipt validity."""
    return bool(_disbursement(_plain(body)))


def _values(amounts):
    return {Decimal(a.replace(",", "")) for a in amounts}


def extract(body):
    """Return compact facts only. A missing or ambiguous receipt remains a hint."""
    text = _plain(body)
    facts = {}
    # The approved amount and the CKB figure must be paired in the same
    # statement. A later installment is not the total grant.
    statements = re.split(r"[。；;\n]|(?<=[.!?])\s+", text)
    approval = any(_GRANT.search(s) and not settlement._UNCERTAIN.search(s) for s in statements)
    paired = any(_TOTAL.search(s) and _USD.search(s) and settlement._CKB.search(s)
                 and not _INSTALLMENT.search(s) and not settlement._UNCERTAIN.search(s) for s in statements)
    if approval:
        usd = _values(m[1] + (m[2] or "") for m in _USD.finditer(text))
        ckb = _values(settlement._CKB.findall(text))
        if paired and len(usd) == len(ckb) == 1 and min(usd) > 0 and min(ckb) > 0:
            facts["grant"] = [str(usd.pop()), format(ckb.pop(), "f")]
        elif usd or ckb:
            facts["warning"] = "立项通知的 USD 或 CKB 总额缺失或不唯一，请核对"
    disbursed = _disbursement(text)
    if disbursed:
        part, clause = disbursed
        amounts = _values(settlement._CKB.findall(clause))
        if (settlement._UNCERTAIN.search(text) or len(amounts) != 1 or min(amounts) <= 0
                or amounts != _values(settlement._CKB.findall(text)) or facts.get("grant")):
            facts["warning"] = "付款通知缺少唯一明确的本期实付 CKB 数量，请核对"
        else:
            amount = format(amounts.pop(), "f")
            try:
                hashes = settlement._note_hashes(text)
            except ValueError:
                hashes = set()
            if len(hashes) == 1 and _TX_CONTEXT.search(text):
                facts["payment"] = dict(amount=amount, tx_hash=hashes.pop(), part=part)
            else:
                facts["warning"] = f"付款通知提及 {amount} CKB，缺少唯一完整交易凭据，未计入实付"
    return facts
