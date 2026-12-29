"""Abort an actual SQLite audit insert behind each web mutation, then retry."""
import json
import unittest
from unittest.mock import patch

import test_panel_meeting_guard as panel
import test_unified_minutes_api as minutes
from spark_web import server


class DecisionAudit(unittest.TestCase):
    def fixture(self, test):
        self.addCleanup(test.doCleanups)
        test.setUp()
        self.store = test.store
        return test

    def snapshot(self):
        return {table: self.store.query(f"SELECT * FROM {table} ORDER BY rowid")
                for table in ("meeting_opinions", "agenda_rounds", "async_minutes", "audit_events")}

    def fail_then_retry(self, action, request):
        with self.store.transaction() as conn:
            conn.execute(f"""CREATE TRIGGER fail_audit BEFORE INSERT ON audit_events
                            WHEN NEW.action='{action}'
                            BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END""")
        before = self.snapshot()
        with patch.object(server.traceback, "print_exc"):
            status, error = request()
        self.assertEqual(status, 500)
        self.assertIn("audit unavailable", error["error"])
        self.assertEqual(self.snapshot(), before)
        with self.store.transaction() as conn:
            conn.execute("DROP TRIGGER fail_audit")
        status, result = request()
        self.assertEqual(status, 200, result)
        events = self.store.query("SELECT * FROM audit_events WHERE action=?", (action,))
        self.assertEqual(len(events), 1)
        return result, json.loads(events[0]["details_json"])

    def test_vote_rollback_and_note_only_audit(self):
        f = self.fixture(panel.PanelMeetingTests())
        server._sync_agenda(f.cached)
        path = "/api/meeting-items/opinions"
        body = dict(week=f.week, topic_id="500", number=1, decision="通过", note="原话")
        result, event = self.fail_then_retry("meeting_opinion_saved", lambda: f.app.call(path, body, token=f.token))
        self.assertEqual(event["decision"], "通过")
        self.assertFalse(event["note_only"])
        del body["decision"]
        body.update(material=result["material"], note="补充意见")
        self.assertEqual(f.app.call(path, body, token=f.token)[0], 200)
        events = self.store.query("SELECT details_json FROM audit_events WHERE action='meeting_opinion_saved' ORDER BY id")
        self.assertEqual(len(events), 2)
        self.assertEqual(json.loads(events[-1]["details_json"]), dict(event, note_only=True))

    def test_restart_rolls_back_archived_ballots_and_round(self):
        f = self.fixture(panel.PanelMeetingTests())
        server._sync_agenda(f.cached)
        self.store.save_meeting_opinion("500", f.week, "hanssen", "通过", "原话")
        data = dict(topic_id="500", week=f.week, token=self.store.agenda_context("500", f.week)["token"])
        result, event = self.fail_then_retry("agenda_round_started", lambda: f.app.call(
            "/api/meeting-items/restart", data, token=f.token))
        self.assertEqual(result["number"], 2)
        self.assertEqual(event["week"], f.week)

    def test_confirm_rolls_back_budget_and_decision(self):
        f = self.fixture(minutes.UnifiedMinutesApi())
        f.vote("303", "通过", "建议 400 USD")
        body = dict(f.ref(f.rows()["303"]), week=minutes.WEEK, decision="有条件通过",
                    budget="400", note="按 400 USD 执行。")
        result, event = self.fail_then_retry("weekly_minutes_confirmed", lambda: f.call(minutes.CONFIRM, body))
        self.assertEqual(event["decision"], "有条件通过")
        self.assertEqual(result["resolution"]["budget"], "400")
