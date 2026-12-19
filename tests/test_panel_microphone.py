"""Extension permission page with synthetic devices and no network access."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"


class MicrophonePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=path, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = p = self.browser.new_page(offline=True, viewport={"width": 320, "height": 760})
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        self.unexpected = []
        p.on('pageerror', lambda exc: self.unexpected.append(str(exc)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'panel.invalid':
                if url.path == '/parent':
                    return route.fulfill(content_type='text/html', body='<iframe src="microphone.html"></iframe>')
                if url.path in ('/microphone.html','/microphone.css','/microphone.js'):
                    return route.fulfill(path=PANEL / url.path[1:])
            self.unexpected.append(route.request.url)
            route.abort()

        p.route('**/*', serve)
        p.add_init_script("""
          window.events = []; window.fail = '';
          navigator.mediaDevices.getUserMedia = async options => {
            events.push(options);
            if (fail) throw new DOMException('private input detail',fail);
            if (window.delay) await new Promise(resolve=>{window.unlock=resolve});
            return {getTracks:()=>[1,2].map(n=>({stop(){events.push('stop'+n)}}))};
          };
          window.chrome ??= {};
          window.chrome.runtime = {sendMessage:async message=>{
            events.push(message); throw Error('panel closed');
          }};
        """)
        p.goto('https://panel.invalid/microphone.html')
        self.test_button = p.get_by_role('button', name='允许并测试麦克风')

    def tearDown(self):
        self.assertEqual(self.unexpected, [])

    def test_explicit_click_releases_all_tracks_before_optional_signal(self):
        p = self.p
        self.assertTrue(self.test_button.is_visible())
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=window.innerWidth'))
        p.evaluate('document.getElementById("test").click()')
        self.assertEqual(p.evaluate('events'), [])
        p.evaluate('window.delay=true')
        self.test_button.click()
        self.assertTrue(self.test_button.is_disabled())
        p.evaluate('window.unlock()')
        p.locator('[data-state=ready]').wait_for()
        self.assertEqual(p.evaluate('events'), [
            {'audio': True}, 'stop1', 'stop2', {'type': 'spark-microphone-ready'}])
        self.assertIn('释放',p.get_by_role('status').inner_text())
        self.assertTrue(self.test_button.is_enabled())

    def test_errors_are_local_and_retryable(self):
        p = self.p
        for failure, message in [('NotAllowedError','未获允许'), ('SecurityError','策略'),
                                 ('NotFoundError','未找到'), ('NotReadableError','独占'),
                                 ('AbortError','中断'), ('Other','未完成')]:
            p.evaluate("name=>{window.fail=name}", failure)
            self.test_button.click()
            self.assertIn(message,p.get_by_role('status').inner_text())
            self.assertTrue(p.locator('details[open]').is_visible())
            self.assertNotIn('private input detail',p.locator('body').inner_text())
        self.assertEqual(p.evaluate("events"), [{'audio':True}]*6)
        p.evaluate("window.fail=''")
        self.test_button.click()
        p.locator('[data-state=ready]').wait_for()

    def test_no_capture_inside_frame(self):
        self.p.goto('https://panel.invalid/parent')
        frame = self.p.frames[1]
        self.assertTrue(frame.locator('main').is_hidden())
        frame.evaluate('document.getElementById("test").click()')
        self.assertEqual(frame.evaluate('events'), [])
