"""Regression coverage for the fixed weekly completion notice, using synthetic payments."""
import unittest
from unittest.mock import patch

from spark_web import decision_guard, legacy, server
import test_execution_drafts as fixtures
from test_final_receipts import BASE, TX, URL


class CompletionNoticeTests(unittest.TestCase):
    def setUp(self):
        f = self.fixture = fixtures.ExecutionDraftTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        title = "Tranfr — Programmable Recovery for CKB"
        f.topic.update(title=title)
        f.post.update(author="SalmanDev", title=title)
        f.row.clear()
        f.row.update(BASE, project=title, grant_ckb="697633.75", paid_ckb="139526.75")

    def render(self, **changes):
        item = self.fixture.preview(**changes)
        self.assertTrue(item["selected"], item)
        payload = dict(topic_id="101", meeting_id="m", template=item["template"], minutes_batch=True,
                       minutes_phase="in_progress", notice_format="short", resolution_index=0,
                       resolution_fingerprint=item["resolution_fingerprint"])
        with patch.object(server, "_call_ai", side_effect=AssertionError("unexpected model call")), \
                patch.object(server, "load_env", return_value={}):
            plan = legacy.ai_draft_plan(payload, forum_username="xingtianchunyan")
            self.assertFalse(plan["stages"])
            body = server._render_draft(plan)[1]
        return body, plan["draft_basis"]

    def test_full_notice_and_protected_paragraphs(self):
        body, basis = self.render()
        self.assertEqual(body, f"""Hi @SalmanDev,

The committee has completed its final review. Congratulations on the successful completion of Tranfr!

The final installment of 558,107 CKB (80% of the total grant) has been disbursed.

Transaction hash: [{TX}]({URL}).

Please confirm receipt. The completion report will be published separately.

Best,
xingtian
On behalf of the Spark Program Committee""")
        paragraphs = basis["paragraph_evidence"]["paragraphs"]
        self.assertEqual([p["text"] for p in paragraphs], body.split("\n\n")[1:-1])
        self.assertTrue(all("D" in p["source_ids"] for p in paragraphs))
        document = dict(basis=basis, draft_content=body)
        for target in ("[" + TX + "]", URL, "558,107", "80%"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                decision_guard.validate_edit(document, body.replace(target, "changed"))

    def test_partial_notice_uses_tracked_name_and_only_the_paid_amount(self):
        projects = [dict(topic_id=202, short_name="Other"), dict(topic_id=101, short_name="Demo")]
        with patch.object(legacy.project_tracking, "load", return_value={"projects": projects}):
            body, _ = self.render(decision="部分通过并结项", funding_action="approve", budget="20%",
                                  grant_ckb="500000", paid_ckb="100000", payout_ckb="100000",
                                  settlement_tx=TX, settlement_ckb="100000", settlement_status="paid",
                                  note="部分验收，已核实恢复流程。")
        self.assertIn("completion of Demo based on the accepted portion of the work.", body)
        self.assertIn("The unapproved balance of the grant will not be disbursed.", body)
        self.assertNotIn("Congratulations", body)
        self.assertIn("100,000 CKB (20% of the total grant) has been disbursed.", body)
        self.assertIn(f"[{TX}]({URL})", body)
        self.assertIn("Please confirm receipt.", body)

    def test_approved_only_is_not_documented_as_paid(self):
        body, _ = self.render(note="委员会同意结项。", settlement_status="approved")
        self.assertIn("approved a final payment of 558,107 CKB", body)
        for text in ("disbursed", "confirm receipt", "Transaction hash", "published separately"):
            self.assertNotIn(text, body)

    def test_ckb_only_receipt_uses_approximate_percentage(self):
        body, _ = self.render(grant_ckb="697634", paid_ckb="139527", note="尾款已付 558107 CKB。" + URL)
        self.assertIn("approximately 80% of the total grant", body)

    def test_name_falls_back_to_topic_and_never_inserts_a_mention_or_link(self):
        for project in ("https://example.com/team", "#101", "@other", "（无标题）"):
            self.assertEqual(legacy._completion_project("101", dict(project=project), self.fixture.post), "Tranfr")
        self.assertEqual(legacy._completion_project("101", {}, dict(title="@someone")), "")
