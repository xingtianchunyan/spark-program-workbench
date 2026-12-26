"""Offline regression tests for the forum → Notion weekly receipt boundary."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from spark_web import forum, server
from spark_web.notion import NotionConflict, NotionError, paragraph
from spark_web.storage import Store
from spark_web.workflows import NotionAutomation, WorkflowInputError
from test_workflows import FakeNotion


class WeeklySyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "test.db")
        self.db.export_legacy_status = lambda: None
        self.db.upsert_project("777", "Example", "", "in_progress", 1)
        self.db.set_project_notion("777", "root")
        self.notion = FakeNotion()
        self.children = []
        self.notion.pages["root"] = {"children": self.children}
        self.worker = NotionAutomation(self.notion, self.db, dict(properties={}, data_sources={}, select_values={}))
        self.sync = self.worker.execute_weekly_update

    @staticmethod
    def update(n=2, **kw):
        payload = dict(topic_id="777", project_name="Example", date="2026-06-05", progress=f"Update {n}",
                       update_key=f"posts-{n}-{n}", post_number=n, source_url=f"https://talk.nervos.org/t/777/{n}")
        return {**payload, **kw}

    @property
    def cursor(self):
        return self.db.query("SELECT last_forum_post_number AS pos FROM projects")[0]["pos"]

    def test_per_floor_same_day_and_legacy_link_alias(self):
        first = self.sync(self.update(source_url="https://talk.nervos.org/t/slug/777?u=builder#2"))
        self.children[0]["child_page"]["title"] = "Update 2026-06-05"
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM external_records")
            conn.execute("DELETE FROM sync_steps")
            conn.execute("DELETE FROM sync_jobs")
        self.assertEqual(self.sync(self.update())["child_page_id"], first["child_page_id"])
        self.sync(self.update(3))
        self.assertEqual((len(self.children), self.cursor), (2, 3))
        self.assertTrue(all(row["status"] == "verified" for row in self.db.weekly_jobs("777")))

    def test_reject_mismatched_floor_or_payload_and_recheck_verified_body(self):
        for bad in [self.update(source_url="https://talk.nervos.org/t/888/2"), self.update(post_number=3),
                    self.update(update_key="posts-2-7", post_number=7, source_url="https://talk.nervos.org/t/777/7")]:
            with self.assertRaises(ValueError):
                self.sync(bad)
        self.assertEqual(self.children, [])
        receipt = self.sync(self.update())
        with self.assertRaises(NotionConflict):
            self.sync(self.update(progress="different"))
        self.assertEqual(json.loads(self.db.weekly_jobs("777")[0]["payload_json"])["progress"], "Update 2")
        body = self.notion.pages[receipt["child_page_id"]]["children"]
        body[2] = paragraph("Changed in Notion")
        with self.assertRaises(NotionConflict):
            self.sync(self.update())
        self.assertEqual(self.db.weekly_jobs("777")[0]["status"], "conflict")
        self.assertEqual(len(self.children), 1)

    def test_bad_readback_link_and_missing_body_leave_cursor_unchanged(self):
        create = self.notion.create_child_page

        def tamper(*args, **kwargs):
            page = create(*args, **kwargs)
            page["children"][-1] = paragraph("来源 / Source: https://talk.nervos.org/t/777/2",
                                             link="https://talk.nervos.org/t/777/3")
            return page

        with patch.object(self.notion, "create_child_page", side_effect=tamper), self.assertRaises(NotionConflict):
            self.sync(self.update())
        self.notion.pages[self.children[0]["id"]]["children"] = [paragraph("missing")]
        with self.assertRaises(NotionConflict):
            self.sync(self.update())
        self.assertEqual((self.cursor, len(self.children)), (1, 1))
        self.assertFalse(self.db.query("SELECT * FROM external_records"))

    def test_creation_timeout_waits_for_visible_receipt_without_second_post(self):
        create = self.notion.create_child_page
        hidden = []

        def lost_response(*args, **kwargs):
            create(*args, **kwargs)
            hidden.append(self.children.pop())
            raise TimeoutError

        with patch.object(self.notion, "create_child_page", side_effect=lost_response) as post:
            with self.assertRaises(TimeoutError):
                self.sync(self.update())
            with self.assertRaises(NotionConflict):
                self.sync(self.update())
            self.assertEqual(self.cursor, 1)
            self.children.extend(hidden)
            self.assertTrue(self.sync(self.update())["duplicate"])
            self.assertEqual(post.call_count, 1)
        self.assertEqual(self.cursor, 2)

    def test_definite_rejection_allows_retry_and_later_floor_cannot_skip_failure(self):
        with patch.object(self.notion, "create_child_page", side_effect=NotionError("Notion API 429: slow")):
            with self.assertRaises(NotionError):
                self.sync(self.update())
        self.sync(self.update(3))
        self.assertEqual(self.cursor, 1)
        self.sync(self.update())
        self.assertEqual(self.cursor, 3)

    def test_concurrent_retry_cannot_create_twice_or_cancel_in_flight_receipt(self):
        create = self.notion.create_child_page

        def while_in_flight(*args, **kwargs):
            job = self.db.weekly_jobs("777")[0]
            self.assertEqual(self.request("/api/jobs/dismiss", {"key": job["idempotency_key"]})[0], 400)
            with self.assertRaises(NotionConflict):
                self.sync(self.update())
            return create(*args, **kwargs)

        with patch.object(self.notion, "create_child_page", side_effect=while_in_flight) as post:
            self.assertEqual(self.sync(self.update())["status"], "verified")
            self.assertEqual(post.call_count, 1)
        self.assertEqual((len(self.children), self.cursor), (1, 2))

    def test_adjustment_must_be_confirmed_before_cursor_and_duplicate_retry(self):
        self.children.append(dict(id="adj", type="child_database", child_database={"title": self.worker.ADJUST_DB_TITLE}))
        create = self.notion.create_page

        def lost_response(*args, **kwargs):
            create(*args, **kwargs)
            raise TimeoutError

        with patch.object(self.notion, "create_page", side_effect=lost_response), self.assertRaises(TimeoutError):
            self.sync(self.update(adjustments="Date changed"))
        self.assertFalse(self.db.query("SELECT * FROM external_records"))
        self.assertEqual(self.cursor, 1)
        self.sync(self.update(adjustments="Date changed"))
        self.sync(self.update(3, adjustments="Date changed"))
        self.assertEqual(self.cursor, 3)
        self.assertEqual(len(self.notion.by_source["ds-adj"]), 2)

    def scan(self, numbers, **overrides):
        topic = dict(id=777, post_stream={"posts": [
            dict(id=n, post_number=n, cooked=f"Milestone {n}") for n in numbers]})
        topic.update(overrides)
        project = self.db.query("SELECT * FROM projects")[0]
        with patch.object(server, "STORE", self.db), patch.object(server, "NOTION_TOKEN", "test"), \
                patch.object(server, "automation", return_value=self.worker), \
                patch.object(server, "extract_weekly_update", side_effect=self._extract) as extract:
            server._sync_weekly(project, topic, {"weekly_updates": []})
        return extract.call_count

    def _extract(self, topic, after):
        rows = topic["post_stream"]["posts"]
        self.assertEqual([p["post_number"] for p in rows], [after + 1])
        return dict(progress=rows[0]["cooked"], date="2026-06-05")

    def test_scan_splits_posts_keeps_pending_visible_and_checks_revisions(self):
        self.assertEqual(self.scan([3, 2]), 2)
        self.assertEqual(self.cursor, 1)
        jobs = self.db.weekly_jobs("777")
        self.sync(json.loads(jobs[1]["payload_json"]))
        self.assertEqual(self.cursor, 1)
        with patch.object(server, "_board_posts", return_value={}):
            state = server.enrich_jobs_state({"jobs": self.db.weekly_jobs("777")})
        self.assertFalse(state["jobs"][0].get("stale"))
        with self.assertRaises(WorkflowInputError):
            self.scan([2, 3], post_stream={"posts": [dict(id=2, post_number=2, cooked="Edited")]})
        self.assertEqual(self.cursor, 1)
        self.assertEqual(self.scan([2, 3]), 0)
        self.assertEqual((self.cursor, len(self.children)), (1, 1))
        self.sync(json.loads(jobs[0]["payload_json"]))
        self.assertEqual((self.cursor, len(self.children)), (3, 2))

    def test_legacy_pending_span_is_not_repackaged_and_gaps_are_blocked(self):
        self.db.queue_job("777", "weekly", self.update(3, update_key="posts-2-3"))
        with self.assertRaises(WorkflowInputError):
            self.scan([2, 3, 4], _fetch_incomplete=True)
        with self.assertRaises(WorkflowInputError):
            self.scan([2, 4])
        self.assertEqual((self.cursor, len(self.children)), (1, 0))
        self.assertEqual(self.scan([2, 3, 4]), 1)
        self.assertEqual((self.cursor, len(self.children)), (1, 0))
        for job in self.db.weekly_jobs("777"):
            self.sync(json.loads(job["payload_json"]))
        self.assertEqual((self.cursor, len(self.children)), (4, 2))

    def request(self, path, body, topic=None):
        handler = Mock(path=path)
        handler.require_auth.return_value = {"username": "tester", "role": "administrator", "csrf_token":"test"}
        handler.body_json.return_value = body
        with patch.object(server, "STORE", self.db), patch.object(server, "AUTO_NOTION", False), \
                patch.object(server, "automation", return_value=self.worker), \
                patch.object(server, "fetch_topic", return_value=topic), \
                patch.object(server, "extract_weekly_update", side_effect=AssertionError("No second extraction")):
            server.Handler.do_POST(handler)
        return handler.json.call_args.args

    def test_no_progress_cannot_create_blank_page_or_block_next_post(self):
        with patch.object(self, "_extract", side_effect=[None, self.update(3)]):
            self.scan([2, 3])
        waiting, sent = self.db.weekly_jobs("777")
        self.assertEqual((waiting["status"], sent["status"]), ("needs_input", "ready"))
        self.assertEqual((self.cursor, len(self.children)), (1, 0))
        self.sync(json.loads(sent["payload_json"]))
        self.assertEqual((self.cursor, len(self.children)), (1, 1))
        self.assertEqual(self.scan([2, 3]), 0)
        self.assertEqual(self.request("/api/jobs/dismiss", {"key": sent["idempotency_key"]})[0], 400)
        self.assertEqual(self.request("/api/jobs/dismiss", {"key": waiting["idempotency_key"]})[0], 200)
        self.assertEqual((self.cursor, len(self.children)), (3, 1))

    def test_manual_completion_with_auto_off_and_stale_dismiss(self):
        with patch.object(self, "_extract", return_value=None):
            self.scan([2])
        waiting = self.db.weekly_jobs("777")[0]
        topic = dict(id=777, post_stream={"posts": [dict(id=2, post_number=2, cooked="Milestone 2")]})
        edited = dict(json.loads(waiting["payload_json"]), progress="Reviewed update", date="2026-06-05")
        self.assertEqual(self.request("/api/notion/weekly", edited, topic)[0], 400)
        status, plan = self.request("/api/notion/plan", dict(workflow="weekly", payload=edited,
            selected=waiting["idempotency_key"]), topic)
        self.assertEqual(status, 200, plan)
        self.assertEqual((self.cursor, len(self.children)), (1, 0))
        status, receipt = self.request("/api/notion/weekly", dict(plan, confirm=True), topic)
        self.assertEqual((status, receipt.get("status")), (200, "verified"), receipt)
        self.assertEqual(self.request("/api/jobs/dismiss", {"key": waiting["idempotency_key"]})[0], 400)
        self.assertEqual((self.cursor, len(self.children)), (2, 1))
        self.assertEqual(self.db.weekly_jobs("777")[0]["status"], "verified")

    def test_classifier_requires_explicit_substantive_update(self):
        topic = dict(id=777, post_stream={"posts": [dict(post_number=2, cooked="Thanks")]})
        for response in ({"has_update": False, "progress": "Thanks"}, {"progress": "Thanks"},
                         {"has_update": True, "progress": "  "}):
            with patch.object(forum, "ai_json", return_value=response):
                self.assertIsNone(forum.extract_weekly_update(topic, 1))
