import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import review_publication as publication, server
from spark_web.storage import ReviewConflict, Store


class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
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

    def test_matches_60_percent_after_edits_and_keeps_other_draft(self):
        first = self.draft("First three weekly milestones remain on schedule with testing.")
        second = self.draft("请补充参加活动的独立账户数量和下次活动的具体改动。")
        result = self.scan((2, "member", "First three weekly milestones remain on schedule after final audits."),
                           (3, "outsider", second["draft_content"]))
        self.assertEqual(result["matched"], 1)
        self.assertEqual([row["id"] for row in self.store.review_drafts("published", "another-member")],
                         [first["id"]])
        current = self.store.review_document(first["id"])
        self.assertEqual(current["published_floor"], 2)
        with self.assertRaises(ReviewConflict):
            self.store.delete_review_draft(first["id"], version=current["delete_version"])
        self.store.set_draft_publication(first["id"], first["revision"], "local-admin", None)
        self.assertEqual(self.scan((2, "member", first["draft_content"]))["matched"], 0)

    def test_ambiguous_and_unreviewed_matches_are_candidates_only(self):
        text = "Keep the first deployment window open for applicant testing."
        first = self.draft(text)
        second = self.draft(text, review=False)
        self.assertEqual(self.scan((8, "member", text))["matched"], 0)
        for draft in (first, second):
            result = self.store.review_document(draft["id"])
            self.assertEqual(json.loads(result["publication_candidates"])[0]["post_number"], 8)
        current = self.store.review_document(first["id"])
        self.store.delete_review_draft(first["id"], version=current["delete_version"])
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
            self.store.delete_review_draft(draft["id"], version=draft["delete_version"])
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
        self.store.delete_review_draft(regenerated, version=current["delete_version"])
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
