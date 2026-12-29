"""An existing agenda can lag the weekly cursor, including after a restart."""
import copy
import json
import unittest
from unittest.mock import patch

import test_forum_refresh as board_tests
from spark_web import (agenda_rounds, legacy, mcp_access, mcp_history,
                       mcp_tools, review_calendar, server)

TOPIC, UNRELATED = "11218", "20002"
MEMBER = dict(username="member", forum_username="hanssen", csrf_token="test", role="viewer")
EXCERPT = "第一周周报。已完成压测脚本。"


def post(n, text, who="owner", topic=TOPIC):
    return dict(topic_id=int(topic), post_number=n, id=1000+n, username=who,
                cooked=text, created_at="2026-01-01T01:00:00Z")


def thread(posts):
    return dict(id=int(TOPIC), posts_count=len(posts), highest_post_number=posts[-1]["post_number"],
                post_stream=dict(posts=posts))


class AgendaScan(unittest.TestCase):
    def setUp(self):
        env = board_tests.SharedRefresh()
        self.addCleanup(env.doCleanups)
        env.setUp()
        self.store = env.store
        self.week = server._meeting_week(None)
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS={}, _APPLICANT_SNAPSHOT={},
                                         _TOPIC_SNAPSHOT=(None, {}), _EXECUTION_SNAPSHOT=(None, {})))
        self.enterContext(patch.object(mcp_access, "enabled", return_value=True))
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
        self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[]))
        self.enterContext(patch.object(server, "automation", side_effect=AssertionError("no external sync")))
        self.enterContext(patch.object(server, "_classify_board", return_value=None))
        self.store.set_meta("board_seeded_v1", "2026-01-01")
        self.posts = [post(1, "Test proposal"), *[post(n, "Test", "other") for n in range(2, 14)],
                      post(14, "收到首款，谢谢！")]
        self.posts[2] = post(3, "第一周开始")
        articles = [dict(id=int(t), title="Test "+t, author="owner", url="https://talk.nervos.org/t/"+t,
                         posts_count=n, highest_post_number=n) for t, n in ((TOPIC, 14), (UNRELATED, 1))]
        self.board = dict(classified=dict(in_progress=articles, spark_program={}), errors=[])
        legacy.save_cache(self.board)
        for t in (TOPIC, UNRELATED):
            self.store.upsert_project(t, "Test "+t, "https://talk.nervos.org/t/"+t, "in_progress", 15)
        with patch.object(legacy, "fetch_topic_posts", side_effect=lambda k:
                self.posts if k==TOPIC else [post(1, "other", topic=k)]):
            legacy.meeting_items_refresh(on_ready=server._sync_agenda)
        self.enterContext(patch.object(legacy, "fetch_topic_posts", side_effect=AssertionError("no refetch")))
        self.posts.append(post(15, EXCERPT))
        self.data = thread(self.posts)
        articles[0].update(posts_count=15, highest_post_number=15)
        env.fetch.side_effect = lambda: copy.deepcopy(self.board)
        self.fetch = self.enterContext(patch.object(server, "fetch_topic", return_value=self.data))
        self.tools = {}
        mcp_tools.register_tools(lambda func: self.tools.setdefault(func.__name__, func))

    def dump(self):
        with self.store.read_snapshot() as conn:
            return list(conn.iterdump())

    def direct(self):
        result = dict(errors=[])
        server._sync_scanned_agenda(self.board, {TOPIC:self.data}, result)
        return result

    def check(self):
        before = self.dump()
        with self.store.read_snapshot() as conn:
            info = agenda_rounds.read(conn, TOPIC, self.week)
            self.assertEqual(info["floor"], 15)
            project = self.tools["get_project"](conn, dict(owner="member", member="hanssen"), TOPIC)
            self.assertEqual((project["floor"],project["latest"]["floor"]), (15,15))
            self.assertFalse(project["history_source"]["stale"])
            self.assertEqual(project["forum_snapshot_at"], project["history_source"]["as_of"])
            self.assertFalse(mcp_history.load(conn, UNRELATED)[0]["stale"])
        detail = server._proposal_detail(MEMBER, TOPIC, structured=True)
        self.assertEqual((detail["floor"], detail["update"]), (15, EXCERPT))
        rows = server._current_agenda()["items"]["in_progress"]
        entry = next(r for r in rows if str(r["post_id"]) == TOPIC)
        self.assertEqual((entry["latest_op_floor"], entry["latest_op_content"]), (15, EXCERPT))
        self.assertEqual(json.loads(self.store.get_meta("panel_posts:"+TOPIC))["floor"], 15)
        self.assertEqual(before, self.dump())

    def test_timer_catches_up_on_cold_restart_after_weekly_cursor_advanced(self):
        old = self.store.get_meta("mcp_thread:"+UNRELATED)
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS={}, _APPLICANT_SNAPSHOT={},
                                         _TOPIC_SNAPSHOT=(None, {}), _EXECUTION_SNAPSHOT=(None, {})))
        result = server.refresh_board("scheduler")
        self.assertFalse(result["errors"], result)
        self.assertEqual(result["agenda_updates"], [dict(topic_id=TOPIC, before=14, after=15)])
        self.fetch.assert_called_once_with(TOPIC)
        self.assertEqual(old,self.store.get_meta("mcp_thread:"+UNRELATED))
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))
        self.check()
        before = self.dump()
        self.assertEqual(self.direct(), dict(errors=[]))
        self.assertEqual(before, self.dump())

    def test_reuse_weekly_topic_even_if_job_failed_and_retain_through_reprojection(self):
        with self.store.transaction() as conn:
            conn.execute("UPDATE projects SET last_forum_post_number=14 WHERE topic_id=?", (TOPIC,))
        with patch.object(server, "_sync_weekly", side_effect=ValueError("test job failure")):
            result = server.refresh_board("tester")
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("weekly",result["errors"][0])
        self.assertEqual(result["agenda_updates"][0]["after"], 15)
        self.fetch.assert_called_once_with(TOPIC)
        self.check()
        server._sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
        self.check()

    def test_reject_unfinished_cross_topic_older_and_rewritten_input(self):
        baseline = copy.deepcopy(self.data)
        for fn in (lambda d:d.update(_fetch_incomplete=True),lambda d:d.update(_fetch_error="private"),
                   lambda d:d.update(id=77),lambda d:d["post_stream"]["posts"][4].update(topic_id=88),
                   lambda d:d["post_stream"]["posts"].pop(4),lambda d:d["post_stream"]["posts"][0].update(username="b"),
                   lambda d:d["post_stream"]["posts"][2].update(cooked="Changed"),
                   lambda d:d["post_stream"]["posts"][3].update(post_number=14)):
            self.data = copy.deepcopy(baseline)
            fn(self.data)
            before = self.dump()
            result = self.direct()
            self.assertTrue(result["errors"], result)
            self.assertNotIn("private", str(result))
            self.assertEqual(before,self.dump())
        self.fetch.assert_not_called()

    def test_voted_or_routed_round_remains_untouched(self):
        with self.store.transaction() as conn:
            review_calendar.put(conn,review_calendar.LINKS+self.week,{TOPIC:dict(week="2025-12-03")})
        before = self.dump()
        self.assertTrue(self.direct()["errors"])
        self.assertEqual(before,self.dump())
        with self.store.transaction() as conn:
            review_calendar.put(conn,review_calendar.LINKS+self.week,{})
        self.store.save_meeting_opinion(TOPIC, self.week, "hanssen", "", "existing comment")
        before = self.dump()
        self.assertTrue(self.direct()["errors"])
        self.assertEqual(before,self.dump())

    def test_forum_failure_and_timeline_never_start_agenda_refresh(self):
        server.refresh_board("test", timeline_only=True)
        self.board.update(errors=["partial"])
        server.refresh_board("test")
        self.fetch.assert_not_called()

    def test_community_post_is_not_an_applicant_update(self):
        self.posts[-1].update(username="third_party")
        before = self.dump()
        self.assertEqual(self.direct(),dict(errors=[]))
        self.assertEqual(before,self.dump())

    def test_failed_transaction_never_publishes_tentative_cache(self):
        before = self.dump()
        with patch.object(mcp_history,"persist_topic",side_effect=ValueError("private")):
            self.assertTrue(self.direct()["errors"])
        self.assertEqual(before,self.dump())
        self.assertEqual(server._proposal_detail(MEMBER,TOPIC,structured=True)["floor"],14)

    def test_business_records_frozen_queue_and_unrelated_material_stay_identical(self):
        tables = [r["name"] for r in self.store.query("SELECT name FROM sqlite_master WHERE type='table'")
                  if r["name"] not in ("meta","agenda_rounds","applicant_floors")]
        def retained():
            with self.store.read_snapshot() as conn:
                saved = {r["key"]:r["value"] for r in conn.execute("SELECT * FROM meta")}
                for key in ("execution_history:"+TOPIC, "execution_snapshot:"+TOPIC+":"+self.week,
                            "mcp_thread:"+TOPIC, "panel_posts:"+TOPIC):
                    saved.pop(key, None)
                board = json.loads(saved.pop("mcp_board"))
                board.pop("topic_at", None)
                roster = json.loads(saved.pop("weekly_roster:"+self.week))
                roster.get("waiting",{}).pop(TOPIC,None)
                rows = {name:[tuple(r) for r in conn.execute(f'SELECT * FROM "{name}"')] for name in tables}
                other_rounds = list(conn.execute("SELECT * FROM agenda_rounds WHERE topic_id!=?", (TOPIC,)))
                others = list(conn.execute("SELECT * FROM applicant_floors WHERE topic_id!=?",(TOPIC,)))
            active = server._current_agenda()["items"]["in_progress"]
            return (rows, saved, board, roster, other_rounds, others, [r["post_id"] for r in active],
                    next(r for r in active if r["post_id"]==UNRELATED))

        before = retained()
        self.assertFalse(self.direct()["errors"])
        self.assertEqual(before, retained())
        self.assertEqual(self.direct(), dict(errors=[]))

    def test_change_while_fetching_never_replaces_newer_round(self):
        def fetch(topic):
            with self.store.transaction() as conn:
                info = agenda_rounds.read(conn, topic, self.week)
                info.update(number=8, floor=17, change="manually confirmed")
                agenda_rounds.write(conn, topic, self.week, info)
            return self.data
        self.fetch.side_effect = fetch
        result = dict(errors=[])
        server._sync_scanned_agenda(self.board, {}, result)
        self.assertTrue(result["errors"])
        with self.store.read_snapshot() as conn:
            saved = agenda_rounds.read(conn, TOPIC, self.week)
        self.assertEqual((saved["number"],saved["floor"],saved["change"]), (8,17,"manually confirmed"))
        self.assertEqual(json.loads(self.store.get_meta("panel_posts:"+TOPIC))["floor"],14)

    def test_change_while_fetching_never_replaces_newer_board(self):
        previous = self.dump()
        self.board.update(snapshot_at="2026-01-01T01:03:00Z")
        legacy.save_cache(dict(self.board,snapshot_at="2026-01-01T01:04:00Z"))
        self.assertTrue(self.direct()["errors"])
        self.assertEqual(previous,self.dump())

    def test_no_publication_draft_or_manual_resolution_is_reopened(self):
        before = self.dump()
        manual = dict(meetings=[dict(date=self.week, resolutions=[
            dict(main_post_url="https://talk.nervos.org/t/test/11218",decision="通过评审")])])
        with patch.object(legacy,"load_data",return_value=manual):
            self.assertTrue(self.direct()["errors"])
            self.assertEqual(before,self.dump())
        self.store.save_review_draft(TOPIC, "Test", "", "reply", "private", reply_week=self.week)
        before = self.dump()
        self.assertTrue(self.direct()["errors"])
        self.assertEqual(before,self.dump())
