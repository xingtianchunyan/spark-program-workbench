"""Exercise the review editor, local HTTP handlers and a temporary SQLite database."""
import unittest
from urllib.parse import urlsplit

import test_completion_prose as sample
import test_live_meeting_frontend as live
import test_unified_minutes_api as minutes
from test_manual_full_text import EXTERNAL


class ManualFullTextUI(unittest.TestCase):
    def setUp(self):
        self.addCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()
        self.fixture = minutes.UnifiedMinutesApi()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        case = sample.CompletionProseTests()
        try:
            self.original, basis = case.render(sample.NEW)
        finally:
            case.doCleanups()
        basis["meeting_id"] = self.fixture.manual["id"]
        self.fixture.manual["resolutions"][0] = basis["resolution"]
        self.draft = self.fixture.store.save_review_draft(
            "101", "MeterNet", basis["resolution"]["main_post_url"], "结项 · 部分验收",
            self.original, basis=basis, reply_week=minutes.WEEK)
        self.writes, self.errors, self.dialogs = [], [], []
        page = self.page = live.MeetingUI.browser.new_page(offline=True)
        self.addCleanup(page.close)
        page.set_default_timeout(15000)
        page.on("pageerror", lambda err: self.errors.append(str(err)))
        page.route("**/*", self.serve)
        page.goto("https://workbench.invalid/")

    def serve(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.hostname != "workbench.invalid":
            return route.abort()
        if url.path == "/":
            return route.fulfill(path=live.STATIC / "index.html")
        if url.path.startswith("/static/"):
            return route.fulfill(path=live.STATIC / url.path.rsplit("/", 1)[1])
        if url.path.startswith("/api/client/"):
            return route.fulfill(json={})
        payload = None
        if request.method == "POST":
            payload = request.post_data_json
            self.writes.append((url.path, payload))
            if url.path != "/api/drafts/edit":
                return route.abort()
        if url.path in ("/api/workbench", "/api/business-records", "/api/drafts",
                        "/api/drafts/item", "/api/drafts/edit"):
            status, data = self.fixture.call(url.path + ("?" + url.query if url.query else ""),
                                             payload, csrf=request.headers.get("x-csrf-token"))
            if url.path == "/api/drafts/item":
                self.item = data
            return route.fulfill(status=status, json=data)
        return route.fulfill(json={})

    def open_editor(self):
        # Navigation is visible before the initial session arrives. A queue
        # read started under a different session is intentionally discarded.
        self.page.wait_for_function("Boolean(state?.session?.username)")
        self.page.click('#nav [data-section=reply]')
        self.page.locator('.nav-item[data-view="review"]').click()
        self.page.locator("#reviewBasis .review-paragraph").first.wait_for()
        self.page.locator("#reviewEditMode").click()
        return self.page.locator("#reviewDraft")

    def test_cancel_then_confirm_with_ctrl_s_and_reopen(self):
        page = self.page
        editor = self.open_editor()
        self.assertEqual(editor.input_value(), self.original)
        before = self.item
        editor.press("ControlOrMeta+a")
        self.assertTrue(editor.evaluate("el => el.selectionStart === 0 && el.selectionEnd === el.value.length"))
        page.keyboard.insert_text(EXTERNAL)

        def cancel(dialog):
            self.dialogs.append(dialog.message)
            dialog.dismiss()

        # The "complete review" button also saves dirty text. Cancelling there
        # must abort the rest of that action, including marking the old version.
        for count, button in enumerate(("#reviewSave", "#reviewMark"), 1):
            page.once("dialog", cancel)
            page.locator(button).click()
            page.locator("#reviewSave:enabled").wait_for()
            self.assertEqual(len(self.dialogs), count, page.locator("#reviewEditStatus").inner_text())
            self.assertIn("人工全文", self.dialogs[-1])
            self.assertEqual(editor.input_value(), EXTERNAL)
            self.assertEqual(self.fixture.store.review_document(self.draft)["draft_content"], self.original)
            self.assertEqual(len(self.writes), count)

        def confirm(dialog):
            self.dialogs.append(dialog.message)
            dialog.accept()

        page.once("dialog", confirm)
        editor.press("ControlOrMeta+s")
        page.wait_for_function("!reviewBusy && !reviewDirty()")
        self.assertEqual(self.dialogs, [self.dialogs[0]] * 3)
        for amount in ("408 USD", "192 USD", "600 USD"):
            self.assertIn(amount, self.dialogs[-1])
        self.assertEqual([path for path, _ in self.writes], ["/api/drafts/edit"] * 4)
        for _, payload in self.writes:
            self.assertEqual(payload["content"], EXTERNAL)
            self.assertEqual(payload["revision"], before["revision"])
            self.assertEqual(payload["id"], self.draft)
        self.assertEqual([bool(data.get("manual_full_text")) for _, data in self.writes],
                         [False, False, False, True])
        confirmed = self.writes[-1][1]
        for key in ("round_token", "decision_stamp"):
            self.assertTrue(before[key])
            self.assertEqual(confirmed[key], before[key])
        self.assertEqual(self.fixture.store.review_document(self.draft)["draft_content"], EXTERNAL)
        page.reload()
        self.assertEqual(self.open_editor().input_value(), EXTERNAL)
        self.assertIn("人工全文", page.locator("#recordWarning").inner_text())
        self.assertEqual(self.item["basis"]["resolution"], before["basis"]["resolution"])
        self.assertEqual(self.item["viewer_status"], "pending")
        self.assertTrue(page.locator("#reviewSave").is_disabled())
        self.assertEqual(self.fixture.app.ai_calls, [])
        self.assertEqual(self.errors, [])
