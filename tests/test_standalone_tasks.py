"""Switching off Notion must preserve historical tasks and completion markers."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_execution_funds as funds
import test_unified_minutes_api as http
from spark_web import business_records, config, server, storage


class StandaloneTasks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / "spark_task_data.json"
        self.enterContext(patch.object(storage, "DATA_PATH", self.data))
        for module in (storage, config, server):
            self.enterContext(patch.object(module, "NOTION_ENABLED", False))

    def test_contact_form_round_trip_preserves_hidden_metadata(self):
        historical = dict(title="联系人", automation_step="contacts", nervos_topic_id="77",
                          link="https://example.invalid/old", type="更新 Notion Dashboard")
        self.data.write_text(json.dumps(dict(tasks=[historical], notion_tasks_created=["77"])), encoding="utf8")
        store = storage.Store(self.root / "test.db")
        form, = store.list_state()["tasks"]
        self.assertEqual((form["type"], form["link"]), ("项目联络", ""))
        task_id = form["id"]
        for fields in ({}, dict(link="https://example.invalid/new", type="edited")):
            self.assertEqual(store.update_task(task_id, fields), form)
        changes = dict(title="更新联系", project="Demo", note="已核对", deadline="2026-12-31", done=True)
        saved = store.update_task(task_id, dict(form, **changes))
        self.assertEqual(saved, store.list_state()["tasks"][0])
        for key, value in changes.items():
            self.assertEqual(saved[key], value)
        mirror = json.loads(self.data.read_text(encoding="utf8"))
        self.assertEqual(mirror["notion_tasks_created"], ["77"])
        with patch.object(storage, "NOTION_ENABLED", True):
            restored, = store.list_state()["tasks"]
        for task in (restored, mirror["tasks"][0]):
            self.assertEqual((task["link"], task["type"]), (historical["link"], historical["type"]))
            self.assertTrue(task["done"])
        manual = store.create_task(dict(title="普通任务"))
        new = store.update_task(manual["id"], dict(type="自定义", link="https://example.invalid/user"))
        self.assertEqual((new["type"], new["link"]), ("自定义", "https://example.invalid/user"))

    def test_old_clients_cannot_change_hidden_workflow_tasks(self):
        f = http.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.store.transaction() as db:
            db.executemany("""INSERT INTO tasks (topic_id,title,automation_step,created_at)
                            VALUES ('77',?,?, 'now')""", [(s, s) for s in ("dashboard", "fund_pool", "project_list")])
        before = f.store.query("SELECT * FROM tasks ORDER BY id")
        self.assertFalse(f.store.list_state()["tasks"])
        ids = [r["id"] for r in before]
        for task_id in ids:
            for action in ("toggle", "update"):
                self.assertEqual(f.call(f"/api/tasks/{task_id}/{action}", dict(title="改写"))[0], 404)
            with self.assertRaises(KeyError):
                f.store.delete_task(task_id)
        for action in ("complete", "delete"):
            status, body = f.call("/api/tasks/batch", dict(ids=ids, action=action))
            self.assertEqual(status, 200)
            self.assertEqual(body["skipped"], ids)
        self.assertEqual(f.store.query("SELECT * FROM tasks ORDER BY id"), before)

    def test_terminal_followups_keep_their_keys_across_modes(self):
        store = storage.Store(self.root / "test.db")

        def tasks(enabled):
            meeting = dict(id="manual", date="2026-12-15", resolutions=[
                dict(project="A", main_post_url="101", decision="完成"),
                funds.record(project="B", main_post_url="102", decision="部分通过并结项", note="已核对",
                             review_scene="final", milestone_id=""),
                funds.record(project="C", main_post_url="103", decision="关停并部分拨款", note="部分交付")])
            with patch.object(config, "NOTION_ENABLED", enabled):
                rows = business_records.project(store, [meeting], board={}, tracking={})
            return {r["topic_id"]: r["task_keys"] for r in rows}

        on, off = tasks(True), tasks(False)
        for topic, label in (("101", "核对结项记录"), ("102", "核对结项记录"), ("103", "核对关停记录")):
            self.assertEqual(off[topic][label], on[topic][label + "及 Notion"])
            self.assertEqual(set(off[topic].values()), set(on[topic].values()))
        self.assertNotIn("Notion", str(off))
        store.set_meta(on["101"]["核对结项记录及 Notion"], "done")
        store.set_meta(off["103"]["核对关停记录"], "done")
        self.assertNotIn("核对结项记录", tasks(False)["101"])
        self.assertNotIn("核对关停记录及 Notion", tasks(True)["103"])
