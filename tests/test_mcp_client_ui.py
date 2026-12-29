"""Exercise client setup and wallet consent without any live wallet or AI provider."""
import json
import tomllib
import unittest

import test_unified_minutes_ui as ui


class McpSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def setUp(self):
        app = ui.api.UnifiedMinutesApi()
        self.addCleanup(app.doCleanups)
        app.setUp()
        self.base = app.app.base
        self.data = dict(app.get("/api/workbench"), mcp_enabled=True)
        self.data["session"]["auth_method"] = "wallet"
        self.page = p = ui.WeeklyPage.browser.new_page()
        self.addCleanup(p.close)
        p.set_default_timeout(6000)
        p.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base)
        p.context.add_cookies([dict(name="spark_session", value=app.app.token, url=self.base)])
        p.route("**/*", lambda r: r.continue_() if r.request.url.startswith(self.base + "/") else r.abort())
        p.route("**/api/notion/preview*", lambda r: r.fulfill(json={"tabs": []}))
        p.route("**/api/workbench", lambda r: r.fulfill(json=self.data))
        p.route(self.base + "/?consented", lambda r: r.fulfill(content_type="text/plain", body="ok"))
        self.requests = []
        self.prepare_allowed = True
        self.errors = []
        p.on("pageerror", lambda e: self.errors.append(str(e)))

        def manage(route):
            body = route.request.post_data_json
            self.requests.append(body)
            response = {
                "list": dict(grants=[], pending=[]),
                "inspect": dict(prepare=self.prepare_allowed, label="Claude <test>",
                                redirect="https://claude.ai/api/mcp/auth_callback"),
                "consent": dict(redirect=self.base + "/?consented"),
                "create": dict(token="fixture-token"),
            }
            route.fulfill(json=response[body["action"]])

        p.route("**/api/ai/manage", manage)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def settings(self):
        self.page.goto(self.base)
        self.page.click('#nav [data-section=more]')
        self.page.locator('.nav-item[data-view="settings"]').click()
        self.page.locator("#aiAccess").wait_for()

    def copy(self, selector):
        p = self.page
        p.evaluate("navigator.clipboard.writeText('unchanged')")
        p.locator(selector).click()
        p.wait_for_function("async () => await navigator.clipboard.readText() !== 'unchanged'")
        return p.evaluate("navigator.clipboard.readText()")

    def test_web_alias_displays_and_copies_only_the_primary_mcp_endpoint(self):
        endpoint = self.data["mcp_endpoint"] = "https://spark-pilot.example/mcp"
        self.settings()
        self.assertEqual(self.page.inner_text("#aiEndpoint"), endpoint)
        self.assertEqual(self.copy("#aiCopyUrl"), endpoint)
        for client in ("gemini", "codex", "vscode"):
            self.page.select_option("#aiClient", client)
            self.assertIn(endpoint, self.copy("#aiCopyConfig"))

    def test_public_address_and_token_free_examples_at_both_widths(self):
        self.settings()
        p = self.page
        endpoint = self.base + "/mcp"
        self.assertEqual(self.copy("#aiCopyUrl"), endpoint)
        self.assertIn("weekly_brief", self.copy("#aiCopyPrompt"))
        for width in (1440, 320):
            p.set_viewport_size(dict(width=width, height=820))
            for kind in ("chatgpt", "claude", "gemini", "codex", "vscode", "http"):
                with self.subTest(width=width, kind=kind):
                    p.select_option("#aiClient", kind)
                    self.assertEqual(p.is_visible("#aiIssue"), kind not in ("chatgpt", "claude"))
                    if kind in ("chatgpt", "claude", "http"):
                        self.assertFalse(p.is_visible("#aiCopyConfig"))
                        self.assertIn({"chatgpt": "OAuth", "claude": "DCR", "http": "Streamable HTTP"}[kind],
                                      p.inner_text("#aiSteps"))
                    else:
                        p.locator("#aiExample summary").click()
                        config = self.copy("#aiCopyConfig")
                        self.assertNotIn("fixture-token", config)
                        if kind == "codex":
                            entry = tomllib.loads(config)["mcp_servers"]["spark"]
                            self.assertEqual((entry["url"], entry["bearer_token_env_var"]), (endpoint, "SPARK_MCP_TOKEN"))
                        elif kind == "gemini":
                            entry = json.loads(config)["mcpServers"]["spark"]
                            self.assertEqual(entry["httpUrl"], endpoint)
                            self.assertEqual(entry["headers"]["Authorization"], "Bearer ${SPARK_MCP_TOKEN}")
                        else:
                            cfg = json.loads(config)
                            self.assertTrue(cfg["inputs"][0]["password"])
                            self.assertEqual(cfg["servers"]["spark"]["url"], endpoint)
                            self.assertEqual(cfg["servers"]["spark"]["headers"]["Authorization"], "Bearer ${input:spark-token}")
                    self.assertTrue(p.locator("#aiAccess").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertTrue(all(req["action"] == "list" for req in self.requests))

    def test_denied_clipboard_reveals_selected_config_and_never_creates_a_token(self):
        self.settings()
        p = self.page
        p.select_option("#aiClient", "gemini")
        p.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
        p.click("#aiCopyConfig")
        p.locator("#aiConfig").wait_for()
        self.assertEqual(p.evaluate("window.getSelection().toString()"), p.text_content("#aiConfig"))
        self.assertTrue(all(req["action"] == "list" for req in self.requests))

    def test_token_copy_formats_separate_from_configuration(self):
        self.settings()
        p = self.page
        p.select_option("#aiClient", "gemini")
        p.click("#aiIssue")
        p.locator("#aiDialog input").fill("Gemini")
        self.assertEqual(p.locator("#aiDialog select").input_value(), "只读")
        p.get_by_role("button", name="创建令牌", exact=True).click()
        self.assertEqual(self.copy('#aiDialog button:text-is("复制请求头值")'), "Bearer fixture-token")
        self.assertEqual(self.copy('#aiDialog button:text-is("仅复制令牌")'), "fixture-token")
        p.get_by_role("button", name="完成", exact=True).click()
        p.locator("#aiDialog input").wait_for(state="detached")
        self.assertEqual([r for r in self.requests if r["action"] == "create"],
                         [{"action": "create", "label": "Gemini", "prepare": False}])
        self.assertNotIn("fixture-token", self.copy("#aiCopyConfig"))

    def test_oauth_survives_load_retry_and_requires_explicit_advice_scope(self):
        p = self.page
        p.route("**/api/workbench", lambda r: r.fulfill(status=503, json={"error": "busy"}), times=1)
        for requested, granted in ((True, False), (True, True), (False, False)):
            self.prepare_allowed = requested
            p.goto(self.base + "/#ai_authorize=fixture")
            p.locator("#aiDialog[open]").wait_for()
            self.assertNotIn("ai_authorize", p.url)
            self.assertIn("Claude <test>", p.inner_text("#aiDialog"))
            mode = p.locator("#aiDialog select")
            self.assertEqual(mode.is_visible(), requested)
            if requested:
                self.assertEqual(mode.input_value(), "只读")
                if granted:
                    mode.select_option(index=1)
            p.get_by_role("button", name="允许连接", exact=True).click()
            p.wait_for_url(self.base + "/?consented")
            self.assertEqual([r for r in self.requests if r["action"] == "consent"][-1],
                             dict(action="consent", id="fixture", prepare=granted))
        self.assertEqual(len([r for r in self.requests if r["action"] == "inspect"]), 3)
