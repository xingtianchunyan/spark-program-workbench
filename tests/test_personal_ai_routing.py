"""Real local encrypted settings and request routing, never real AI calls."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

import test_ai_settings_permissions as shared
import test_execution_drafts as drafts
from spark_web import backups, forum, legacy, personal_ai, server


class PersonalRouting(shared.SharedSettingsFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(personal_ai, "setting", return_value=""))
        self.mine = dict(provider="siliconflow", api_key="fake-protected-personal-key",
                         enabled=True, model="model-for-private-use")
        self.member = "hanssen"
        self.path = self.root / ".personal-ai" / "hanssen.bin"
        self.route = "/api/settings/ai/personal"
        self.assertEqual(self.app.call(self.mine, path=self.route)[0], 200)

    def test_export_and_daily_snapshot_exclude_both_key_and_encrypted_profile(self):
        encrypted = self.path.read_bytes()
        master = (self.path.parent / "master.key").read_bytes()
        self.assertNotIn(self.mine["api_key"].encode(), encrypted)
        self.assertNotIn(self.mine["model"].encode(), encrypted)
        if os.name == "posix":
            for path in self.path.parent.iterdir():
                self.assertEqual(path.stat().st_mode & 0o077, 0)
        with backups.snapshot(self.app.store, self.root, self.root / "knowledge") as archive, ZipFile(archive) as z:
            self.assertFalse(any(".personal-ai" in name for name in z.namelist()))
            for name in z.namelist():
                for value in (master, encrypted, self.mine["api_key"].encode(), self.mine["model"].encode()):
                    self.assertNotIn(value, z.read(name))

    def test_external_key_is_not_copied_to_volume_and_loss_stops_usage(self):
        from cryptography.fernet import Fernet
        directory = self.root / "external"
        external = Fernet.generate_key().decode()
        with patch.object(personal_ai, "setting", return_value=external):
            personal_ai.save(directory, self.member, self.mine)
            self.assertTrue(personal_ai.settings(directory, self.member)["has_key"])
            self.assertFalse((directory / ".personal-ai" / "master.key").exists())
        self.assertTrue(personal_ai.settings(directory, self.member)["unavailable"])
        with personal_ai.request_scope(directory, self.member):
            with self.assertRaisesRegex(RuntimeError, "无法读取"):
                legacy.ai_credentials()
        self.assertFalse((directory / ".personal-ai" / "master.key").exists())

    def test_damaged_record_fails_closed_but_can_be_removed(self):
        self.path.write_bytes(b"corrupt")
        self.assertTrue(self.state("operator")["effective_ai"]["unavailable"])
        self.assertEqual(self.state("approver")["effective_ai"]["scope"], "shared")
        with patch.object(server, "_call_ai") as model:
            code, result = self.app.call({"text": "test"}, path="/api/ai/translate")
            self.assertEqual(code, 500)
            self.assertIn("个人 AI", result["error"])
            model.assert_not_called()
        self.assertEqual(self.app.call({"clear": True}, path=self.route)[0], 200)
        self.assertEqual(self.state("operator")["effective_ai"]["scope"], "shared")

    def test_record_is_bound_to_member_and_write_error_keeps_old_key(self):
        self.path.with_name("xingtianchunyan.bin").write_bytes(self.path.read_bytes())
        self.assertTrue(self.state("administrator")["effective_ai"]["unavailable"])
        original = self.path.read_bytes()
        with patch.object(personal_ai.os, "replace", side_effect=OSError("synthetic-input-key")):
            code, output = self.app.call(dict(self.mine, api_key="synthetic-input-key"), path=self.route)
        self.assertEqual(code, 500)
        self.assertNotIn("synthetic-input-key", json.dumps([output, self.app.store.audit_events()]))
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(len(list(self.path.parent.iterdir())), 3)

    def test_extract_and_request_snapshot_do_not_change_background_or_next_user(self):
        shared_creds = ("kimi", "fixture-old-key", "initial")
        personal_creds = ("siliconflow", self.mine["api_key"], self.mine["model"])
        with ThreadPoolExecutor(1) as worker:
            self.assertEqual(worker.submit(legacy.ai_credentials).result(), shared_creds)
            with personal_ai.request_scope(self.root, self.member):
                self.assertEqual(legacy.ai_credentials(), personal_creds)
                self.assertEqual(forum._ai_endpoint()[1:], personal_creds[1:])
                self.assertEqual(legacy.ai_settings()["model"], "initial")
                self.assertEqual(worker.submit(legacy.ai_credentials).result(), shared_creds)
                personal_ai.save(self.root, self.member, {"clear": True})
                self.assertEqual(legacy.ai_credentials(), personal_creds)
        self.assertEqual(legacy.ai_credentials(), shared_creds)
        self.assertEqual(forum._ai_endpoint()[1:], shared_creds[1:])

    def test_parse_and_draft_use_personal_provider_model_and_key(self):
        with patch.object(server, "_call_ai", return_value=('{"resolutions":[]}', None)) as model:
            status, _ = self.app.call(dict(text="测试", mode="ai"), path="/api/meetings/parse")
            self.assertEqual(status, 200)
            self.assertEqual(model.call_args.args[1:3], ("siliconflow", self.mine["api_key"]))
            self.assertEqual(model.call_args.args[4], self.mine["model"])
        case = drafts.ExecutionDraftTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        with personal_ai.request_scope(self.root, self.member):
            plan = case.generate()
            self.assertEqual((plan["provider"], plan["model"]), ("siliconflow", self.mine["model"]))
            self.assertNotIn(self.mine["api_key"], str(plan))
            with patch.object(server, "_call_ai", return_value=(None, "mocked stop")) as call:
                with self.assertRaisesRegex(RuntimeError, "mocked stop"):
                    server._render_draft(plan)
                self.assertEqual(call.call_args.args[1:3], ("siliconflow", self.mine["api_key"]))
                self.assertEqual(call.call_args.args[4], self.mine["model"])
                with self.assertRaises(ValueError):
                    server._render_draft(dict(plan, provider="kimi"))
                call.assert_called_once()

    def test_remote_error_bodies_are_never_returned(self):
        key = self.mine["api_key"]
        body = json.dumps({"error": {"message": key}}).encode()
        error = HTTPError("https://invalid.test", 401, "Unauthorized", {}, BytesIO(body))
        with personal_ai.request_scope(self.root, self.member):
            with patch("spark_web.ai_transport._open", side_effect=RuntimeError(key)):
                with self.assertRaises(RuntimeError) as raised:
                    forum.ai_json("test")
                self.assertNotIn(key, str(raised.exception))
            with patch("spark_web.ai_transport._open", side_effect=error):
                _, message = legacy.tracker_module().call_ai_api("siliconflow", key, "test")
                self.assertIn("401", message)
                self.assertNotIn(key, message)
