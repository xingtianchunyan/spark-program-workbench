"""Full local board scans with detached Notion, synthetic Talk threads and legacy jobs."""
from copy import deepcopy
import json
import unittest
from unittest.mock import call, patch

import test_agenda_scan as agenda
import test_forum_refresh as boards
from spark_web import agenda_rounds, forum_intake, legacy, mcp_access, mcp_history, server


class IndependentScan(unittest.TestCase):
    def setUp(self):
        env = boards.SharedRefresh()
        self.addCleanup(env.doCleanups)
        env.setUp()
        self.store = env.store
        self.store.set_meta("board_seeded_v1", "2026-01-01")
        self.week = server._meeting_week(None)
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS={}, _APPLICANT_SNAPSHOT={},
                                         _TOPIC_SNAPSHOT=(None, {}), _EXECUTION_SNAPSHOT=(None, {})))
        self.enterContext(patch.object(mcp_access, "enabled", return_value=True))
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server, "NOTION_ENABLED", False))
        self.enterContext(patch.object(server, "_classify_board", return_value=None))
        for obj, name in ((server, "automation"), (server, "_sync_weekly"),
                          (server, "extract_new_project"), (self.store, "queue_job")):
            denied = self.enterContext(patch.object(obj, name, side_effect=AssertionError(name)))
            self.addCleanup(denied.assert_not_called)
        self.threads = {}
        self.articles = {}
        env.fetch.side_effect = lambda: deepcopy(self.board())
        self.fetch = self.enterContext(patch.object(
            server, "fetch_topic", side_effect=lambda key: deepcopy(self.threads[key])))

    def board(self):
        return dict(classified=dict(in_progress=list(self.articles.values()), spark_program={}), errors=[])

    def add(self, topic, end, *, cursor=None):
        url = "https://talk.nervos.org/t/" + topic
        self.articles[topic] = dict(id=int(topic), title="Example " + topic, author="owner", url=url)
        self.threads[topic] = dict(id=int(topic), post_stream=dict(posts=[]))
        for n in range(1, end + 1):
            self.append(topic, n, "Initial proposal" if n == 1 else "Update", n in (1, end))
        if cursor is not None:
            self.store.upsert_project(topic, "Example " + topic, url, "in_progress", cursor)

    def append(self, topic, number, text, author=True):
        post = agenda.post(number, text, "owner" if author else "community", topic)
        post["id"] = int(topic) * 1000 + number
        self.threads[topic]["post_stream"]["posts"].append(post)
        for item in (self.threads[topic], self.articles[topic]):
            item.update(posts_count=number, highest_post_number=number)

    def agenda_snapshot(self):
        legacy.save_cache(self.board())
        with patch.object(legacy, "fetch_topic_posts",
                          side_effect=lambda key: deepcopy(self.threads[key]["post_stream"]["posts"])):
            legacy.meeting_items_refresh(on_ready=server._sync_agenda)
        self.enterContext(patch.object(legacy, "fetch_topic_posts", side_effect=AssertionError("refetch")))

    def scan(self):
        self.fetch.reset_mock()
        result = server.refresh_board("offline")
        self.assertCountEqual(self.fetch.call_args_list, [call(key) for key in self.threads])
        return result

    def legacy_records(self):
        return [self.store.query("SELECT * FROM " + table + " ORDER BY rowid")
                for table in ("sync_jobs", "sync_steps", "external_records")] + [
            self.store.query("SELECT topic_id,last_forum_post_number FROM projects ORDER BY topic_id")]

    def test_four_legacy_overlaps_and_rescan_do_not_touch_jobs_or_cursor(self):
        # Simulate the historical group sizes and end floors, not actual contents or receipts.
        ranges = {"10807": (40, 48, 7), "10997": (18, 21, 4),
                  "10653": (31, 32, 2), "11041": (19, 26, 6)}
        for topic, (first, last, count) in ranges.items():
            self.add(topic, last, cursor=first - 1)
            with self.store.transaction() as conn:
                for n in range(last - count + 1, last + 1):
                    span = f"posts-{first}-{n}"
                    key = f"nervos:{topic}:weekly:{span}:v1"
                    payload = json.dumps(dict(topic_id=topic, update_key=span, post_number=n, progress="Old"))
                    conn.execute("""INSERT INTO sync_jobs
                        (idempotency_key,topic_id,workflow,status,payload_json,created_at,updated_at)
                        VALUES (?,?,'weekly','ready',?,'2026-01-01','2026-01-01')""", (key, topic, payload))
                    conn.execute("""INSERT INTO sync_steps(idempotency_key,step,status)
                                    VALUES (?, 'weekly_update', 'pending')""", (key,))
        before = self.legacy_records()
        first = self.scan()
        self.assertFalse(first["errors"])
        self.assertEqual(len(first["intake"]), 4)
        for row in first["intake"]:
            _, end, _ = ranges[row["topic_id"]]
            self.assertTrue(row["first_scan"])
            self.assertEqual(row["added"], list(range(1, end + 1)))
            self.append(row["topic_id"], end + 1, agenda.EXCERPT)
        second = self.scan()
        self.assertFalse(second["errors"])
        self.assertEqual({r["topic_id"]: r["added"] for r in second["intake"]},
                         {"10807": [49], "10997": [22], "10653": [33], "11041": [27]})
        third = self.scan()
        self.assertFalse(third["errors"])
        self.assertEqual(len(third["intake"]), 4)
        self.assertFalse(any(row["added"] or row["edited"] for row in third["intake"]))
        self.assertEqual(self.legacy_records(), before)

    def test_catch_up_preserves_voted_round_when_other_topic_advances(self):
        self.add("11218", 14, cursor=15)
        self.add("11446", 5, cursor=6)
        self.agenda_snapshot()
        self.store.save_meeting_opinion("11218", self.week, "hanssen", "通过", "keep")
        with self.store.read_snapshot() as conn:
            saved = agenda_rounds.read(conn, "11218", self.week)
        votes = self.store.query("SELECT * FROM meeting_opinions")
        self.append("11218", 15, agenda.EXCERPT)
        self.append("11446", 6, agenda.EXCERPT)
        result = self.scan()
        self.assertFalse(result["errors"])
        self.assertEqual(result["agenda_review"][0]["topic_id"], "11218")
        with self.store.read_snapshot() as conn:
            self.assertEqual(forum_intake.read(conn, "11218")["highest"], 15)
            self.assertEqual(agenda_rounds.read(conn, "11218", self.week), saved)
            self.assertEqual(agenda_rounds.read(conn, "11446", self.week)["floor"], 6)
            self.assertEqual(mcp_history.load(conn, "11446")[1][6]["text"], agenda.EXCERPT)
        self.assertEqual(self.store.query("SELECT * FROM meeting_opinions"), votes)

    def test_missing_floor_does_not_block_unrelated_catchup_or_move_incomplete_topic(self):
        self.add("11218", 14, cursor=15)
        self.add("11446", 5, cursor=6)
        self.agenda_snapshot()
        self.assertFalse(self.scan()["errors"])
        self.append("11218", 15, agenda.EXCERPT)
        self.append("11446", 6, agenda.EXCERPT)
        self.threads["11446"]["post_stream"]["posts"].pop(2)
        result = self.scan()
        self.assertEqual(result["status"], "partial")
        with self.store.read_snapshot() as conn:
            self.assertEqual(forum_intake.read(conn, "11446")["highest"], 5)
            self.assertEqual(agenda_rounds.read(conn, "11446", self.week)["floor"], 5)
            self.assertEqual(agenda_rounds.read(conn, "11218", self.week)["floor"], 15)
            self.assertEqual(mcp_history.load(conn, "11218")[1][15]["text"], agenda.EXCERPT)

    def test_same_floor_revision_is_detected_without_duplicate_task(self):
        self.add("10807", 4, cursor=4)
        self.assertFalse(self.scan()["errors"])
        self.threads["10807"]["post_stream"]["posts"][-1].update(
            cooked="Edited progress", updated_at="2026-01-02T00:00:00Z")
        second = self.scan()
        self.assertEqual(second["intake"][0]["edited"], [4])
        self.assertFalse(second["intake"][0]["added"])
        self.assertEqual(second["status"], "ok")
        self.assertEqual(second["agenda_review"][0]["topic_id"], "10807")
        self.assertFalse(self.scan()["intake"][0]["edited"])
        self.assertFalse(self.store.query("SELECT * FROM tasks"))

    def test_stage_does_not_rewrite_draft_or_advance_its_existing_material(self):
        self.add("11218", 14, cursor=14)
        self.agenda_snapshot()
        self.store.save_review_draft("11218", "Example", "", "reply", "original", reply_week=self.week)
        before = self.store.query("SELECT * FROM review_drafts")
        self.append("11218", 15, agenda.EXCERPT)
        result = self.scan()
        self.assertFalse(result["errors"])
        self.assertEqual(result["agenda_review"][0]["topic_id"], "11218")
        with self.store.read_snapshot() as conn:
            self.assertEqual(forum_intake.read(conn, "11218")["highest"], 15)
            self.assertEqual(agenda_rounds.read(conn, "11218", self.week)["floor"], 14)
        self.assertEqual(self.store.query("SELECT * FROM review_drafts"), before)

    def test_new_project_creates_only_one_manually_completable_contact_task(self):
        self.add("11552", 2)
        self.assertFalse(self.scan()["errors"])
        tasks = self.store.query("SELECT * FROM tasks WHERE topic_id='11552'")
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task["automation_step"], "contacts")
        self.assertFalse(task["verification_gated"])
        self.assertNotIn("notion", str(task).lower())
        self.assertTrue(self.store.update_task(task["id"], {"done": True})["done"])
        self.assertFalse(self.scan()["errors"])
        self.assertEqual(self.store.query("SELECT id,done FROM tasks"), [{"id": task["id"], "done": 1}])
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))

    def test_pending_then_active_then_closed_never_resurrects_project(self):
        self.add("11552", 2)
        candidate = self.board()
        row = candidate["classified"]["in_progress"].pop()
        candidate["classified"]["pending"] = [row]
        with patch.object(self, "board", return_value=candidate):
            self.assertEqual(self.scan()["intake"][0]["added"], [1, 2])
        self.assertFalse(self.store.query("SELECT * FROM tasks"))
        self.assertEqual(self.scan()["new_projects"], ["11552"])
        candidate["classified"]["closure"] = [row]
        with patch.object(self, "board", return_value=candidate):
            self.fetch.reset_mock()
            self.assertEqual(server.refresh_board("offline")["transitions"], ["11552"])
            self.fetch.assert_not_called()
        self.assertTrue(self.scan()["errors"])
        self.assertEqual(self.store.query("SELECT lifecycle FROM projects"), [{"lifecycle": "closure"}])
        self.assertEqual(len(self.store.query("SELECT * FROM tasks")), 1)
