"""Member-owned AI settings and request routing, using disposable wallet sessions and fake keys."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
from unittest.mock import patch

import test_ai_settings_permissions as shared
import test_unified_minutes_ui as ui
from spark_web import legacy, personal_ai, server


PERSONAL = "/api/settings/ai/personal"
TRANSLATE = "/api/ai/translate"


class PersonalFixture(shared.SharedSettingsFixture):
    def setUp(self):
        super().setUp()
        # Use an ephemeral master key even if the developer has set one outside the fixture.
        self.enterContext(patch.object(personal_ai, "setting", return_value=""))
        self.mine = dict(provider="siliconflow", model="private-model", api_key="fake-private-key", enabled=True)


class PersonalAI(PersonalFixture):
    def update(self, data=None, **session):
        code, result = self.app.call(self.mine if data is None else data, path=PERSONAL, **session)
        self.assertNotIn("fake-private-key", json.dumps(result))
        return code, result

    def check_translation(self, provider, key, model, role="operator"):
        with patch.object(server, "_call_ai", return_value=("译文", None)) as call:
            code, result = self.app.call({"text": "hello"}, path=TRANSLATE, role=role)
            self.assertEqual((code, result), (200, {"content": "译文"}))
            call.assert_called_once()
            args = call.call_args.args
            self.assertEqual((args[1], args[2], args[4]), (provider, key, model))

    def test_personal_lifecycle_keeps_shared_config_intact(self):
        before = self.snapshot()
        original = self.state("operator")
        self.assertTrue(original["can_manage_personal_ai"])
        self.assertFalse(original["personal_ai"]["has_key"])
        self.assertEqual(original["effective_ai"], dict(original["ai"], scope="shared"))
        code, settings = self.update()
        self.assertEqual(code, 200, settings)
        self.assertEqual(settings, dict(provider="siliconflow", model="private-model", has_key=True, enabled=True))
        own = self.state("operator")
        self.assertEqual(own["ai"], original["ai"])
        self.assertEqual(own["personal_ai"], settings)
        self.assertEqual(own["effective_ai"], dict(provider="siliconflow", model="private-model",
                                                   has_key=True, scope="personal"))
        self.assertNotIn("fake-private-key", json.dumps(own))
        self.check_translation("siliconflow", "fake-private-key", "private-model")

        # Explicit disable keeps the private key for re-enabling. Neither action edits the shared files.
        preferences = dict(self.mine, model="another-model", api_key="")
        code, settings = self.update(dict(preferences, enabled=False))
        self.assertEqual(code, 200, settings)
        self.assertFalse(settings["enabled"])
        self.assertTrue(settings["has_key"])
        self.assertEqual(self.state("operator")["effective_ai"], original["effective_ai"])
        self.check_translation("kimi", "fixture-old-key", "initial")
        self.assertEqual(self.update(preferences)[0], 200)
        self.check_translation("siliconflow", "fake-private-key", "another-model")
        self.assertEqual(self.update({"clear": True})[0], 200)
        cleared = self.state("operator")
        self.assertFalse(cleared["personal_ai"]["has_key"])
        self.assertFalse(cleared["personal_ai"]["enabled"])
        self.assertEqual(cleared["effective_ai"], original["effective_ai"])
        self.assertEqual(self.update(preferences)[0], 400)
        self.check_translation("kimi", "fixture-old-key", "initial")
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn("fake-private-key", json.dumps(self.app.store.audit_events()))

    def test_only_current_writable_member_can_save_or_clear(self):
        self.assertEqual(self.update()[0], 200)
        for role in ("viewer", None, "guest"):
            with self.subTest(role=role):
                self.assertEqual(self.update(role=role)[0], 403)
                self.assertEqual(self.update({"clear": True}, role=role)[0], 403)
                if role:
                    state = self.state(role)
                    self.assertFalse(state.get("can_manage_personal_ai"))
                    self.assertFalse(state.get("personal_ai"))
        for csrf in (False, "csrf-administrator"):
            self.assertEqual(self.update({"clear": True}, csrf=csrf)[0], 403)
        for field, value in (("forum_username", "hanssen"), ("username", "user-operator"), ("member", "hanssen")):
            with self.subTest(field=field):
                for data in (self.mine, {"clear": True}):
                    self.assertIn(self.update({**data, field: value}, role="administrator")[0], (400, 403))
        other = self.state("administrator")
        self.assertFalse(other["personal_ai"]["has_key"])
        self.assertNotIn("private-model", json.dumps(other))
        self.check_translation("siliconflow", "fake-private-key", "private-model")
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='viewer' WHERE username='user-operator'")
        self.assertFalse(self.state("operator").get("can_manage_personal_ai"))
        self.assertEqual(self.update({"clear": True})[0], 403)

    def test_provider_change_requires_own_key_even_when_shared_key_exists(self):
        self.assertEqual(self.update(dict(self.mine, provider="kimi", api_key=""))[0], 400)
        self.assertEqual(self.update()[0], 200)
        for changes in (dict(provider="kimi", api_key=""), dict(provider="other"),
                        dict(api_key="bad\ninput"), dict(enabled="false")):
            with self.subTest(changes=changes):
                self.assertEqual(self.update(dict(self.mine, **changes))[0], 400)
        self.check_translation("siliconflow", "fake-private-key", "private-model")
        self.assertEqual(self.update(dict(self.mine, provider="kimi", api_key="fake-private-key-2"))[0], 200)
        self.check_translation("kimi", "fake-private-key-2", "private-model")
        self.check_translation("kimi", "fixture-old-key", "initial", role="approver")

    def test_four_independent_profiles_survive_shared_change_and_concurrent_translations(self):
        with self.app.store.transaction() as db:
            db.execute("UPDATE users SET role='operator'")
        profiles = {role: dict(self.mine, api_key="fake-private-key-" + role, model="model-" + role)
                    for role in server.WALLET_BINDINGS}
        self.assertEqual(len(profiles), 4)
        for role, data in profiles.items():
            self.assertEqual(self.update(data, role=role)[0], 200)
        self.assertEqual(self.save(role="approver")[0], 200)
        for role, data in profiles.items():
            state = self.state(role)
            self.assertTrue(state["can_manage_ai_settings"] and state["can_manage_personal_ai"])
            self.assertEqual(state["ai"]["model"], self.payload["model"])
            self.assertEqual(state["personal_ai"]["model"], data["model"])
            self.assertEqual(state["effective_ai"]["model"], data["model"])
            self.assertNotIn("fake-private-key", json.dumps(state))
            for other, profile in profiles.items():
                if other != role:
                    self.assertNotIn(profile["model"], json.dumps(state))

        barrier = threading.Barrier(len(profiles), timeout=4)

        def translate(operation, provider, key, prompt, model, **kwargs):
            barrier.wait()
            role = next(role for role in profiles if prompt.endswith(role))
            expected = profiles[role]
            if (provider, key, model) != (expected["provider"], expected["api_key"], expected["model"]):
                return None, "wrong credentials"
            return role, None

        with patch.object(server, "_call_ai", side_effect=translate), ThreadPoolExecutor(4) as pool:
            calls = {role: pool.submit(self.app.call, {"text": role}, path=TRANSLATE, role=role)
                     for role in profiles}
            for role, future in calls.items():
                self.assertEqual(future.result(), (200, {"content": role}))
        self.assertEqual(legacy.ai_credentials(), ("siliconflow", "fixture-new-key", "fixture-new-model"))
        self.assertEqual(self.update({"clear": True}, role="operator")[0], 200)
        self.check_translation("siliconflow", "fixture-new-key", "fixture-new-model")
        self.check_translation("siliconflow", "fake-private-key-approver", "model-approver", role="approver")
        self.assertNotIn("fake-private-key", json.dumps(self.app.store.audit_events()))

    def test_personal_model_error_never_retries_with_shared_key(self):
        self.assertEqual(self.update()[0], 200)
        with patch.object(server, "_call_ai", return_value=(None, "provider unavailable")) as call:
            code, _ = self.app.call({"text": "hello"}, path=TRANSLATE)
            self.assertGreaterEqual(code, 400)
            call.assert_called_once()
            self.assertEqual(call.call_args.args[2], "fake-private-key")
        self.assertTrue(self.state("operator")["personal_ai"]["enabled"])


class PersonalAIUI(PersonalFixture):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def open_settings(self, role):
        from playwright.sync_api import expect

        base = f"http://127.0.0.1:{self.app.port}"
        page = ui.WeeklyPage.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(7000)
        page.context.add_cookies([dict(name="spark_session", value=self.app.tokens[role], url=base)])
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
        page.route("**/api/notion/preview*", lambda r: r.fulfill(json={"tabs": []}))
        page.goto(base)
        page.click('#nav [data-section=more]')
        page.locator('.nav-item[data-view="settings"]').click()
        expect(page.locator("#settingModel")).to_have_value("initial")
        return page

    def test_browser_shows_separate_settings_and_never_reloads_key(self):
        page = self.open_settings("operator")
        self.assertTrue(page.is_visible("#personalAISettings"))
        page.check("#personalEnabled")
        page.select_option("#personalProvider", "siliconflow")
        page.fill("#personalModel", "browser-personal")
        page.fill("#personalKey", "browser-personal-key")
        page.click("#savePersonalAI")
        page.get_by_text("个人 AI 设置已保存", exact=True).wait_for()
        self.assertEqual(page.input_value("#personalKey"), "")
        self.assertEqual(page.input_value("#settingModel"), "initial")
        self.assertEqual(page.input_value("#draftModel"), "browser-personal")
        self.assertIn("个人", page.text_content("#draftAIScope"))
        self.assertNotIn("browser-personal-key", page.evaluate("JSON.stringify([localStorage,sessionStorage])"))
        self.assertEqual(self.state("operator")["effective_ai"]["model"], "browser-personal")
        page.close()
        other = self.open_settings("approver")
        self.assertFalse(other.is_checked("#personalEnabled"))
        self.assertNotEqual(other.input_value("#personalModel"), "browser-personal")
        other.close()
        viewer = self.open_settings("viewer")
        self.assertFalse(viewer.is_visible("#personalAISettings"))
        viewer.close()

        page = self.open_settings("operator")
        self.assertTrue(page.is_checked("#personalEnabled"))
        self.assertEqual(page.input_value("#personalModel"), "browser-personal")
        self.assertEqual(page.input_value("#personalKey"), "")
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("#clearPersonalAI")
        page.get_by_text("个人 AI 设置已清除", exact=True).wait_for()
        self.assertFalse(page.is_checked("#personalEnabled"))
        self.assertEqual(page.input_value("#draftModel"), "initial")
        self.assertIn("共用", page.text_content("#draftAIScope"))
        self.assertEqual(self.state("operator")["effective_ai"]["scope"], "shared")
        self.assertNotIn("browser-personal-key", json.dumps(self.app.store.audit_events()))

    def test_account_switch_does_not_retry_a_private_key_under_the_next_identity(self):
        page = self.open_settings("operator")
        page.check("#personalEnabled")
        page.fill("#personalModel", "private-model")
        page.fill("#personalKey", "unsaved-private-key")
        page.fill("#settingKey", "unsaved-shared-key")
        page.context.add_cookies([dict(name="spark_session", value=self.app.tokens["approver"],
                                       url=f"http://127.0.0.1:{self.app.port}")])
        page.click("#savePersonalAI")
        page.get_by_text("登录身份已变化", exact=False).wait_for()
        self.assertEqual(page.input_value("#personalKey"), "")
        self.assertEqual(page.input_value("#settingKey"), "")
        for role in ("operator", "approver"):
            self.assertFalse(self.state(role)["personal_ai"]["has_key"])
        self.assertNotIn("unsaved-", json.dumps(self.app.store.audit_events()))
