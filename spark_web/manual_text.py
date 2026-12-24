"""Human-authored review copy. Never derive a decision or payment from editor text."""
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP

from . import decision_guard, execution_funds


class ConfirmationRequired(ValueError):
    def __init__(self, original, prompt):
        super().__init__(str(original))
        self.prompt = prompt


NOTICE = "人工全文稿 · 请核对正文与原决议、资金记录是否一致"
_APPROX = re.compile(r"(?:约(?:为)?|大约|≈|~|approximately|roughly|about|approx\.?)\s*$")
_HISTORY = re.compile(
    r"(?:already |previously |earlier )(?:paid|disbursed|released|transferred)\b"
    r"|(?:已|此前已|先前已)(?:支付|发放|付|拨付|拨款)")
_TOTAL = re.compile(r"(?:final funding amount|total (?:award|approved funding|approved amount)|"
                    r"累计核定(?:金额)?|最终核定(?:总额|金额)?)\s*(?:of|is|为|[:：])?\s*$")
_PAYOUT = re.compile(r"(?:remaining amount|final payment|final installment|本次补发|本次批准|应付尾款)"
                     r"\s*(?:of|is|为|[:：])?\s*$")


def _funds(row):
    """Display the original allocation, previous payments and incremental award separately."""
    usd, ckb = execution_funds._totals(row)
    paid, reserved = execution_funds._balances(row)
    payout = execution_funds._units(execution_funds.calculate(row), "本次拨款")

    def dollars(amount):
        return Decimal((amount * usd * 2 + ckb) // (2 * ckb)) / 100

    result = {"立项": ckb, "此前已付": paid}
    if reserved:
        result["此前已批未付"] = reserved
    result["本次批准"] = payout
    result["累计核定"] = paid + reserved + payout
    if ckb > result["累计核定"]:
        result["未批准余额"] = ckb - result["累计核定"]
    return {name: (dollars(value), Decimal(execution_funds._ckb(value))) for name, value in result.items()}


def _label(part, match):
    # Use only adjacent, explicit labels. Do not assign an entire sentence to
    # one amount, as a deduction and a new payment can share a sentence.
    prefix = part[max(0, match.start() - 60):match.start()]
    suffix = part[match.end():match.end() + 40].lstrip()
    if _HISTORY.match(suffix) or re.search(r"(?:already |previously |此前|已)(?:paid|disbursed|已?付|支付|发放)\s*(?:of|为|:)?\s*$", prefix):
        return "此前已付"
    if _TOTAL.search(prefix):
        return "累计核定"
    if _PAYOUT.search(prefix):
        return "本次批准"
    return None


def _check_money(text, facts):
    # This check never rewrites the original, including precision, Markdown or whitespace.
    # A rounded CKB figure is for display only and must be identified as approximate.
    amounts = set(facts.values())
    paid = facts["此前已付"]
    for part in decision_guard._PART.split(text):
        previous = False
        for match in decision_guard._MONEY.finditer(part):
            prefix, raw, unit = match.groups()
            if not (unit or prefix) or unit in ("%", "percent"):
                continue
            value = Decimal(raw.replace(",", ""))
            index = int(unit == "ckb")
            if unit in ("usdi", "usdc", "usdt") or (index and prefix):
                raise ValueError("正文币种与原决议不符，请核对后保存。")
            approximate = index and _APPROX.search(part[max(0, match.start()-30):match.start()])

            def matches(number):
                if approximate:
                    return number.quantize(Decimal(1).scaleb(value.as_tuple().exponent), rounding=ROUND_HALF_UP) == value
                return number == value

            if not any(matches(pair[index]) for pair in amounts):
                raise ValueError(f"正文中的 {match[0].strip()} 与原决议的资金记录不符，请核对后保存。")
            label = _label(part, match)
            if label and not matches(facts[label][index]):
                raise ValueError(f"请核对「{label}」金额，原记录为 {facts[label][0]:,} USD / {facts[label][1]:,} CKB。")
            if paid[index] and matches(paid[index]):
                previous = True
        if previous:
            part = _HISTORY.sub(" ", part)
        if decision_guard._TRANSFER.search(part):
            raise ValueError("请区分此前已付和本次批准。尾款已支付时，请先核对付款凭据。")


def confirmation(document, content, *, replace=False):
    """Offer a separate save only when a protected wording check rejected a human edit."""
    basis = document["basis"]
    context = basis.get("draft_context") or {}
    row = basis.get("resolution") or {}
    before = document["draft_content"]
    if (context.get("settlement_receipt") or (context.get("materials") or {}).get("payment")
            or (context.get("approval") or {}).get("confirmed") or row.get("settlement_tx")
            or re.search(r"0x[0-9a-f]{64}", before + "\n" + content, re.I)):
        return None
    # Changing numbers alone is a correction of terms, not a new wording.
    if re.sub(r"\d+", "#", before) == re.sub(r"\d+", "#", content):
        return None
    lines = []
    decision = row.get("decision") or (context.get("draft_situation") or {}).get("recorded_decision")
    if decision:
        lines.append("原决议　" + str(decision))
    text = unicodedata.normalize("NFKC", content).lower().translate(decision_guard._MARKUP)
    if row.get("funding_action") in ("approve", "all") and row.get("grant_ckb"):
        facts = _funds(row)
        _check_money(text, facts)
        lines.extend(f"{label}　{usd:,} USD / {ckb:,} CKB" for label, (usd, ckb) in facts.items())
    else:
        if decision_guard._TRANSFER.search(text):
            return None
        if row.get("budget"):
            lines.append(f"原决议金额或比例　{row['budget']}")
    lines.append("请核对全文与原决议一致。只保存正文，不更改决议、付款记录或发布状态。")
    if replace:
        lines.append("旧稿及批注将归档，新正文进入待审阅。")
    elif any(not c.get("deleted_at") for c in document.get("comments", [])):
        lines.append("批注会保留，无法匹配的原句将取消定位。")
    return "\n".join(lines)
