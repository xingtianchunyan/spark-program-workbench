import datetime as dt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from spark_web import backups, storage, legacy, notion


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "source"
        self.state.mkdir()
        self.data = self.state / "spark_task_data.json"
        self.enterContext(patch.object(storage, "DATA_PATH", self.data))
        self.enterContext(patch.dict(os.environ, {"SPARK_BACKUP_DIR": str(self.root / "disk")}))
        self.db = storage.Store(self.state / "spark_workbench.db")
        self.data.write_text(json.dumps({"meetings":[{"title":"demo","resolutions":[{"budget":"400"}]}],
                                         "board_whitelist":{"123":"pending"}, "ai_api_key":"private"}), encoding="utf-8")
        self.args = self.db, self.state, self.state / "knowledge"

    def test_restore_review_history_minutes_tracking_and_attachment_to_fresh_directory(self):
        did = self.db.save_review_draft("345", "Demo", "", "", "version one", replace_untouched=False,
                                        reply_week="2026-12-23")
        old = self.db.review_document(did, "a")
        self.db.save_review_draft("345", "Demo", "", "", "version two", replace_untouched=False,
             reply_week="2026-12-23", target_id=did, target_revision=old["revision"], target_round_token=old["round_token"])
        doc = self.db.review_document(did, "b")
        self.db.comment_on_review_draft(did, doc["revision"], 0, 4, "check", "b")
        self.db.mark_review_draft(did, "b", revision=doc["revision"])
        self.db.set_draft_publication(did, doc["revision"], "b",
                {"id":1234,"post_number":5,"url":"https://talk.nervos.org/t/345/5","created_at":"2026-12-24T10:05:00Z"})
        self.db.audit("b", "exercise", "345", {})
        (self.state / "meetings").mkdir()
        (self.state / "meetings" / "fixture.mp3").write_bytes(b"test")
        (self.state / "project_tracking.json").write_text('{"projects":[{"topic_id":"345"}]}', encoding="utf-8")
        backups.configure(self.db, True, "admin")
        restored = self.root / "restored"
        with backups.snapshot(*self.args) as file:
            m = backups.inspect_archive(file)
            with self.assertRaises(ValueError):
                backups.inspect_archive(file, self.state)
            backups.inspect_archive(file, restored)
            with self.assertRaises(ValueError):
                backups.inspect_archive(file, restored)
        self.assertIn("private", self.data.read_text())
        self.assertNotIn("private", (restored / self.data.name).read_text())
        self.assertEqual((restored / "meetings" / "fixture.mp3").read_bytes(), b"test")
        self.assertEqual(json.loads((restored/"project_tracking.json").read_text())["projects"][0]["topic_id"],"345")
        data = legacy.read_task_data(restored / self.data.name)
        self.assertEqual(data["board_whitelist"], {"123":"pending"})
        self.assertEqual(data["meetings"][0]["resolutions"][0]["budget"],"400")
        with patch.object(storage, "DATA_PATH", restored / self.data.name):
            copy = storage.Store(restored / self.db.path.name)
        self.assertFalse(backups.status(copy)["enabled"])
        self.assertEqual(copy.review_document(did, "b")["published_floor"],5)
        for table in ("review_drafts","review_draft_versions","review_draft_comments","review_draft_reviews","audit_events"):
            self.assertGreater(m["database"]["rows"][table], 0)
            self.assertEqual(self.db.query("SELECT * FROM " + table), copy.query("SELECT * FROM " + table))

    def test_payment_evidence_is_restored_with_draft(self):
        from test_payment_edits import FIRST, body
        basis = dict(draft_context=dict(materials=dict(payment=FIRST)))
        with patch.object(legacy, "DATA_PATH", self.data):
            did = self.db.save_review_draft("771","Demo","","打款通知",body(FIRST),basis=basis,reply_week="2026-12-23")
        restored = self.root / "restored"
        with backups.snapshot(*self.args) as file:
            backups.inspect_archive(file, restored)
        with patch.object(storage, "DATA_PATH", restored / self.data.name):
            copy = storage.Store(restored / self.db.path.name)
            result = copy.review_document(did)
        self.assertEqual(result["basis"]["draft_context"]["materials"]["payment"],FIRST)
        self.assertEqual(result["draft_content"],body(FIRST))

    def test_changed_or_misdirected_files_never_installed(self):
        destination = self.root / "new"
        fake = self.root / "fake.zip"
        with backups.snapshot(*self.args) as file, ZipFile(file) as z:
            for name in ("state/spark_task_data.json","knowledge/../../outside.json"):
                with ZipFile(fake,"w") as w:
                    m = json.loads(z.read("manifest.json"))
                    src = "state/spark_task_data.json"
                    m["sha256"][name] = m["sha256"].pop(src)
                    m["files"] = list(m["sha256"])
                    w.writestr("manifest.json",json.dumps(m))
                    w.writestr(name, b"{}")
                    w.writestr("state/spark_workbench.db",z.read("state/spark_workbench.db"))
                with self.assertRaises(ValueError):
                    backups.inspect_archive(fake,destination)
                self.assertFalse(destination.exists())
                self.assertFalse((self.root / "outside.json").exists())

    def test_pending_writes_and_invalid_json_block_backup(self):
        path = legacy.meeting_journal_path(self.data)
        path.write_text("{}")
        with self.assertRaises(ValueError), backups.snapshot(*self.args):
            self.fail()
        path.unlink()
        self.data.write_text("{")
        with self.assertRaises(ValueError), backups.snapshot(*self.args):
            self.fail()

    def test_daily_is_opt_in_once_per_day_and_rotates_own_files_only(self):
        base = backups.directory(self.state)
        backups.daily(*self.args)
        self.assertFalse(base.exists())
        backups.configure(self.db, True, "admin")
        base.mkdir(parents=True)
        extra = base / "daily-2020-01-01.zip"
        extra.write_bytes(b"unrelated")
        for i in range(1,9):
            when = dt.datetime(2026, 12, i, 17, tzinfo=dt.timezone.utc)
            backups.daily(*self.args, now=when)
            self.assertNotIn("error", backups.status(self.db))
            with patch.object(backups, "snapshot") as second:
                backups.daily(*self.args, now=when)
                second.assert_not_called()
        self.assertEqual(extra.read_bytes(),b"unrelated")
        self.assertEqual(len(list(base.glob("*.zip"))),8)
        self.assertFalse((base / "daily-2026-12-02.zip").exists())
        self.assertTrue((base / "daily-2026-12-09.zip").is_file())
        backups.configure(self.db, False, "admin")
        backups.daily(*self.args, now=when + dt.timedelta(days=1))
        self.assertFalse((base / "daily-2026-12-10.zip").exists())


class NotionPolicyTests(unittest.TestCase):
    def test_disabled_client_never_opens_a_connection(self):
        with patch("spark_web.config.NOTION_ENABLED", False), patch("urllib.request.urlopen") as request:
            with self.assertRaisesRegex(notion.NotionError, "已停用"):
                notion.NotionClient("fixture")
            request.assert_not_called()

    @patch("spark_web.config.NOTION_ENABLED", True)
    def test_only_reads_and_post_queries_allowed_when_refresh_writes_are_off(self):
        client = notion.NotionClient("fixture")
        with patch("urllib.request.urlopen") as request:
            request.return_value.__enter__.return_value.read.return_value = b'{"results":[]}'
            with notion.refresh_policy(lambda: False):
                client.me()
                client.query("mock")
                for method, path in [("PATCH","/pages/x"),("POST","/pages"),("DELETE","/blocks/x")]:
                    with self.assertRaises(notion.NotionError):
                        client.request(method,path,{})
                self.assertEqual(request.call_count,2)
            client.request("PATCH","/pages/x",{})
            self.assertEqual(request.call_count,3)

    @patch("spark_web.config.NOTION_ENABLED", True)
    def test_switch_off_stops_retry(self):
        client = notion.NotionClient("fixture")
        with patch("urllib.request.urlopen", side_effect=TimeoutError()) as request, patch("time.sleep"), \
                notion.refresh_policy(iter([True,False]).__next__):
            with self.assertRaisesRegex(notion.NotionError,"自动写入已关闭"):
                client.request("PATCH","/pages/x",{})
            request.assert_called_once()


class NotionInspectionTests(unittest.TestCase):
    def test_inspection_and_source_read_cannot_backfill_or_confirm_local_jobs(self):
        from spark_web import workflows
        class Remote:
            def retrieve_data_source(self, source):
                return {"properties":{"Title":{}}}
            def query(self, source):
                if source != "ongoing_projects":
                    return []
                return [{"id":"page", "properties":{"Title":{"type":"title","title":[{"plain_text":"Demo"}]}}}]
        keys = ("fund_allocations", "ongoing_projects", "completed_projects", "transactions")
        props = dict(title="Title",topic_id="Topic",proposal_url="Url",team="Team",start_date="Start",
                     expected_completion="Expected",total_funding="Total",wallet="Address")
        config = dict(select_values={},properties={key:props for key in keys},data_sources={key:key for key in keys})
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage,"DATA_PATH",Path(tmp)/"missing"):
            db = storage.Store(Path(tmp)/"db")
            db.upsert_project("345","Demo","https://talk.nervos.org/t/345","in_progress",1)
            worker = workflows.NotionAutomation(Remote(), db, config)
            tables = ("projects","meta","sync_jobs","sync_steps","external_records","audit_events")
            def rows():
                return [db.query("SELECT * FROM "+t) for t in tables]
            before = rows()
            self.assertEqual(worker.read_ongoing_base("345")["project_name"],"Demo")
            result = worker.reconcile_notion("admin",inspect_only=True)
            self.assertEqual(len(result["missing_columns"]),3)
            self.assertEqual(len(result["missing_values"]),2)
            self.assertEqual(rows(),before)
