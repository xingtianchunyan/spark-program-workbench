"""Manual full-text replacement in the review queue, using a synthetic final review."""
import json
import unittest

import test_completion_prose as sample
import test_unified_minutes_api as minutes
from spark_web import decision_guard

# Keep the real document out of the source package. Exercise its Markdown,
# historical deduction, partial award, rounded CKB display and sign-off.
EXTERNAL = """Hello, @Applicant:

Thanks for explaining the field trial and sharing the logs.

After discussion, the committee has decided to approve the demo project’s request for partial completion.

Please make the following updates to the final report:

- Revise the H3 conclusion to match the trial.
- Include a breakdown of the funds spent.

**Final Funding Decision**

The committee has approved a final funding amount of **$600**. After deducting the $408 already disbursed, the remaining amount is **$192 (approximately 163,962 CKB)**, using the original approval rate.

Sincerely,
Example reviewer
On behalf of the test committee"""


class ManualFullText(unittest.TestCase):
    def setUp(self):
        self.fixture = minutes.UnifiedMinutesApi()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.store, self.call = self.fixture.store, self.fixture.call
        case = sample.CompletionProseTests()
        try:
            self.original, self.basis = case.render(sample.OLD)
        finally:
            case.doCleanups()
        self.basis["meeting_id"] = self.fixture.manual["id"]
        self.fixture.manual["resolutions"][0] = self.basis["resolution"]
        self.draft_id = self.store.save_review_draft(
            "101", "MeterNet", self.basis["resolution"]["main_post_url"],
            "结项", self.original, basis=self.basis, reply_week=minutes.WEEK)
        self.initial = self.get()

    def get(self):
        status, doc = self.call(f"/api/drafts/item?id={self.draft_id}&proposal=0")
        self.assertEqual(200, status, doc)
        return doc

    def save(self, doc, body=EXTERNAL, **overrides):
        data = dict(id=self.draft_id, content=body, revision=doc["revision"], manual_full_text=True,
                    decision_stamp=doc["decision_stamp"], round_token=doc["round_token"])
        data.update(overrides)
        return self.call("/api/drafts/edit", data)

    def test_preview_and_confirm_then_reopen_and_submit_round(self):
        doc = self.initial
        with self.assertRaisesRegex(ValueError, "完整保留"):
            decision_guard.validate_edit(doc, EXTERNAL, human_edit=True)
        status, preview = self.save(doc, manual_full_text=False)
        self.assertEqual(status, 400, preview)
        prompt = preview["manual_save"]
        for term in ("部分通过并结项", "408 USD", "192 USD", "600 USD", "163,962.35294117 CKB"):
            self.assertIn(term, prompt)
        self.assertNotIn("DONT_SHOW", prompt)
        self.assertEqual(self.get()["round_token"], doc["round_token"])
        text = EXTERNAL + "  \n\n  保留 Markdown 行尾空格。  \n"
        status, changed = self.save(doc, text.replace("\n", "\r\n"))
        self.assertEqual(status, 200, changed)
        updated = self.get()
        self.assertEqual(updated["draft_content"], text)
        self.assertEqual(updated["round_base"], self.original)
        self.assertTrue(updated["modified"])
        self.assertTrue(any("人工全文" in line for line in updated["record_notices"]))
        self.assertEqual(updated["basis"]["manual_full_text"]["actor"], "operator")
        for key in ("resolution", "paragraph_evidence"):
            self.assertEqual(updated["basis"][key], doc["basis"][key])
        # The stored evidence remains intact. The view must flag checks of the old text.
        original = doc["basis"]["draft_context"]
        stored = json.loads(self.store.review_draft(self.draft_id)["basis_json"])
        self.assertEqual(stored["draft_context"], original)
        view = updated["basis"]["draft_context"].copy()
        review = view.pop("evidence_review")
        self.assertTrue(review["stale"] and review["needs_review"])
        self.assertNotIn("body_digest", review)
        self.assertEqual(view, {k: v for k, v in original.items() if k != "evidence_review"})
        self.assertEqual(updated["decision_stamp"], doc["decision_stamp"])
        self.assertFalse(updated["published_post_id"])
        self.assertEqual(409, self.save(doc)[0])
        code, result = self.call("/api/drafts/round", dict(id=self.draft_id, round_token=updated["round_token"],
                                                         decision_stamp=updated["decision_stamp"]))
        self.assertEqual(200, code, result)
        current = self.get()
        self.assertEqual(current["draft_content"], text)
        self.assertFalse(current["modified"])
        self.assertEqual(current["history"][-1]["final"], text)
        self.assertEqual(current["history"][-1]["content"], self.original)
        self.assertEqual(self.fixture.app.ai_calls, [])

    def test_reedit_after_reopening_and_real_change_in_minutes(self):
        self.assertEqual(200, self.save(self.initial)[0])
        edited = EXTERNAL.replace("Hello, @Applicant:", "Dear @Applicant,")
        self.assertEqual(200, self.save(self.get(), edited)[0])
        current = self.get()
        self.assertEqual(current["draft_content"], edited)
        rows = self.fixture.manual["resolutions"]
        rows[0] = dict(rows[0], note="另有新的决议说明")
        self.assertNotEqual(current["decision_stamp"], self.get()["decision_stamp"])
        self.assertEqual(409, self.save(current)[0])
        self.assertEqual(edited, self.get()["draft_content"])

    def test_new_approvals_comments_and_decision_stamp_cannot_be_lost(self):
        doc = self.initial
        self.assertEqual(409, self.save(doc, decision_stamp="old")[0])
        self.assertEqual(409, self.save(doc, round_token=None)[0])
        self.store.comment_on_review_draft(self.draft_id, doc["revision"], 0, 5, "原开头", "a")
        self.assertEqual(409, self.save(doc)[0])
        with_comment = self.get()
        self.store.set_review_approval(self.draft_id, "b", doc["revision"], True, round_token=with_comment["round_token"])
        self.assertEqual(409, self.save(with_comment)[0])
        fresh = self.get()
        self.assertTrue(fresh["approvals"])
        code, result = self.save(fresh)
        self.assertEqual(200, code, result)
        self.assertFalse(result["approvals"])
        self.assertEqual(result["comments"][0]["body"], "原开头")
        self.assertIsNone(result["comments"][0]["start_offset"])

    def test_protected_amounts_transfers_empty_and_viewer(self):
        doc = self.initial
        for invalid in ("", " ", "a"*100001, EXTERNAL.replace("$192", "$193"),
                        EXTERNAL.replace("$192", "$600"), EXTERNAL.replace("$600", "$192"),
                        EXTERNAL.replace("$408", "$192"),
                        EXTERNAL.replace("163,962", "163,963"), EXTERNAL.replace("$408", "$407"),
                        EXTERNAL + "\nThe final payment has been disbursed.",
                        EXTERNAL + "\n0x" + "a"*64, self.original.replace("192 USD", "193 USD")):
            with self.subTest(text=invalid[-42:]):
                code, error = self.save(doc, invalid)
                self.assertEqual(400, code, str(error)[:160])
                self.assertNotIn("manual_save", error)
        self.assertEqual(400, self.save(doc, manual_full_text="true")[0])
        with self.store.transaction() as conn:
            conn.execute("UPDATE users SET role='viewer' WHERE username='operator'")
        self.assertEqual(403, self.save(doc)[0])
        self.assertNotIn("manual_save", self.save(doc, manual_full_text=False)[1])
        self.assertEqual(self.original, self.get()["draft_content"])

    def test_receipt_cannot_be_dropped_and_the_strict_editor_stays_available(self):
        from spark_web import manual_text
        context = self.initial["basis"]["draft_context"]
        for field, value in (("settlement_receipt", {"amount":"100"}), ("materials", {"payment":{"amount":"100"}}),
                             ("approval", {"confirmed":True})):
            patched = dict(context, **{field: value})
            document = dict(self.initial, basis=dict(self.initial["basis"], draft_context=patched))
            self.assertIsNone(manual_text.confirmation(document, EXTERNAL))
        with self.assertRaises(ValueError):
            decision_guard.validate_edit(self.initial, EXTERNAL)
        edited = self.original.replace("revise the assessment", "correct the assessment")
        self.assertNotEqual(self.original, edited)
        code, result = self.save(self.initial, edited, manual_full_text=False)
        self.assertEqual(200, code, result)
        self.assertNotIn("manual_full_text", result["basis"])
