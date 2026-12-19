"""Exercise the Railway timeline snapshot on an isolated local volume."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from deploy.railway import start


class TimelineSnapshot(unittest.TestCase):
    def setUp(self):
        self.volume = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.volume / "state"
        self.state.mkdir()
        self.source = self.state / "project_tracking.json"
        self.target = self.volume / "pre-2.37.0-project_tracking.json"
        self.raw = '{ "projects": [{"topic_id":7,"name":"内部记录"}] }\r\n'.encode()
        self.source.write_bytes(self.raw)

    def capture(self):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            start.preserve_tracking(self.state)
        self.assertNotIn("内部记录", log.getvalue())
        return log.getvalue()

    def test_snapshot_is_private_byte_exact_and_write_once(self):
        before = self.source.stat().st_mtime_ns
        self.assertIn("Verified pre-2.37.0 timeline snapshot (1 rows)", self.capture())
        self.assertEqual(self.source.stat().st_mtime_ns, before)
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertEqual(self.target.read_bytes(), self.raw)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(self.volume.iterdir()), {self.target, self.state})
        self.source.write_text('{"projects":[]}')
        identity = self.target.stat()
        self.assertIn("Retained", self.capture())
        self.assertTrue(os.path.samestat(identity, self.target.stat()))
        self.assertEqual(self.target.read_bytes(), self.raw)
        self.assertEqual(self.source.read_text(), '{"projects":[]}')

    def test_missing_source_and_malformed_input_leave_no_snapshot(self):
        self.source.unlink()
        self.assertIn("source missing", self.capture())
        self.assertFalse(self.target.exists())
        for data in (b"", b"\xff", b"{}", b'{"projects":[null]}', '内部记录'.encode()):
            self.source.write_bytes(data)
            self.assertIn("WARNING", self.capture())
            self.assertEqual(self.source.read_bytes(), data)
            self.assertEqual(set(self.volume.iterdir()), {self.state})

    def test_empty_project_list_is_valid(self):
        self.source.write_text('{"projects":[]}')
        self.assertIn("Verified pre-2.37.0 timeline snapshot (0 rows)", self.capture())
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_source_and_target_links_are_never_followed(self):
        protected = self.volume / "private"
        protected.write_bytes(self.raw)
        protected.chmod(0o600)
        self.source.unlink()
        self.source.symlink_to(protected)
        self.assertIn("WARNING", self.capture())
        self.assertFalse(self.target.exists())
        self.source.unlink()
        self.source.write_text('{"projects":[]}')
        self.target.symlink_to(protected)
        self.assertIn("WARNING", self.capture())
        self.assertTrue(self.target.is_symlink())
        self.assertEqual(protected.read_bytes(), self.raw)

    def test_existing_invalid_or_public_snapshot_not_replaced(self):
        for data, mode in ((b"invalid", 0o600), (self.raw, 0o644)):
            self.target.write_bytes(data)
            self.target.chmod(mode)
            self.assertIn("WARNING", self.capture())
            self.assertEqual(self.target.read_bytes(), data)

    def test_failures_are_reported_without_printing_data_or_publishing_partial_copy(self):
        for method in ("fsync", "link"):
            with patch.object(start.os, method, side_effect=OSError("内部记录")):
                self.assertIn("WARNING", self.capture())
            self.assertEqual(set(self.volume.iterdir()), {self.state})
            self.assertEqual(self.source.read_bytes(), self.raw)

    def test_atomic_publication_never_replaces_a_competing_snapshot(self):
        real_link = os.link

        def race(tmp, target):
            target.write_bytes(b'{"projects":[]}')
            target.chmod(0o600)
            real_link(tmp, target)

        with patch.object(start.os, "link", side_effect=race):
            self.assertIn("WARNING", self.capture())
        self.assertEqual(self.target.read_bytes(), b'{"projects":[]}')
        self.assertIn("Retained", self.capture())
        self.assertEqual(self.source.read_bytes(), self.raw)

    def test_startup_snapshots_before_any_service_is_started(self):
        with patch.object(start, "deployment_settings", return_value=(self.state, "test.invalid")), \
             patch.object(start, "prepare_state"), patch.object(start.os, "umask"), \
             patch.object(start.os, "geteuid", return_value=1), patch.object(start.signal, "signal"), \
             patch.object(start.subprocess, "Popen", side_effect=InterruptedError), \
             redirect_stdout(io.StringIO()), self.assertRaises(InterruptedError):
            start.main()
        self.assertEqual(self.target.read_bytes(), self.raw)
