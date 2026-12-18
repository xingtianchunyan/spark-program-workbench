"""Exercise board snapshots, host order, editing and publication boundaries offline."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import (agenda_rounds, committee_agenda, legacy, live_meeting, minutes_edit,
                       minutes_view, server, weekly_roster)
from spark_web.storage import ReviewConflict, Store

FIRST, WEEK, NEXT = "2026-12-02", "2026-12-09", "2026-12-16"
HOST = "xingtianchunyan"


def post(topic, **fields):
    return dict(id=int(topic), title=f"Project {topic}", **fields)


def card(topic, **fields):
    return dict(post_id=int(topic), title=f"Project {topic}", **fields)


def decision(topic, **fields):
    return dict(project=f"Project {topic}", main_post_url=f"https://talk.nervos.org/t/{topic}", **fields)


class WeeklyRoster(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(Store, "import_legacy_once"):
            self.store = Store(Path(tmp.name) / "minutes.sqlite")
        self.board = {"classified": {}}
        self.data = {"meetings": []}
        self.enterContext(patch.object(server, "STORE", self.store))
        self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
        self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[]))
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server.mcp_access, "enabled", return_value=False))
        self.enterContext(patch.object(legacy, "load_cache", return_value=self.board))
        self.enterContext(patch.object(legacy, "load_data", side_effect=lambda: deepcopy(self.data)))
        self.enterContext(patch.object(legacy, "save_data", side_effect=lambda value: self.data.update(deepcopy(value))))

    def sync(self, week, **items):
        with patch.object(server, "_meeting_week", return_value=week):
            server._sync_agenda(dict(updated_at=week + "T12:00:00Z", items=items))

    def view(self, current=WEEK):
        with patch.object(server, "_meeting_week", return_value=current):
            view = server._records()
        with self.store.read_snapshot() as conn:
            groups = minutes_view.build(view["meetings"], view["records"], memos=minutes_edit.memos(conn))
        return {g["week"]: g["rows"] for g in groups}

    def test_quiet_current_board_is_read_only_and_can_be_edited_before_sync(self):
        self.board["classified"] = dict(in_progress=[post(9), post(7)], pending=[post(6), post(7)],
                                        submitted=[post(8)], spark_program=dict(pre_review=[post(5)]))
        self.data["meetings"].append(dict(id="past", date=FIRST, resolutions=[decision(3, decision="拒绝")]))
        view = self.view()
        self.assertEqual([r["topic_id"] for r in view[FIRST]], ["3"])
        self.assertEqual([r["topic_id"] for r in view[WEEK]], ["9", "7", "6"])
        self.assertTrue(all(not r["selectable"] and not r["confirmable"] for r in view[WEEK]))
        self.assertTrue(all(r["status"] == "本周无更新" for r in view[WEEK]))
        self.assertEqual(view, self.view())
        for table in ("agenda_rounds", "meeting_opinions", "async_minutes", "review_drafts"):
            self.assertFalse(self.store.query(f"SELECT * FROM {table}"))
        self.assertFalse(self.store.query("SELECT key FROM meta WHERE key LIKE 'weekly_roster:%'"))
        with self.store.transaction() as conn:
            minutes_edit.save(conn, WEEK, view[WEEK][0], dict(note="本周备注"))
            minutes_edit.save(conn, WEEK, view[WEEK][-1], dict(decision="暂无沟通", note="暂缓沟通"))
        self.sync(WEEK)
        rows = self.view()[WEEK]
        self.assertEqual(rows[0]["memo"], "本周备注")
        self.assertEqual(rows[-1]["decision"], "暂无沟通")
        self.assertFalse(any(row["selectable"] for row in rows))

    def test_complete_order_from_old_panel_after_restart_and_without_side_effects(self):
        # The old display held five ongoing, two pending and one candidate.
        active = ["5", "3", "2", "1", "4"]
        quiet = ["6", "7", "8", "9"]
        self.board["classified"] = board = dict(
            in_progress=[post(i) for i in range(1, 10)] + [post(9), post(14)],
            pending=[post(10), post(11), post(12), post(9), post(15)],
            completion=[post(14)], rejection=[post(15)])
        order = dict(in_progress=active, pending=["11", "10"], pre_review=["13"])
        self.store.set_meta("panel_agenda", json.dumps(dict(week=WEEK, order=order)))
        rows = {str(i): dict(bucket="in_progress" if i < 10 else "pending" if i < 13 else "pre_review",
                             title=f"Project {i}") for i in range(1, 14)}
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, rows, [], WEEK)
            weekly_roster.capture(conn, WEEK, classified=board, panel=active+["11", "10", "13"])
        before = self.store.query("SELECT * FROM agenda_rounds")
        expected = active + quiet + ["11", "10", "12", "13"]
        self.enterContext(patch.object(legacy, "meeting_items_get", return_value={}))
        self.enterContext(patch.object(server, "_meeting_week", return_value=WEEK))
        agenda = server._current_agenda()
        self.assertEqual(committee_agenda.topics(agenda), expected)
        self.assertEqual([c["quiet"] for c in agenda["items"]["pending"]], [False, False, True])
        self.assertEqual([c["review_optional"] for c in agenda["items"]["pending"]], [False, False, True])
        self.assertEqual(self.store.query("SELECT * FROM agenda_rounds"), before)
        with patch.object(legacy, "load_cache", return_value={}):
            self.assertEqual(committee_agenda.topics(server._current_agenda()), expected)
        self.assertEqual(committee_agenda.topics(server._sync_agenda({})), expected)
        self.assertEqual([c["quiet"] for c in server._current_agenda()["items"]["pending"]],
                         [False, False, True])
        room = live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=expected))
        self.assertEqual([card["topic_id"] for card in room["queue"]], expected)
        self.assertFalse(room["skipped"])
        for table in ("meeting_opinions", "async_minutes", "review_drafts"):
            self.assertFalse(self.store.query(f"SELECT * FROM {table}"))

    def test_filtered_status_is_not_attendance_or_an_unanswered_request(self):
        def board_post(i):
            return post(i, url=f"https://talk.nervos.org/t/{i}")
        self.board["classified"] = dict(
            in_progress=[board_post(1), board_post(1), board_post(4)],
            pending=[board_post(1), board_post(2), board_post(3)], closure=[board_post(4)])
        def thread(topic):
            first = dict(post_number=1, username="builder", cooked="Original proposal", created_at=WEEK)
            if topic == "3":
                return [first]
            return [first, dict(post_number=2, username="builder" if topic == "1" else "hanssen",
                                cooked="Week 1 update. Implemented new features.", created_at=WEEK)]
        self.enterContext(patch.object(server, "_meeting_week", return_value=WEEK))
        self.enterContext(patch.object(legacy, "_MEETING_ITEMS", {}))
        self.enterContext(patch.object(legacy, "_EXECUTION_SNAPSHOT", (None, {})))
        self.enterContext(patch.object(legacy, "_APPLICANT_SNAPSHOT", {}))
        with patch.object(legacy, "fetch_topic_posts", side_effect=thread) as fetch:
            refreshed = legacy.meeting_items_refresh()
        self.assertEqual([c.args[0] for c in fetch.call_args_list], ["1", "2", "3"])
        refreshed["updated_at"] = WEEK
        agenda = server._sync_agenda(refreshed)
        self.assertEqual(committee_agenda.topics(agenda), ["1", "2", "3"])
        self.assertTrue(agenda["items"]["in_progress"][0]["execution"]["quiet"])
        self.assertTrue(agenda["items"]["in_progress"][0]["review_optional"])
        self.assertEqual([c["quiet"] for c in agenda["items"]["pending"]], [True, False])
        with self.store.read_snapshot() as conn:
            self.assertEqual(weekly_roster.snapshot(conn, WEEK)["waiting"], {})
            self.assertTrue(committee_agenda.is_quiet_pending(conn, "2", WEEK, {}, []))
            self.assertFalse(committee_agenda.is_quiet_pending(conn, "3", WEEK, {}, []))
            self.assertFalse(committee_agenda.is_quiet_pending(conn, "2", WEEK, {}, [{"decision": "通过"}]))
            report = [dict(topic_id="2", bucket="pending", title="Reported")]
            cold = committee_agenda.Agenda(WEEK, {}, self.board["classified"], report, {})
            replay = cold.project(conn, *agenda_rounds.weekly_context(conn, WEEK))
            self.assertEqual([c["review_optional"] for c in replay["items"]["pending"]], [True, False])
        self.assertFalse(any(row["needs_reply"] for row in self.view()[WEEK]))
        with patch.object(legacy, "ai_credentials", return_value=("provider", "fixture", "model")), \
             patch.object(legacy, "tracker_module") as tracker:
            tracker.return_value.call_ai_api.return_value = ("Review", "")
            result = legacy.meeting_items_summarize()
        self.assertEqual(result["summarized"], 1)
        tracker.return_value.call_ai_api.assert_called_once()
        self.assertEqual([c["ai_summary"] for c in result["items"]["pending"]], ["", "Review"])
        self.assertEqual(result["items"]["in_progress"][0]["ai_summary"], "")

    def test_closed_seat_never_returns_from_saved_order_when_board_unavailable(self):
        self.board["classified"] = dict(pending=[post(6)])
        self.sync(WEEK, pending=[card(6)])
        with self.store.transaction() as conn:
            weekly_roster.capture(conn, WEEK, classified=dict(closure=[post(6)]))
        self.board.clear()
        with patch.object(server, "_meeting_week", return_value=WEEK), \
             patch.object(legacy, "meeting_items_get", return_value={}):
            self.assertEqual(committee_agenda.topics(server._current_agenda()), [])

    def test_weekly_snapshot_without_meeting_and_no_current_board_bleed(self):
        with self.store.transaction() as db:
            weekly_roster.capture(db, FIRST, classified=dict(pending=[post(2)], in_progress=[post(1)]))
            weekly_roster.capture(db, FIRST, classified=dict(pending=[post(2), post(3)]))
        self.board["classified"] = dict(in_progress=[post(4)])
        view = self.view()
        self.assertEqual([r["topic_id"] for r in view[WEEK]], ["4"])
        self.assertEqual([r["topic_id"] for r in view[FIRST]], ["1", "2", "3"])
        self.sync(WEEK)
        self.board["classified"] = dict(pending=[post(2)], in_progress=[post(5)])
        self.sync(NEXT)
        current = self.view(NEXT)
        self.assertEqual([r["topic_id"] for r in current[WEEK]], ["4"])
        self.assertEqual(current[FIRST], view[FIRST])
        self.assertEqual([r["topic_id"] for r in current[NEXT]], ["5", "2"])

    def test_original_indices_and_host_order_survive_a_resorted_panel_and_new_week(self):
        self.board["classified"] = dict(in_progress=[post(4), post(2), post(1)], pending=[post(6), post(5)])
        entries = [decision(t, decision="待定") for t in (9, 7, 5, 6)]
        self.data["meetings"] = [dict(id="import", date=WEEK, resolutions=entries)]
        self.sync(WEEK, in_progress=[card(2), card(1)], pending=[card(6), card(5)],
                  pre_review=[card(7), card(9), card(8)])
        self.store.save_meeting_opinion("9", WEEK, "hanssen", "待定", "保留原话")
        first = self.view()[WEEK]
        self.assertEqual([r["topic_id"] for r in first], ["2", "1", "4", "6", "5", "7", "9"])
        self.assertEqual([r["phase"] for r in first[-2:]], ["pre_review", "pre_review"])
        for member in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("5", WEEK, member, "待定", "请补充")
        session = live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=[5, 6, 1, 2, 9, 7]))
        self.assertIn("5", [item["topic_id"] for item in session["skipped"]])
        self.sync(WEEK, in_progress=[card(2), card(1)], pending=[card(6), card(5)],
                  pre_review=[card(7), card(9)])
        self.sync(NEXT, in_progress=[card(4), card(1)], pending=[card(6), card(5)])
        rows = self.view(NEXT)[WEEK]
        self.assertEqual([r["topic_id"] for r in rows], ["1", "2", "4", "5", "6", "9", "7"])
        self.assertEqual([r["resolution_index"] for r in rows if r["meeting_id"] == "import"], [2, 3, 0, 1])
        self.assertEqual(self.data["meetings"][0]["resolutions"], entries)

    def test_only_unanswered_applicant_updates_need_feedback(self):
        self.board["classified"] = dict(in_progress=[post(t) for t in range(1, 5)])
        self.sync(WEEK, in_progress=[card(1, latest_op_floor=8), card(2, latest_op_floor=7, overdue_7d=True),
                                     card(3, latest_op_floor=1)])
        def pending():
            with patch.object(server, "_meeting_week", return_value=WEEK):
                return [r["topic_id"] for r in server._records()["records"] if r.get("needs_reply")]
        self.assertEqual(pending(), ["1"])
        first = self.view()[WEEK][0]
        self.assertEqual(first["status"], "待定论 · 需回复")
        self.assertTrue(first["confirmable"])
        self.assertFalse(first["selectable"])
        self.sync(WEEK)  # Restart without a forum refresh is not a reply.
        self.assertEqual(pending(), ["1"])
        with patch.object(server, "_meeting_week", return_value=WEEK):
            server._sync_agenda(dict(applicant_updates={"1": dict(title="Project 1", bucket="in_progress",
                                                                  latest_op_floor=8)}, items={}))
        self.assertEqual(pending(), [])

    def test_wednesday_rollover_does_not_copy_last_weeks_in_memory_agenda(self):
        self.board["classified"] = dict(pending=[post(2)])
        cached = dict(updated_at="2026-12-08T15:59:00Z", items=dict(in_progress=[card(3, latest_op_floor=12)]))
        with patch.object(server, "_meeting_week", return_value=WEEK):
            server._sync_agenda(cached)
        self.assertEqual([r["topic_id"] for r in self.view()[WEEK]], ["2"])
        cached["updated_at"] = "2026-12-08T16:00:00Z"
        with patch.object(server, "_meeting_week", return_value=WEEK):
            server._sync_agenda(cached)
        self.assertEqual([r["topic_id"] for r in self.view()[WEEK]], ["3", "2"])

    def test_late_publication_keeps_quiet_pending_and_protects_the_old_supplement(self):
        self.board["classified"] = dict(pending=[post(6)])
        self.sync(FIRST)
        for member in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("6", FIRST, member, "拒绝", "原话")
        url = "https://talk.nervos.org/t/6"
        draft = self.store.save_review_draft("6", "Project 6", url, "reply", "draft", reply_week=FIRST)
        reviewed = self.store.mark_review_draft(draft, HOST)
        self.sync(WEEK)
        self.data["meetings"] = [dict(id="extra", date=WEEK, supplement_week=WEEK,
                                      resolutions=[decision(6, round="1", decision="拒绝", note="保留的补录")])]
        self.store.set_draft_publication(draft, reviewed["revision"], HOST, dict(
            id=900, post_number=9, url=url + "/9", created_at="2026-12-09T01:00:00Z"))
        blank, archived = self.view()[WEEK]
        self.assertTrue(blank["reopen_required"])
        self.assertFalse(blank["decision"] or blank["selectable"] or blank["confirmable"])
        self.assertNotEqual(blank["key"], archived["key"])
        self.assertEqual(archived["note"], "保留的补录")
        self.assertEqual(archived["prior_publication"]["floor"], 9)
        self.assertFalse(archived["selectable"])
        with self.store.transaction() as conn:
            with self.assertRaises(ReviewConflict):
                minutes_edit.save(conn, WEEK, blank, dict(decision="拒绝", note="重复"))
            minutes_edit.save(conn, WEEK, blank, dict(note="新一周备注"))
        row, old = self.view()[WEEK]
        self.assertEqual(row["memo"], "新一周备注")
        self.assertEqual(old, archived)
        self.assertFalse(self.store.meeting_opinions("6", WEEK))
        self.assertEqual(len(self.store.meeting_opinions("6", FIRST)), 2)
        token = self.store.agenda_context("6", WEEK)["token"]
        self.store.restart_agenda("6", WEEK, token, HOST)
        reopened = self.view()[WEEK]
        active, = [r for r in reopened if not r["past_round"]]
        self.assertEqual((active["memo"], active["round"]), ("新一周备注", "2"))
        self.assertFalse(active["decision"] or active["selectable"])
        old, = [r for r in reopened if r["past_round"]]
        self.assertEqual((old["note"], old["round"]), ("保留的补录", "1"))
        self.assertFalse(old["selectable"])

    def test_pre_upgrade_rounds_prove_only_their_own_weeks_membership(self):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, FIRST, {
                "4": dict(title="Past", bucket="pending"), "5": dict(title="Earlier", bucket="in_progress"),
                "6": dict(title="Untouched", bucket="pre_review")}, [], FIRST + "T12:00:00Z")
        self.board["classified"] = dict(in_progress=[post(7)], pending=[post(8)])
        view = self.view()
        self.assertEqual([r["topic_id"] for r in view[FIRST]], ["5", "4"])
        self.assertEqual([r["topic_id"] for r in view[WEEK]], ["7", "8"])
        self.assertTrue(all(r["status"] == "本周无更新" for r in view[FIRST]))
        self.assertFalse(self.store.query("SELECT * FROM async_minutes"))

    def test_first_edit_preserves_idle_memo_before_sync_even_after_stage_exit(self):
        self.board["classified"] = dict(in_progress=[post(4)])
        self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[
            dict(week=FIRST, topic_id="4", title="Original", outcome="直接上会")]))
        row, = self.view()[WEEK]
        self.assertEqual(row["round"], "2")
        with patch.object(server, "_meeting_week", return_value=WEEK):
            server._edit_week_row(dict(role="operator", username=HOST, forum_username=HOST),
                                  dict(week=WEEK, key=row["key"], revision=row["revision"], note="内部备注"))
        self.assertFalse(self.store.query("SELECT * FROM agenda_rounds"))
        self.board["classified"] = dict(completion=[post(4)])
        history = self.view(NEXT)
        self.assertNotIn(NEXT, history)
        self.assertEqual(history[WEEK][0]["memo"], "内部备注")
        self.assertEqual(history[WEEK][0]["key"], row["key"])
