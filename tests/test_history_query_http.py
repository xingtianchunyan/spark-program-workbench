"""Read-only archive routes use the same committee sessions as the funds API."""
import json
import unittest
from unittest.mock import patch

import test_fund_review_http as http
import test_history_store as fixture
from spark_web import decision_store, history_store, server


PROJECTS = "/api/history/projects"
UNASSIGNED = "/api/history/unassigned"
PATHS = (PROJECTS, UNASSIGNED)


class HistoryQueryHTTP(unittest.TestCase):
    def setUp(self):
        self.http = http.ReviewHTTP()
        self.addCleanup(self.http.doCleanups)
        self.http.setUp()
        self.addCleanup(self.http.tearDown)

    def call(self, path, **kwargs):
        # ReviewHTTP.call also checks Cache-Control: no-store for every response.
        with patch.object(http, "PATH", path):
            return self.http.call(**kwargs)

    def stage(self):
        archive = fixture.Archive()
        self.addCleanup(archive.doCleanups)
        archive.setUp()
        archive.talk()
        for page in archive.package["pages"][:2]:
            page["body"]["text"] = "private-document"
        for row in archive.package["rows"]:
            row["raw"]["note"] = "private-note"
        decision_store.initialize(self.http.store)
        history_store.import_batch(self.http.store, archive.tracking, archive.package, "fixture")
        self.http.expected_events.extend(["fund_ledger_import", history_store.ACTION])

    def snapshot(self):
        with self.http.store.read_snapshot() as db:
            return list(db.iterdump())

    def test_not_imported_is_not_an_empty_verified_archive(self):
        before = self.snapshot()
        for path in PATHS:
            status, data = self.call(path)
            self.assertEqual(status, 200, data)
            self.assertEqual((data["state"], data["revision"], data["items"], data["counts"]),
                             ("not_imported", "", [], None))
        self.assertEqual(self.snapshot(), before)

    def test_four_members_see_summaries_without_private_data_or_writes(self):
        self.stage()
        before = self.snapshot()
        for path in (PROJECTS + "?topic_id=900", UNASSIGNED):
            for member in server.legacy.COMMITTEE_MEMBERS:
                with self.subTest(path=path, member=member):
                    status, data = self.call(path, member=member)
                    self.assertEqual(status, 200, data)
                    self.assertEqual((data["state"], data["total"], len(data["items"])), ("ready", 1, 1))
                    self.assertRegex(data["revision"], r"^[a-f0-9]{64}$")
                    self.assertIsInstance(data["counts"], dict)
                    for private in ("private-document", "private-note", "team@example.invalid",
                                    "@quoted", "notion-file-block://", "YQ==", fixture.chain.A, fixture.chain.USER):
                        self.assertNotIn(private, json.dumps(data))
        self.assertEqual(self.snapshot(), before)

    def test_session_binding_and_post_rejection(self):
        self.stage()
        before = self.snapshot()
        for path in PATHS:
            for member in (None, "guest", "visitor", "switched", "readonly"):
                with self.subTest(path=path, member=member):
                    status, data = self.call(path, member=member)
                    self.assertEqual(status, 403 if member == "readonly" else 401)
                    self.assertNotIn("items", data)
            self.assertEqual(self.call(path, payload=http.PAYLOAD)[0], 405)
        self.assertEqual(self.snapshot(), before)
        self.http.record.assert_not_called()

    def test_local_administrator_must_connect_directly(self):
        with patch.multiple(server, TEAM_MODE=False, WALLET_ONLY_LOGIN=False):
            for path in PATHS:
                self.assertEqual(self.call(path, member=None)[0], 200)
                for headers in ({"X-Forwarded-For": "127.0.0.1"}, {"Origin": "https://example.invalid"}):
                    self.assertEqual(self.call(path, member=None, headers=headers)[0], 401)

    def test_bad_filters_and_stale_pages_do_not_return_the_full_archive(self):
        self.stage()
        for path in PATHS:
            for suffix in (";extra", "?member=hanssen", "?limit=0", "?limit=1&limit=2",
                           "?limit=%zz", "?offset=-1", "?offset=1", "?revision=bad"):
                with self.subTest(path=path, suffix=suffix):
                    self.assertEqual(self.call(path + suffix)[0], 400)
            status, data = self.call(path + "?offset=1&revision=" + "0"*64)
            self.assertEqual(status, 409)
            self.assertNotIn("items", data)
        for suffix in ("?topic_id=", "?topic_id=01", "?topic_id=900&%74opic_id=900"):
            self.assertEqual(self.call(PROJECTS + suffix)[0], 400)
        self.assertEqual(self.call(UNASSIGNED + "?topic_id=900")[0], 400)

    def test_recovery_and_tampered_archive_never_return_partial_results(self):
        self.stage()
        with patch.object(server, "_RECOVERY_REQUIRED", True):
            for path in PATHS:
                self.assertEqual(self.call(path)[0], 503)
        with self.http.store.transaction() as db:
            db.execute("UPDATE history_sources_v1 SET topic='901' WHERE kind='project' AND topic='900'")
        for path in PATHS:
            status, data = self.call(path)
            self.assertEqual(status, 503)
            self.assertTrue(data["recovery_required"])
            self.assertNotIn("items", data)
            self.assertNotIn("private-document", json.dumps(data))
