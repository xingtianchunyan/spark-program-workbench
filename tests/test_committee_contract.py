"""Read-only v1 protocol, using the same real loopback session gates as the existing panel."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_committee_tasks as fixtures
from spark_web import committee_contract as api, committee_tasks, forum_refresh, server

ROOT = Path(__file__).resolve().parents[1] / "docs" / "committee-v1"
BASE = "/api/committee-tasks"
PANEL = "/api/review-panel"
VERSION = "?contract=v1"
SCAN = "/api/refresh/status"


class CommitteeContract(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.TaskPanel()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.get = self.f.get
        self.wallet = self.f.f.token
        server._sync_agenda(self.f.f.cached)
        self.f.draft()
        self.f.store.save_meeting_opinion("500", self.f.week, fixtures.A, "", "PRIVATE_BALLOT")

    def read(self, path=BASE + VERSION, token=None):
        code, reply = self.get(path, token=token, csrf=False)
        self.assertEqual(code, 200, reply)
        self.assertEqual(reply["contract"], "v1")
        return reply

    def test_web_and_wallet_share_projection_without_changing_existing_routes(self):
        web = self.read()
        self.assertEqual(web, self.read(PANEL + VERSION, self.wallet))
        self.assertEqual(web["member"], fixtures.A)
        self.assertTrue(web["can_vote"])
        self.assertFalse(web["is_liaison"])
        for sensitive in ("csrf_token", "PRIVATE_", "missing", "automatic", "operator", "username", "config"):
            self.assertNotIn(sensitive, str(web))
        old = self.get(BASE)[1]
        self.assertEqual(set(old), {"member", "week", "tasks"})
        self.assertEqual(old["tasks"], self.f.f.panel()["tasks"])
        self.assertIn("projects", self.f.f.panel())
        for key, rows in web["tasks"].items():
            self.assertEqual([r["topic_id"] for r in rows], [r["topic_id"] for r in old["tasks"][key]])
            for row, legacy in zip(rows, old["tasks"][key]):
                self.assertNotIn("number", row)
                number = "reply_number" if row["kind"] == "review" else "round_number"
                self.assertEqual(row[number], int(legacy["number"]))
                self.assertNotIn(number, legacy)
        self.assertEqual(fixtures.find(web["tasks"]["vote"], "500")["vote_state"], "commented")
        self.assertEqual(web["tasks"]["review"][0]["review_state"], "pending")
        self.f.store.save_meeting_opinion("500", self.f.week, fixtures.A, "待定", "继续核对")
        row = fixtures.find(self.read()["tasks"]["waiting"], "500")
        self.assertEqual(row["vote_state"], "voted")

    def test_four_identities_are_derived_from_session(self):
        for token, name in [(None, fixtures.A), ("editor", fixtures.B), ("team3", fixtures.C), ("host", fixtures.HOST)]:
            view = self.read(token=token)
            self.assertEqual(view["member"], name)
            host = token == "host"
            self.assertIs(view["is_liaison"], host)
            self.assertIs(view["can_vote"], not host)
            for rows in view["tasks"].values():
                for row in rows:
                    self.assertEqual("missing" in row, host)
                    self.assertEqual("automatic" in row, host and row["kind"] == "review")
            if host:
                self.assertEqual(view["tasks"]["vote"], [])
                self.assertEqual(view["tasks"]["review"][0]["missing"], [fixtures.A, fixtures.B, fixtures.C])
            else:
                self.assertEqual(view["tasks"]["followup"], [])

    def test_comment_only_is_a_private_subset_of_missing(self):
        for token in (None, "editor", "team3", "host"):
            tasks = self.read(token=token)["tasks"]
            for group in tasks.values():
                for row in group:
                    if token != "host" or row["kind"] != "vote":
                        self.assertFalse(set(row) & {"comment_only", "minutes_reason", "meeting_deferred",
                                                    "followup_kind"})
                    else:
                        self.assertLessEqual(set(row["comment_only"]), set(row["missing"]))
        self.assertEqual(fixtures.find(tasks["waiting"], "500")["comment_only"], [fixtures.A])
        self.f.store.save_meeting_opinion("500", self.f.week, fixtures.A, "待定", "继续核对")
        row = fixtures.find(self.read(token="host")["tasks"]["waiting"], "500")
        self.assertEqual(row["comment_only"], [])
        self.assertNotIn(fixtures.A, row["missing"])

    def test_query_version_parameters_and_gates_fail_closed(self):
        for base, token in [(BASE, None), (PANEL, self.wallet)]:
            for path in (base + VERSION, base + "/detail" + VERSION + "&topic_id=500"):
                self.assertEqual(self.get(path, authenticated=False)[0], 401)
                if base == PANEL:
                    self.assertEqual(self.get(path)[0], 401)
                with patch.object(server.Handler, "_session", return_value=dict(
                        role="operator", auth_method="wallet", forum_username="unknown")):
                    self.assertEqual(self.get(path)[0], 403)
                for invalid in (path.replace("=v1", "="), path.replace("=v1", "=v2"),
                                path + "&contract=v1", path + "&member=other", path + "&week=1999-01-01"):
                    self.assertEqual(self.get(invalid, token=token)[0], 400, invalid)
            for suffix in ["?topic_id=500&topic_id=", VERSION + "&topic_id=500&topic_id=",
                           VERSION, VERSION + "&topic_id=01", VERSION + "&topic_id=0"]:
                self.assertEqual(self.get(base + "/detail" + suffix, token=token)[0], 400)
            self.assertEqual(self.get(base + "/detail" + VERSION + "&topic_id=12345678", token=token)[0], 404)

    def test_scan_never_runs_a_refresh_and_preserves_legacy_status(self):
        with patch.object(server, "refresh_board", side_effect=AssertionError("GET triggered scan")):
            self.assertEqual(self.get(SCAN + VERSION, authenticated=False)[0], 401)
            self.assertEqual(self.get(SCAN + VERSION + "&member=hanssen")[0], 400)
            self.assertEqual(self.get(SCAN + "?contract=v2")[0], 400)
            self.assertEqual(set(self.get(SCAN)[1]), {"refresh_status"})
            previous = dict(source="manual", last_status="partial", last_error="PRIVATE",
                            last_full_at="2026-12-27T10:50:00+00:00")
            self.f.store.set_meta(forum_refresh._HISTORY, json.dumps(previous))
            data = self.read(SCAN + VERSION)
            self.assertEqual(data["scan"]["last_full_status"], "partial")
            self.assertIsNone(data["scan"]["snapshot_updated"])
            self.assertIsNone(data["scan"]["last_full_snapshot_updated"])
            self.assertNotIn("PRIVATE", str(data))
            self.assertEqual(forum_refresh.history(self.f.store), previous)

    def test_no_persistent_effect_on_sqlite(self):
        def snapshot():
            with self.f.store.read_snapshot() as conn:
                return list(conn.iterdump())
        before = snapshot()
        for _ in range(2):
            self.read()
            self.read(token="host")
            self.read(SCAN + VERSION)
            self.read(BASE + "/drafts" + VERSION)
            self.read(BASE + "/detail" + VERSION + "&topic_id=900")
            self.read(PANEL + VERSION, self.wallet)
            self.read(PANEL + "/detail" + VERSION + "&topic_id=500", self.wallet)
        self.assertEqual(snapshot(), before)

    def test_schema_matches_http_and_documented_examples(self):
        try:
            from jsonschema import Draft202012Validator, FormatChecker
        except ImportError:
            self.skipTest("Install jsonschema 4.x to run the development contract validator")
        schema = json.loads((ROOT / "schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        check = Draft202012Validator(schema, format_checker=FormatChecker())
        samples = [self.read(SCAN + VERSION), self.read(), self.read(token="host"), self.read(PANEL + VERSION, self.wallet)]
        samples += [self.read(BASE + "/drafts" + VERSION + "&status=" + k) for k in api.DRAFT_FILTERS]
        samples += [self.read(BASE + "/detail" + VERSION + "&topic_id=" + topic) for topic in ("500", "600", "900")]
        examples = sorted(p for p in ROOT.glob("*.json") if p.name != "schema.json")
        self.assertGreaterEqual(len(examples), 4)
        samples += [json.loads(p.read_text(encoding="utf-8")) for p in examples]
        for path in sorted((ROOT / "comparison").glob("*.json")):
            for role in json.loads(path.read_text(encoding="utf-8")).values():
                samples.append(role["v1"])
        for view in samples:
            check.validate(view)
        for key in ("missing", "automatic"):
            view = self.read()
            view["tasks"]["review"][0][key] = []
            self.assertFalse(check.is_valid(view))
        detail = self.read(BASE + "/detail" + VERSION + "&topic_id=900")
        detail["funds"]["paid_ckb"] = 0.01
        self.assertFalse(check.is_valid(detail))


class Projection(unittest.TestCase):
    def test_carried_vote_and_deferred_followup_have_separate_flags(self):
        for member in (fixtures.A, fixtures.HOST):
            tasks = {key: [] for key in api.GROUPS}
            cards = [dict(topic_id="123", title="Test", warning="材料变化", number=2,
                          followup_required=True, followup_deferred=True, review_week="2026-12-16")]
            opinions = {"123": [dict(username=fixtures.A, decision="通过", origin_week="2026-12-09")]}
            committee_tasks._ballots(tasks, cards, opinions, member, "2026-12-23", structured=True)
            view = api.tasks(dict(member=member, week="2026-12-23", tasks=tasks))
            self.assertEqual(sum(map(len, view["tasks"].values())), 1)
            row = view["tasks"]["vote" if member == fixtures.A else "followup"][0]
            self.assertEqual(row["week"], "2026-12-16")
            self.assertEqual(row["inherited"], member == fixtures.A)
            self.assertEqual(row["followup_deferred"], member == fixtures.HOST)
            self.assertEqual(row["vote_state"], "voted" if member == fixtures.A else "none")

    def test_unrecognized_nested_fields_cannot_escape_the_projection(self):
        ctx = dict(request_summary="PRIVATE_AGGREGATE", request_hash="PRIVATE_HASH",
                   review_items=[dict(summary="shown", private="PRIVATE_NOTE",
                                      matters={"review": "open", "payment": {"value": "PRIVATE"},
                                               "future": "PRIVATE"})])
        execution = api._execution(ctx)
        self.assertNotIn("PRIVATE", str(execution))
        self.assertEqual(execution["review_items"][0]["matters"], {"review": "open"})
        self.assertIsNone(execution["request_hash"])
        self.assertEqual(execution["primary_summary"], "")
