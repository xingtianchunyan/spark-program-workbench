"""End-to-end single-topic generation with an independently selected destination."""
import json
import unittest
from unittest.mock import patch

import test_completion_picker as picker
import test_manual_full_text as texts
from spark_web import server


class ManualDestination(unittest.TestCase):
    def setUp(self):
        self.case = picker.CompletionPickerAPI()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.store, self.call = self.case.store, self.case.api.call
        self.request = dict(topic_id="101", template="进展 · 日常回应", standalone=True,
                            meeting_id="", manual_destination=True, knowledge_mode="off",
                            supplement="ONLY_USER_MATERIAL")
        self.short = self.case.create()
        clock = patch.object(server, "utcnow", return_value="2026-12-24T02:00:00+00:00")
        clock.start()
        self.addCleanup(clock.stop)

    def choices(self, **overrides):
        code, choices = self.call("/api/ai/drafts/choices", dict(self.request, **overrides))
        self.assertEqual(200, code, choices)
        return choices["drafts"]

    def target(self, draft):
        return dict(self.request, replace_body_only=True, target_id=draft["id"],
                    target_revision=draft["revision"], target_round_token=draft["round_token"])

    def preview(self, draft, **fields):
        request = dict(self.target(draft), **fields)
        with patch.object(server, "_call_ai", return_value=(texts.EXTERNAL, None)):
            code, result = self.call("/api/ai/draft", request)
        self.assertEqual(200, code, result)
        self.assertNotIn("draft_id", result)
        chosen = result["replacement"]
        self.assertEqual(chosen["id"], draft["id"])
        self.assertEqual(chosen["round_token"], draft["round_token"])
        self.assertIn("ONLY_USER_MATERIAL", result["prompt"])
        self.assertNotIn("现场测试不足", result["prompt"])
        self.assertNotIn("PRIVATE_SCOPE", str(result))
        return dict(chosen, replace_body_only=True, topic_id="101", content=result["content"])

    def test_unlinked_preview_can_replace_older_decision_without_touching_its_sibling(self):
        with patch.object(server, "_call_ai", return_value=("Recovery demo verified.\n[[basis:V1]]", None)):
            report = self.case.create("report")
        self.store.comment_on_review_draft(self.short["id"], self.short["revision"], 0, 4, "核对 H3", "operator")
        short, other = self.choices()
        self.assertEqual((short["notice_format"], other["notice_format"]), ("short", "report"))
        self.assertEqual(short["week"], picker.workflow.WEEK)
        self.assertNotEqual(short["week"], server._meeting_week(None))
        edit = self.preview(short)
        self.assertEqual(edit["decision"], "部分通过并结项")
        self.assertEqual(self.store.review_document(short["id"])["round_token"], short["round_token"])
        code, prompt = self.call("/api/drafts/edit", edit)
        self.assertEqual(code, 400, prompt)
        self.assertIn("192 USD", prompt["manual_save"])
        self.assertEqual(self.store.review_document(short["id"])["round_token"], short["round_token"])
        confirmed = dict(edit, manual_full_text=True)
        code, updated = self.call("/api/drafts/edit", confirmed)
        self.assertEqual(code, 200, updated)
        self.assertEqual(updated["draft_content"], edit["content"])
        self.assertEqual(updated["reply_week"], short["week"])
        self.assertEqual(updated["reply_number"], short["reply_number"])
        for field in ("meeting_id", "resolution", "notice_format"):
            self.assertEqual(updated["basis"][field], self.short["basis"][field])
        # Retain the archived facts, but never present checks of the old text as current.
        original = self.short["basis"]["draft_context"]
        stored = json.loads(self.store.review_draft(short["id"])["basis_json"])
        self.assertEqual(stored["draft_context"], original)
        view = updated["basis"]["draft_context"].copy()
        review = view.pop("evidence_review")
        self.assertTrue(review["stale"] and review["needs_review"])
        self.assertNotIn("body_digest", review)
        self.assertEqual(view, {k: v for k, v in original.items() if k != "evidence_review"})
        self.assertEqual(updated["history"][0]["comments"][0]["body"], "核对 H3")
        self.assertEqual(updated["history"][0]["final"], self.short["draft_content"])
        self.assertEqual(updated["comments"], [])
        self.assertEqual(updated["status"], "pending")
        self.assertEqual(self.store.review_document(report["id"])["round_token"], report["round_token"])
        self.assertEqual(self.call("/api/drafts/edit", confirmed)[0], 409)
        self.assertEqual(len(self.choices()), 2)

    def test_reject_stale_mixed_incomplete_and_published_targets(self):
        short, = self.choices()
        for changes in (dict(topic_id="202"), dict(target_round_token="stale"),
                        dict(replace_body_only=False), dict(manual_destination=False),
                        dict(minutes_selection=[]), dict(target_revision="stale")):
            with self.subTest(changes=changes):
                code, _ = self.call("/api/ai/draft", dict(self.target(short), **changes))
                self.assertIn(code, (400, 409))
        edit = dict(self.preview(short), manual_full_text=True)
        for changes in (dict(topic_id="202"), dict(decision_stamp="stale"),
                        dict(round_token="stale"), dict(revision="stale")):
            self.assertEqual(409, self.call("/api/drafts/edit", dict(edit, **changes))[0])
        wrong = dict(edit, content=edit["content"].replace("$192", "$299"))
        self.assertEqual(400, self.call("/api/drafts/edit", wrong)[0])
        self.assertEqual(self.store.review_document(short["id"])["round_token"], short["round_token"])
        self.store.comment_on_review_draft(short["id"], short["revision"], 0, 4, "新批注", "operator")
        self.assertEqual(409, self.call("/api/drafts/edit", edit)[0])
        self.assertEqual(self.store.review_document(short["id"])["history"], [])
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET published_post_id=12345, published_floor=44 WHERE id=?", (short["id"],))
        self.assertEqual([], self.choices())
        self.assertEqual(409, self.call("/api/ai/draft", self.target(short))[0])
        self.assertEqual(409, self.call("/api/drafts/edit", edit)[0])

    def test_new_and_overwrite_are_independent_in_both_directions(self):
        code, result = self.call("/api/ai/draft", self.request)
        self.assertEqual(200, code, result)
        independent = self.store.review_document(result["draft_id"])
        self.assertTrue(independent["basis"]["standalone"])
        self.assertNotEqual(result["draft_id"], self.short["id"])
        self.assertEqual(self.store.review_document(self.short["id"])["revision"], self.short["revision"])
        linked = dict(self.request, standalone=False, meeting_id=self.short["basis"]["meeting_id"],
                      template=picker.AUTO, supplement="")
        drafts = self.choices(**linked)
        self.assertEqual(len(drafts), 2)
        dest = next(draft for draft in drafts if draft["standalone"])
        code, result = self.call("/api/ai/draft", dict(self.target(dest), **linked))
        self.assertEqual(200, code, result)
        self.assertIn("replacement", result)
        self.assertEqual(self.store.review_document(dest["id"])["round_token"], dest["round_token"])
        edit = dict(result["replacement"], topic_id="101", content=result["content"], replace_body_only=True)
        code, updated = self.call("/api/drafts/edit", edit)
        self.assertEqual(200, code, updated)
        self.assertEqual(updated["basis"], independent["basis"])
        self.assertEqual(updated["history"][0]["content"], independent["draft_content"])
        self.assertEqual(updated["draft_content"], result["content"])
        code, fresh = self.call("/api/ai/draft", linked)
        self.assertEqual(200, code, fresh)
        self.assertNotIn(fresh["draft_id"], (self.short["id"], dest["id"]))
        self.assertEqual(len(self.choices()), 3)


class ManualDestinationBrowser(unittest.TestCase):
    """Use the real choices, generation and edit HTTP handlers from the offline page."""

    @classmethod
    def setUpClass(cls):
        picker.browser.PaymentSwitchUI.setUpClass.__func__(cls)

    def test_standalone_to_linked_draft_with_real_preview_and_confirmation(self):
        picker.browser.PaymentSwitchUI.setUp(self)
        page = self.page
        page.set_default_timeout(12000)
        fixture = ManualDestination()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        original = fixture.short
        calls = []

        def request(path, data):
            code, result = fixture.call(path, data)
            calls.append((path, code))
            return [code, result]

        page.expose_function("localRequest", request)
        page.evaluate("""()=>{
          const previousApi = api;
          window.confirms=[];
          window.confirm=msg=>{confirms.push(msg);return true};
          api=async(path,options)=>{
            if(!['/api/ai/drafts/choices','/api/ai/draft','/api/drafts/edit'].includes(path))
              return previousApi(path,options);
            const [status,data]=await localRequest(path,JSON.parse(options.body));
            if(status!==200)throw Object.assign(new Error(data.error),{status,manualSave:data.manual_save});
            return data;
          };
        }""")
        self.url.fill("https://talk.nervos.org/t/101")
        self.url.blur()
        page.locator("#draftTemplate").select_option(value="进展 · 日常回应")
        self.extra.fill("ONLY_USER_MATERIAL")
        self.assertEqual(page.locator("#draftMeeting").input_value(), "")
        with patch.object(server, "_call_ai", return_value=(texts.EXTERNAL, None)):
            page.locator("#generateDraft").click()
            choice = page.locator("dialog[open]").filter(has_text="选择起草操作")
            self.assertEqual(choice.locator("select").input_value(), "")
            choice.locator("select").select_option(str(original["id"]))
            choice.get_by_text("生成覆盖预览").click()
            preview = page.locator("dialog[open]").filter(has_text="核对要覆盖的草稿")
            self.assertIn("部分通过并结项", preview.inner_text())
            self.assertEqual(fixture.store.review_document(original["id"])["history"], [])
            preview.get_by_text("确认覆盖正文").click()
            page.locator("#draftStatus").filter(has_text="已替换所选草稿正文").wait_for()
        # The unsaved-input warning precedes the separate amount confirmation.
        prompts = page.evaluate("confirms")
        self.assertIn("清空这些内容", prompts[0])
        self.assertEqual(sum("192 USD" in text for text in prompts[1:]), 1, prompts)
        self.assertEqual(calls, [("/api/ai/drafts/choices", 200), ("/api/ai/draft", 200),
                                 ("/api/drafts/edit", 400), ("/api/drafts/edit", 200)])
        current = fixture.store.review_document(original["id"])
        self.assertEqual(current["draft_content"], self.output.input_value())
        self.assertEqual(current["basis"]["resolution"], original["basis"]["resolution"])
        self.assertEqual(current["history"][0]["final"], original["draft_content"])
