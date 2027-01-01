"""Offline rendering tests. Public transaction values, synthetic identifiers."""
import os
from pathlib import Path
import unittest

from tools.treasury_html import render


def example():
    project = dict(name="CellCat", wallet="wallet-A", amount="645,200 CKB", refund="",
                   balance_ckb="516167.99997659", action="新增", old="")
    tx = dict(tx_hash="0x" + "a" * 64, day="2026-11-06", direction="in", amount="893,064.788 CKB",
              purpose="兑换到账", action="改金额", old="893,064 CKB")
    total = dict(ckb="645200", usdi="0")
    return dict(schema="sample", source="对照表", block_ceiling=21369711,
                summary=dict(funding=total, refund=dict(ckb="0", usdi="0"), net=total,
                             balance_ckb="322329.73729235", unmapped_wallets=0),
                projects=[project], transactions=[tx], exceptions=[])


class Checklist(unittest.TestCase):
    def test_values_actions_and_escaping(self):
        report = example()
        malicious = '</script><img src=x onerror="alert(1)">'
        report.update(source=malicious, exceptions=[malicious])
        report["projects"][0]["name"] = malicious
        report["transactions"][0]["purpose"] = malicious
        text = render(report)
        self.assertNotIn(malicious, text)
        self.assertEqual(text.count("&lt;/script&gt;&lt;img"), 4)
        for part in ('data-kind="new"', 'data-kind="edit"', '322,329.73729235 CKB', '0 USDI',
                     '893,064.788 CKB', '893,064 CKB', '存款 / Deposit', '516167.99997659'):
            self.assertIn(part, text)

    def test_missing_coverage_never_shows_zero(self):
        report = example()
        report["summary"].update(funding=None, refund=None, net=None, unmapped_wallets=2)
        text = render(report)
        self.assertIn('2 个多签未确认归属', text)
        self.assertEqual(text.count('<strong>待核</strong>'), 3)
        self.assertNotIn('0 USDI', text)

    def test_browser_filters_without_network(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        with sync_playwright() as pw:
            exe = os.getenv("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
            if not Path(exe).is_file():
                self.skipTest("Chromium required")
            browser = pw.chromium.launch(executable_path=exe, headless=True)
            page = browser.new_page(offline=True)
            errors, requests = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda r: requests.append(r.url))
            page.set_content(render(example()))
            page.select_option("select", "edit")
            self.assertEqual(page.locator("tbody tr:visible").count(), 1)
            page.locator("tbody tr:visible button").filter(has_text="893,064.788 CKB").click()
            self.assertIn("复制", page.locator("#notice").text_content())
            page.locator("tbody tr:visible input").check()
            page.check("#hide")
            self.assertEqual(page.locator("tbody tr:visible").count(), 0)
            page.select_option("select", "")
            page.fill("input[type=search]", "645200")
            self.assertEqual(page.locator("tbody tr:visible").count(), 1)
            self.assertFalse(errors or requests)
            browser.close()
