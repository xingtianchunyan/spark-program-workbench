"""Small offline guardrails. Supply real, private snapshots only to the CLI."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from spark_web import backups, storage
from tools import check_lifecycle as check
from tools import check_upgrade as upgrade
import test_history_query as sample


class LifecycleMigration(unittest.TestCase):
    def setUp(self):
        example = sample.HistoricalIndex()
        self.addCleanup(example.doCleanups)
        example.setUp()
        self.arc = example.arc
        self.state = self.arc.root
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "history.json"
        self.file.write_text(json.dumps(self.arc.package), encoding="utf-8")
        self.arc.store.set_meta("legacy_imported_v1", "existing")
        self.arc.store.audit("test", "prior", "900", {})
        self.did = self.arc.store.save_review_draft("900", "Demo", "", "", "keep", reply_week="2026-12-23")
        for name, value in (("project_tracking.json", self.arc.tracking),
                            ("spark_project_cache.json", {"classified": {}}),
                            ("spark_pre_review_reference.json", {"references": ["kept"], "api_key": "removed"})):
            (self.state / name).write_text(json.dumps(value), encoding="utf-8")
        with closing(sqlite3.connect(self.arc.store.path)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def replay(self, digest=None):
        script = Path(check.__file__).resolve()
        return subprocess.run([sys.executable, "-I", "-B", str(script), str(self.state), str(self.file),
                               "--sha256", digest or sha256(self.file.read_bytes()).hexdigest()],
                              capture_output=True, text=True, timeout=90)

    def test_disposable_import_preserves_prior_rows_and_candidate_stays_unlinked(self):
        source = {p: p.read_bytes() for p in (*self.state.glob("*"), self.file) if p.is_file()}
        p = self.replay()
        self.assertEqual(p.returncode, 0, p.stderr)
        report = json.loads(p.stdout)
        self.assertEqual(report["history_index"], dict(topics=1, unassigned=1, with_candidate=1))
        self.assertTrue(report["restored"] and report["retry"])
        self.assertEqual(report["lifecycle"]["counts"]["draft"], 1)
        for private in ("team@example.invalid", "keep", "removed", "Telegram"):
            self.assertNotIn(private, p.stdout)
        self.assertEqual(source, {f: f.read_bytes() for f in source})

    def test_wrong_package_cannot_change_the_backup(self):
        before = upgrade.snapshot(self.state)
        self.assertNotEqual(self.replay("0" * 64).returncode, 0)
        self.assertEqual(before, upgrade.snapshot(self.state))

    def test_bound_annotations_survive_account_removal_and_stay_with_their_version(self):
        store = self.arc.store
        with store.transaction() as db:
            db.execute("INSERT INTO users VALUES ('local-reviewer', '', 'viewer', '@Hanssen', 1, '')")
        rev = store.review_document(self.did)["revision"]
        store.comment_on_review_draft(self.did, rev, 0, 3, "test comment", "local-reviewer")
        draft = store.mark_review_draft(self.did, "local-reviewer", revision=rev)
        store.change_round(self.did, draft["round_token"], "xingtianchunyan")
        with closing(sqlite3.connect(store.path)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        p = self.replay()
        self.assertEqual(p.returncode, 0, p.stderr)
        report = json.loads(p.stdout)["lifecycle"]
        self.assertEqual(report["bound_annotations"], 2)
        self.assertNotEqual(report["digest"], report["restored_digest"])
        self.assertNotIn("local-reviewer", p.stdout)

    def test_restore_projection_rejects_wrong_actor_or_wrong_version(self):
        event = dict(kind="comment", id="annotation", actor="hanssen", related=["draft"])
        data = dict(events=[event])
        view = dict(data, revision=storage.checksum(data))
        for actor, draft in (("xingtianchunyan", "draft"), ("hanssen", "other"), (None, "draft")):
            with self.assertRaises(ValueError):
                check._expected_restore(view, {"annotation": (draft, actor)})
        expected = check._expected_restore(view, {"annotation": ("draft", "hanssen")})
        self.assertNotIn("actor", expected["events"][0])
        self.assertEqual(expected["events"][0]["warning"], "账号与委员绑定待核实")
        self.assertEqual(view["events"][0]["actor"], "hanssen")

    def test_reference_survives_without_secret_and_same_count_drift_is_detected(self):
        target = self.root / "restore"
        with backups.snapshot(self.arc.store, self.state, self.state / "knowledge") as archive:
            backups.inspect_archive(archive, target)
        check.check_restore(self.state, target)
        ref = target / "spark_pre_review_reference.json"
        self.assertEqual(json.loads(ref.read_text(encoding="utf-8")), {"references": ["kept"]})
        with closing(sqlite3.connect(target / upgrade.DB)) as conn, conn:
            conn.execute("UPDATE review_drafts SET draft_content='wrong'")
        with self.assertRaisesRegex(ValueError, "review_drafts"):
            check.check_restore(self.state, target)

    def test_older_archive_without_optional_reference_still_restores(self):
        (self.state / "spark_pre_review_reference.json").unlink()
        target = self.root / "restore"
        with backups.snapshot(self.arc.store, self.state, self.state / "knowledge") as archive:
            backups.inspect_archive(archive, target)
        check.check_restore(self.state, target)

    def test_duplicate_and_cross_topic_edges_block_acceptance(self):
        event = dict(id="first", kind="round", source="agenda_rounds", at="", title="round", detail="")
        pair = dict(event, id="second", related=["first"])
        row = dict(topic_id="900", revision="v", events=[event, pair])
        check.check_events("900", row)
        for events in ([event, event], [event, dict(pair, related=["other-topic"])],
                       [event, dict(pair, related=["second"])], [event, dict(pair, related=["first", "first"])]):
            with self.assertRaises(ValueError):
                check.check_events("900", dict(row, events=events))
        with self.assertRaises(ValueError):
            check.check_events("901", row)
