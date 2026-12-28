"""Local-only replay of cumulative weekly jobs, including the old direct retry path."""
import json
import unittest
from unittest.mock import patch

import test_weekly_sync as fixture
from spark_web import notion_confirmation, server, weekly_coverage
from spark_web.notion import NotionConflict
from spark_web.workflows import WorkflowInputError


class WeeklyCoverage(unittest.TestCase):
    def setUp(self):
        self.f = fixture.WeeklySyncTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.db = self.f.db
        self.enterContext(patch.object(server, "STORE", self.db))
        self.enterContext(patch.object(server, "automation", side_effect=AssertionError("scan wrote Notion")))
        self.enterContext(patch.object(server, "fetch_topic", side_effect=AssertionError("unexpected fetch")))

    def snapshot(self):
        with self.db.read_snapshot() as conn:
            return list(conn.iterdump())

    def legacy(self, first, last, *, status="ready", alias=None, **overrides):
        # Only fixture construction can bypass the overlap guard on new jobs.
        update = alias or f"posts-{first}-{last}"
        key = f"nervos:777:weekly:{update}:v1"
        payload = self.f.update(last, update_key=update)
        payload.update(overrides)
        with self.db.transaction() as conn:
            conn.execute("""INSERT INTO sync_jobs
                (idempotency_key,topic_id,workflow,status,payload_json,created_at,updated_at)
                VALUES (?, '777', 'weekly', ?, ?, '2026-06-05', '2026-06-05')""",
                         (key, status, json.dumps(payload, ensure_ascii=False)))
            conn.execute("""INSERT INTO sync_steps(idempotency_key,step,status)
                VALUES (?, 'weekly_update', 'pending')""", (key,))
        return key

    def scan(self, floors, expected=()):
        result = dict(weekly_updates=[])
        project = self.db.query("SELECT * FROM projects")[0]
        posts = [dict(id=n, post_number=n, cooked=f"Milestone {n}") for n in floors]
        with patch.object(server, "extract_weekly_update", side_effect=self.f._extract) as extract:
            try:
                server._sync_weekly(project, dict(id=777, post_stream={"posts": posts}), result)
            finally:
                self.assertEqual([call.args[1] + 1 for call in extract.call_args_list], list(expected))
        return result

    def assert_blocked(self, floors=(2, 3, 4, 5)):
        before = self.snapshot()
        with self.assertRaises(WorkflowInputError):
            self.scan(floors)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.f.children)

    def test_unordered_cumulative_ranges_are_covered_once_without_rewriting_summaries(self):
        self.legacy(2, 5, progress={"zh": ["交付", {"en": "milestone"}]},
                    source_url="https://talk.nervos.org/t/example/777?u=builder#5")
        self.legacy(2, 2)
        self.legacy(2, 3, progress=["first", "second"])
        jobs = self.db.weekly_jobs("777")
        before = self.snapshot()
        review = [dict(topic_id="777", first=2, last=5, jobs=3)]
        self.assertEqual(self.scan([5, 3, 2, 4]), dict(weekly_updates=[], weekly_review=review))
        self.assertEqual(self.snapshot(), before)
        result = self.scan([7, 4, 2, 6, 5, 3], (6, 7))
        self.assertEqual(result, dict(weekly_updates=["777"], weekly_review=review))
        rows = self.db.weekly_jobs("777")
        self.assertEqual(rows[:3], jobs)
        self.assertEqual([(r["first"], r["last"]) for r in rows[3:]], [(6, 6), (7, 7)])
        self.assertEqual(self.f.cursor, 1)
        after = self.snapshot()
        self.assertEqual(self.scan(range(2, 8)), dict(weekly_updates=[], weekly_review=review))
        self.assertEqual(self.snapshot(), after)
        self.assertFalse(self.f.children)

    def test_separate_groups_leave_unclaimed_floors_available_in_order(self):
        for span in [(7, 8), (3, 5), (7, 7), (3, 4)]:
            self.legacy(*span)
        result = self.scan(range(9, 1, -1), (2, 6, 9))
        self.assertEqual([(g["first"], g["last"]) for g in result["weekly_review"]], [(3, 5), (7, 8)])
        cards = self.db.list_state()["jobs"]
        with patch.object(server, "_board_posts", return_value={}), \
                patch.object(server.legacy, "meeting_items_get", return_value={}):
            rows = server.enrich_jobs_state({"jobs": cards})["jobs"]
        self.assertEqual(len(rows), 7)
        self.assertCountEqual([r["payload"]["post_number"] for r in rows if r.get("weekly_overlap")],
                              [4, 5, 7, 8])
        self.assertTrue(all("weekly_overlap" not in r for r in self.db.list_state()["jobs"]))

    def test_incomplete_range_or_unseen_tail_blocks_before_extracting_an_earlier_gap(self):
        self.legacy(3, 3)
        self.legacy(3, 5)
        for floors in ([2, 3, 5, 6], [2, 3, 4], [2, 3, 4, 5, 5], []):
            with self.subTest(floors=floors):
                self.assert_blocked(floors)

    def test_crossing_ranges_straddling_cursor_and_equivalent_alias_are_not_collapsed(self):
        self.legacy(2, 3)
        self.legacy(2, 5)
        rows = self.db.weekly_jobs("777")
        with self.assertRaises(WorkflowInputError):
            weekly_coverage.pending_floors("777", 2, {3: {}, 4: {}, 5: {}}, rows)
        self.legacy(4, 6)
        self.assert_blocked(range(2, 8))
        self.db.advance_forum_cursor("777", 6)
        self.legacy(7, 7)
        self.legacy(7, 7, alias="post-7")
        self.assert_blocked((7, 8))

    def test_mixed_topic_or_incomplete_tail_never_proves_coverage(self):
        self.legacy(2, 2)
        self.legacy(2, 3)
        before = self.snapshot()
        for args in (dict(posts_count=8), dict(highest_post_number=8),
                     dict(post_stream={"posts": [dict(topic_id=888, post_number=n) for n in (2, 3, 4)]})):
            with self.assertRaises(WorkflowInputError):
                self.f.scan([2, 3, 4], **args)
            self.assertEqual(self.snapshot(), before)

    def test_bad_inner_job_is_checked_even_when_longest_payload_is_valid(self):
        key = self.legacy(2, 2)
        self.legacy(2, 4)
        for bad in ({"topic_id": "888"}, {"post_number": 3}, {"update_key": "post-2"},
                    {"source_url": "https://talk.nervos.org/t/777/3"},
                    {"source_url": "https://example.org/t/777/2"}, {"source_revision": "other"},
                    {"progress": {"zh": ["  ", None]}}, {"progress": 4}):
            with self.subTest(bad=bad):
                self.db.set_job_payload(key, self.f.update(2, **bad))
                self.assert_blocked()

    def test_in_flight_attempts_unknown_receipts_or_verification_evidence_block_scan(self):
        self.legacy(2, 2)
        key = self.legacy(2, 3)
        for column, value in (("attempt_count", 1), ("status", "creating"), ("status", "adjusting"),
                              ("checksum", "prior"), ("remote_ids_json", '["remote"]'),
                              ("remote_ids_json", "bad"), ("verified_at", "2026-06-05"),
                              ("last_error", "timeout")):
            with self.subTest(column=column, value=value):
                with self.db.transaction() as conn:
                    conn.execute("""UPDATE sync_steps SET attempt_count=0,status='pending',checksum=NULL,
                        remote_ids_json='[]',verified_at=NULL,last_error=NULL WHERE idempotency_key=?""", (key,))
                    conn.execute(f"UPDATE sync_steps SET {column}=? WHERE idempotency_key=?", (value, key))
                self.assert_blocked()

    def test_external_receipt_blocks_coverage_even_if_local_step_looks_pristine(self):
        self.legacy(2, 3)
        self.legacy(2, 2)
        self.db.record_external("notion", "weekly_update", "topic:777:posts-2-2", "older-receipt")
        self.assertEqual([r["has_receipt"] for r in self.db.weekly_jobs("777")], [1, 0])
        self.assert_blocked()

    def test_neither_preview_nor_repeated_direct_retry_can_publish_an_overlapping_job(self):
        self.legacy(2, 2)
        self.legacy(2, 3)
        before = self.snapshot()
        for row in self.db.weekly_jobs("777"):
            payload = json.loads(row["payload_json"])
            with self.assertRaises(NotionConflict):
                notion_confirmation.plan(self.f.worker, "weekly", payload, row["idempotency_key"])
            for _ in range(2):
                with self.assertRaises(ValueError):
                    self.f.sync(payload)
        self.assertFalse(self.f.children)
        self.assertEqual(self.snapshot(), before)

    def test_stale_dismiss_cannot_mutate_overlapping_placeholder(self):
        key = self.legacy(2, 2, status="needs_input", progress="")
        self.legacy(2, 3)
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.db.set_job_status(key, "ignored")
        self.assertEqual(self.snapshot(), before)

    def test_later_verified_floor_does_not_advance_past_pending_history(self):
        self.legacy(2, 2)
        self.legacy(2, 3)
        self.scan([2, 3, 4], (4,))
        payload = json.loads(self.db.weekly_jobs("777")[-1]["payload_json"])
        self.assertEqual(self.f.sync(payload)["status"], "verified")
        self.assertEqual(self.f.cursor, 1)
        self.assertEqual(len(self.f.children), 1)

    def test_overlap_entirely_before_cursor_does_not_block_verified_single_floor(self):
        self.legacy(2, 2)
        self.legacy(2, 3)
        self.db.advance_forum_cursor("777", 3)
        self.assertEqual(self.scan([2, 3, 4], (4,)), {"weekly_updates": ["777"]})
        payload = json.loads(self.db.weekly_jobs("777")[-1]["payload_json"])
        self.assertEqual(self.f.sync(payload)["status"], "verified")
        self.assertEqual(self.f.cursor, 4)
        self.assertTrue(self.f.sync(payload)["duplicate"])
        self.assertEqual(len(self.f.children), 1)
