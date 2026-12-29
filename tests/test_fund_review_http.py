"""Loopback-only review contract, independent of evidence files and external services."""
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from spark_web import fund_ledger, fund_review, server
from spark_web.storage import Store, checksum


PATH = "/api/funds/reviews"
PAYLOAD = dict(revision="a"*64, issue_id="b"*64, action="confirm", reason="已复核", evidence="原楼 3")


class ReviewHTTP(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root / "test.db")
        roles = {"hanssen": "operator", "zz_tovarishch": "approver",
                 "xingtianchunyan": "administrator", "yixiu.ckbfans.bit": "operator"}
        self.assertEqual(set(roles), set(server.legacy.COMMITTEE_MEMBERS))
        bindings = {name: name for name in roles}
        bindings.update(visitor="outsider", readonly="hanssen", switched="hanssen")
        roles.update(visitor="administrator", readonly="viewer", switched="operator")
        self.tokens = {"guest": "ckb-guest.test"}
        expires = "9999-01-01T00:00:00+00:00"
        with self.store.transaction() as db:
            db.execute("INSERT INTO wallet_guest_sessions VALUES(?,?,?)",
                       (server._team_token_hash(self.tokens["guest"]), "csrf-guest", expires))
            for name, role in roles.items():
                token = self.tokens[name] = f"ckb-wallet.{name.replace('.', '-')}.test"
                db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                           ("user-"+name, "unused", role, bindings[name], 1, server.utcnow()))
                db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                           (server._team_token_hash(token), "user-"+name, "csrf-"+name, expires, server.utcnow()))
        bindings["switched"] = "zz_tovarishch"
        bindings = {key.replace(".", "-"): value for key, value in bindings.items()}
        self.enterContext(patch.multiple(server, STORE=self.store, TEAM_MODE=True,
                                        WALLET_ONLY_LOGIN=True, WALLET_BINDINGS=bindings, NOTION_ENABLED=False))
        self.enterContext(patch.object(server.Handler, "log_message", return_value=None))
        self.enterContext(patch.object(server.legacy, "forum_binding", return_value=""))
        self.actual_read, self.actual_record = fund_review.view, fund_review.record
        self.expected_events = []
        self.read = self.enterContext(patch.object(fund_review, "view", autospec=True, return_value={"items": []}))
        self.record = self.enterContext(patch.object(fund_review, "record", autospec=True, return_value={"ok": True}))
        self.posting = self.enterContext(patch.object(fund_ledger, "post", side_effect=AssertionError("posting")))
        self.network = self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network")))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def tearDown(self):
        self.posting.assert_not_called()
        self.network.assert_not_called()
        self.assertCountEqual([event["action"] for event in self.store.audit_events()], self.expected_events)

    def call(self, payload=None, *, member="hanssen", suffix="", headers=None):
        request = {"Content-Type": "application/json; charset=utf-8"}
        if member:
            request.update({"Cookie": "spark_session=" + self.tokens[member], "X-CSRF-Token": "csrf-" + member})
        request.update(headers or {})
        body = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode()
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            client.request("GET" if payload is None else "POST", PATH+suffix, body=body, headers=request)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.load(response)
        finally:
            client.close()

    def test_members_can_read_snapshot_and_actor_is_always_the_session_user(self):
        def view(conn, topic=""):
            self.assertTrue(conn.in_transaction)
            return {"topic": topic}

        self.read.side_effect = view
        for member in server.legacy.COMMITTEE_MEMBERS:
            with self.subTest(member=member):
                self.assertEqual(self.call(member=member), (200, {"topic": ""}))
                self.assertEqual(self.call(member=member, suffix="?topic_id=123"), (200, {"topic": "123"}))
                self.assertEqual(self.call(PAYLOAD, member=member), (200, {"ok": True}))
                self.record.assert_called_with(self.store, actor="user-"+member, **PAYLOAD)

    def test_optional_evidence_and_supported_actions(self):
        for action in ("confirm", "supplement", "dispute", "reopen"):
            data = dict(PAYLOAD, action=action)
            if action in ("dispute", "reopen"):
                del data["evidence"]
            self.assertEqual(self.call(data)[0], 200)
            self.record.assert_called_with(self.store, actor="user-hanssen", **({"evidence": ""} | data))

    def test_guest_unbound_switched_and_viewer_cannot_read_or_write(self):
        for member in (None, "guest", "visitor", "switched", "readonly"):
            with self.subTest(member=member):
                self.assertEqual(self.call(member=member)[0], 403 if member == "readonly" else 401)
                self.assertEqual(self.call(PAYLOAD, member=member)[0], 403)
        self.record.assert_not_called()
        self.read.assert_not_called()

    def test_local_administrator_requires_direct_loopback(self):
        with patch.multiple(server, TEAM_MODE=False, WALLET_ONLY_LOGIN=False):
            self.assertEqual(self.call(member=None)[0], 200)
            self.assertEqual(self.call(PAYLOAD, member=None)[0], 200)
            self.record.assert_called_once_with(self.store, actor="local-admin", **PAYLOAD)
            for headers in ({"X-Forwarded-For": "127.0.0.1"}, {"Origin": "https://example.invalid"}):
                self.assertEqual(self.call(member=None, headers=headers)[0], 401)
                self.assertEqual(self.call(PAYLOAD, member=None, headers=headers)[0], 403)
        self.assertEqual(self.record.call_count, 1)
        self.assertEqual(self.read.call_count, 1)

    def test_stale_token_and_client_identity_are_rejected_before_recording(self):
        for token in ("", "csrf-zz_tovarishch"):
            self.assertEqual(self.call(PAYLOAD, headers={"X-CSRF-Token": token})[0], 403)
        for key in ("username", "actor", "topic_id", "role", "transfer"):
            self.assertEqual(self.call(dict(PAYLOAD, **{key: "fake"}))[0], 400)
        self.record.assert_not_called()

    def test_bad_query_never_selects_the_whole_batch(self):
        for suffix in ("?topic_id=", "?topic_id=0", "?topic_id=-1", "?topic_id=01",
                       "?topic_id="+"1"*19, "?topic_id=7&topic_id=7", "?topic_id=7&x", "?scope=all", ";extra"):
            self.assertEqual(self.call(suffix=suffix)[0], 400)
        self.assertEqual(self.call(PAYLOAD, suffix="?topic_id=1")[0], 400)
        self.read.assert_not_called()
        self.record.assert_not_called()

    def test_bad_request_bodies_never_reach_recorder(self):
        duplicate = ('{"reason":"x",' + json.dumps(PAYLOAD)[1:]).encode()
        invalid = [[], {}, b"bad", b"", duplicate, b" "*16001, b"\xff", dict(PAYLOAD, action="post"),
                   dict(PAYLOAD, revision="c"*63), dict(PAYLOAD, issue_id="X"*64), dict(PAYLOAD, reason=" "),
                   dict(PAYLOAD, reason="a"*501), dict(PAYLOAD, evidence="b"*501),
                   dict(PAYLOAD, evidence=""), dict(PAYLOAD, action="supplement", evidence=" ")]
        for key in PAYLOAD:
            invalid.append(dict(PAYLOAD, **{key: []}))
            if key != "evidence":
                invalid.append({k: v for k,v in PAYLOAD.items() if k != key})
        for i, data in enumerate(invalid):
            with self.subTest(case=i):
                self.assertEqual(self.call(data)[0], 400)
        self.assertEqual(self.call(PAYLOAD, headers={"Content-Type": "text/plain"})[0], 415)
        self.record.assert_not_called()

    def test_conflict_and_validation_errors_are_distinct_from_storage_failures(self):
        for error, code in ((fund_review.Conflict, 409), (fund_review.Invalid, 400),
                            (ValueError, 503), (sqlite3.OperationalError, 503)):
            for method, payload in ((self.read, None), (self.record, PAYLOAD)):
                method.side_effect = error("test-detail")
                status, data = self.call(payload)
                self.assertEqual(status, code)
                if code == 503:
                    self.assertTrue(data["recovery_required"])
                    self.assertNotIn("test-detail", data["error"])
                else:
                    self.assertEqual(data["error"], "test-detail")

    def test_recovery_lock_blocks_both_methods(self):
        with patch.object(server, "_RECOVERY_REQUIRED", True):
            self.assertEqual(self.call()[0], 503)
            self.assertEqual(self.call(PAYLOAD)[0], 503)
        self.read.assert_not_called()
        self.record.assert_not_called()

    def test_local_sqlite_replay_preserves_facts_and_rejects_stale_confirmation(self):
        self.read.side_effect = self.actual_read
        self.record.side_effect = self.actual_record
        self.assertEqual(self.call()[1]["state"], "not_imported")
        item = dict(issue_id=PAYLOAD["issue_id"], topic_id="123", code="amount_difference",
                    detail=dict(original_amount="200", observed_amount="210"))
        preview = dict(batch=dict(digest="d"*64, registry_digest=checksum({})), projects={}, issues=[item])
        with self.store.transaction() as conn:
            first = fund_ledger.stage(conn, list(fund_review.sources(preview, {})), "fixture")
            original = fund_ledger.facts(conn)
        self.expected_events.append("fund_ledger_import")
        self.assertEqual(self.call(suffix="?topic_id=124")[1]["issues"], [])
        payload = dict(PAYLOAD, revision=first)
        status, body = self.call(payload)
        self.assertEqual(status, 200, body)
        self.expected_events.append("fund_ledger_review")
        self.assertFalse(body["posting_allowed"])
        self.assertEqual(self.call(payload, member="zz_tovarishch")[0], 409)
        status, view = self.call(suffix="?topic_id=123")
        self.assertEqual(status, 200, view)
        self.assertEqual(view["revision"], body["revision"])
        self.assertEqual(view["issues"][0]["status"], "confirmed")
        self.assertEqual(view["issues"][0]["history"][0]["actor"], "user-hanssen")
        with self.store.read_snapshot() as conn:
            self.assertEqual(fund_ledger.facts(conn), original)
            self.assertEqual([e["action"] for e in fund_ledger.validate(conn)], ["import", "review"])
