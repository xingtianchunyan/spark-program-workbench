"""Distinguish failure to acquire a snapshot from failure after publishing it."""
import json
import unittest
from unittest.mock import patch

from spark_web import forum_refresh, legacy, server, storage
import test_forum_refresh as sandbox


class ScanContract(unittest.TestCase):
    def setUp(self):
        f = sandbox.SharedRefresh()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.fetch, self.store = f.fetch, f.store

    def read(self):
        return forum_refresh.status(self.store, legacy.load_cache(), True, structured=True)

    def test_sparse_and_archived_topics_do_not_turn_review_into_failure(self):
        self.fetch.return_value = sandbox.scan(11308, 11421)
        def replay(actor, board, result):
            result.update(intake=[dict(topic_id="11308", text="PRIVATE"),
                                  dict(topic_id="11421", gaps=[[2, 2]])],
                          agenda_review=[dict(topic_id="11308", before=20, after=23, reason="PRIVATE")])

        with patch.object(server, "_sync_board", side_effect=replay):
            response = server.refresh_board()
        self.assertEqual(response["status"], "ok")
        self.assertEqual(response["refresh_status"]["last_error"], "")
        summary = response["refresh_status"]["last_intake"]
        self.assertEqual(summary["reviews"], [dict(topic_id="11308", before=20, after=23)])
        self.assertEqual(summary["gaps"], [dict(topic_id="11421", count=1, ranges=[[2, 2]])])
        self.assertEqual((summary["captured"], summary["updated"], summary["error_count"]), (2, 0, 0))
        self.assertNotIn("PRIVATE", self.store.get_meta(forum_refresh._HISTORY))
        # Keep the strict v1 response unchanged. Timeline refresh cannot resolve a full-scan notice.
        self.assertNotIn("last_intake", self.read())
        server.refresh_board(timeline_only=True)
        with patch.object(server, "STORE", storage.Store(self.store.path)):
            self.assertEqual(server.refresh_status()["last_intake"], summary)
        with patch.object(server, "_sync_board", side_effect=lambda a,b,r: r.update(intake=[])):
            result = server.refresh_board()
        self.assertFalse(result["refresh_status"]["last_intake"]["reviews"])

    def test_mixed_failure_summary_limits_ranges_and_omits_arbitrary_text(self):
        self.fetch.return_value = sandbox.scan(11308, 11421)
        def replay(actor, board, result):
            result.update(intake=[dict(topic_id="11421", gaps=[[2, 2], [4, 6], [8, 9], [11, 9999999999]])],
                          agenda_review=[dict(topic_id="11421", reason="PRIVATE")],
                          errors=["论坛 11308: PRIVATE"])
        with patch.object(server, "_sync_board", side_effect=replay):
            response = server.refresh_board("scheduler")
        self.assertEqual(response["status"], "partial")
        self.assertNotIn("PRIVATE", self.store.get_meta(forum_refresh._HISTORY))
        summary = server.refresh_status()["last_intake"]
        self.assertEqual((summary["error_count"], summary["error_topics"]), (1, ["11308"]))
        self.assertEqual(summary["reviews"], [dict(topic_id="11421")])
        self.assertEqual(summary["gaps"][0], dict(topic_id="11421", count=4, ranges=[[2,2],[4,6],[8,9]]))

    def test_postprocessing_failure_then_timeline_success_then_full_recovery(self):
        self.fetch.side_effect = [sandbox.scan(n) for n in (42, 43, 44)]
        with patch.object(server, "_sync_board", side_effect=RuntimeError("PRIVATE")):
            result = server.refresh_board()
        self.assertEqual(result["status"], "partial")
        self.assertIn("论坛快照已更新", result["message"])
        status = self.read()
        self.assertTrue(status["has_snapshot"] and status["snapshot_updated"])
        self.assertEqual(status["last_full_status"], "partial")
        self.assertTrue(status["last_full_snapshot_updated"])
        self.assertNotIn("PRIVATE", str(status))
        self.assertNotIn("last_full_status", server.refresh_status())
        self.assertEqual(server.refresh_board(timeline_only=True)["status"], "ok")
        self.store = storage.Store(self.store.path)
        status = self.read()
        self.assertEqual(status["last_source"], "timeline")
        self.assertEqual(status["last_status"], "ok")
        self.assertTrue(status["last_full_snapshot_updated"])
        self.assertEqual(status["last_full_status"], "partial")
        self.assertEqual(server.refresh_board()["status"], "ok")
        self.assertEqual(self.read()["last_full_status"], "ok")
        self.assertEqual(self.fetch.call_count, 3)

    def test_incomplete_scan_preserves_old_snapshot_and_never_syncs(self):
        self.fetch.side_effect = [sandbox.scan(34), sandbox.scan(35, errors=["timeout"]), TimeoutError()]
        self.assertEqual(server.refresh_board(timeline_only=True)["status"], "ok")
        old = self.read()
        self.assertIsNone(old["last_full_status"])
        with patch.object(server, "_sync_board", side_effect=AssertionError("unexpected sync")) as sync:
            for reason in ("partial", "failed"):
                server.refresh_board("scheduler")
                status = self.read()
                self.assertEqual(status["last_full_status"], reason)
                self.assertEqual(status["snapshot_at"], old["snapshot_at"])
                self.assertTrue(status["has_snapshot"])
                self.assertFalse(status["snapshot_updated"])
                self.assertFalse(status["last_full_snapshot_updated"])
            sync.assert_not_called()

    def test_legacy_result_does_not_gain_a_fabricated_success_flag(self):
        self.store.set_meta(forum_refresh._HISTORY, json.dumps(dict(
            source="manual", last_full_at="2026-12-27T10:50:00+00:00", last_status="partial")))
        self.fetch.return_value = sandbox.scan(47)
        server.refresh_board(timeline_only=True)
        self.assertEqual(self.read()["last_full_status"], "partial")
        self.assertIsNone(self.read()["last_full_snapshot_updated"])
