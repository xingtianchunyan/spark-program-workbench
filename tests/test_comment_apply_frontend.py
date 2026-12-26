"""Exercise the actual review controls in Chromium with offline API responses."""
import os
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
QUOTE = "Please send a demo."
TEXT = f"Hi 🌱,\n\n{QUOTE}\n\nThanks."
START = TEXT.index(QUOTE)
END = START + len(QUOTE)
FIRST = dict(id=11, author="hanssen", kind="replace", quote=QUOTE, body="  Please share a demo.  ",
             start_offset=START, end_offset=END, can_adopt=True, can_manual=False, overlap_ids=[])
DRAFT = dict(id=12, topic_id="123", title="Example", revision="r1", round_token="t1", decision_stamp="d1",
             reply_week="2026-12-09", viewer_status="pending", draft_content=TEXT, round_number=1,
             history=[], reviewers=[], other_reviews=[], approvals=[], comments=[FIRST])
LIAISON = "xingtianchunyan"
LEGACY = dict(FIRST, kind="note", disposition="已采纳", legacy_accepted=True, applied_text=None,
              handled_by="zz_tovarishch", handled_at="2026-12-10T07:10:45Z", can_manual=True,
              can_adopt=False, usd_change=None, can_confirm_usd=True)
GRANT = TEXT + "\nGrant: $500, subject to review."
USD = dict(before="$500", after="$400", replacement="$400,")
AMOUNT = dict(LEGACY, id=15, quote="$500,", body="400", usd_change=USD,
              start_offset=GRANT.index("$500,"), end_offset=GRANT.index("$500,") + 5)


class CommentApplyFrontend(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        chromium = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(chromium).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=chromium, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.calls = []
        self.current = DRAFT
        self.status, self.response = 200, DRAFT
        self.page = self.browser.new_page(offline=True)
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3500)
        self.page.route("**/*", self.serve)
        self.page.goto("https://workbench.invalid/")
        js = (STATIC / "app.js").read_text("utf-8")
        self.page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/":
            html = (STATIC / "index.html").read_text("utf-8")
            return route.fulfill(body=re.sub(r"<script.*?</script>", "", html), content_type="text/html")
        if path == "/static/style.css":
            return route.fulfill(path=STATIC / "style.css")
        if path.startswith("/api/drafts/") and route.request.method == "POST":
            self.calls.append((path, route.request.post_data_json))
            if self.status == 200:
                self.current = self.response
            return route.fulfill(status=self.status, json=self.response)
        if path == "/api/drafts/item":
            return route.fulfill(json=self.current)
        return route.fulfill(json={"records": [], "drafts": [self.current]})

    def show(self, draft, user):
        self.current = draft
        self.page.evaluate("""([d, username])=>{
          state={session:{username,forum_username:username,role:username==='xingtianchunyan'?'operator':'viewer'}};
          $('#view-overview').classList.remove('active');
          $('#view-review').classList.add('active');
          reviewQueueMode=d.viewer_status;
          reviewList=[d];
          applyReviewDocument(d);
        }""", [draft, user])

    def wait_for_save(self):
        self.page.wait_for_function("!reviewBusy && reviewDocument.revision==='r2'")
        self.assertEqual(self.page.locator("#reviewDraft").input_value(), self.response["draft_content"])
        self.assertTrue(self.page.locator("#reviewLamp").is_visible())
        self.assertEqual(self.page.locator("#reviewLamp").get_attribute("data-color"), "orange")
        self.assertIn("待复核", self.page.locator("#reviewLamp").inner_text())
        self.assertEqual(self.page.locator("[data-adopt-kind], [data-manual-apply]").count(), 0)

    def test_cross_week_plans_and_publication_recheck(self):
        page = self.page
        page.add_script_tag(content=(STATIC / "publication_work.js").read_text("utf-8"))
        current = dict(DRAFT, comments=[], reply_number=1, publish_stage="待我审阅")
        self.show(current, LIAISON)
        page.evaluate("refreshReviewQueues()")
        self.assertEqual(page.locator("#reviewWeek").input_value(), "*")
        self.assertIn("全部未办 · 1", page.locator("#publicationSummary").inner_text())
        self.response = dict(current, publish_on="2026-12-17", publish_due="逾期")
        page.locator("#publishOn").fill("2026-12-17")
        page.locator("#publicationPlan button[type=submit]").click()
        page.wait_for_function("!reviewBusy && reviewDocument.publish_on==='2026-12-17'")
        self.assertEqual(self.calls[-1], ("/api/drafts/plan",
            dict(id=12, revision="r1", previous="", publish_on="2026-12-17")))
        self.assertIn("逾期", page.locator("#publicationSummary").inner_text())
        self.show(dict(current, viewer_status="reviewed"), LIAISON)
        self.current = dict(current, viewer_status="reviewed", record_alerts=["会议决议已变化"])
        page.evaluate("Object.defineProperty(navigator, 'clipboard', {value:{writeText:()=>{window.sent=true}}})")
        page.locator("#reviewCopyDraft").click()
        page.wait_for_function("reviewDocument.record_alerts?.length===1")
        self.assertFalse(page.evaluate("!!window.sent"))
        self.assertIn("会议决议已变化", page.locator("#recordWarning").text_content())
        self.show(dict(current, viewer_status="published", published_post_id=23,
                       published_at="2026-12-17T05:05:05Z", publish_stage="已发布"), LIAISON)
        self.assertTrue(page.locator("#publicationPlan").is_hidden())
        self.assertIn("实际发帖", page.locator("#publicationDate").text_content())

    def test_comment_and_reopen_use_the_displayed_round_and_keep_local_input_on_conflict(self):
        page = self.page
        self.show(dict(DRAFT, comments=[dict(FIRST, can_adopt=False)]), "hanssen")
        self.status, self.response = 409, {"error": "审阅记录已变化"}
        row = page.locator('[data-comment-id="11"]')
        row.get_by_role("button", name="编辑", exact=True).click()
        page.locator("#reviewCommentText").fill("未保存的修改")
        page.locator("#reviewCommentForm [type=submit]").click()
        page.wait_for_function("!reviewBusy && $('#reviewCommentError').textContent.includes('已变化')")
        self.assertTrue(page.locator("#reviewCommentDialog").is_visible())
        self.assertEqual(page.locator("#reviewCommentText").input_value(), "未保存的修改")
        self.assertEqual(self.calls[-1][0], "/api/drafts/comment/update")
        self.assertEqual(self.calls[-1][1]["round_token"], "t1")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#reviewCommentCancel").click()
        page.locator("#reviewCommentDialog").wait_for(state="hidden")
        page.once("dialog", lambda dialog: dialog.accept())
        row.get_by_role("button", name="删除", exact=True).click()
        page.wait_for_function("!reviewBusy && $('#reviewEditStatus').textContent.includes('已变化')")
        self.assertEqual(self.calls[-1], ("/api/drafts/comment/delete",
                                         dict(id=12, revision="r1", comment_id=11, round_token="t1")))
        self.assertIn("Please share a demo.", row.inner_text())
        self.show(dict(DRAFT, viewer_status="reviewed", round_token="t2"), "hanssen")
        page.locator("#reviewMark").click()
        page.wait_for_function("!reviewBusy")
        self.assertEqual(self.calls[-1], ("/api/drafts/reopen", dict(id=12, round_token="t2")))
        self.assertEqual(page.evaluate("reviewDocument.viewer_status"), "reviewed")

    def test_wording_selection_and_peer_apply(self):
        page = self.page
        self.show(dict(DRAFT, comments=[]), "hanssen")
        page.locator("#reviewEditMode").click()
        page.locator("#reviewDraft").evaluate("""(el,quote)=>{
          const i=el.value.indexOf(quote);
          el.setSelectionRange(i,i+quote.length);
        }""", QUOTE)
        page.locator("#reviewCommentAdd").click()
        page.locator("#reviewCommentKind").select_option("replace")
        page.locator("#reviewCommentText").fill(FIRST["body"])
        self.response = dict(DRAFT, comments=[dict(FIRST, can_adopt=False)])
        page.locator("#reviewCommentForm [type=submit]").click()
        page.locator("#reviewCommentDialog").wait_for(state="hidden")
        path, entry = self.calls.pop()
        self.assertEqual(path, "/api/drafts/comment")
        self.assertEqual((entry["start"], entry["end"], entry["kind"]), (START, END, "replace"))
        self.assertEqual(entry["body"], FIRST["body"])
        self.assertFalse(page.locator("[data-adopt-kind]").count())

        page.locator("#reviewEditMode").click()
        self.show(DRAFT, "zz_tovarishch")
        apply = page.locator('[data-comment-id="11"] [data-adopt-kind="replace"]')
        self.status, self.response = 409, {"error": "批注已变化，请刷新"}
        apply.click()
        page.wait_for_function("!reviewBusy && document.body.innerText.includes('批注已变化')")
        self.assertEqual(page.locator("#reviewDraft").input_value(), TEXT)
        self.show(DRAFT, "zz_tovarishch")
        done = dict(FIRST, disposition="已采纳", applied_text=FIRST["body"], applied_kind="replace",
                    handled_by="zz_tovarishch", can_adopt=False)
        self.status, self.response = 200, dict(DRAFT, revision="r2", modified=True, comments=[done],
                                               draft_content=TEXT.replace(QUOTE, FIRST["body"]))
        apply.click()
        self.wait_for_save()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[-1], ("/api/drafts/comment/apply", dict(
            id=12, revision="r1", round_token="t1", decision_stamp="d1", comment_id=11, kind="replace", manual=False)))

    def test_reviewed_liaison_selects_conflicting_rewrite(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 640})
        first = dict(FIRST, can_adopt=False, can_manual=True, overlap_ids=[15])
        other = dict(first, id=15, author="zz_tovarishch", kind="rewrite", body="表达得更委婉", overlap_ids=[11])
        draft = dict(DRAFT, viewer_status="reviewed", comments=[first, other])
        self.show(draft, "xingtianchunyan")
        self.assertIn("待裁定", page.locator("#reviewLamp").inner_text())
        self.assertFalse(page.locator("[data-adopt-kind]").count())
        page.locator('[data-comment-id="11"] [data-manual-apply]').click()
        page.locator("#reviewApplyComment").select_option("15")
        self.assertEqual(page.locator("#reviewApplyKind").input_value(), "rewrite")
        self.assertEqual(page.locator("#reviewApplyBody").input_value(), other["body"])
        self.assertTrue(page.locator("#reviewApplyWarning").is_visible())
        self.assertTrue(page.locator("#reviewApplyDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        page.locator("#reviewApplyBody").fill("请用英文礼貌询问")
        done = dict(other, disposition="已采纳", applied_kind="rewrite", handled_by="xingtianchunyan",
                    applied_text="Could you share a demo?", can_manual=False, overlap_ids=[])
        replaced = dict(first, disposition="已被替代", superseded_by=15, can_manual=False, overlap_ids=[])
        self.response = dict(draft, revision="r2", modified=True, comments=[replaced, done],
                             draft_content=TEXT.replace(QUOTE, done["applied_text"]))
        page.locator("#reviewApplySubmit").click()
        self.wait_for_save()
        self.assertEqual(len(self.calls), 1)
        payload = self.calls[0][1]
        self.assertEqual((payload["comment_id"], payload["kind"], payload["manual"], payload["body"]),
                         (15, "rewrite", True, "请用英文礼貌询问"))
        self.assertIn("已被替代", page.locator("#reviewComments").inner_text())

    def test_note_requires_a_choice_and_unsaved_draft_blocks_rewrite(self):
        page = self.page
        item = dict(FIRST, kind="note", body="表达得更委婉")
        draft = dict(DRAFT, comments=[item])
        self.show(draft, "zz_tovarishch")
        apply = page.locator('[data-adopt-kind="rewrite"]')
        self.assertFalse(apply.is_visible())
        page.locator("#reviewComments summary").click()
        self.assertTrue(apply.is_visible())
        page.locator("#reviewEditMode").click()
        page.locator("#reviewDraft").fill(TEXT + " unsaved")
        apply.click()
        self.assertIn("请先保存", page.locator("#reviewEditStatus").inner_text())
        self.assertFalse(self.calls)
        page.locator("#reviewDraft").fill(TEXT)
        self.status, self.response = 409, {"error": "改写失败，未修改正文"}
        apply.click()
        page.wait_for_function("!reviewBusy && document.body.innerText.includes('改写失败')")
        self.assertEqual(page.locator("#reviewDraft").input_value(), TEXT)
        self.assertIn("待处理批注", page.locator("#reviewLamp").inner_text())
        self.assertEqual(self.calls, [("/api/drafts/comment/apply", dict(
            id=12, revision="r1", round_token="t1", decision_stamp="d1", comment_id=11, kind="rewrite", manual=False))])

    def test_detached_quote_requires_fresh_codepoint_selection(self):
        page = self.page
        item = dict(FIRST, quote="old", start_offset=None, end_offset=None, can_adopt=False, can_manual=True)
        self.show(dict(DRAFT, comments=[item]), "xingtianchunyan")
        page.locator("[data-manual-apply]").click()
        self.assertTrue(page.locator("#reviewApplySubmit").is_disabled())
        page.locator("#reviewApplyDraft").evaluate("""(el,quote)=>{
          el.focus();
          const i=el.value.indexOf(quote);
          el.setSelectionRange(i,i+quote.length);
        }""", QUOTE)
        self.status, self.response = 409, {"error": "草稿已变更"}
        page.locator("#reviewApplySubmit").click()
        page.locator("#reviewApplyError").wait_for()
        self.assertIn("草稿已变更", page.locator("#reviewApplyError").inner_text())
        payload = self.calls[0][1]
        self.assertEqual((payload["start"], payload["end"], payload["quote"]), (START, END, QUOTE))
        self.assertEqual(page.locator("#reviewDraft").input_value(), TEXT)

    def test_legacy_acceptance_is_pending_and_accessible_with_sidebar_hidden(self):
        page = self.page
        self.show(dict(DRAFT, comments=[dict(LEGACY, author=LIAISON)]), LIAISON)
        row = page.locator('.review-comment[data-comment-id="11"]')
        self.assertIn("旧版已采纳 · 待应用", row.inner_text())
        self.assertIn(LEGACY["handled_by"], row.inner_text())
        self.assertNotRegex(row.inner_text(), "仅讨论|编辑|删除")
        self.assertEqual(page.locator("#reviewLamp").get_attribute("data-color"), "orange")
        self.assertTrue(page.locator("#reviewLamp").is_visible())
        page.locator("#reviewCommentsToggle").click()
        self.assertTrue(page.locator("#reviewCommentsPane").is_hidden())
        toolbar = page.locator("#reviewApplyOpen")
        self.assertIn("按批注修改", toolbar.inner_text())
        toolbar.click()
        self.assertEqual(page.locator("#reviewApplyKind").input_value(), "")
        self.assertTrue(page.locator("#reviewApplySubmit").is_disabled())
        page.locator("#reviewApplyKind").select_option("replace")
        self.assertTrue(page.locator("#reviewApplySubmit").is_enabled())
        page.locator("#reviewApplyCancel").click()
        self.assertFalse(self.calls)

    def assert_usd_preview(self, change):
        page = self.page
        preview = page.locator("#reviewApplyUsd")
        preview.wait_for()
        self.assertIn(change["before"] + ",", preview.inner_text())
        self.assertIn(change["replacement"], preview.inner_text())
        confirmation = page.locator("#reviewApplyConfirmUsd")
        self.assertTrue(confirmation.is_visible())
        self.assertFalse(confirmation.is_checked())
        self.assertTrue(page.locator("#reviewApplySubmit").is_disabled())

    def test_manual_amount_change_reconfirms_after_409_and_preserves_history(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 640})
        draft = dict(DRAFT, draft_content=GRANT, viewer_status="reviewed", comments=[AMOUNT])
        self.show(draft, LIAISON)
        manual = page.locator("[data-manual-apply]")
        self.assertIn("手动应用", manual.inner_text())
        manual.click()
        self.assertEqual(page.locator("#reviewApplyKind").input_value(), "replace")
        self.assertEqual(page.locator("#reviewApplyBody").input_value(), "400")
        self.assert_usd_preview(USD)
        self.assertTrue(page.locator("#reviewApplyDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        confirmation = page.locator("#reviewApplyConfirmUsd")
        confirmation.check()
        page.locator("#reviewApplyBody").fill("300")
        change = dict(USD, after="$300", replacement="$300,")
        self.status, self.response = 409, {"error": "请核对", "usd_change": change}
        submit = page.locator("#reviewApplySubmit")
        submit.click()
        page.wait_for_function("!reviewBusy")
        self.assertNotIn("usd_confirmation", self.calls[0][1])
        self.assertEqual(page.locator("#reviewDraft").input_value(), GRANT)
        self.assert_usd_preview(change)
        confirmation.check()
        done = dict(AMOUNT, can_manual=False, can_confirm_usd=False, legacy_accepted=False,
                    start_offset=None, end_offset=None, usd_change=None,
                    applied_kind="replace", applied_instruction="300", applied_quote="$500,",
                    applied_text="$300,", applied_manually=True, handled_by=LIAISON, handled_at="2026-12-12T12:00:00Z",
                    legacy_handled_by=LEGACY["handled_by"], legacy_handled_at=LEGACY["handled_at"])
        self.status, self.response = 200, dict(draft, revision="r2", modified=True, comments=[done],
                                               draft_content=GRANT.replace("$500,", "$300,"))
        submit.click()
        self.wait_for_save()
        self.assertEqual(self.calls[1], ("/api/drafts/comment/apply", dict(
            id=12, revision="r1", round_token="t1", decision_stamp="d1", comment_id=15, kind="replace",
            manual=True, body="300", usd_confirmation=change)))
        row = page.locator(".review-comment")
        self.assertIn(LEGACY["handled_by"], row.inner_text())
        self.assertIn(page.evaluate("x=>fmtDate(x)", LEGACY["handled_at"]), row.inner_text())
        self.assertIn(LIAISON, row.inner_text())
        self.assertTrue(page.locator("#reviewApplyOpen").is_hidden())

    def test_switching_modes_or_comments_revokes_amount_confirmation(self):
        page = self.page
        self.show(dict(DRAFT, draft_content=GRANT, comments=[AMOUNT, LEGACY]), LIAISON)
        page.locator('[data-comment-id="15"] [data-manual-apply]').click()
        confirmation = page.locator("#reviewApplyConfirmUsd")
        confirmation.check()
        page.locator("#reviewApplyKind").select_option("rewrite")
        page.locator("#reviewApplyKind").select_option("replace")
        self.assert_usd_preview(USD)
        confirmation.check()
        page.locator("#reviewApplyComment").select_option("11")
        self.assertTrue(page.locator("#reviewApplyUsd").is_hidden())
        page.locator("#reviewApplyComment").select_option("15")
        self.assert_usd_preview(USD)
        self.assertFalse(self.calls)
        confirmation.check()
        self.status, self.response = 409, {"error": "草稿已变更"}
        page.locator("#reviewApplySubmit").click()
        page.wait_for_function("!reviewBusy")
        self.assertEqual(self.calls[0][1]["body"], "400")
        self.assertEqual(self.calls[0][1]["usd_confirmation"], USD)

    def test_reanchoring_identical_amount_requires_new_confirmation(self):
        page = self.page
        text = GRANT + "\nA second grant: $500, subject to review."
        item = dict(AMOUNT, start_offset=None, end_offset=None, usd_change=None)
        self.show(dict(DRAFT, draft_content=text, comments=[item]), LIAISON)
        page.locator("[data-manual-apply]").click()
        page.locator("#reviewApplyKind").select_option("replace")
        self.status, self.response = 409, {"error": "请核对", "usd_change": USD}
        for index in (text.index("$500,"), text.rindex("$500,")):
            page.locator("#reviewApplyDraft").evaluate("""(el,i)=>{
              el.focus();
              const start=Array.from(el.value).slice(0,i).join('').length;
              el.setSelectionRange(start,start+5);
            }""", index)
            page.locator("#reviewApplySubmit").click()
            page.wait_for_function("!reviewBusy")
            self.assertEqual(self.calls[-1][1]["start"], index)
            self.assertNotIn("usd_confirmation", self.calls[-1][1])
            self.assert_usd_preview(USD)
            page.locator("#reviewApplyConfirmUsd").check()

    def test_legacy_amount_waits_for_liaison(self):
        item = dict(AMOUNT, can_manual=False, can_confirm_usd=False)
        self.show(dict(DRAFT, draft_content=GRANT, comments=[item]), item["author"])
        row = self.page.locator(".review-comment")
        self.assertIn("待联络员确认金额", row.inner_text())
        self.assertFalse(row.locator("[data-manual-apply], [data-adopt-kind]").count())
        self.assertTrue(self.page.locator("#reviewApplyOpen").is_hidden())

    def test_protected_comment_previews_whole_block_insert_and_preserves_typed_reason(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 760})
        item = dict(FIRST, kind="rewrite", body="补充测试人数", can_manual=True, author=LIAISON)
        span = dict(start=START, end=len(TEXT), opening_end=END, wording="Reviewed wording.", needs_repair=True)
        draft = dict(DRAFT, comments=[item], protected_ranges=[span])
        self.show(draft, LIAISON)
        self.assertEqual(page.locator("[data-adopt-kind]").count(), 0)
        page.locator("[data-manual-apply]").click()
        position = page.locator("#reviewApplyPosition")
        self.assertEqual(position.input_value(), "after")
        # Playwright's is_disabled() for an option reports its parent select.
        self.assertTrue(position.locator('option[value="replace"]').evaluate("el=>el.disabled && el.matches(':disabled')"))
        self.assertTrue(page.locator("#reviewApplyRepair").is_visible())
        self.assertFalse(page.locator("#reviewApplyRepair").is_checked())
        self.assertIn("补正", page.locator("#reviewApplyProtection").inner_text())
        page.locator("#reviewApplyBody").fill("指出实际测试人数")
        position.select_option("wording")
        self.assertTrue(page.locator("#reviewApplyBody").is_hidden())
        self.assertEqual(page.locator("#reviewApplyWording").inner_text(), span["wording"])
        position.select_option("before")
        self.assertEqual(page.locator("#reviewApplyBody").input_value(), "指出实际测试人数")
        self.assertTrue(page.locator("#reviewApplyDialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        page.locator("#reviewApplyRepair").check()
        self.status, self.response = 409, {"error": "草稿已变更"}
        page.locator("#reviewApplySubmit").click()
        page.wait_for_function("!reviewBusy")
        self.assertEqual(len(self.calls), 1)
        payload = self.calls[0][1]
        self.assertEqual((payload["position"], payload["body"], payload["kind"], payload["repair_wording"]),
                         ("before", "指出实际测试人数", "rewrite", span["wording"]))
        self.assertEqual(page.locator("#reviewDraft").input_value(), TEXT)
        self.assertEqual(page.locator("#reviewApplyBody").input_value(), "指出实际测试人数")
        self.assertIn("草稿已变更", page.locator("#reviewApplyError").inner_text())

    def test_manual_insertion_never_claims_overlapping_comments_are_superseded(self):
        page = self.page
        item = dict(FIRST, can_manual=True, overlap_ids=[12])
        other = dict(FIRST, id=12, overlap_ids=[11])
        self.show(dict(DRAFT, comments=[item, other]), LIAISON)
        page.locator("[data-manual-apply]").click()
        self.assertTrue(page.locator("#reviewApplyWarning").is_visible())
        page.locator("#reviewApplyPosition").select_option("after")
        self.assertTrue(page.locator("#reviewApplyWarning").is_hidden())
        self.assertIn("不调用 AI", page.locator("#reviewApplyHint").inner_text())
        self.status, self.response = 400, {"error": "请核对"}
        page.locator("#reviewApplySubmit").click()
        page.wait_for_function("!reviewBusy")
        payload = self.calls[0][1]
        self.assertEqual((payload["position"], payload["kind"]), ("after", "replace"))
        self.assertNotIn("repair_wording", payload)
