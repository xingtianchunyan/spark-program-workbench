"""A late publication match must invalidate the carried source, not the topic."""
import unittest
from unittest.mock import patch

import test_meeting_draft_api as fixture
from spark_web import agenda_rounds, server


FIRST, NEXT = "2026-12-02", "2026-12-09"
DRAFT = "/api/ai/draft"


class PriorPublicationGuard(unittest.TestCase):
    def setUp(self):
        self.app = fixture.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.enterContext(patch.object(server.legacy, "ai_credentials", return_value=("kimi", "fake", "test")))
        self.store = self.app.store
        self.app.meeting.update(date="2026-12-15", supplement_week=NEXT)
        self.app.meeting["resolutions"][0].update(decision="待定", budget="", note="请补充演示。")
        cards = {"101": dict(title="Alpha", bucket="pre_review")}
        with self.store.transaction() as db:
            agenda_rounds.sync(db, FIRST, cards, [], server.utcnow())
        self.store.save_meeting_opinion("101", FIRST, "hanssen", "待定", "上周意见")
        self.old = self.store.save_review_draft("101", "Alpha", "", "reply", "old", reply_week=FIRST)
        self.review = self.store.mark_review_draft(self.old, "local-admin")
        with self.store.transaction() as db:
            agenda_rounds.sync(db, NEXT, cards, [], server.utcnow())
        self.payload = self.app.draft_payload(self.app.plan()["items"][0])

    def publish(self):
        self.store.set_draft_publication(self.old, self.review["revision"], "local-admin",
            dict(id=33, post_number=3, url="https://talk.nervos.org/t/101/3", created_at=FIRST))

    def test_stale_plan_single_and_opinion_requests_blocked_but_import_allowed(self):
        snapshot = self.store.weekly_meeting_opinions(NEXT)["101"]
        self.publish()
        alpha, beta = self.app.plan()["items"]
        self.assertEqual((alpha["action"], alpha["selected"], beta["action"]), ("blocked", False, "generate"))
        for payload in (self.payload, dict(topic_id="101", meeting_id="m1"),
                        dict(topic_id="101", opinion_week=NEXT, opinion_batch=True,
                             opinion_fingerprint=snapshot["fingerprint"])):
            self.assertEqual(self.app.call(DRAFT, payload)[0], 409)
        self.assertFalse(self.app.ai_calls)
        self.app.meeting.pop("supplement_week")
        row = self.app.plan()["items"][0]
        self.assertEqual(row["action"], "generate")
        code, result = self.app.call(DRAFT, self.app.draft_payload(row))
        self.assertEqual(code, 200, result)
        self.assertNotIn("committee_opinions", result["draft_basis"])

    def test_publication_during_generation_discards_stale_reply(self):
        # An older sync could have emptied the inherited list but left the
        # supplement in place. The write must not depend on an opinion snapshot.
        with self.store.transaction() as db:
            info = agenda_rounds.read(db, "101", NEXT)
            agenda_rounds.write(db, "101", NEXT, dict(info, inherited=[]))

        def generate(*args, **kwargs):
            self.publish()
            return "No longer needed", None

        with patch.object(server, "_call_ai", side_effect=generate) as model:
            code, response = self.app.call(DRAFT, self.payload)
            model.assert_called_once()
        self.assertEqual(code, 409, response)
        self.assertFalse(self.store.query("SELECT id FROM review_drafts WHERE reply_week=?", (NEXT,)))
