"""Pre-start checkpoint on isolated volumes using the real workbench schema."""
from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from deploy.railway import start
from spark_web import storage


class PilotCheckpoint(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir()
        self.db = self.state / start._DATABASE
        self.saved = self.root / start._PILOT_SNAPSHOT
        with patch.object(storage, "DATA_PATH", self.root / "unused"):
            storage.Store(self.db)
        for name in start._BUSINESS_JSON:
            (self.state / name).write_text(json.dumps({"projects": [], "meetings": []}))
        self.secret = self.state / ".env"
        self.secret.write_bytes(b"private-fixture")
        self.log = self.enterContext(redirect_stdout(io.StringIO()))

    def stop(self):
        with self.assertRaises(SystemExit) as result:
            start.preserve_pilot(self.state)
        self.assertNotIn("private-fixture", str(result.exception) + self.log.getvalue())
        self.assertNotIn(str(self.root), str(result.exception))
        self.assertFalse(list(self.root.glob(".pilot-prepare-*")))

    def test_full_private_copy_write_once(self):
        (self.root / "old.zip").write_bytes(b"old")
        (self.root / "lost+found").mkdir()
        (self.root / "lost+found/ignored").write_bytes(b"ignore")
        (self.state / ".personal-ai").mkdir()
        (self.state / ".personal-ai/entry").write_bytes(b"private-fixture")
        (self.state / "empty").mkdir()
        before = {f.relative_to(self.root): f.read_bytes() for f in self.root.rglob("*") if f.is_file()}
        start.preserve_pilot(self.state)
        self.assertIn("Verified pre-review", self.log.getvalue())
        self.assertEqual(self.saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.saved.stat().st_uid, os.geteuid())
        with ZipFile(self.saved) as z:
            self.assertIn("data/state/empty/", z.namelist())
            self.assertFalse(any("lost+found" in name or ".pilot-prepare-" in name for name in z.namelist()))
            for name, content in before.items():
                self.assertEqual((self.root / name).read_bytes(), content)
                if name.parts[0] != "lost+found":
                    self.assertEqual(z.read("data/" + str(name)), content)
        original = self.saved.read_bytes()
        self.secret.write_bytes(b"changed")
        start.preserve_pilot(self.state)
        self.assertEqual(original, self.saved.read_bytes())
        self.assertIn("Retained verified", self.log.getvalue())
        self.assertNotIn("private-fixture", self.log.getvalue())

    def test_wal_verified_without_touching_source(self):
        conn = self.enterContext(closing(sqlite3.connect(self.db)))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("INSERT INTO meta VALUES ('test-pilot','record')")
        conn.commit()
        files = {p.name: p.read_bytes() for p in self.state.glob(start._DATABASE+"*")}
        self.assertTrue(files[start._DATABASE+"-wal"])
        start.preserve_pilot(self.state)
        self.assertEqual(files, {p.name: p.read_bytes() for p in self.state.glob(start._DATABASE+"*")})
        with ZipFile(self.saved) as z:
            for name, content in files.items():
                self.assertEqual(z.read("data/state/" + name), content)

    def test_live_meeting_only_in_wal_blocks_boot(self):
        conn = self.enterContext(closing(sqlite3.connect(self.db)))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("INSERT INTO live_meeting VALUES (1,'2026-12-30',0,'{}')")
        conn.commit()
        self.stop()
        self.assertFalse(self.saved.exists())

    def test_invalid_json_journal_and_foreign_keys_block_boot(self):
        f = self.state / start._BUSINESS_JSON[0]
        content = f.read_bytes()
        for raw in (None, b"private-fixture", b"[]"):
            if raw is None:
                f.unlink()
            else:
                f.write_bytes(raw)
            self.stop()
        f.write_bytes(content)
        pending = self.state / ".spark_task_data.json.meeting-pending"
        pending.touch()
        self.stop()
        pending.unlink()
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("PRAGMA foreign_keys=OFF; CREATE TABLE p(id PRIMARY KEY);"
                               "CREATE TABLE c(pid REFERENCES p(id)); INSERT INTO c VALUES (1);")
        self.stop()
        self.db.write_bytes(b"private-fixture")
        self.stop()
        self.assertFalse(self.saved.exists())

    def test_never_follow_links_or_open_special_files(self):
        link = self.state / "item"
        for source in (self.secret, self.root):
            link.symlink_to(source)
            self.stop()
            link.unlink()
        os.mkfifo(link)
        self.stop()
        self.assertFalse(self.saved.exists())
        link.unlink()
        self.saved.symlink_to(self.secret)
        self.stop()
        self.assertEqual(self.secret.read_bytes(), b"private-fixture")

    def test_failed_and_concurrent_copies_never_replace_original(self):
        with patch.object(start.shutil, "disk_usage") as usage:
            usage.return_value.free = 1
            self.stop()
        with patch.object(start.os, "fsync", side_effect=OSError("private-fixture")):
            self.stop()
        verify = start._verify_pilot_copy
        def changed(archive):
            self.secret.write_bytes(b"changed")
            return verify(archive)
        with patch.object(start, "_verify_pilot_copy", side_effect=changed):
            self.stop()
        self.assertFalse(self.saved.exists())
        def race(source, dest):
            self.saved.write_bytes(b"concurrent")
            raise FileExistsError
        with patch.object(start.os, "link", side_effect=race):
            self.stop()
        self.saved.chmod(0o600)
        self.stop()
        self.assertEqual(self.saved.read_bytes(), b"concurrent")

    def test_before_prepare_and_all_processes(self):
        self.db.write_bytes(b"private-fixture")
        with patch.object(start, "deployment_settings", return_value=(self.state, "example.invalid")), \
             patch.object(start.os, "umask"), patch.object(start, "prepare_state") as prepare, \
             patch.object(start.subprocess, "Popen") as spawn, self.assertRaises(SystemExit):
            start.main()
        prepare.assert_not_called()
        spawn.assert_not_called()
        self.db.unlink()
        start.preserve_pilot(self.state)
        self.assertFalse(self.saved.exists())
