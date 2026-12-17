"""Reconcile a committee-recorded final transfer with the frozen decision.

This checks the committee's record, not on-chain execution. A receipt never
creates an authorization or changes the amount calculated from the grant.
"""
from decimal import Decimal, localcontext
import re
import unicodedata

from .committee_writing import public_text
from .execution_scenes import SETTLEMENT

FIELDS = ("settlement_status", "settlement_tx", "settlement_ckb")
_HASH = r"0x[0-9a-f]{64}"
_TX = re.compile(r"(?:https://explorer\.nervos\.org/(?:(?:en|zh|zh-CN)/)?transaction/)?(" + _HASH + r")/?", re.I)
_AMOUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,21})(?:\.[0-9]{1,8})?"
_CKB = re.compile(r"(?<![\d.,+$-])(" + _AMOUNT + r")\s*CKB(?![a-z])", re.I)
_PERCENT = re.compile(r"(?<![\d.+-])([0-9]{1,3}(?:\.[0-9]+)?)\s*%")
_PAID = re.compile(
    r"已(?:经)?(?:完成|成功|全额|全部|实际)?(?:拨付|发放|支付|打款|拨款|转账|汇出|转出|付清|付(?!款申请|出|诸))"
    r"|(?:拨付|发放|支付|打款|转账)(?:完成|完毕|成功)"
    r"|\b(?:has been|have been|was|were|we have|we|already)\s+(?:fully |already )?(?:paid|disbursed|transferred|sent)\b", re.I)
_FINAL = re.compile(r"尾款|结项款|剩余(?:拨款|资助|款项|资金|部分|金额)|余款|\b(?:final|remaining) (?:payment|grant|balance|installment|funds)\b", re.I)
_UNCERTAIN = re.compile(
    r"未(?:实际|完成|曾|能|经|确认|全部|完全)?(?:付款|支付|拨付|发放|打款|拨款|转账|到账|核实)"
    r"|待(?:支付|发放|转账|付款|核实|确认)|尚未|并非|未必|没有|不是|是否|如(?:果)?已|假设|示例|据称|声称|自称"
    r"|申请人(?:说|称|表示|反馈)|据申请人|测试网|测试交易|\b(?:reportedly|testnet|applicant says)\b"
    r"|失败|撤回|退回|未结项|不(?:同意|予)结项|暂缓|[?？]|\b(?:not|never|pending|failed|if|example|unconfirmed|reversed)\b", re.I)
_OTHER = re.compile(r"首款|首笔|首期|中期款|此前|上次|以往|之前|\b(?:previous|first|earlier|prior)\b", re.I)
_MONEY = re.compile(r"\d\s*(?:%|ckb|usd|美元)|[$]\s*\d|尾款|交易(?:链接|哈希)|拨付|发放|拨款|"
                    r"\b(?:paid|disbursed|payment|transaction|transfer)\b|0x[a-f0-9]{8,}|explorer\.nervos\.org", re.I)
_SPLIT = re.compile(r"[。；;\n]|(?<=[.!?])\s+|，|,(?![0-9])")


def applicable(row):
    return bool(row and row.get("review_scene") == "final" and row.get("decision") in SETTLEMENT)


def public_evidence(note):
    """Only give the report writer non-financial parts of the public note."""
    return "\n".join(part.strip() for part in _SPLIT.split(public_text(note))
                     if part.strip() and not (_MONEY.search(part) or _PAID.search(part)))


def _transaction(value):
    match = _TX.fullmatch(value.strip())
    if not match:
        raise ValueError("请填写完整的尾款交易哈希（0x 加 64 位）或 Nervos 主网浏览器交易链接")
    return match[1].lower()


def _note_hashes(text):
    # An embedded hash in an arbitrary URL is not a transaction reference.
    hashes = set()
    for url in re.findall(r"(?i)https?://[^\s<>()\[\]，。；]+", text):
        if "0x" in url.lower() or "explorer.nervos.org" in url.lower():
            hashes.add(_transaction(url.rstrip(".,;")))
    for tx in re.findall(r"(?i)(?<![a-z0-9])0x[a-z0-9]+", text):
        hashes.add(_transaction(tx))
    return hashes


def _percentage(amount, total, marks):
    # Whole-CKB installments can leave a rounding residue at final settlement.
    # Never relax the amount check. A rounded percentage must be marked approximate.
    with localcontext() as ctx:
        ctx.prec = 64
        whole = Decimal(total)
        exact = amount * 100 / whole
        for mark in marks:
            pct = Decimal(mark)
            if not 0 < pct <= 100 or abs(amount - whole * pct / 100) >= 1 or abs(pct - exact) > Decimal("0.01"):
                raise ValueError("尾款比例与立项总额不符，请核对本次实付 CKB 及占立项总额的比例")
        if exact == exact.quantize(Decimal("0.01")):
            return format(exact.normalize(), "f") + "%"
        if len(marks) == 1:
            return format(Decimal(next(iter(marks))).normalize(), "f") + "%"
        return ""


def receipt(row):
    """Return one unambiguous receipt, or {} for an approval without payment."""
    if not applicable(row):
        return {}
    status, tx, actual = (str(row.get(k) or "").strip() for k in FIELDS)
    if status not in ("", "paid", "approved") or (status != "paid" and (tx or actual)):
        raise ValueError("请核对尾款状态，只有已发放的尾款可填写交易凭证")
    raw = public_text(str(row.get("note") or "")).replace("，", "， ")
    note = unicodedata.normalize("NFKC", raw).replace("*", "").replace("`", "")
    # Old minutes have no settlement fields. Never use a vote, third-party
    # statement, internal note, amount alone or link alone as proof of payment.
    claimed = bool(_PAID.search(note))
    if status == "approved" or (not status and not claimed):
        return {}
    if not status and _OTHER.search(note) and not _FINAL.search(note):
        return {}
    amounts, hashes, marks = set(), set(), set()
    if status == "paid":
        hashes.add(_transaction(tx))
        if not re.fullmatch(_AMOUNT, actual):
            raise ValueError("请填写本次已发放的尾款数量（CKB），不要填累计金额")
        amounts.add(Decimal(actual.replace(",", "")))
    # Explicit fields can accompany technical notes ("测试失败" is not a
    # failed transfer). Still compare every transaction and CKB figure.
    if (not status or claimed or _FINAL.search(note) or _MONEY.search(note)) and (
            _UNCERTAIN.search(note) or (_OTHER.search(note) and not status)):
        raise ValueError("尾款付款记录存在歧义，请在纪要编辑中单独确认本次付款状态和交易")
    hashes.update(_note_hashes(note))
    amounts.update(Decimal(a.replace(",", "")) for a in _CKB.findall(note))
    marks.update(p for part in _SPLIT.split(note) if not re.search(r"覆盖率|通过率|完成度|coverage", part, re.I)
                 for p in _PERCENT.findall(part))
    if len(hashes) != 1 or len(amounts) != 1:
        raise ValueError("请在纪要编辑中核对本次实付 CKB 和唯一的完整尾款交易链接，或选择仅批准")
    from .execution_funds import calculate
    canonical = dict(row)
    canonical.setdefault("funding_action", "all" if row["decision"] == "通过并结项" else "approve")
    payout = calculate(canonical)
    amount = amounts.pop()
    if not payout or amount <= 0 or amount != Decimal(payout):
        raise ValueError("本次实付 CKB 与结项尾款不符，请核对尾款前已发放和已批准未付数量，勿重复计入本次付款")
    return dict(tx_hash=hashes.pop(), amount=payout, currency="CKB",
                percent=_percentage(amount, row["grant_ckb"], marks))


def recorded(row):
    """Read-only displays must remain usable when old evidence needs repair."""
    try:
        return receipt(row)
    except (ValueError, TypeError):
        return {}
