"""USD/CKB quotes for new grant notices only. Payments never look up a new price."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import http.client
import json
import re
import secrets
import time
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_GECKO = ("https://api.coingecko.com/api/v3/simple/price?ids=nervos-network"
          "&vs_currencies=usd&include_last_updated_at=true&precision=full")
_PAPRIKA = "https://api.coinpaprika.com/v1/tickers/ckb-nervos-network"
_MAX_AGE = 600
_KEY = secrets.token_bytes(32)


def total_ckb(usd: str, rate: str) -> int:
    """Round the exact ratio of the displayed numbers to the nearest whole CKB."""
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", usd) or Decimal(usd) <= 0:
        raise ValueError("请核对批准金额（USD）")
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,12})?", rate) or Decimal(rate) <= 0:
        raise ValueError("请获取或填写有效的起草时 CKB 单价（USD/CKB）")
    # Use integer units at the finest supported scale, including exact halfway cases.
    units = int(Decimal(usd) * 10**12)
    price = int(Decimal(rate) * 10**12)
    total = (2 * units + price) // (2 * price)
    if total <= 0:
        raise ValueError("折算结果不足 1 CKB，请核对金额与单价")
    return total


def funding_text(usd: str, rate: str, zh: bool = False) -> str:
    total = total_ckb(usd, rate)
    if zh:
        return f"按起草时每枚 CKB {rate} 美元的参考价，本次获批的 {usd} 美元折合 {total:,} CKB。"
    return (f"At the time of drafting, the reference price is {rate} USD per CKB. "
            f"The approved grant of {usd} USD comes to {total:,} CKB.")


def _fresh(stamp):
    return type(stamp) is int and -60 <= time.time() - stamp <= _MAX_AGE


def fetch_quote():
    """Request only public CKB/USD market data. Never pass proposal or account details."""
    for name, url in (("CoinGecko", _GECKO), ("CoinPaprika", _PAPRIKA)):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "SparkProgramWorkbench/2",
                                                           "Accept": "application/json", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(request, timeout=3) as reply:
                data = json.loads(reply.read(65536), parse_float=Decimal)
            if name == "CoinGecko":
                item = data["nervos-network"]
                value, stamp = item["usd"], item["last_updated_at"]
            else:
                if data["id"] != "ckb-nervos-network" or data["symbol"] != "CKB":
                    continue
                updated = dt.datetime.fromisoformat(data["last_updated"].replace("Z", "+00:00"))
                if updated.tzinfo is None:
                    continue
                value, stamp = data["quotes"]["USD"]["price"], int(updated.timestamp())
            if not _fresh(stamp) or type(value) not in (Decimal, int):
                continue
            value = Decimal(value)
            if not value.is_finite() or not 0 < value < 10**9:
                continue
            price = value.quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
            if price > 0:
                return dict(rate=format(price.normalize(), "f"), source=name, as_of=stamp)
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError, OverflowError, InvalidOperation):
            continue
    return None


def _signature(rate, source, as_of):
    return hmac.new(_KEY, f"{rate}|{source}|{as_of}".encode(), hashlib.sha256).hexdigest()


def preview():
    """Allow confirmation of the exact quote displayed, even during a price move."""
    quote = fetch_quote()
    if not quote:
        return {"rate": "", "quote": None}
    return {"rate": quote["rate"], "quote": dict(quote, signature=_signature(**quote),
                                                expires_at=quote["as_of"] + _MAX_AGE)}


def confirmed(rate, quote):
    if quote is None:
        return "手动核对", int(time.time())
    if isinstance(quote, dict) and quote.get("rate") == rate:
        source, stamp = quote.get("source"), quote.get("as_of")
        token = quote.get("signature")
        if (source in ("CoinGecko", "CoinPaprika") and _fresh(stamp) and isinstance(token, str)
                and token.isascii() and hmac.compare_digest(token, _signature(rate, source, stamp))):
            return source, stamp
    raise ValueError("自动报价已过期或发生变更，请刷新报价后重新确认")
