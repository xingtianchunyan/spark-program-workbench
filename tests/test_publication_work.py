"""Checks for a draft that is prepared, reviewed, scheduled and posted in different weeks."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import agenda_rounds, business_records, publication_work as work
from spark_web.storage import Store, ReviewConflict, utcnow

ORIGINAL = "2026-12-09"
NEXT = "2026-12-16"


class PublicationWork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "review.db")

    def test_beijing_cutover_and_real_post_date_are_independent(self):
        plan = dict(publish_on="2026-12-15")
        self.assertEqual(work.dates(plan, "2026-12-15T15:59:59Z")["publish_due"], "今日计划")
        self.assertEqual(work.dates(plan, "2026-12-15T16:00:00Z")["publish_due"], "逾期")
        did = self.store.save_review_draft("101", "Alpha", "", "", "draft", reply_week=ORIGINAL)
        doc = self.store.mark_review_draft(did, "operator")
        planned = self.store.plan_draft_publication(did, "operator", doc["revision"], "", "2026-12-15")
        self.assertEqual(planned["my_review"], doc["my_review"])
        self.assertEqual(planned["revision"], doc["revision"])
        self.assertEqual(planned["viewer_status"], "reviewed")
        post = dict(id=91, post_number=5, created_at="2026-12-17T12:00:00Z", url="https://talk.nervos.org/t/101/5")
        with patch("spark_web.storage.utcnow", return_value="2026-12-25T02:01:00+00:00"):
            linked = self.store.set_draft_publication(did, doc["revision"], "operator", post)
        self.assertEqual(linked["published_at"], post["created_at"])
        self.assertEqual(linked["publication_linked_at"][:10], "2026-12-25")
        self.assertEqual(linked["published_week"], NEXT)
        self.assertEqual(linked["publish_due"], "")
        self.assertEqual(linked["reply_week"], ORIGINAL)
        self.assertEqual(linked["publish_on"], "2026-12-15")
        with self.assertRaises(ReviewConflict):
            self.store.plan_draft_publication(did, "operator", doc["revision"], "2026-12-15", "")
        unlinked = self.store.set_draft_publication(did, linked["revision"], "operator", None)
        self.assertFalse(unlinked["publication_linked_at"])
        self.assertEqual(unlinked["publish_on"], "2026-12-15")

    def test_expiry_is_not_approval_and_candidates_are_not_publications(self):
        row = dict(viewer_status="reviewed", my_review={"automatic": True})
        self.assertEqual(work.progress({}, row), "审阅到期未表态")
        self.assertEqual(work.progress({}, dict(row, publication_candidates="[{}]")), "待核对发布关联")
        row["my_review"] = {"automatic": False}
        self.assertEqual(work.progress({}, row), "待委员审阅")
        self.assertEqual(work.progress({"count": 2}, row), "已审待发")
        self.assertEqual(work.progress({"count": 3, "modified": True}, row), "待改或复审")
        self.assertEqual(work.progress({"count": 3, "unresolved": 1}, row), "待改或复审")

    def test_late_input_and_material_edits_prompt_recheck_but_week_change_does_not(self):
        def sync(week, floor):
            with self.store.transaction() as conn:
                agenda_rounds.sync(conn, week, {"101": dict(title="Alpha", bucket="in_progress",
                                                           latest_op_floor=floor, latest_hash=str(floor))}, [], utcnow())
        def item():
            record = next(r for r in business_records.project(self.store, []) if r["week"] == ORIGINAL)
            return record["drafts"][0]
        sync(ORIGINAL, 3)
        did = self.store.save_review_draft("101", "Alpha", "", "", "draft", reply_week=ORIGINAL)
        sync(NEXT, 3)
        self.assertFalse(item()["notices"])
        self.store.save_meeting_opinion("101", ORIGINAL, "hanssen", "", "公开回复调整措辞")
        self.assertIn("委员意见", "".join(item()["notices"]))
        sync(NEXT, 4)
        self.assertIn("申请人材料", "".join(item()["notices"]))
        doc = self.store.review_document(did)
        self.store.change_round(did, doc["round_token"], "operator", decision_ack=item()["decision_stamp"])
        self.assertFalse(item()["notices"])
        self.assertFalse(item()["reasons"])
        sync(NEXT, 5)
        self.assertTrue(item()["reasons"])


if __name__ == "__main__":
    unittest.main()
