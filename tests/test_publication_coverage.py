"""Publication links remain immutable when weekly coverage is uncertain."""
from unittest import TestCase

import test_mcp_weekly as fixture
from spark_web import mcp_weekly, publication_coverage


PAYMENT = """Hi @applicant,

The first installment (20%, 129,032 CKB) has been disbursed.

The funding has been transferred to the project's multi-signature wallet.
Transaction hash [redacted].

Please confirm receipt of the funds and we look forward to your first update.

Best,
xingtian
On behalf of the Spark Program Committee"""
TOPIC = "771"


class Coverage(TestCase):
    def setUp(self):
        f = self.f = fixture.WeeklyTools()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.resolution = fixture.resolution(
            TOPIC, "肯定与鼓励", round="1", weekly_phase="in_progress", review_scene="progress",
            note="钱包操作很简洁，希望了解如何实现。")
        f.meetings.append(dict(id="manual", date=fixture.WEEK, resolutions=[self.resolution]))

    def post(self, body=PAYMENT, floor=16, basis=None, publish=True, week=fixture.WEEK):
        store = self.f.store
        draft = store.save_review_draft(TOPIC, "Project", "", "Reply", body, reply_week=week,
                                        basis=basis, replace_untouched=False)
        if publish:
            doc = store.mark_review_draft(draft, fixture.HOST)
            store.set_draft_publication(draft, doc["revision"], fixture.HOST,
                dict(id=9700+floor, post_number=floor, url=f"https://talk.nervos.org/t/{TOPIC}/{floor}",
                     created_at=week+"T11:00:00Z"))
        return draft

    def record(self):
        return next(r for r in self.f.read(mcp_weekly.snapshot)["records"]
                    if r["topic_id"] == TOPIC and r["week"] == fixture.WEEK)

    def test_payment_and_committee_question_are_separate(self):
        draft = self.post()
        before = self.f.store.review_document(draft)
        record = self.record()
        self.assertIn("#16", record["publication_warning"])
        self.assertIn("打款通知", record["publication_warning"])
        self.assertIn("复核决议与回复", record["tasks"])
        self.assertNotIn("起草正式回复", record["tasks"])
        self.assertEqual(record["drafts"][0]["floor"], 16)
        item, = self.f.read(mcp_weekly.rows, fixture.WEEK)["items"]
        self.assertEqual((item["status"], item["drafts"][0]["floor"]), ("待核对", 16))
        self.assertFalse(item["selectable"] or item["confirmable"])
        self.assertIn("#16", item["reason"])
        check = self.f.read(mcp_weekly.check, fixture.WEEK)
        self.assertEqual((check["counts"]["recheck"], check["counts"]["ready"]), (1, 0))
        self.assertIn("recheck", check["items"][0]["flags"])
        self.assertEqual(self.f.store.review_document(draft), before)
        self.assertEqual(before["viewer_status"], "published")

    def test_only_a_published_answer_can_clear_the_discrepancy(self):
        self.post()
        followup = self.post("We liked the UX. How did you simplify signing?", publish=False)
        self.assertIn("publication_warning", self.record())
        doc = self.f.store.mark_review_draft(followup, fixture.HOST)
        self.f.store.set_draft_publication(followup, doc["revision"], fixture.HOST,
            dict(id=9718, post_number=18, url=f"https://talk.nervos.org/t/{TOPIC}/18",
                 created_at=fixture.WEEK+"T18:00:00Z"))
        self.assertNotIn("publication_warning", self.record())
        self.assertEqual([r["floor"] for r in self.record()["drafts"]], [16, 18])

    def test_linked_resolution_and_combined_reply_do_not_trigger_payment_heuristic(self):
        self.post(basis=dict(meeting_id="manual", resolution_index=0, resolution=self.resolution))
        self.assertNotIn("publication_warning", self.record())
        mixed = publication_coverage.evidence(16, PAYMENT + "\n请解释实现方式。", {}, None)
        self.assertFalse(mixed.payment_only)
        for body in ("We will pay the first installment.", "首款尚未发放。", "> "+PAYMENT.splitlines()[2]):
            self.assertFalse(publication_coverage.evidence(16, body, {}, None).payment_only)

    def test_specific_request_after_old_publication_needs_a_check(self):
        self.resolution.update(decision="回应问题", request_floor="19")
        self.post("Thanks for sending the demo.", floor=16)
        self.assertIn("#19", self.record()["publication_warning"])
        self.post("The new demo works for us.", floor=20)
        self.assertNotIn("publication_warning", self.record())

    def test_no_cross_week_match_or_assumption_from_an_unpublished_payment(self):
        self.post(week=fixture.OLD)
        self.post(publish=False)
        self.assertNotIn("publication_warning", self.record())

    def test_resolution_scope_excludes_settlement_and_earlier_rounds(self):
        post = publication_coverage.evidence(16, PAYMENT, {}, None)
        for choice in ("同意拨款", "通过并结项", "部分通过并结项", "关闭", "暂无沟通"):
            self.assertFalse(publication_coverage.warning({}, [dict(decision=choice)], [post]))
        self.assertFalse(publication_coverage.warning(
            dict(round_number=2), [self.resolution], [post]))
        self.assertTrue(publication_coverage.warning(
            dict(round_number=1, weekly_resolution=self.resolution), [], [post]))
