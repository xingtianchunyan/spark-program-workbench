"""Cross-check the same saved week through minutes, the sidebar and read-only MCP."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_mcp_weekly as fixture
from deploy.railway.start import preserve_tasks
from spark_web import (agenda_rounds, business_records, execution_context, legacy, mcp_tools,
                       mcp_weekly, minutes_brief, minutes_view, server, weekly_roster)

WEEK, MEMBER = fixture.WEEK, fixture.HOST


class Coordination(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.WeeklyTools()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(server, "STORE", f.store))
        self.enterContext(patch.object(server, "_meeting_week", return_value=WEEK))
        self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
        self.api = {}
        mcp_tools.register_tools(lambda fn: self.api.setdefault(fn.__name__, fn))

    def test_upgrade_recovers_quiet_projects_without_creating_votes(self):
        f = self.f
        grants = ["41", "42", "43", "44"]
        self.enterContext(patch.object(legacy, "meeting_items_get", return_value={}))
        f.classified.update(in_progress=[dict(id=int(i), title="Project "+i) for i in grants],
                            pending=[dict(id=51), dict(id=52)])
        for topic in grants:
            f.sync(topic, "in_progress", floor=7)
            evidence = dict(week=WEEK, observed="2026-12-10", tracking={}, events=[
                dict(floor=6, date=WEEK, applicant=False, approval=True,
                     funding_notice=dict(grant=["400", "307692"]))])
            f.store.set_meta("execution_history:" + topic, json.dumps(evidence))
        for topic in ("51", "52"):
            f.sync(topic, "pending")
        with f.store.transaction() as db:
            weekly_roster.capture(db, WEEK, panel=["51"], classified=f.classified)
        f.store.set_meta("panel_agenda", json.dumps(dict(week=WEEK, order=dict(pending=["51"]))))
        member = dict(owner=fixture.A, member=fixture.A)
        result = f.read(self.api["list_projects"], member, agenda_only=True)
        web = server._current_agenda()["items"]
        panel = server._review_panel(dict(forum_username=fixture.A, csrf_token="x"))["projects"]
        for cards in (result["items"], panel, web["in_progress"] + web["pending"]):
            self.assertEqual([r.get("topic_id") or r.get("post_id") for r in cards], grants + ["51", "52"])
            self.assertEqual([r["agenda_label"] for r in cards], ["立项跟进"]*4 + ["", "本周无更新"])
            self.assertEqual([r["review_optional"] for r in cards], [True]*4 + [False, True])
        self.assertTrue(all(r["votable"] for r in result["items"]))
        self.assertEqual([r["topic_id"] for r in result["items"] if r["needs_vote"]], ["51"])
        self.assertEqual(f.read(self.api["my_pending"], member)["projects"]["total"], 1)
        self.assertEqual(f.read(self.api["get_project"], member, "41")["agenda_label"], "立项跟进")
        self.assertEqual(f.store.meeting_opinions("41", WEEK), [])
        evidence["events"].append(dict(floor=8, date="2026-12-10", applicant=False, first_payment=""))
        f.store.set_meta("execution_history:41", json.dumps(evidence))
        self.assertNotEqual(f.read(self.api["get_project"], member, "41")["agenda_label"], "立项跟进")
        f.votes("52", "通过")
        self.assertFalse(f.read(self.api["get_project"], member, "52")["review_optional"])

    def test_new_stage_visible_before_refresh_without_using_old_ballot(self):
        f = self.f
        self.enterContext(patch.object(legacy, "meeting_items_get", return_value={}))
        f.sync("71", "pending")
        f.votes("71", "通过")
        f.classified.update(in_progress=[dict(id=71), dict(id=72)])
        panel = server._review_panel(dict(forum_username=fixture.A, csrf_token="x"))["projects"]
        member = dict(owner=fixture.A, member=fixture.A)
        cards = f.read(self.api["list_projects"], member, agenda_only=True)["items"]
        self.assertEqual([r["topic_id"] for r in cards], ["71", "72"])
        self.assertTrue(all(r["closed"] and not r["voted"] for r in panel))
        self.assertTrue(all(r["bucket"] == "in_progress" and r["agenda_label"] == "待同步" for r in cards + panel))
        self.assertTrue(all(not (r["votes"] or r["votable"] or r["needs_vote"]) for r in cards))
        with f.store.read_snapshot() as db:
            self.assertEqual(agenda_rounds.read(db, "71", WEEK)["bucket"], "pending")
            self.assertFalse(agenda_rounds.read(db, "72", WEEK))

    def test_deferred_reply_consistent_across_clients_but_never_a_vote(self):
        f = self.f
        f.classified.update(in_progress=[dict(id=81, title="Example")])
        f.sync("81", "in_progress", floor=21)
        refreshed = dict(updated_at=WEEK+"T10:00:00Z", items=dict(in_progress=[
            dict(post_id="81", title="Example", latest_op_floor=21)]))
        with f.store.transaction() as db:
            info = agenda_rounds.read(db, "81", WEEK)
            info.update(deferred_fingerprint="")
            agenda_rounds.write(db, "81", WEEK, info)
            weekly_roster.capture(db, WEEK, panel=["81"], refreshed=refreshed)
            mcp_tools.save_agenda(db, refreshed, {})
        self.enterContext(patch.object(legacy, "meeting_items_get", return_value=refreshed))
        evidence = dict(scene="final", has_evidence=True, needs_reply=True, request_floor="19")
        self.enterContext(patch.object(execution_context, "describe", return_value=evidence))
        def read(name, member=MEMBER):
            return f.read(self.api[name], dict(owner=member, member=member))
        def panel(member):
            return server._review_panel(dict(forum_username=member, csrf_token="x"))["projects"][0]
        result = read("my_pending")
        self.assertEqual(result["projects"]["total"], 0)
        self.assertEqual(result["followups"]["total"], 1)
        item = result["followups"]["items"][0]
        self.assertFalse(item["needs_vote"])
        self.assertEqual(item["followup_floor"], 21)
        self.assertTrue(item["followup_deferred"])
        self.assertEqual(panel(MEMBER)["followup_floor"], 21)
        self.assertNotIn("followup_required", panel(fixture.A))
        self.assertEqual(read("my_pending", fixture.A)["projects"]["total"], 1)
        counts = f.read(mcp_weekly.check)["counts"]
        self.assertEqual((counts["needs_reply"], counts["missing_decision"], counts["ready"]), (1, 0, 0))
        self.assertEqual(f.read(mcp_weekly.weeks)["items"][0]["needs_reply"], 1)
        self.assertEqual(f.store.meeting_opinions("81", WEEK), [])
        f.store.save_review_draft("81", "Example", "https://talk.nervos.org/t/81", "reply", "text", reply_week=WEEK)
        self.assertEqual(read("my_pending")["followups"]["total"], 0)
        self.assertFalse(panel(MEMBER).get("followup_required"))

    def test_quiet_acceptance_is_not_another_vote_and_explicit_review_survives(self):
        f = self.f
        f.sync("82", "in_progress", floor=7)
        with f.store.transaction() as db:
            info = agenda_rounds.read(db, "82", WEEK)
            info.update(since=WEEK+"T11:00:00Z")
            agenda_rounds.write(db, "82", WEEK, info)
        evidence = dict(scene="progress", quiet=True, has_evidence=True, recommendation="暂无沟通")
        with patch.object(execution_context, "describe", return_value=evidence):
            self.assertEqual(f.read(mcp_weekly.rows)["items"][0]["status"], "无需回复")
            self.assertEqual(f.read(mcp_weekly.check)["counts"]["missing_decision"], 0)
            evidence["manual"] = True
            self.assertEqual(f.read(mcp_weekly.rows)["items"][0]["status"], "待表决")

    def test_terminal_seat_and_cross_week_publication_are_not_automatic_reopenings(self):
        for stage, expected in [("closure", "已关停"), ("completion", "已结项"), ("rejection", "已拒绝")]:
            record = dict(week=WEEK, phase="pending", topic_id="84", title="Example", roster=True,
                          round_number=1, terminal_stage=stage, prior_publication=dict(reply_week=fixture.OLD, floor=5))
            row, = minutes_view.build([], [record])[0]["rows"]
            self.assertEqual(row["status"], expected)
            self.assertIn(expected, minutes_brief._item(1, row))
            self.assertTrue(row["reopen_required"])
            self.assertFalse(row["confirmable"] or row["selectable"])
            self.assertFalse(business_records.liaison_followup(dict(record, needs_reply=True)))
        self.f.sync("84", "pending")
        self.f.classified.update(rejection=[{"id":84}])
        self.assertEqual(self.f.read(mcp_weekly.rows)["items"][0]["status"], "已拒绝")
        self.assertEqual(self.f.read(mcp_weekly.check)["total"], 0)

    def test_pending_update_requires_an_unfinished_followup(self):
        record = dict(phase="pending", new_floors=[3], tasks=["核对申请人新增回复"], deferred=True)
        self.assertEqual(business_records.liaison_followup(record)["followup_floor"], 3)
        self.assertFalse(business_records.liaison_followup(record, closed=True))
        self.assertFalse(business_records.liaison_followup(dict(record, tasks=[])))
        self.assertFalse(business_records.liaison_followup(dict(record, formal=[{"outcome":"暂无沟通"}])))

    def test_task_snapshot_before_migration_is_private_and_write_once(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            state.mkdir()
            preserve_tasks(state)
            with sqlite3.connect(state / "spark_workbench.db") as conn:
                conn.executescript("CREATE TABLE tasks(id INTEGER, title TEXT); INSERT INTO tasks VALUES(7,'原始任务');")
                preserve_tasks(state)
                target = state.parent / "pre-2.34.0-tasks.json"
                self.assertEqual(target.stat().st_mode & 0o077, 0)
                conn.executescript("UPDATE tasks SET title='后来修改'")
                preserve_tasks(state)
                self.assertEqual(json.loads(target.read_text()), [dict(id=7, title="原始任务")])
