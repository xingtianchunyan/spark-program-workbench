"""Member onboarding uses the same eligibility as the real ballot."""
import unittest
from urllib.parse import urlsplit

import test_live_meeting_frontend as live
import test_unified_minutes_api as minutes


class MemberGuideWeb(unittest.TestCase):
    def setUp(self):
        self.fixture = minutes.UnifiedMinutesApi()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def session(self, username, role):
        with self.fixture.store.transaction() as conn:
            conn.execute("UPDATE users SET role=?, forum_username=?", (role, username))
        return self.fixture.get("/api/workbench")

    def test_workbench_and_ballot_agree_independently_of_operator_role(self):
        for name, role, vote, confirm in (
            (minutes.HOST, "operator", False, True),
            (minutes.A, "viewer", True, False),
            (minutes.B, "operator", True, False),
        ):
            with self.subTest(role=role, member=name):
                workbench = self.session(name, role)
                status, ballot = self.fixture.call(
                    "/api/meeting-items/opinions?topic_id=303&week=" + minutes.WEEK)
                self.assertEqual(status, 200)
                self.assertIs(workbench["can_vote"], vote)
                self.assertIs(workbench["can_vote"], ballot["can_vote"])
                self.assertIs(workbench["can_confirm_week"], confirm)

    def test_entry_is_optional_on_small_screens_and_hidden_for_guests(self):
        self.addCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()
        data = self.session(minutes.A, "viewer")
        page = live.MeetingUI.browser.new_page(offline=True, viewport={"width": 320, "height": 568})
        self.addCleanup(page.close)
        errors, writes = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == "/":
                return route.fulfill(path=live.STATIC / "index.html", headers={
                    "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'"})
            if path.startswith("/static/"):
                return route.fulfill(path=live.STATIC / path.rsplit("/", 1)[1])
            if path == "/api/workbench":
                return route.fulfill(json=data)
            if route.request.method != "GET" and not path.startswith("/api/client/"):
                writes.append(path)
            return route.fulfill(json={"drafts": [], "records": []})

        page.route("**/*", serve)
        page.goto("https://workbench.invalid/")
        entry = page.get_by_role("button", name="新手教程", exact=True)
        page.locator('#accountTools:not([open]) summary').click()
        entry.wait_for()
        bounds = entry.bounding_box()
        self.assertGreaterEqual(bounds["x"], 0)
        self.assertLessEqual(bounds["x"] + bounds["width"], 320)
        guide = page.locator("#sparkTraining[open]")
        self.assertFalse(guide.is_visible())
        self.assertEqual(entry.get_attribute("data-new"), "true")
        entry.click()
        guide.wait_for()
        self.assertIn("委员练习", guide.inner_text())
        page.keyboard.press("Escape")
        guide.wait_for(state="hidden")
        self.assertTrue(page.locator("#view-overview.active").is_visible())
        self.assertEqual(entry.get_attribute("data-new"), "false")

        # Shortcut handlers for real drafts must not receive training input.
        page.evaluate("""() => {
          document.querySelector('.view.active').classList.remove('active');
          document.querySelector('#view-review').classList.add('active');
          window.touchedDraft = [];
          closeReview = () => touchedDraft.push('close');
          saveReviewEdit = () => touchedDraft.push('save');
          stepReview = () => touchedDraft.push('next');
        }""")
        entry.click()
        guide.wait_for()
        self.assertIn("审阅队列", guide.locator(".st-recommended").inner_text())
        # Workbench and the shadow-scoped lesson both use the same HTML IDs.
        # Focus and shortcuts must stay inside the lesson even as it replaces the page.
        guide.locator('.st-recommended').click()
        guide.locator('#reviewModeGroup [data-review-mode="meeting"]').click()
        self.assertIn("私信", guide.locator("#reviewPracticeQuote").inner_text())
        self.assertEqual(page.evaluate("document.activeElement.id"), "stPractice")
        for key in ("Control+s", "ArrowRight", "Escape"):
            page.keyboard.press(key)
        guide.wait_for(state="hidden")
        self.assertEqual(page.evaluate("window.touchedDraft"), [])
        self.assertTrue(page.locator("#view-review.active").is_visible())
        self.assertEqual(writes, [])

        data = self.session(minutes.HOST, "operator")
        page.reload()
        page.locator('#accountTools:not([open]) summary').click()
        entry.wait_for()
        self.assertEqual(entry.get_attribute("data-new"), "true")
        entry.click()
        guide.wait_for()
        self.assertIn("联络员练习", guide.inner_text())
        page.keyboard.press("Escape")
        data.clear()
        data.update(session={"role": "guest", "username": "guest"}, config={"team_mode": True},
                    board={}, timeline=[])
        page.reload()
        page.locator("body.guest-access").wait_for()
        self.assertTrue(page.locator("#memberGuide").is_hidden())
        self.assertEqual(errors, [])
