"""Upgrade the retired automatic queue without completing or rewriting any task."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from spark_web import data_export, mcp_tools, storage, task_archive
import test_unified_minutes_ui as ui


TITLE = "【预审】Spark Program | PayMOD"


class TaskArchive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "test.db"
        self.json = self.root / "spark_task_data.json"
        self.enterContext(patch.object(storage, "DATA_PATH", self.json))

    def test_upgrade_and_backup_preserve_whole_tasks_and_manual_work(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(storage.SCHEMA)
            db.executemany("""INSERT INTO tasks
                (id,title,type,note,done,completed_at,automation_step,created_at)
                VALUES(?,?,?,?,?,?,?,'2026-12-14')""", [
                (32, TITLE, "预审", "edited", 0, None, None),
                (33, "【预审】Title: Spark Program | PagePay", "预审", "", 0, None, None),
                (34, "【预审】旧标题", "预审", "仅带Spark-Program标签，需要预审反馈", 1, "2026-12-16", None),
                (35, TITLE, "预审", "", 0, None, "contacts"),
                (36, TITLE, "其他", "", 0, None, None),
                (37, "【预审】人工核对", "预审", "自行跟进", 0, None, None),
                (38, "【删除标签】旧标题", "删除标签", "", 0, None, None),
            ])
            db.commit()
            original = db.execute("SELECT * FROM tasks ORDER BY id").fetchall()

        store = storage.Store(self.path)
        state = store.list_state()
        self.assertCountEqual([r["id"] for r in state["tasks"]], [35, 36, 37, 38])
        self.assertEqual([r["id"] for r in state["archived_tasks"]], [34, 33, 32])
        self.assertEqual(len(storage.Store(self.path).audit_events()), 3)
        self.assertEqual([tuple(t.values()) for t in store.query("SELECT * FROM tasks ORDER BY id")], original)
        for row in state["archived_tasks"]:
            self.assertTrue(row.pop("archived_at"))
            self.assertEqual(tuple(row.values()), original[row["id"]-32])
        with data_export.build_archive(self.path, self.root, self.root / "knowledge") as archive:
            with ZipFile(archive) as z:
                copy = self.root / "copy.db"
                copy.write_bytes(z.read("state/spark_workbench.db"))
        restored = storage.Store(copy)
        self.assertEqual(len(restored.list_state()["archived_tasks"]), 3)
        restored.restore_pre_review_task(34, "liaison")
        with self.assertRaises(KeyError):
            restored.restore_pre_review_task(34, "liaison")
        task = restored.create_task(dict(title=TITLE, type="预审"))
        rebooted = storage.Store(copy)
        self.assertEqual([t["id"] for t in rebooted.list_state()["archived_tasks"]], [33, 32])
        self.assertCountEqual([t["id"] for t in rebooted.list_state()["tasks"]], [34,35,36,37,38,task["id"]])
        self.assertEqual(tuple(rebooted.query("SELECT * FROM tasks WHERE id=34")[0].values()), original[2])
        self.assertEqual(rebooted.audit_events()[0]["actor"], "liaison")
        self.assertEqual(len(store.list_state()["archived_tasks"]), 3)

    def test_desktop_import_early_late_and_restored(self):
        storage.Store(self.path)
        raw = json.dumps({"tasks":[dict(title=TITLE,type="预审",note="原文",extra="保留")]})
        self.json.write_text(raw, encoding="utf-8")
        store = storage.Store(self.path)
        self.assertEqual(self.json.read_text(encoding="utf-8"), raw)
        self.assertEqual(store.list_state()["archived_tasks"][0]["note"], "原文")
        store.restore_pre_review_task(1, "liaison")
        data = json.loads(self.json.read_text(encoding="utf-8"))
        self.assertFalse(task_archive.is_legacy_review(data["tasks"][0]))
        self.assertEqual(data["tasks"][0]["extra"], "保留")
        exported = storage.Store(self.root / "fresh.db").list_state()
        self.assertEqual(exported["archived_tasks"], [])
        self.assertEqual(exported["tasks"][0]["note"], "原文")

    def api_fixture(self):
        f = ui.api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.store.transaction() as db:
            db.execute("INSERT INTO tasks(id,title,type,note,created_at) VALUES (32,?,'预审','核对记录',?)",
                       (TITLE, storage.utcnow()))
            task_archive.migrate(db, storage.utcnow())
        return f

    def test_stale_operations_and_restore_permissions(self):
        f = self.api_fixture()
        state = f.get("/api/workbench")
        self.assertEqual(state["tasks"], [])
        self.assertEqual(state["archived_tasks"][0]["id"], 32)
        tools = {}
        mcp_tools.register_tools(lambda fn: tools.setdefault(fn.__name__, fn))
        with f.store.read_snapshot() as db:
            summary = tools["list_tasks"](db, {})
            self.assertEqual(summary["archived_pre_review_ids"], [32])
            self.assertEqual(summary["archived_pre_review_count"], 1)
            self.assertEqual(summary["items"], [])
            self.assertNotIn("核对记录", str(summary))
        for route in ("toggle","update","open-link"):
            path = f"/api/tasks/32/{route}" if route!="open-link" else "/api/tasks/open-link"
            self.assertEqual(f.call(path, dict(id=32,title="changed"))[0], 404)
        with self.assertRaises(KeyError):
            f.store.delete_task(32)
        for action in ("delete","complete"):
            self.assertEqual(f.call("/api/tasks/batch", dict(ids=[32], action=action))[1]["skipped"], [32])
        path = "/api/tasks/32/restore"
        self.assertEqual(f.call(path, {}, csrf=False)[0], 403)
        with f.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE username='operator'")
        self.assertEqual(f.call(path, {})[0], 403)
        with f.store.transaction() as db:
            db.execute("UPDATE users SET role='operator' WHERE username='operator'")
        self.assertEqual(f.call(path, {})[0], 200)
        self.assertEqual(f.call(path, {})[0], 404)
        row, = f.get("/api/workbench")["tasks"]
        self.assertEqual((row["id"], row["title"], row["note"], row["done"]), (32, TITLE, "核对记录", 0))
        with f.store.read_snapshot() as db:
            summary = tools["list_tasks"](db, {})
            self.assertEqual(summary["archived_pre_review_ids"], [])
            self.assertEqual(summary["items"][0]["id"], 32)

    def test_archive_filter_download_restore(self):
        self.addCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()
        f = self.api_fixture()
        p = ui.WeeklyPage.browser.new_page()
        self.addCleanup(p.close)
        p.route("**/*", lambda r: r.continue_() if r.request.url.startswith(f.app.base+"/") else r.abort())
        p.route("**/api/notion/preview*", lambda r: r.fulfill(json={"tabs":[]}))
        p.context.add_cookies([dict(name="spark_session",value=f.app.token,url=f.app.base)])
        p.set_default_timeout(6000)
        p.goto(f.app.base)
        p.locator("#mOpen").get_by_text("0", exact=True).wait_for()
        p.locator(".nav-item[data-view=tasks]").click()
        p.locator("#taskFilter").select_option("all")
        self.assertNotIn(TITLE, p.locator("#taskRows").inner_text())
        p.locator("#taskFilter").select_option("archive")
        p.locator("#archivedTaskRows summary").click()
        self.assertIn("核对记录", p.locator("#archivedTaskRows").inner_text())
        self.assertFalse(p.locator("#batchDelete").is_visible())
        with p.expect_download() as download:
            p.locator("#exportTaskArchive").click()
        task, = json.loads(download.value.path().read_text(encoding="utf-8"))
        self.assertEqual((task["id"],task["note"]), (32,"核对记录"))
        p.on("dialog", lambda dialog: dialog.accept())
        p.locator("[data-restore-task]").click()
        p.locator("#archivedTaskRows summary").wait_for(state="detached")
        p.locator("#taskFilter").select_option("open")
        self.assertIn(TITLE, p.locator("#taskRows").inner_text())
        self.assertEqual(p.locator("#mOpen").inner_text(), "1")
