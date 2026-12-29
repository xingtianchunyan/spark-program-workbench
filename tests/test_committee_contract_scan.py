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
