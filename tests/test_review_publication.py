import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import agenda_rounds, review_publication as publication, server
from spark_web.storage import ReviewConflict, Store


class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch("spark_web.storage.utcnow", return_value="2026-12-10T04:00:00+00:00"))
        self.store = Store(Path(tmp.name) / "test.db")
        self.week = "2026-12-09"

    def draft(self, content, review=True):
        draft_id = self.store.save_review_draft(
            "123", "Alpha", "", "模板", content, replace_untouched=False, reply_week=self.week)
        result = self.store.review_document(draft_id)
        if review:
            result = self.store.mark_review_draft(draft_id, "local-admin", revision=result["revision"])
        return result

    def scan(self, *replies):
        topic = {"id": 123, "post_stream": {"posts": [
            {"id": number + 100, "post_number": number, "username": name,
             "created_at": "2026-12-12T02:01:00Z", "cooked": body}
            for number, name, body in replies
        ]}}
        return publication.scan_publications(self.store, lambda _: topic, {"member"})

    def test_similar_is_only_a_candidate_and_exact_match_can_be_revoked(self):
        first = self.draft("First three weekly milestones remain on schedule with testing.")
        second = self.draft("请补充参加活动的独立账户数量和下次活动的具体改动。")
        result = self.scan((2, "member", "First three weekly milestones remain on schedule after final audits."),
                           (3, "outsider", second["draft_content"]))
        self.assertEqual(result["matched"], 0)
        candidate, = json.loads(self.store.review_document(first["id"])["publication_candidates"])
        self.assertGreaterEqual(candidate["similarity"], 0.6)
        self.assertEqual(self.scan((2, "member", first["draft_content"]))["matched"], 1)
        self.assertEqual([row["id"] for row in self.store.review_drafts("published", "another-member")],
                         [first["id"]])
        current = self.store.review_document(first["id"])
        self.assertEqual(current["published_floor"], 2)
        with self.assertRaises(ReviewConflict):
            self.store.delete_review_draft(first["id"], current["round_token"])
        self.store.set_draft_publication(first["id"], current["revision"], "local-admin", None)
        self.assertEqual(self.scan((2, "member", first["draft_content"]))["matched"], 0)

    def test_unique_but_changed_verdict_number_currency_or_url_is_never_a_receipt(self):
        body = "We decided to reject the proposed grant of $500.00. Please see [evidence](https://example.org/ABC)."
        draft = self.draft(body)
        for change in (body.replace("reject", "approve"), body.replace("500", "400"),
                       body.replace("$", "€"), body.replace("500.00", "50000"),
                       body.replace("ABC", "abc"), body.replace("reject", "<del>reject</del>")):
            with self.subTest(change=change):
                self.assertEqual(self.scan((3, "member", change))["matched"], 0)
                doc = self.store.review_document(draft["id"])
                self.assertIsNone(doc["published_post_id"])
                self.assertTrue(json.loads(doc["publication_candidates"]))
        self.assertEqual(self.scan((3, "member", "<p>" + body + "</p>"))["matched"], 1)

    def test_exact_post_before_review_in_same_week_remains_a_candidate(self):
        body = "This is the review text from an earlier separate reply."
        with patch("spark_web.storage.utcnow", return_value="2026-12-13T04:00:00+00:00"):
            draft = self.draft(body)
        self.assertEqual(self.scan((3, "member", body))["matched"], 0)
        self.assertTrue(json.loads(self.store.review_document(draft["id"])["publication_candidates"]))

    def test_new_agenda_round_cannot_be_closed_by_an_earlier_reviewed_draft(self):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, self.week, {"123": dict(title="Alpha", bucket="pending")}, [],
                               "2026-12-09T05:00:00+00:00")
        body = "Please add a working example to your implementation plan."
        draft = self.draft(body)
        with patch("spark_web.storage.utcnow", return_value="2026-12-11T04:00:00+00:00"):
            token = self.store.agenda_context("123", self.week)["token"]
            self.store.restart_agenda("123", self.week, token, "operator")
        self.assertEqual(self.scan((3, "member", body))["matched"], 0)
        self.assertFalse(self.store.agenda_context("123", self.week)["closed"])
        self.assertTrue(json.loads(self.store.review_document(draft["id"])["publication_candidates"]))

    def test_correcting_an_automatic_link_in_a_later_round_preserves_the_new_round(self):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, self.week, {"123": dict(title="Alpha", bucket="pending")}, [],
                               "2026-12-09T05:00:00+00:00")
        body = "Please add a working example to your implementation plan."
        draft = self.draft(body)
        self.assertEqual(self.scan((3, "member", body))["matched"], 1)
        current = self.store.review_document(draft["id"])
        with self.assertRaises(ReviewConflict):
            self.store.set_draft_publication(draft["id"], draft["revision"], "local-admin", None)
        with patch("spark_web.storage.utcnow", return_value="2026-12-13T04:00:00+00:00"):
            token = self.store.agenda_context("123", self.week)["token"]
            self.store.restart_agenda("123", self.week, token, "operator")
            correction = dict(id=104, post_number=4, url=publication.reply_url("123", 4))
            linked = self.store.set_draft_publication(draft["id"], current["revision"], "local-admin", correction)
            info = self.store.agenda_context("123", self.week)
            self.assertEqual((info["number"], info["closed"], info["handled_posts"]), (2, False, [104]))
            self.store.set_draft_publication(draft["id"], linked["revision"], "local-admin", None)
            self.assertEqual(self.store.agenda_context("123", self.week)["handled_posts"], [])

    def test_identical_historical_post_even_in_previous_week_needs_manual_confirmation(self):
        body = "Please post an update with the missing screenshots this week."
        draft = self.draft(body)
        posts = [dict(id=floor + 100, post_number=floor, username="member", raw=body, created_at=date)
                 for floor, date in ((2,"2026-12-02T00:00:00Z"), (3,"2026-12-12T00:00:00Z"))]
        result = publication.scan_publications(self.store, lambda _: dict(id=123, post_stream=dict(posts=posts)),
                                               {"member"})
        self.assertEqual(result["matched"], 0)
        doc = self.store.review_document(draft["id"])
        candidate, = json.loads(doc["publication_candidates"])
        self.assertEqual(candidate["post_number"], 3)
        linked = self.store.set_draft_publication(doc["id"], doc["revision"], "local-admin",
                                                  publication._post_metadata(posts[1], "123"))
        self.assertEqual(linked["published_floor"], 3)

    def test_revoke_is_not_undone_by_another_automatic_candidate(self):
        body = "Please post an update with the missing screenshots this week."
        draft = self.draft(body)
        previous = dict(id=101, post_number=2, url=publication.reply_url("123", 2))
        linked = self.store.set_draft_publication(draft["id"], draft["revision"], "local-admin", previous)
        self.store.set_draft_publication(draft["id"], linked["revision"], "local-admin", None)
        self.assertEqual(self.scan((3, "member", body))["matched"], 0)
        self.assertTrue(json.loads(self.store.review_document(draft["id"])["publication_candidates"]))

    def test_manual_correction_during_scan_wins_and_older_version_cannot_revoke_it(self):
        body = "Please post an update with the missing screenshots this week."
        draft = self.draft(body)
        def fetch(topic_id):
            chosen = dict(id=109, post_number=9, url=publication.reply_url("123", 9))
            self.store.set_draft_publication(draft["id"], draft["revision"], "local-admin", chosen)
            return dict(id=123, post_stream=dict(posts=[dict(id=105, post_number=5, username="member",
                        created_at="2026-12-12T03:00:00Z", raw=body)]))
        self.assertEqual(publication.scan_publications(self.store, fetch, {"member"})["matched"], 0)
        self.assertEqual(self.store.review_document(draft["id"])["published_floor"], 9)

    def test_old_post_precedes_revised_draft_even_when_original_already_existed(self):
        body = "Please publish a working example of your proposed integration."
        draft = self.draft("First version", review=False)
        with patch("spark_web.storage.utcnow", return_value="2026-12-13T04:00:00+00:00"):
            self.store.edit_review_draft(draft["id"], draft["revision"], body)
            self.store.mark_review_draft(draft["id"], "local-admin")
        self.assertEqual(self.scan((3, "member", body))["matched"], 0)

    def test_racing_new_draft_cannot_be_ignored_when_deciding_uniqueness(self):
        body = "Please add the missing steps for verifying the new report."
        draft = self.draft(body)

        def fetch(topic_id):
            self.draft(body, review=False)
            return dict(id=123, post_stream=dict(posts=[dict(id=55, post_number=5, username="member",
                        created_at="2026-12-12T03:00:00Z", raw=body)]))

        self.assertEqual(publication.scan_publications(self.store, fetch, {"member"})["matched"], 0)
        self.assertIsNone(self.store.review_document(draft["id"])["published_post_id"])

    def test_relink_and_revoke_reject_stale_receipt_even_if_previous_floor_reappears(self):
        d = self.draft("First review")
        def link(doc, floor):
            post = dict(id=floor + 10, post_number=floor, url=publication.reply_url("123", floor)) if floor else None
            return self.store.set_draft_publication(d["id"], doc["revision"], "local-admin", post)
        first = link(d, 3)
        second = link(first, 4)
        for floor in (5, None):
            with self.assertRaises(ReviewConflict):
                link(first, floor)
        self.assertEqual(self.store.review_document(d["id"])["published_floor"], 4)
        same_floor = link(second, 3)
        with self.assertRaises(ReviewConflict):
            link(first, None)
        self.assertNotEqual(link(same_floor, None)["revision"], d["revision"])

    def test_ambiguous_and_unreviewed_matches_are_candidates_only(self):
        text = "Keep the first deployment window open for applicant testing."
        first = self.draft(text)
        second = self.draft(text, review=False)
        self.assertEqual(self.scan((8, "member", text))["matched"], 0)
        for draft in (first, second):
            result = self.store.review_document(draft["id"])
            self.assertEqual(json.loads(result["publication_candidates"])[0]["post_number"], 8)
        self.store.delete_review_draft(first["id"], self.store.review_document(first["id"])["round_token"])
        self.assertEqual(self.scan((8, "member", text))["matched"], 0)

    def test_scan_changes_the_version_only_when_the_candidates_change(self):
        text = "Keep the first deployment window open for applicant testing."
        draft = self.draft(text, review=False)

        def scan(floor, reply):
            self.scan((floor, "member", reply))
            return self.store.review_document(draft["id"])["round_token"]

        unrelated = "An unrelated announcement about the forum."
        self.assertEqual(scan(8, unrelated), draft["round_token"])
        matched = scan(8, text)
        self.assertNotEqual(matched, draft["round_token"])
        with self.assertRaises(ReviewConflict):
            self.store.delete_review_draft(draft["id"], round_token=draft["round_token"])
        self.assertEqual(scan(8, text), matched)
        changed = scan(9, text)
        self.assertNotEqual(changed, matched)
        cleared = scan(9, unrelated)
        self.assertNotEqual(cleared, changed)
        self.assertEqual(scan(9, unrelated), cleared)

    def test_selected_regeneration_archives_only_selected_version(self):
        first = self.draft("first")
        second = self.draft("second")
        regenerated = self.store.save_review_draft(
            "123", "Alpha", "", "模板", "changed", replace_untouched=False, reply_week=self.week,
            target_id=second["id"], target_revision=second["revision"])
        self.assertEqual(regenerated, second["id"])
        current = self.store.review_document(regenerated)
        self.assertEqual((current["draft_content"], current["reply_number"], current["status"]),
                         ("changed", 2, "pending"))
        self.assertEqual(self.store.review_document(first["id"])["draft_content"], "first")
        snapshot = self.store.query("SELECT snapshot_json FROM review_draft_versions")[0]["snapshot_json"]
        self.assertEqual(json.loads(snapshot)["draft_content"], "second")
        with self.assertRaises(ReviewConflict):
            self.store.draft_generation_target("123", self.week, regenerated, second["revision"])
        self.store.delete_review_draft(regenerated, current["round_token"])
        self.assertEqual(self.draft("third")["reply_number"], 3)

    def test_requires_a_reply_in_the_same_topic(self):
        for url in ("https://talk.nervos.org/t/alpha/123/3", "https://talk.nervos.org/t/123/3",
                    "https://talk.nervos.org/t/alpha/123?u=member#3"):
            self.assertEqual(publication.reply_coordinates(url), ("123", 3))
        for url in ("https://elsewhere.example/t/123/3", "https://talk.nervos.org/t/123",
                    "https://talk.nervos.org/t/alpha/123/1"):
            with self.assertRaises(ValueError):
                publication.reply_coordinates(url)
        with patch.object(publication, "_request_json") as request:
            with self.assertRaises(ValueError):
                publication.resolve_reply("https://talk.nervos.org/t/124/3", "123")
            request.assert_not_called()

    def test_completion_extraction_cache_uses_same_inputs_only(self):
        calls = []

        def extract(topic, args):
            calls.append(topic["id"])
            return {"arg": args}

        topic = {"id": 123, "title": "original"}
        with patch.object(server, "STORE", self.store):
            self.assertEqual(server._cached_sync_extraction("completion", "123", topic, ("a",), extract), {"arg": "a"})
            self.assertEqual(server._cached_sync_extraction("completion", "123", topic, ("a",), extract), {"arg": "a"})
            self.assertEqual(server._cached_sync_extraction("completion", "123", topic, ("b",), extract), {"arg": "b"})
        self.assertEqual(calls, [123, 123])
