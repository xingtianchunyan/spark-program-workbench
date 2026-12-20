"""The payment confirmation UI and draft handler share a temporary, offline store."""
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import test_meeting_draft_api as fixture
from spark_web import first_payment, legacy
from spark_web.timeline_funding_history import HISTORY

STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
WALLET = ("ckb1qrg6n7rh4mfltcruh8zjkcdtjmgx7fg2u6yre3ls5fprmvyhdlyzzqvmyhr4"
          "mge5cz0rfgtqfqyygvku2mkfcnsqw0g8f")
TX = HISTORY["11218"]["13"]["payment"]["tx_hash"]
LINK = "https://explorer.nervos.org/en/transaction/" + TX
NOTE = "首次打款 20%，共 76,923 CKB，\n交易哈希\n" + LINK


class FirstPaymentFrontend(unittest.TestCase):
    def test_cancel_and_confirm_single_payment_on_mobile(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        pw = self.enterContext(sync_playwright())
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            self.skipTest("Chromium required")
        browser = pw.chromium.launch(executable_path=path, headless=True)
        self.addCleanup(browser.close)
        page = browser.new_page(offline=True, viewport={"width": 375, "height": 640})
        page.set_default_timeout(4000)
        app = fixture.MeetingDraftApiTests()
        app.setUp()
        self.addCleanup(app.tearDown)
        topic = dict(id=11218, title="ShareCut", tags=["In-Progress"], url="https://talk.nervos.org/t/11218")
        self.enterContext(patch.object(legacy, "fetch_topic", return_value=topic))
        self.enterContext(patch.object(legacy, "load_cache", return_value={"classified": {"in_progress": [topic]}}))
        drafts, errors = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                html = (STATIC / "index.html").read_text("utf-8")
                return route.fulfill(body=re.sub(r"<script.*?</script>", "", html), content_type="text/html")
            if path == "/static/style.css":
                return route.fulfill(path=STATIC / "style.css")
            if path == "/api/ai/opinion-drafts/weeks":
                return route.fulfill(json=dict(weeks=["2026-12-09"], current_week="2026-12-16"))
            if path in ("/api/ai/drafts/choices", "/api/ai/draft"):
                data = route.request.post_data_json
                status, result = app.call(path, data)
                if path == "/api/ai/draft":
                    drafts.append((status, data, result))
                return route.fulfill(status=status, json=result)
            return route.fulfill(json=dict(items=[], votes={}))

        page.route("**/*", serve)
        page.goto("https://workbench.invalid/")
        js = (STATIC / "app.js").read_text("utf-8")
        page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        page.evaluate("""([templates, topic]) => {
          state={session:{role:'operator', draft_identity:{name:'xingtian', account:'xingtianchunyan'}},
                 templates, board:{classified:{in_progress:[topic]}}};
          renderDraftOptions();switchView('draft');
        }""", [legacy.merged_templates(), topic])
        find = page.locator
        find("#draftTemplate").select_option(label="实际拨款通知")
        find("#draftProject").select_option(value=topic["url"])
        dialog = find("#firstPaymentDialog")
        wallet = dialog.locator("textarea")
        note = NOTE + "\n项目多签地址\n" + WALLET
        find("#draftSupplement").fill(note)
        find("#generateDraft").click()
        dialog.wait_for()
        self.assertEqual(wallet.input_value(), WALLET)
        self.assertFalse(wallet.is_editable())
        dialog.get_by_text("取消", exact=True).click()
        page.wait_for_function("!document.querySelector('#generateDraft').disabled")
        self.assertEqual(find("#draftSupplement").input_value(), note)
        self.assertEqual(find("#draftOutput").input_value(), "")
        with app.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM review_drafts").fetchone()[0], 0)

        # The same amount was sent to PayMOD. Its transaction must not pass the
        # ShareCut confirmation dialog or create a draft even after confirmation.
        foreign = HISTORY["11421"]["5"]["payment"]["tx_hash"]
        find("#draftSupplement").fill(NOTE.replace(TX, foreign))
        find("#generateDraft").click()
        dialog.wait_for()
        wallet.fill(WALLET)
        dialog.locator("[type=submit]").click()
        page.wait_for_function("!document.querySelector('#generateDraft').disabled")
        self.assertIn("其他项目", find("#draftStatus").inner_text())
        with app.store.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM review_drafts").fetchone()[0], 0)

        find("#draftSupplement").fill(NOTE)
        find("#generateDraft").click()
        dialog.wait_for()
        self.assertTrue(wallet.is_editable())
        self.assertEqual(wallet.input_value(), "")
        self.assertIn("#11218 · 首款 20% · 76,923 CKB", dialog.inner_text())
        self.assertEqual(dialog.locator("a").text_content(), TX)
        self.assertEqual(dialog.locator("a").get_attribute("href"), LINK)
        wallet.fill(WALLET)
        self.assertTrue(dialog.evaluate("el=>el.scrollWidth<=el.clientWidth && el.offsetHeight<=innerHeight"))
        dialog.locator("[type=submit]").click()
        page.wait_for_function("!document.querySelector('#generateDraft').disabled")
        self.assertEqual([status for status, _, _ in drafts], [409, 409, 400, 409, 200])
        _, payload, result = drafts[-1]
        self.assertEqual(payload["template"], first_payment.GENERAL_NAME)
        self.assertEqual(payload["supplement"], NOTE)
        self.assertEqual(payload["first_payment_confirmation"],
                         dict(drafts[-2][2]["first_payment_confirmation"], wallet=WALLET, confirmed=True))
        saved = app.store.review_document(result["draft_id"])
        self.assertEqual(saved["draft_content"], find("#draftOutput").input_value())
        self.assertEqual(saved["status"], "pending")
        for value in ("first installment (20%, 76,923 CKB)", WALLET, LINK):
            self.assertIn(value, saved["draft_content"])
        self.assertIn(TX, saved["basis"]["paragraph_evidence"]["sources"]["PAY"]["url"])
        self.assertEqual(app.ai_calls, [])
        self.assertEqual(errors, [])
