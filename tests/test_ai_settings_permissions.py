"""Shared model settings on loopback with real disposable task data, credentials and audit store."""
from functools import partial
import json
import unittest
from unittest.mock import patch

import test_tracking_review_http as http_fixture
import test_unified_minutes_ui as ui
from spark_web import config, legacy, server, setup


class SharedSettingsFixture(unittest.TestCase):
    def setUp(self):
        load_data = legacy.load_data
        app = self.app = http_fixture.TrackingReviewHTTPTests()
        self.addCleanup(app.doCleanups)
        app.setUp()
        self.root = app.path.parent
        self.data = self.root / "settings.json"
        self.data.write_text('{"ai_provider":"kimi","ai_model":"initial"}', encoding="utf-8")
        self.env = self.root / ".env"
        setup.write_env({"SPARK_KIMI_API_KEY": "fixture-old-key"}, self.env)
        read_env = partial(config.load_env, self.env)
        self.enterContext(patch.multiple(legacy, DATA_PATH=self.data, load_data=load_data, load_env=read_env))
        self.enterContext(patch.object(server, "load_env", read_env))
        self.enterContext(patch.object(setup, "write_env", partial(setup.write_env, path=self.env)))
        self.payload = dict(provider="siliconflow", model="fixture-new-model", api_key="fixture-new-key")

    def save(self, data=None, **session):
        return self.app.call(self.payload if data is None else data, path="/api/settings/ai", **session)

    def snapshot(self):
        return self.data.read_bytes(), self.env.read_bytes()

    def state(self, role):
        code, state = self.app.call(path="/api/workbench", role=role)
        self.assertEqual(code, 200, state)
        self.assertNotIn("fixture-old-key", json.dumps(state))
        self.assertNotIn("fixture-new-key", json.dumps(state))
        return state


class SharedSettingsTests(SharedSettingsFixture):
    def test_denied_requests_leave_both_files_unchanged(self):
        initial = self.snapshot()
        for role in ("guest", None, "viewer"):
            with self.subTest(role=role):
                code, body = self.save(dict(self.payload, role="administrator",
                                            can_manage_ai_settings=True, forum_username="xingtianchunyan"), role=role)
                self.assertEqual(code, 403, body)
                self.assertEqual(self.snapshot(), initial)
                if role:
                    self.assertFalse(self.state(role).get("can_manage_ai_settings"))
        self.assertEqual(self.save(role="administrator", csrf=False)[0], 403)
        self.assertEqual(self.snapshot(), initial)
        self.assertNotIn("fixture-new-key", json.dumps(self.app.store.audit_events()))
        with patch.object(server, "_call_ai", return_value=("译文", None)) as call_ai:
            code, body = self.app.call({"text": "hello"}, path="/api/ai/translate")
            self.assertEqual((code, body), (200, {"content": "译文"}))
            self.assertEqual(call_ai.call_args.args[1:3], ("kimi", "fixture-old-key"))

    def test_administrator_can_change_shared_settings_without_disclosing_secrets(self):
        self.assertTrue(self.state("administrator")["can_manage_ai_settings"])
        original = dict(json.loads(self.data.read_text(encoding="utf-8")), tasks=[{"id": "historical"}],
                        meetings=[], nervos_username="fixture-user")
        self.data.write_text(json.dumps(original), encoding="utf-8")
        code, body = self.save(role="administrator")
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(self.data.read_text(encoding="utf-8")),
                         dict(original, ai_provider="siliconflow", ai_model="fixture-new-model"))
        self.assertEqual(body, dict(provider="siliconflow", model="fixture-new-model", has_key=True))
        self.assertEqual(self.state("operator")["ai"], body)
        self.assertEqual(self.save(dict(self.payload, api_key="", model="next"), role="administrator")[0], 200)
        self.assertEqual(config.load_env(self.env), dict(SPARK_KIMI_API_KEY="fixture-old-key",
                                                        SPARK_AI_API_KEY="fixture-new-key"))
        events = self.app.store.audit_events()
        self.assertEqual(len(events), 2)
        for event in events:
            self.assertEqual(event["actor"], "user-administrator")
            self.assertEqual(event["action"], "ai_settings")
            self.assertEqual(json.loads(event["details_json"])["result"], "saved")
        self.assertNotIn("fixture-", json.dumps(events))

    def test_all_four_members_share_one_configuration_without_changing_business_roles(self):
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='operator'")
        accounts = server.WALLET_BINDINGS
        self.assertEqual(set(accounts.values()), {"hanssen", "zz_tovarishch", "yixiu.ckbfans.bit", "xingtianchunyan"})
        for login, talk_name in accounts.items():
            with self.subTest(member=talk_name):
                state = self.state(login)
                self.assertTrue(state["can_manage_ai_settings"])
                self.assertEqual(state["can_vote"], talk_name != "xingtianchunyan")
                self.assertEqual(state["can_confirm_week"], talk_name == "xingtianchunyan")
                model = "selected-by-" + talk_name
                self.assertEqual(self.save(dict(self.payload, model=model), role=login)[0], 200)
                for other in accounts:
                    self.assertEqual(self.state(other)["ai"]["model"], model)
        self.assertEqual(len(self.app.store.audit_events()), 4)
        self.assertNotIn("fixture-new-key", json.dumps(self.app.store.audit_events()))
        self.assertEqual({row["role"] for row in self.app.store.query("SELECT role FROM users")}, {"operator"})

    def test_change_to_read_only_takes_effect_on_existing_session(self):
        self.assertTrue(self.state("operator")["can_manage_ai_settings"])
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE username='user-operator'")
        before = self.snapshot()
        self.assertEqual(self.save(role="operator")[0], 403)
        self.assertFalse(self.state("operator")["can_manage_ai_settings"])
        self.assertFalse(server._can_manage_ai_settings(dict(role="administrator", forum_username="unknown")))
        self.assertEqual(self.snapshot(), before)

    def test_invalid_input_and_failed_save_never_return_the_key(self):
        before = self.snapshot()
        for data in (dict(self.payload, provider="other"), dict(self.payload, api_key=["x"]),
                     dict(self.payload, api_key="first\nsecond")):
            self.assertEqual(self.save(data, role="administrator")[0], 400)
            self.assertEqual(before, self.snapshot())
        with patch.object(legacy, "save_ai_preferences", side_effect=OSError("fixture-new-key")):
            status, body = self.save(role="administrator")
            self.assertEqual(status, 500)
            self.assertNotIn("fixture-new-key", json.dumps(body))
        self.assertEqual(before, self.snapshot())
        self.assertNotIn("fixture-new-key", json.dumps(self.app.store.audit_events()))

    def test_direct_single_user_keeps_access(self):
        with patch.object(server, "TEAM_MODE", False):
            self.assertTrue(self.state(None)["can_manage_ai_settings"])
            self.assertEqual(self.save(role=None, csrf=False)[0], 200)


class SharedSettingsUI(SharedSettingsFixture):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def test_settings_form_follows_server_permission(self):
        base = f"http://127.0.0.1:{self.app.port}"
        for role in ("viewer", "approver", "administrator", "operator"):
            p = ui.WeeklyPage.browser.new_page()
            self.addCleanup(p.close)
            p.set_default_timeout(5000)
            p.context.add_cookies([dict(name="spark_session", value=self.app.tokens[role], url=base)])
            p.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
            p.route("**/api/notion/preview*", lambda r: r.fulfill(json={"tabs": []}))
            p.goto(base)
            p.click('#nav [data-section=more]')
            p.locator('.nav-item[data-view="settings"]').click()
            p.wait_for_function('document.querySelector("#settingModel").value === "initial"')
            self.assertEqual(p.is_visible("#settingKey"), role != "viewer")
            self.assertEqual(p.is_visible("#saveSettings"), role != "viewer")
            for control in ("#settingProvider", "#settingModel", "#settingKey", "#saveSettings"):
                self.assertEqual(p.is_disabled(control), role == "viewer")
            if role == "operator":
                p.fill("#settingModel", "browser-model")
                p.fill("#settingKey", "browser-fake-key")
                p.click("#saveSettings")
                p.get_by_text("AI 设置已保存", exact=True).wait_for()
                self.assertEqual(p.input_value("#settingKey"), "")
                self.assertEqual(legacy.ai_settings()["model"], "browser-model")
                self.assertNotIn("browser-fake-key", json.dumps(self.app.store.audit_events()))
