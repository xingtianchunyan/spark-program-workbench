"""Wallet-enabled login, without wallet extensions, RPCs or real credentials."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
BUNDLE = STATIC / "wallet-auth.js"


class WalletPickerFrontend(unittest.TestCase):
    def setUp(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        chromium = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(chromium).is_file():
            self.skipTest("Chromium required")
        browser = pw.chromium.launch(executable_path=chromium, headless=True)
        self.addCleanup(browser.close)
        self.page = browser.new_page(offline=True, viewport={"width": 320, "height": 568})
        self.page.set_default_timeout(5000)
        self.page.route("**/*", self.serve)
        self.downloads = []
        self.logins = []
        self.networks = ["mainnet", "testnet"]
        self.use_bundle = False

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/":
            return route.fulfill(path=STATIC / "index.html")
        if path == "/static/wallet-auth.js":
            self.downloads.append(route)  # Simulate a slow download until explicitly released.
            if self.use_bundle:
                return route.fulfill(path=BUNDLE)
            return
        if path.startswith("/static/"):
            return route.fulfill(path=STATIC / Path(path).name)
        if path == "/api/workbench":
            return route.fulfill(status=401, json={
                "wallet_login": self.networks, "wallet_only": bool(self.networks),
            })
        if path.startswith("/api/client/"):
            return route.fulfill(json={})
        if path.startswith("/api/login"):
            self.logins.append(path)
        return route.abort()

    def test_access_code_only_never_imports_wallet(self):
        self.networks = []
        self.page.goto("https://workbench.invalid/")
        self.page.locator(".team-login input[name=access_code]").wait_for()
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.page.locator("#walletLogin").count(), 0)

    def test_preload_failure_retry_and_cancel(self):
        page = self.page
        with page.expect_request("**/static/wallet-auth.js"):
            page.goto("https://workbench.invalid/", wait_until="domcontentloaded")
        button = page.locator("#walletLogin")
        button.click()
        page.locator(".wallet-loading [role=status]").wait_for()
        self.assertEqual(len(self.downloads), 1)
        self.downloads[0].fulfill(status=503, body="unavailable")
        page.locator(".team-login .login-error").wait_for()
        with page.expect_request("**/static/wallet-auth.js?retry=*"):
            button.click()
        page.locator(".wallet-loading button").click()
        self.assertTrue(button.is_enabled())
        page.locator("#walletNetwork").select_option("testnet")
        self.downloads[1].fulfill(content_type="application/javascript", body="""
            export function connectWallet({network}) {
                window.opened = (window.opened || []).concat(network);
                return {close() {}};
            }""")
        page.evaluate("() => loadWalletModule().then(() => null)")
        self.assertIsNone(page.evaluate("window.opened"))
        button.click()
        self.assertEqual(page.evaluate("window.opened"), ["testnet"])
        self.assertEqual(len(self.downloads), 2)
        self.assertEqual(self.logins, [])

    @unittest.skipUnless(BUNDLE.is_file(), "Build deploy/railway/wallet-auth for the CCC smoke test")
    def test_bundled_picker_opacity_dismiss_and_network_switch(self):
        page = self.page
        self.use_bundle = True
        with page.expect_request("**/static/wallet-auth.js"):
            page.goto("https://workbench.invalid/", wait_until="domcontentloaded")
        page.evaluate("() => loadWalletModule().then(() => null)")
        self.assertEqual(page.locator("ccc-connector").count(), 0)
        for network, prefix in [("mainnet", "ckb"), ("testnet", "ckt")]:
            page.locator("#walletNetwork").select_option(network)
            page.locator("#walletLogin").click()
            page.locator("ccc-button").first.wait_for()
            host = page.locator("ccc-connector")
            self.assertEqual(host.evaluate("el => el.client.addressPrefix"), prefix)
            panel = host.locator(".main")
            self.assertRegex(panel.evaluate("el => getComputedStyle(el).backgroundColor"), r"^rgb\(")
            self.assertEqual(panel.evaluate("el => getComputedStyle(el).outlineStyle"), "solid")
            bounds = panel.bounding_box()
            self.assertGreaterEqual(bounds["x"], 0)
            self.assertLessEqual(bounds["x"] + bounds["width"], 320)
            if network == "mainnet":
                page.keyboard.press("Escape")
            else:
                host.locator("ccc-dialog .close").click()
            page.locator(".wallet-picker").wait_for(state="hidden")
            self.assertTrue(page.locator("#walletLogin").is_enabled())
        page.locator("#walletLogin").click()
        page.locator("ccc-button").first.wait_for()
        self.assertEqual(page.locator("ccc-connector").count(), 1)
        self.assertEqual(len(self.downloads), 1)
        self.assertEqual(self.logins, [])
