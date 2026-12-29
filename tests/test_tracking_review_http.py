"""Loopback tests for the timeline preview, date decisions and funding edits."""
import http.client
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from spark_web import project_tracking as tracking, server
from spark_web.storage import Store


class TrackingReviewHTTPTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "tracking.json"
        self.store = Store(root / "fixture.db")
        bindings = {"operator": "hanssen", "administrator": "xingtianchunyan",
                    "viewer": "zz_tovarishch", "approver": "yixiu.ckbfans.bit"}
        self.tokens = {"guest": "ckb-guest.fixture"}
        expiry = "9999-01-01T00:00:00+00:00"
        with self.store.transaction() as db:
            db.execute("INSERT INTO wallet_guest_sessions VALUES(?,?,?)",
                       (server._team_token_hash(self.tokens["guest"]), "csrf-guest", expiry))
            for role, forum in bindings.items():
                token = self.tokens[role] = f"ckb-wallet.{role}.fixture"
                db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                           (f"user-{role}", "unused", role, forum, 1, server.utcnow()))
                db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                           (server._team_token_hash(token), f"user-{role}", f"csrf-{role}", expiry, server.utcnow()))
        self.enterContext(patch.multiple(server, STORE=self.store, TEAM_MODE=True,
                                         WALLET_BINDINGS=bindings, WALLET_ONLY_LOGIN=True))
        self.enterContext(patch.object(tracking, "PROJECT_TRACKING_PATH", self.path))
        board = {"board_whitelist": {}, "classified": {"in_progress": [{"id": 701, "title": "Fixture"}]}}
        self.enterContext(patch.object(server.legacy, "load_cache", return_value=board))
        self.enterContext(patch.object(server.legacy, "load_data", return_value={"meetings": []}))
        tracking.save({"projects": [{"topic_id": "701", "name": "Fixture", "current_status": "In-Progress",
                                     "proposal_date": "2024-03-01", "start_date": "2024-03-01"}]})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = httpd.server_port
        worker = threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def call(self, payload=None, *, role="operator", csrf=True, path=None):
        headers = {"Content-Type": "application/json"}
        if role:
            headers["Cookie"] = f"spark_session={self.tokens[role]}"
        if csrf:
            headers["X-CSRF-Token"] = f"csrf-{role}" if csrf is True else csrf
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            if payload is None:
                conn.request("GET", path or "/api/project-tracking/preview", headers=headers)
            else:
                conn.request("POST", path or "/api/project-tracking/review", json.dumps(payload), headers)
            response = conn.getresponse()
            return response.status, json.load(response)
        finally:
            conn.close()

    def manual(self):
        status, data = self.call()
        self.assertEqual(status, 200, data)
        return {"topic_id": "701", "field": "start_date", "version": data["projects"][0]["review"]["version"],
                "action": "manual", "value": "2024-03-05", "reason": "申请人确认实际开工日期"}

    def write_funding(self, version, changes, **options):
        payload = {"topic_id": "701", "version": version, "changes": changes}
        return self.call(payload, path="/api/project-tracking/funding", **options)

    def public_funding(self, response):
        status, data = response
        self.assertEqual(status, 200, data)
        serialized = json.dumps(data)
        self.assertNotIn('"funding_log"', serialized)
        self.assertNotIn('"funding_overrides"', serialized)
        row = data["projects"][0]
        self.assertEqual(row["topic_id"], "701")
        self.assertIn("review", row)
        self.assertEqual(bool(row["funding"].get("version")), row["funding"]["editable"])
        return row["funding"]

    def test_preview_is_authenticated_read_only_and_does_not_refresh(self):
        original = self.path.read_bytes()
        for role in (None, "guest"):
            self.assertEqual(self.call(role=role)[0], 401)
        with patch.object(tracking, "refresh_from_forum") as refresh, \
                patch.object(tracking, "sync_funding") as funding, patch.object(tracking, "save") as save:
            for role in ("operator", "administrator", "viewer", "approver"):
                with self.subTest(role=role):
                    status, data = self.call(role=role)
                    self.assertEqual(status, 200, data)
                    self.assertEqual(data["can_review"], role in {"operator", "administrator"})
                    review = data["projects"][0]["review"]
                    self.assertTrue(review["version"])
                    self.assertEqual({f["field"] for f in review["fields"]},
                                     {"start_date", "planned_completion", "actual_completion"})
            refresh.assert_not_called()
            funding.assert_not_called()
            save.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])

    def test_workbench_and_refresh_return_the_same_review_projection(self):
        status, expected = self.call()
        self.assertEqual(status, 200, expected)
        with patch.object(server, "quick_links", return_value={}), \
                patch.object(server.legacy, "public_state", return_value={"board": server.legacy.load_cache()}), \
                patch.object(server, "_include_weeks"), patch.object(server.business_records, "project", return_value={}):
            status, initial = self.call(path="/api/workbench")
        self.assertEqual(status, 200, initial)
        self.assertEqual(initial["project_tracking"], expected)
        with patch.object(tracking, "refresh_from_forum", return_value=tracking.load()):
            status, refreshed = self.call({"scope": "active"}, path="/api/project-tracking/refresh")
        self.assertEqual(status, 200, refreshed)
        self.assertEqual(refreshed, expected)

    def test_unauthorized_or_invalid_csrf_cannot_change_dates(self):
        payload = dict(self.manual(), role="administrator", can_review=True)
        original = self.path.read_bytes()
        for role in (None, "guest", "viewer", "approver"):
            with self.subTest(role=role):
                self.assertEqual(self.call(payload, role=role)[0], 403)
        for csrf in (False, "csrf-administrator"):
            self.assertEqual(self.call(payload, csrf=csrf)[0], 403)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])

    def test_decision_rechecks_board_and_never_trusts_a_client_candidate(self):
        payload = self.manual()
        original = self.path.read_bytes()
        self.assertEqual(self.call(dict(payload, action="accept", candidate=payload["value"]))[0], 400)
        self.assertEqual(self.call(dict(payload, reason="   "))[0], 400)
        board = {"board_whitelist": {}, "classified": {"closure": [{"id": 701}]}}
        with patch.object(server.legacy, "load_cache", return_value=board):
            self.assertEqual(self.call(payload)[0], 409)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])

    def test_decision_and_undo_use_session_actor_and_reject_stale_replay(self):
        payload = dict(self.manual(), user="fake", username="fake", actor="fake")
        status, data = self.call(payload)
        self.assertEqual(status, 200, data)
        row = data["projects"][0]
        self.assertEqual(row["start_date"], payload["value"])
        entry = row["review"]["history"][0]
        self.assertEqual((entry["user"], entry["action"], entry["can_undo"]), ("user-operator", "manual", True))
        self.assertEqual(self.call(payload)[0], 409)
        undo = {"topic_id": "701", "field": "start_date", "version": row["review"]["version"],
                "action": "undo", "history_id": entry["id"]}
        status, restored = self.call(undo, role="administrator")
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["projects"][0]["start_date"], "2024-03-01")
        self.assertEqual(self.call(undo, role="administrator")[0], 409)
        self.assertEqual(self.call(payload)[0], 409)  # Same date as before, different review history.
        self.assertEqual([event["actor"] for event in self.store.audit_events()],
                         ["user-administrator", "user-operator"])

    def test_two_reviewers_cannot_both_write_the_same_version(self):
        payload = self.manual()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.call, payload)
            second = pool.submit(self.call, dict(payload, value="2024-03-06"), role="administrator")
            statuses = [first.result()[0], second.result()[0]]
        self.assertCountEqual(statuses, [200, 409])
        self.assertEqual(tracking.load()["projects"][0]["start_date"],
                         "2024-03-05" if statuses[0] == 200 else "2024-03-06")
        self.assertEqual(len(self.store.audit_events()), 1)

    def test_funding_requires_an_editor_session_and_its_csrf_token(self):
        original = self.path.read_bytes()
        for role in ("operator", "administrator", "viewer", "approver"):
            with self.subTest(role=role):
                view = self.public_funding(self.call(role=role))
                self.assertEqual(view["editable"], role in {"operator", "administrator"})
        version = self.public_funding(self.call())["version"]
        changes = {"approved": {"value": "400", "unit": "USD"}}
        for role in (None, "guest", "viewer", "approver"):
            with self.subTest(role=role):
                self.assertEqual(self.write_funding(version, changes, role=role)[0], 403)
        for csrf in (False, "csrf-administrator"):
            self.assertEqual(self.write_funding(version, changes, csrf=csrf)[0], 403)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])

    def test_funding_zero_persists_across_sync_and_reset_does_not_adopt_notion(self):
        state = tracking.load()
        raw = dict(proposed_amount="$900", proposed_amount_source="fund_allocations.amount",
                   actual_amount="20%", actual_amount_source="ongoing_projects.distributed")
        state["projects"][0].update(raw)
        tracking.save(state)
        before = self.public_funding(self.call())
        self.assertFalse(before["approved"].get("value"))  # An allocation is not an approval.
        self.assertEqual(before["paid"]["value"], "")
        self.assertIn("20%", str(before["notes"]))
        changes = {"approved": {"value": "400.00", "unit": "USD"}, "paid": {"value": "0", "unit": "CKB"}}
        saved = self.public_funding(self.write_funding(before["version"], changes))
        self.assertNotEqual(saved["version"], before["version"])
        self.assertEqual(saved["approved"]["value"], "400")
        self.assertEqual(saved["approved"]["unit"], "USD")
        self.assertTrue(saved["approved"]["manual"])
        self.assertTrue(saved["paid"]["manual"])
        self.assertEqual((saved["paid"]["value"], saved["paid"]["unit"]), ("0", "CKB"))
        stored = tracking.load()["projects"][0]
        self.assertEqual({key: stored[key] for key in raw}, raw)
        self.assertEqual(stored["start_date"], "2024-03-01")
        self.assertEqual(self.public_funding(self.call(role="viewer"))["paid"]["value"], "0")

        props = {"fund_allocations": {}, "ongoing_projects": {"topic_id": "ID", "distributed": "Paid"},
                 "completed_projects": {}}
        config = {"api_version": "fixture", "data_sources": {k: k for k in props}, "properties": props}
        page = {"properties": {"ID": {"type": "number", "number": 701},
                               "Paid": {"type": "rich_text", "rich_text": [{"plain_text": "37.5%"}]}}}
        if server.NOTION_ENABLED:
            with patch.multiple(server, NOTION_TOKEN="fixture", WORKSPACE=config), \
                    patch.object(server, "NotionClient") as client:
                client.return_value.query.side_effect = lambda source: [page] if source == "ongoing_projects" else []
                synced = self.public_funding(self.call({}, path="/api/project-tracking/sync-funding"))
            original_amount = "37.5%"
        else:
            original = self.path.read_bytes()
            status, data = self.call({}, path="/api/project-tracking/sync-funding")
            self.assertEqual(status, 409)
            self.assertTrue(data["integration_disabled"])
            self.assertEqual(self.path.read_bytes(), original)
            synced = self.public_funding(self.call())
            original_amount = "20%"
        self.assertEqual(synced["paid"]["value"], "0")
        self.assertTrue(synced["paid"]["manual"])
        self.assertEqual(tracking.load()["projects"][0]["actual_amount"], original_amount)
        reset = self.public_funding(self.write_funding(synced["version"], {"paid": None}, role="administrator"))
        self.assertEqual(reset["paid"]["value"], "")
        self.assertIn(original_amount, str(reset["notes"]))
        self.assertFalse(reset["paid"]["manual"])
        self.assertEqual(reset["approved"], saved["approved"])
        self.assertEqual(self.write_funding(synced["version"], changes)[0], 409)
        self.assertEqual(self.public_funding(self.call()), reset)

    def test_funding_rejects_invalid_changes_atomically_and_compares_only_like_units(self):
        version = self.public_funding(self.call())["version"]
        original = self.path.read_bytes()
        approved = {"value": "400", "unit": "USD"}
        invalid = [{}, {"start_date": approved}, {"approved": {"value": "5", "unit": "%"}},
                   {"approved": {"value": "1.001", "unit": "USD"}}, {"paid": "20%"}]
        for value, unit in (("12", "EUR"), ("400.01", "USD"), ("-1", "CKB"), ("0.123456789", "CKB"),
                            ("", "USD"), ("1e2", "USD"), ("1.001", "USD"), ("100.01", "%"), ("1.001", "%")):
            invalid.append({"approved": approved, "paid": {"value": value, "unit": unit}})
        for changes in invalid:
            with self.subTest(changes=changes):
                self.assertEqual(self.write_funding(version, changes)[0], 400)
                self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])
        paid = {"value": "401.12345678", "unit": "CKB"}
        saved = self.public_funding(self.write_funding(version, {"approved": approved, "paid": paid}))
        self.assertEqual(saved["paid"]["value"], paid["value"])
        version = saved["version"]
        lower = {"approved": {"value": "401.12345677", "unit": "CKB"}}
        self.assertEqual(self.write_funding(version, lower)[0], 400)
        self.assertEqual(self.public_funding(self.call()), saved)
        same = self.public_funding(self.write_funding(version, {"approved": paid}))
        self.assertEqual(same["approved"]["value"], paid["value"])
        self.assertEqual(same["paid"]["value"], paid["value"])

    def test_funding_concurrent_writes_only_save_and_audit_the_winner(self):
        version = self.public_funding(self.call())["version"]
        roles = ("operator", "administrator")
        amounts = ("99.99", "100")
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(self.write_funding, version, {"paid": {"value": amount, "unit": "%"}}, role=role)
                      for role, amount in zip(roles, amounts)]
            statuses = [write.result()[0] for write in writes]
        self.assertCountEqual(statuses, [200, 409])
        winner = statuses.index(200)
        saved = self.public_funding(self.call())
        self.assertEqual((saved["paid"]["value"], saved["paid"]["unit"]), (amounts[winner], "%"))
        self.assertEqual([event["actor"] for event in self.store.audit_events()], [f"user-{roles[winner]}"])
