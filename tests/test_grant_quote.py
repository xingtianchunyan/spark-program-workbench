import datetime as dt
import io
import json
import unittest
from unittest.mock import patch
from spark_web import grant_quote as fx


def payload(data):
    return io.BytesIO(json.dumps(data).encode())


class GrantQuoteTests(unittest.TestCase):
    def test_posted_price_and_total_are_consistent(self):
        for usd, price, expected in (("680", "0.001171", 580700), ("580", "0.000899", 645161),
                                     ("100.05", "0.02", 5003), ("1", "0.000000000001", 10**12)):
            self.assertEqual(fx.total_ckb(usd, price), expected)
            for zh in (True, False):
                notice = fx.funding_text(usd, price, zh)
                self.assertIn(price, notice)
                self.assertIn(f"{expected:,} CKB", notice)
        for bad in ("", "-1", "0", "1e-3", "inf", "NaN", "0.0000000000001", "10000"):
            with self.assertRaises(ValueError):
                fx.total_ckb("100", bad)

    @patch("time.time", return_value=1770000000)
    @patch("urllib.request.urlopen")
    def test_automatic_price_is_fresh_and_exactly_as_displayed(self, fetch, clock):
        fetch.return_value = payload({"nervos-network": {"usd": 0.0012345678945, "last_updated_at": 1769999981}})
        data = fx.preview()
        self.assertEqual(data["rate"], "0.00123457")
        quote = data["quote"]
        self.assertEqual(fx.confirmed(data["rate"], quote), ("CoinGecko", 1769999981))
        for bad in (dict(quote, rate="0.01"), dict(quote, as_of=1770000000), dict(quote, source="CoinPaprika")):
            with self.assertRaises(ValueError):
                fx.confirmed(bad["rate"], bad)
        clock.return_value += 610
        with self.assertRaises(ValueError):
            fx.confirmed(data["rate"], quote)
        self.assertEqual(fetch.call_count, 1)

    @patch("time.time", return_value=1770000000)
    @patch("urllib.request.urlopen")
    def test_invalid_or_stale_price_falls_back_to_fresh_usd_or_manual(self, fetch, _clock):
        backup = dict(id="ckb-nervos-network", symbol="CKB", quotes={"USD": {"price": 0.001171}},
                      last_updated=dt.datetime.fromtimestamp(1769999970, dt.timezone.utc).isoformat())
        for bad in ({"usd": 0.1, "last_updated_at": 1769999200}, {"usd": 0.0001},
                    {"usd": True, "last_updated_at": 1770000000}, {"usd": -1, "last_updated_at": 1770000000}):
            fetch.side_effect = [payload({"nervos-network":bad}),payload(backup)]
            self.assertEqual(fx.fetch_quote(),dict(rate="0.001171", source="CoinPaprika", as_of=1769999970))
        fetch.side_effect = [TimeoutError(), payload(dict(backup, symbol="BTC"))]
        self.assertEqual(fx.preview(), {"rate": "", "quote": None})
        fetch.side_effect = OSError()
        self.assertIsNone(fx.fetch_quote())
