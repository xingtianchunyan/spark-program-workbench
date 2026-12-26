"""Offline Chrome checks for the liaison's approval and wording controls."""
import os
from pathlib import Path
import re
import time
import unittest
from urllib.parse import urlsplit

STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"


class ApprovalFrontend(unittest.TestCase):
    def test_confirmation_cancellation_regeneration_and_sources(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        with sync_playwright() as pw:
            path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
            if not Path(path).is_file():
                self.skipTest("Chromium required")
            browser = pw.chromium.launch(executable_path=path, headless=True)
            page = browser.new_page(offline=True, viewport={"width": 375, "height": 640})
            page.set_default_timeout(3000)
            requests = []
            preview = dict(fingerprint="approval1", title="<b>Test</b>", amount="400", conditional=True,
                           notes=["<img src=x>"], warnings=["Confirm the amount."], wallet_needed=True)
            quote = dict(rate="0.001171", source="CoinGecko", as_of=int(time.time()),
                         expires_at=int(time.time())+600, signature="stub")
            corpus = dict(indexed=21, analyzed=10, more=True)
            style = dict(guide="<i>guide</i>", sources=[dict(topic_id="1/2", floor=4)] +
                         [dict(topic_id=32, floor=n) for n in (3, 3, 4, 5, 6)])

            def serve(route):
                path = urlsplit(route.request.url).path
                if path == "/":
                    html = (STATIC / "index.html").read_text("utf-8")
                    return route.fulfill(body=re.sub(r'<script.*?</script>', '', html), content_type="text/html")
                if path == "/static/style.css":
                    return route.fulfill(path=STATIC / "style.css")
                if path == "/api/ai/drafts/choices":
                    return route.fulfill(json={"drafts": []})
                if path == "/api/meeting-items/opinions":
                    return route.fulfill(json={"items": [], "votes": {}})
                if path == "/api/ai/opinion-drafts/weeks":
                    return route.fulfill(json={"weeks": ["2026-12-09"], "current_week": "2026-12-09"})
                if path == "/api/ai/approval-quote":
                    return route.fulfill(json=dict(rate=quote["rate"], quote=quote))
                if path == "/api/ai/draft":
                    data = route.request.post_data_json
                    requests.append(data)
                    if "approval_terms" not in data:
                        return route.fulfill(status=409, json={"approval_confirmation": preview})
                    if data.get("target_id"):
                        return route.fulfill(status=409, json={"error": "轮次已改变"})
                    return route.fulfill(json=dict(content="Notice", prompt="", draft_id=4,
                                                   draft_context={"liaison_style": style}))
                if path == "/api/liaison-corpus":
                    return route.fulfill(json=corpus)
                if path == "/api/liaison-corpus/sync":
                    return route.fulfill(json=dict(indexed=22, analyzed=22, more=False, message="已同步"))
                if path == "/api/drafts":
                    return route.fulfill(json={"items": []})
                return route.fulfill(json={})

            page.route("**/*", serve)
            page.goto("https://workbench.invalid/")
            js = (STATIC / "app.js").read_text("utf-8")
            page.add_script_tag(path=STATIC / "talk_brief.js")
            page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
            page.evaluate("""() => {
              state={session:{role:'operator',draft_identity:{
                  account:'xingtianchunyan',name:'xingtian',character_id:'xingtianchunyan'}},
                templates:{approval:{structure:{kind:'reply'}}},
                characters:[{id:'xingtianchunyan'},{id:'Hanssen',enabled:true}]};
              renderDraftOptions();
              $('#draftCharacter').value='Hanssen';
              $('#draftOutput').value='Original';
              $('#view-overview').classList.remove('active');
              $('#view-meeting-items').classList.add('active');
              showMiDetail({topic_id:101,title:'Case',url:'https://talk.nervos.org/t/101',
                detailWeek:'2026-12-09'},MEETING_BUCKET_LABELS.pre_review);
            }""")
            page.once("dialog", lambda d: d.accept())  # Replace the local preview.
            page.get_by_text("按委员会评审起草", exact=True).click()
            dialog = page.locator("#approvalDialog")
            dialog.wait_for()
            self.assertTrue(requests[0]["approval_preview"])
            self.assertEqual(requests[0]["character"], "")
            self.assertEqual(requests[0]["template"], "__role_auto__")
            self.assertEqual(requests[0]["opinion_week"], "2026-12-09")
            self.assertIn("xingtian (@xingtianchunyan)", page.locator("#draftSigner").text_content())
            self.assertEqual(dialog.locator("b, img").count(), 0)
            self.assertTrue(dialog.evaluate("el=>el.scrollWidth<=el.clientWidth && el.clientHeight<=innerHeight"))
            self.assertIn("未取得",page.locator("#approvalQuoteSource").text_content())
            self.assertEqual(page.locator("#approvalSchedule").input_value(), "milestone")
            self.assertNotIn("%", page.locator("#approvalSchedule").text_content())
            first, remaining = page.locator("#approvalFirstPercent"), page.locator("#approvalRemainingPercent")
            self.assertEqual(first.input_value(), "20")
            self.assertIn("80%", remaining.inner_text())
            first.fill("35")
            self.assertIn("65%", remaining.inner_text())
            page.locator("#approvalSchedule").select_option("unspecified")
            self.assertTrue(first.is_hidden())
            self.assertTrue(first.is_disabled())
            page.locator("#approvalSchedule").select_option("standard")
            self.assertEqual(first.input_value(), "35")
            self.assertTrue(first.is_editable())
            self.assertFalse(page.locator("#approvalBudgetOnly").is_checked())
            self.assertTrue(page.locator("#approvalPrevious").is_hidden())
            self.assertTrue(page.locator("#approvalReview").is_hidden())
            page.locator("#approvalScope").fill("Provide a demo.")
            dialog.locator("button[type=submit]").click()
            self.assertIn("单价",page.locator("#approvalError").text_content())
            page.locator("#approvalRefresh").click()
            page.wait_for_function("document.querySelector('#approvalRate').value==='0.001171'")
            self.assertIn("341,588 CKB",page.locator("#approvalTotal").text_content())
            page.locator("#approvalAmount").fill("680")
            self.assertIn("580,700 CKB",page.locator("#approvalTotal").text_content())
            self.assertIn("CoinGecko",page.locator("#approvalQuoteSource").text_content())
            page.once("dialog", lambda d: d.accept())
            page.keyboard.press("Escape")
            page.wait_for_function("!document.querySelector('#generateDraft').disabled")
            self.assertEqual(len(requests), 1)
            self.assertEqual(page.locator("#draftOutput").input_value(), "Original")

            page.once("dialog", lambda d: d.accept())
            page.evaluate("() => {window.done=generateDraft()}")
            submit = dialog.locator("button[type=submit]")
            for field, value in [("Amount", "0"), ("Amount", "400"), ("Scope", "  "), ("Scope", "外部仓库复现。"),
                                 ("Rate", "0.0000000000001"), ("Rate", "0.0009")]:
                page.locator("#approval" + field).fill(value)
                if value in ("0", "  ", "0.0000000000001"):
                    submit.click()
                    self.assertTrue(page.locator("#approvalError").is_visible())
                    self.assertEqual(len(requests), 2)
            self.assertIn("444,444 CKB",page.locator("#approvalTotal").text_content())
            self.assertIn("手动",page.locator("#approvalQuoteSource").text_content())
            self.assertEqual(first.input_value(), "20")
            for invalid in ("", "0", "100", "1.5"):
                first.fill(invalid)
                submit.click()
                self.assertIn("首款比例", page.locator("#approvalError").inner_text())
                self.assertEqual(len(requests), 2)
            for percent in (1, 99, 20):
                first.fill(str(percent))
                self.assertIn(f"{100-percent}%", remaining.inner_text())
                self.assertEqual(first.get_attribute("aria-invalid"), "false")
            page.locator("#approvalTime").check()
            submit.click()
            page.evaluate("window.done")
            self.assertEqual(requests[-1], dict(requests[-2], approval_terms=dict(
                fingerprint="approval1", amount="400", conditional=True, budget_only=False, scope="外部仓库复现。",
                rate="0.0009", schedule="milestone", first_percent=20, wallet_needed=True, time_known=True)))
            self.assertEqual(page.locator("#draftOutput").input_value(), "Notice")
            self.assertEqual(page.locator("#draftContext .liaison-style a").count(), 3)
            self.assertEqual(page.locator("#draftContext i").count(), 0)

            preview.update(amount_locked=True,conditional=False,conditional_locked=True,rate=quote["rate"],quote=quote,scope="Run the existing action.")
            page.set_viewport_size({"width": 1220, "height": 830})
            page.evaluate("""() => {
              meetingDraftPlan={items:[{action:'generate',selected:true,template:'approval',project:'Test'}]};
              window.done=generateSelectedMeetingDrafts();
            }""")
            dialog.wait_for()
            self.assertFalse(page.locator("#approvalAmount").is_editable())
            self.assertTrue(page.locator("#approvalDecision").is_disabled())
            self.assertTrue(page.locator("#approvalBudgetOnly").is_hidden())
            self.assertFalse(page.locator("#approvalScope").evaluate("el=>el.required"))
            self.assertEqual(page.locator("#approvalDecision").input_value(), "approved")
            self.assertEqual(page.locator("#approvalRate").input_value(), "0.001171")
            self.assertEqual(first.input_value(), "20")
            first.fill("45")
            self.assertIn("55%", remaining.inner_text())
            self.assertTrue(page.locator(".approval-funding").evaluate("el=>el.scrollWidth<=el.clientWidth"))
            page.once("dialog", lambda d: d.accept())
            page.locator("#approvalCancel").click()
            page.evaluate("window.done")
            self.assertEqual(page.evaluate("meetingDraftPlan.items[0].status"), "pending")
            self.assertEqual(len(requests), 4)

            page.evaluate("""style=>{
              $('#view-review').classList.add('active');
              reviewDocument={id:17,topic_id:33,revision:5,reply_number:1,template:'approval',draft_content:'Original',
                basis:{draft_context:{approval:{amount:'400',conditional:true,confirmed:true},liaison_style:style}}};
              reviewEditor().value=reviewDocument.draft_content;
              renderReviewBasis(reviewDocument);
              window.confirm=()=>true;
            }""", style)
            self.assertEqual(page.locator("#reviewBasis .liaison-style a").count(), 3)
            self.assertEqual(page.locator("#reviewBasis select").count(), 0)
            page.evaluate("""() => {
              const brief={items:[{source:'N1',kind:'suggestion',text:'<img src=x> UI'}],
                thread:[{floor:8,role:'applicant',signals:['回应进展']}]};
              const context={reply_brief:brief,quality_warnings:['建议待核对'],
                liaison_style:{match:'style_only',guide:'通用指引',sources:[]}};
              showDraftContext(context);
              Object.assign(reviewDocument.basis.draft_context,context);
              reviewAlignedText=null;renderReviewBasis(reviewDocument);
            }""")
            for container in ('#draftContextContent', '#reviewBasis'):
                panel = page.locator(container + ' .reply-brief')
                self.assertIn("N1 · 可选建议", panel.text_content())
                self.assertIn("同帖 #8", panel.text_content())
                self.assertEqual(panel.locator('img').count(), 0)
                self.assertIn("建议待核对", page.locator(container).text_content())
                self.assertIn("未匹配同场景", page.locator(container).text_content())
            page.evaluate("() => {window.done=$('#reviewBasis details button').onclick()}")
            submit.click()
            page.evaluate("window.done")
            self.assertEqual(requests[-1]["approval_terms"]["quote"],quote)
            self.assertEqual(requests[-1]["target_id"], 17)
            self.assertEqual(requests[-1]["target_revision"], 5)
            self.assertIn("请刷新", page.locator("#toast").text_content())
            self.assertEqual(page.evaluate("reviewDocument.draft_content"), "Original")

            self.check_budget_only_notice(page, preview, quote, requests)

            page.evaluate("loadLiaisonCorpus()")
            self.assertEqual(page.locator("#liaisonCorpusSync").text_content(), "继续同步")
            page.evaluate("loadLiaisonCorpus(true)")
            self.assertIn("22", page.locator("#liaisonCorpusCount").text_content())
            page.evaluate("state.session.role='viewer'; loadLiaisonCorpus()")
            self.assertTrue(page.locator("#liaisonCorpusSync").evaluate("button=>button.hidden"))
            browser.close()

    def check_budget_only_notice(self, page, preview, quote, requests):
        """Re-open an existing conditional notice from the toolbar, with no silent carry-over."""
        preview.update(conditional=True, conditional_locked=False, budget_only=True, schedule="standard", first_percent=30,
                       scope="Unresolved scope", previous_rate="0.001", previous_total="400000",
                       review_notes=["#9 参考 <b>$950</b>", "#10 参考其他项目的 300,000 CKB 格式"])
        page.set_viewport_size({"width": 320, "height": 620})
        page.evaluate("""() => {
          $('#view-meeting-items').classList.remove('active');
          $('#view-draft').classList.remove('active');
          reviewQueueMode=reviewDocument.viewer_status='reviewed';
          reviewControls();
          window.confirm=()=>false;
        }""")
        toolbar = page.locator("#reviewApprovalRewrite")
        self.assertTrue(toolbar.is_visible())
        count = len(requests)
        toolbar.click()
        self.assertEqual(len(requests), count)
        page.evaluate("window.confirm=()=>true")
        toolbar.click()
        dialog = page.locator("#approvalDialog")
        dialog.wait_for()
        self.assertTrue(toolbar.is_disabled())
        self.assertIn("#10", page.locator("#approvalReviewNotes").inner_text())
        self.assertIn("<b>$950</b>", page.locator("#approvalReviewNotes").inner_text())
        self.assertEqual(dialog.locator("b").count(), 0)
        self.assertIn("不会套用", page.locator("#approvalReview").inner_text())
        self.assertTrue(dialog.evaluate("el=>el.scrollWidth<=el.clientWidth && el.clientHeight<=innerHeight"))
        self.assertTrue(page.locator(".approval-body").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        budget, scope = page.locator("#approvalBudgetOnly"), page.locator("#approvalScope")
        self.assertTrue(budget.is_checked())
        schedule_only = page.locator("#approvalScheduleOnly")
        schedule_only.check()
        self.assertFalse(budget.is_checked())
        self.assertTrue(scope.is_hidden())
        budget.check()
        self.assertFalse(schedule_only.is_checked())
        self.assertTrue(scope.is_hidden())
        self.assertTrue(scope.is_disabled())
        self.assertEqual(page.locator("#approvalSchedule").input_value(), "standard")
        self.assertEqual(page.locator("#approvalFirstPercent").input_value(), "30")
        self.assertIn("70%", page.locator("#approvalRemainingPercent").inner_text())
        page.locator("#approvalFirstPercent").fill("25")
        self.assertIn("75%", page.locator("#approvalRemainingPercent").inner_text())
        self.assertEqual(page.locator("#approvalRate").input_value(), quote["rate"])
        self.assertEqual(page.locator("#approvalAmount").input_value(), "400")
        self.assertIn("341,588 CKB", page.locator("#approvalTotal").inner_text())
        self.assertIn("400,000 CKB", page.locator("#approvalPreviousSummary").inner_text())
        budget.uncheck()
        self.assertTrue(scope.is_visible())
        self.assertTrue(scope.evaluate("el=>el.required"))
        scope.fill("  ")
        submit = dialog.locator("button[type=submit]")
        submit.click()
        self.assertTrue(page.locator("#approvalError").is_visible())
        scope.fill("Still unresolved")
        budget.check()
        page.locator("#approvalUsePrevious").click()
        self.assertIn("手动核对", page.locator("#approvalQuoteSource").inner_text())
        self.assertIn("400,000 CKB", page.locator("#approvalTotal").inner_text())
        submit.click()
        page.wait_for_function("!reviewBusy")
        self.assertEqual(requests[-1]["target_id"], 17)
        self.assertEqual(requests[-1]["approval_terms"], dict(
            fingerprint="approval1", amount="400", conditional=True, budget_only=True, scope="",
            rate="0.001", schedule="standard", first_percent=25, wallet_needed=True, time_known=False))
        self.assertEqual(page.evaluate("reviewDocument.draft_content"), "Original")

        # Explicitly reusing the old price remains manual even when the new quote matches.
        preview.update(schedule="unspecified", previous_rate=quote["rate"], review_notes=[])
        toolbar.click()
        dialog.wait_for()
        self.assertTrue(page.locator("#approvalReview").is_hidden())
        self.assertEqual(page.locator("#approvalSchedule").input_value(), "unspecified")
        self.assertTrue(schedule_only.is_disabled())
        self.assertTrue(page.locator("#approvalFirstPercent").is_disabled())
        self.assertTrue(page.locator("#approvalSplit").is_hidden())
        page.locator("#approvalDecision").select_option("approved")
        self.assertTrue(budget.is_hidden())
        self.assertFalse(budget.is_checked())
        self.assertFalse(scope.evaluate("el=>el.required"))
        scope.fill("")
        page.locator("#approvalUsePrevious").click()
        submit.click()
        page.wait_for_function("!reviewBusy")
        terms = requests[-1]["approval_terms"]
        self.assertFalse(terms["budget_only"])
        self.assertFalse(terms["conditional"])
        self.assertNotIn("quote", terms)
        self.assertEqual(terms["schedule"], "unspecified")
        self.assertNotIn("first_percent", terms)
        preview.update(conditional=True, schedule="milestone", first_percent=25, budget_only=False,
                       schedule_only=True, scope="DO_NOT_SEND")
        toolbar.click()
        dialog.wait_for()
        self.assertTrue(schedule_only.is_checked())
        page.locator("#approvalSchedule").select_option("unspecified")
        self.assertFalse(schedule_only.is_checked())
        self.assertTrue(scope.evaluate("el=>el.required"))
        page.locator("#approvalSchedule").select_option("milestone")
        schedule_only.check()
        submit.click()
        page.wait_for_function("!reviewBusy")
        terms = requests[-1]["approval_terms"]
        self.assertTrue(terms["schedule_only"])
        self.assertEqual(terms["first_percent"], 25)
        self.assertEqual(terms["scope"], "")
        self.assertFalse(terms["budget_only"])
        page.evaluate("reviewQueueMode=reviewDocument.viewer_status='published';reviewControls()")
        self.assertTrue(toolbar.is_hidden())
