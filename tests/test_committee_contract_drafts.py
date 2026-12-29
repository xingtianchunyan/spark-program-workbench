"""HTTP contract for a member's draft summaries, using only local test identities."""
from datetime import datetime
import unittest
from unittest.mock import patch

from spark_web import server
import test_committee_tasks as fixture


BASE = "/api/committee-tasks/drafts"
URL = BASE + "?contract=v1"
FIELDS = {
    "review_round_number", "draft_id", "topic_id", "title", "reply_week", "reply_number", "viewer_status",
    "review_state", "wording_approved", "review_due_at", "publish_on", "publish_due",
    "published_floor",
}


class DraftContract(unittest.TestCase):
    def setUp(self):
        case = fixture.TaskPanel()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.store, self.get, self.draft, self.week = case.store, case.get, case.draft, case.week
        self.wallet, self.cached = case.f.token, case.f.cached

    def read(self, token=None, status=None):
        path = URL if status is None else URL + "&status=" + status
        code, result = self.get(path, token=token, csrf=False)
        self.assertEqual(code, 200, result)
        self.assertEqual(set(result), {"contract", "member", "can_vote", "is_liaison", "status", "drafts"})
        self.assertEqual(result["contract"], "v1")
        self.assertEqual(result["status"], status or "pending")
        member = {"host": fixture.HOST, "editor": fixture.B, "team3": fixture.C}.get(token, fixture.A)
        self.assertEqual(result["member"], member)
        self.assertIs(result["can_vote"], member != fixture.HOST)
        self.assertIs(result["is_liaison"], member == fixture.HOST)
        self.assertIsInstance(result["drafts"], list)
        for row in result["drafts"]:
            self.assertEqual(set(row), FIELDS)
            self.assertEqual(row["viewer_status"], result["status"])
            self.assertIs(type(row["draft_id"]), int)
            self.assertIs(type(row["wording_approved"]), bool)
            self.assertIsNotNone(datetime.fromisoformat(row["review_due_at"]).tzinfo)
        self.assertNotIn("PRIVATE_", str(result))
        return result["drafts"]

    def test_reject_unbound_sessions_and_caller_selected_identities(self):
        self.draft()
        self.assertEqual(self.get(URL, authenticated=False)[0], 401)
        with patch.object(server.Handler, "_session", return_value=dict(role="guest", forum_username=fixture.A)):
            self.assertEqual(self.get(URL)[0], 401)
        with patch.object(server.Handler, "_session", return_value=dict(role="operator", forum_username="outsider")):
            self.assertEqual(self.get(URL)[0], 403)
        with patch.object(server, "WALLET_ONLY_LOGIN", True):
            self.assertEqual(self.get(URL, token="host")[0], 401)
            self.assertEqual(len(self.read(self.wallet)), 1)
        for query in ("", "?contract=", "?contract=v2", "?contract=v1&contract=v1", "?contract=v1&status=",
                      "?contract=v1&status=all", "?contract=v1&status=pending&status=published",
                      "?contract=v1&member=hanssen", "?contract=v1&username=operator", "?contract=v1&draft_id=1"):
            with self.subTest(query=query):
                code, result = self.get(BASE + query, token="editor")
                self.assertEqual(code, 400)
                self.assertEqual(set(result), {"error"})

    def test_independent_targets_within_and_across_weeks_agree_with_home(self):
        self.assertEqual(self.read(), [])
        first, second, old = self.draft(), self.draft(), self.draft("2025-02-05")
        rows = self.read()
        self.assertEqual(self.read(status="pending"), rows)
        self.assertEqual([(d["draft_id"], d["reply_week"], d["reply_number"]) for d in rows],
                         [(first, self.week, 1), (second, self.week, 2), (old, "2025-02-05", 1)])
        for d in rows:
            self.assertEqual(d["topic_id"], "500")
            self.assertEqual(d["title"], "Beta")
            self.assertIsNone(d["publish_on"])
            self.assertEqual(d["publish_due"], "")
            self.assertIsNone(d["published_floor"])
        code, home = self.get("/api/committee-tasks?contract=v1")
        self.assertEqual(code, 200, home)
        self.assertEqual([(t["draft_id"], t["week"], t["reply_number"]) for t in home["tasks"]["review"]],
                         [(d["draft_id"], d["reply_week"], d["reply_number"]) for d in rows])

    def test_round_display_tracks_each_draft_without_leaking_a_write_token(self):
        first, second = self.draft(), self.draft()
        doc = self.store.review_document(first, "operator")
        self.store.change_round(first, doc["round_token"], "operator")
        expected = {first: 2, second: 1}
        for token in (None, "editor", "team3", "host"):
            rows = self.read(token)
            code, home = self.get("/api/committee-tasks?contract=v1", token=token)
            self.assertEqual(code, 200)
            for items in (rows, home["tasks"]["review"]):
                self.assertEqual({r["draft_id"]: r["review_round_number"] for r in items}, expected)
                self.assertNotIn("round_token", str(items))
            for row in home["tasks"]["review"]:
                self.assertEqual(row["target"], dict(type="draft", topic_id="500", draft_id=row["draft_id"]))

    def test_approval_review_and_endorsement_are_personal_and_separate(self):
        item = self.draft()
        doc = self.store.review_document(item, "operator")
        self.store.set_review_approval(item, "operator", doc["revision"], True, round_token=doc["round_token"])
        row, = self.read()
        self.assertEqual(row["review_state"], "pending")
        self.assertTrue(row["wording_approved"])
        self.assertFalse(self.read("editor")[0]["wording_approved"])
        self.store.mark_review_draft(item, "operator")
        self.assertEqual(self.read(), [])
        mine, = self.read(status="reviewed")
        self.assertEqual(mine["review_state"], "reviewed")
        self.assertTrue(mine["wording_approved"])
        self.assertEqual(self.read("editor", "reviewed"), [])
        self.store.mark_review_draft(item, "editor", decision="endorsed", target_username="operator")
        other, = self.read("editor", "reviewed")
        self.assertEqual(other["review_state"], "endorsed")
        self.assertFalse(other["wording_approved"])
        self.assertEqual(self.read("host")[0]["review_state"], "pending")

    def test_expiry_is_not_agreement_and_reopening_resets_only_one_clock(self):
        item = self.draft()
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET created_at='2000-01-01',review_started_at=NULL WHERE id=?", (item,))
        self.assertEqual(self.read(), [])
        row, = self.read(status="reviewed")
        self.assertEqual(row["review_state"], "expired")
        self.assertFalse(row["wording_approved"])
        self.assertEqual(row["review_due_at"], "2000-01-08T00:00:00+00:00")
        self.assertEqual(self.store.query("SELECT * FROM review_draft_reviews"), [])
        doc = self.store.review_document(item, "operator")
        self.store.reopen_review_draft(item, "operator", round_token=doc["round_token"])
        self.assertEqual(self.read()[0]["review_state"], "pending")
        self.assertEqual(self.read("editor", "reviewed"), [row])

    def test_publication_is_shared_but_does_not_fabricate_a_review(self):
        item = self.draft()
        doc = self.store.review_document(item, "operator")
        self.store.plan_draft_publication(item, "operator", doc["revision"], "", "2000-01-01")
        planned, = self.read("editor")
        self.assertEqual((planned["publish_on"], planned["publish_due"]), ("2000-01-01", "逾期"))
        accepted = self.store.mark_review_draft(item, "operator")
        self.store.set_draft_publication(item, accepted["revision"], "operator", dict(
            id=12345, post_number=2, url="https://talk.nervos.org/t/500/2", created_at=self.week))
        self.assertEqual(self.read(status="reviewed"), [])
        self.assertEqual(self.read("editor"), [])
        for token, state in [(None, "reviewed"), ("editor", "pending")]:
            row, = self.read(token, "published")
            self.assertEqual((row["draft_id"], row["published_floor"]), (item, 2))
            self.assertEqual(row["publish_due"], "")
            self.assertEqual(row["review_state"], state)
            self.assertFalse(row["wording_approved"])

    def test_summary_excludes_private_text_and_reviewer_data_and_does_not_persist(self):
        item = self.draft()
        doc = self.store.review_document(item, "operator")
        self.store.comment_on_review_draft(item, doc["revision"], 0, 2, "PRIVATE_COMMENT", "operator")
        self.store.mark_review_draft(item, "editor")
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET title='', publication_candidates=? WHERE id=?",
                         ('["PRIVATE_CANDIDATE"]', item))
        self.cached["items"]["pending"][0]["title"] = "Recovered title"

        def snapshot():
            return [self.store.query("SELECT * FROM " + table)
                    for table in ("review_drafts", "review_draft_comments", "review_draft_reviews", "audit_events")]

        before = snapshot()
        for token in (None, "host", "team3"):
            row, = self.read(token)
            self.assertEqual(row["title"], "Recovered title")
        self.assertEqual(snapshot(), before)
