"""Isolated SQLite and adversarial input tests. Real extracts are never committed."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import test_history_reconciliation as chain
from test_ledger_import import demo
from spark_web import decision_store, fund_ledger, history_store as archive, legacy, storage


class Archive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.root / "spark_task_data.json"
        self.enterContext(patch.object(legacy, "DATA_PATH", path))
        self.enterContext(patch.object(storage, "DATA_PATH", path))
        self.store = storage.Store(self.root / "spark_workbench.db")
        legacy._atomic_json(path, dict(meetings=[]))
        decision_store.initialize(self.store)
        source = chain.CaptureCheck()
        source.setUp()
        source.sample["claims"][0]["topic_id"] = "900"
        self.tracking = dict(projects=[dict(topic_id="900", current_status="In-Progress")])
        rows, tables = demo()
        for item in rows + tables:
            if item["parent_id"] == "dashboard":
                item["parent_id"] = ""
        for item in rows:
            item["raw"] = dict(item["fields"])
        pages = [dict(id=k, parent_id="", kind="project", body=dict(text="old"))
                 for k in ("ongoing_projects", "completed_projects")]
        pages.append(dict(id="child", parent_id="ongoing_projects", kind="child",
                          body=dict(text="![x](notion-file-block://img)")))
        self.package = dict(schema=archive.SCHEMA, rows=rows, tables=tables, pages=pages,
                            media=[dict(id="notion-file-block://img", parent_id="child", data="YQ==", mime="image/png")],
                            directory=dict(state="verified", count=1, source="fixture"),
                            contacts=[dict(id="test", topic_id="900", body=dict(source="directory", value="example"))],
                            funds=dict(capture=source.sample, registry=dict(projects=[
                                dict(topic_id="900", wallet=chain.A, reviewer="fixture", source="fixture",
                                     source_digest="a"*64)]), dispositions=None))

    def save(self, data=None, **kw):
        return archive.import_batch(self.store, self.tracking, data or self.package, "test", **kw)

    def test_same_sources_retry_preserves_original_and_reviews(self):
        info = self.save()
        self.assertEqual(self.save(), info)
        self.assertEqual(info["counts"]["contact"], 1)
        self.assertEqual(info["unassigned"], 1)
        with self.store.read_snapshot() as db:
            self.assertEqual(len(fund_ledger.validate(db)), 1)
            self.assertEqual(archive.validate(db), info)
            self.assertEqual(db.execute("SELECT topic FROM history_sources_v1 WHERE kind='media'").fetchone()[0], "900")
        self.package["pages"][0]["body"]["text"] = "changed"
        with self.assertRaises(ValueError):
            self.save()

    def test_missing_roster_is_unknown(self):
        self.package.update(directory=dict(state="unavailable", count=None), contacts=[])
        with self.assertRaises(ValueError):
            self.save()
        self.assertEqual(self.save(rehearsal=True)["directory"], "unavailable")

    def test_reject_incomplete_or_cross_linked_sources(self):
        def change(k, i, **fields):
            data = deepcopy(self.package)
            data[k][i].update(fields)
            return data
        for bad in [dict(self.package, media=[]), dict(self.package, contacts=[]),
                    dict(self.package, pages=self.package["pages"][1:]),
                    change("pages", 2, parent_id="child"), change("media", 0, parent_id="ongoing_projects"),
                    change("rows", 1, row_id=self.package["rows"][0]["row_id"]), change("tables", 0, count=2),
                    change("contacts", 0, topic_id="999"), change("pages", 0, body={"password":"x"})]:
            with self.assertRaises(ValueError):
                self.save(bad)
        self.assertFalse(self.store.query("SELECT 1 FROM sqlite_master WHERE name='fund_sources_v1'"))

    def test_abort_both_on_interrupted_history_write(self):
        with self.store.transaction() as db:
            db.execute("""CREATE TRIGGER stop BEFORE INSERT ON audit_events WHEN NEW.action='history_import_v1'
                          BEGIN SELECT RAISE(ABORT,'interrupt'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save()
        with self.store.read_snapshot() as db:
            self.assertIsNone(archive.validate(db))
            self.assertEqual(fund_ledger.validate(db), [])

    def test_corruption_blocks_restore(self):
        self.save()
        with self.store.transaction() as db:
            db.execute("UPDATE history_sources_v1 SET topic='1' WHERE kind='contact'")
        with self.assertRaises(ValueError):
            archive.validate_file(self.store.path)

    def test_pin_and_duplicate_keys(self):
        path = self.root / "private.json"
        path.write_bytes(b'{"x":1,"x":2}')
        with self.assertRaises(ValueError):
            archive.read_package(path, hashlib.sha256(path.read_bytes()).hexdigest())
        path.write_text(json.dumps(self.package))
        with self.assertRaises(ValueError):
            archive.read_package(path, "0"*64)
        self.assertEqual(archive.read_package(path, hashlib.sha256(path.read_bytes()).hexdigest()), self.package)

    def talk(self):
        self.tracking["projects"][0]["applicant"] = "Author"
        def post(number):
            return dict(topic_id="900", post_number=number, username="author",
                        url=f"https://talk.nervos.org/t/900/{number}", source="talk_public_json",
                        as_of="2026-12-29", body="Telegram: @quoted\nEmail: team@example.invalid",
                        contact_body="Email: team@example.invalid", body_available=True,
                        complete=True, truncated=False)
        self.package.update(contacts=[], directory=dict(
            state="talk", count=1, post_count=2, posts=[post(1), post(3)]))
        return self.package["directory"]["posts"]

    def test_owner_hints_are_private_and_attributed(self):
        self.talk()
        info = self.save()
        with self.store.read_snapshot() as db:
            self.assertEqual(info["counts"]["talk_author"], 1)
            records = list(archive.lookup(db, "900", "talk_hint"))
            self.assertEqual(records[0]["unverified_hints"], ["Email: team@example.invalid"])
            self.assertEqual(records[0]["post_number"], 3)
            self.assertEqual(list(archive.lookup(db, "901", "talk_author")), [])
            self.assertNotIn("@quoted", str(records))
            self.assertNotIn("team@example.invalid", str(db.execute(
                "SELECT details_json FROM audit_events").fetchall()[1][0]))
            self.assertNotIn("team@example.invalid", json.dumps(fund_ledger.facts(db)))

    def test_refuse_foreign_author_invalid_url_or_missing_proposal(self):
        posts = self.talk()
        original = deepcopy(posts)
        for bad in (dict(username="another"), dict(url="https://example.invalid/t/900/3"),
                    dict(post_number=1, url="https://talk.nervos.org/t/900/1"), dict(truncated=True)):
            posts[1] = dict(original[1], **bad)
            with self.assertRaises(ValueError):
                self.save()
        posts[:] = original[1:]
        self.package["directory"]["post_count"] = 1
        with self.assertRaises(ValueError):
            self.save()

    def test_digest_pin_and_truncated_reply(self):
        posts = self.talk()
        posts[1].update(truncated=True, complete=False)
        with self.assertRaises(ValueError):
            self.save(expected="0"*64)
        self.assertFalse(self.store.query("SELECT 1 FROM sqlite_master WHERE name='fund_sources_v1'"))
        info = self.save()
        self.assertNotIn("talk_hint", info["counts"])
        self.assertEqual(info, self.save(expected=storage.checksum(info)))

    def test_new_board_subject_is_separate_from_tracked_grants(self):
        posts = self.talk()
        posts.append(dict(posts[0], topic_id="901", url="https://talk.nervos.org/t/901/1"))
        self.package["directory"].update(board_only={"901": "author"}, post_count=3)
        info = self.save()
        self.assertEqual(info["counts"]["board_talk_author"], 1)
        self.assertEqual(info["counts"]["tracking"], 1)
        with self.store.read_snapshot() as db:
            self.assertEqual(list(archive.lookup(db, "901", "talk_author")), [])
            self.assertEqual(len(list(archive.lookup(db, "901", "board_talk_author"))), 1)
