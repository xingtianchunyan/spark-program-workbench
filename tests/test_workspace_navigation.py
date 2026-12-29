"""End-to-end navigation using the offline workbench and real section buttons."""
import unittest
import test_unsaved_edits_ui as ui


SECTIONS = {
    "desk": ["overview", "tasks"],
    "projects": ["board", "timeline"],
    "meeting": ["meeting-items", "meetings"],
    "reply": ["draft", "review", "templates"],
    "funds": ["funds"],
    "more": ["settings", "links", "knowledge", "notion", "audit"],
}


class WorkspaceNavigation(unittest.TestCase):
    setUpClass = classmethod(ui.EditGuardUI.setUpClass.__func__)
    tearDown = ui.EditGuardUI.tearDown
    serve = ui.EditGuardUI.serve
    protected = ui.EditGuardUI.protected

    def setUp(self):
        ui.EditGuardUI.setUp(self)
        self.data["session"]["committee_member"] = True
        self.page.evaluate("load()")

    def sections(self):
        return self.page.locator("#nav button:visible").evaluate_all("items=>items.map(x=>x.dataset.section)")

    def tabs(self):
        return self.page.locator("#sectionNav button:visible").evaluate_all("items=>items.map(x=>x.dataset.view)")

    def location(self, section, view):
        self.page.locator(f"#view-{view}.active").wait_for()
        self.assertEqual(self.page.locator("#nav [aria-current]").get_attribute("data-section"), section)
        self.assertEqual(self.page.locator("#sectionNav [aria-current]").get_attribute("data-view"), view)
        self.assertEqual(self.page.locator(".view.active").count(), 1)

    def test_original_pages_and_ledger_are_reachable_without_duplicate_routes(self):
        p = self.page
        self.assertEqual(self.sections(), list(SECTIONS))
        self.assertEqual(p.locator("#nav button > span:first-of-type").all_text_contents(),
                         ["工作台", "项目", "会议", "回复", "资金", "更多"])
        self.assertEqual(p.locator("#sectionNav [data-view]").count(), sum(map(len, SECTIONS.values())))
        self.assertEqual(p.inner_text("[data-view=overview]"), "待办")
        for section, views in SECTIONS.items():
            with self.subTest(section=section):
                p.click(f"#nav [data-section={section}]")
                self.location(section, views[0])
                self.assertEqual(self.tabs(), views if len(views) > 1 else [])
                for name in views[1:]:
                    p.click(f"#sectionNav [data-view={name}]")
                    self.location(section, name)
        p.click("#nav [data-section=desk]")
        self.location("desk", "overview")

    def test_guest_and_detached_mode_hide_unavailable_routes_and_prevent_jumps(self):
        p = self.page
        p.click("#nav [data-section=more]")
        p.click("[data-view=notion]")
        p.set_viewport_size(dict(width=320, height=780))
        self.assertTrue(p.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        self.data["config"]["notion_enabled"] = False
        p.evaluate("load()")
        self.location("desk", "overview")
        p.click("#nav [data-section=more]")
        self.assertEqual(self.tabs(), ["settings", "links", "knowledge", "audit"])
        self.assertFalse(p.evaluate("switchView('notion')"))
        p.evaluate("""() => {
          Object.assign(state.session,{role:'guest',committee_member:false});
          render();
        }""")
        self.location("desk", "overview")
        self.assertEqual(self.sections(), ["desk", "projects"])
        self.assertEqual(self.tabs(), [])
        self.assertTrue(p.locator("#committeeTasks").is_hidden())
        self.assertFalse(p.evaluate("['tasks','settings','funds','review','meeting-items'].some(x=>switchView(x))"))
        p.click("#nav [data-section=projects]")
        self.assertEqual(self.tabs(), ["board", "timeline"])
        p.click("#sectionNav [data-view=timeline]")
        self.location("projects", "timeline")

    def test_detached_settings_tracking_and_guest_do_not_offer_retired_actions(self):
        p = self.page
        self.data["config"].update(notion_enabled=False, notion_configured=True)
        p.evaluate("load()")
        p.click("#nav [data-section=more]")
        self.assertNotIn("Notion", p.inner_text("#view-settings"))
        p.evaluate("""() => {
          state.refresh_status={last_status:'partial', last_error:'部分步骤未完成，请核对任务和同步记录。'};
          ForumScan.render();
        }""")
        self.assertIn("请核对待办和审计记录", p.text_content("#scanInfo"))
        self.assertIn("同步记录", p.evaluate("state.refresh_status.last_error"))
        self.assertNotIn("Notion", p.get_attribute("#refresh", "title") or "")
        self.assertNotIn("Notion", p.get_attribute("#refreshTimelinePosts", "title") or "")
        p.click("#nav [data-section=projects]")
        p.click("[data-view=timeline]")
        p.click("[data-timeline-tab=tracking]")
        p.click("#openTrackingTools")
        self.assertNotIn("ZIP", p.inner_text("#trackingTools"))
        self.assertTrue(p.locator("#syncTrackingFunding").is_hidden())
        self.assertTrue(p.locator("#importTrackingText").is_visible())
        dialogs = []
        p.on("dialog", lambda d: (dialogs.append(d.type), d.dismiss()))
        p.evaluate("""() => {
          const dt=new DataTransfer();
          dt.items.add(new File([''], 'old.zip', {type:'application/zip'}));
          document.querySelector('#trackingTools').dispatchEvent(new DragEvent('drop',{dataTransfer:dt}));
        }""")
        self.assertEqual(dialogs, [])
        self.assertTrue(p.locator("#trackingTools").is_visible())
        p.keyboard.press("Escape")
        requests = []
        p.on("request", lambda r: requests.append(r.url))
        p.evaluate("""async () => {
          state.session.role='guest';
          delete state.config.notion_enabled;
          await loadNotionPreview(); await loadNotionOverview();
        }""")
        self.assertFalse(any("/api/notion/" in url for url in requests))

    def test_labels_and_queue_reminders_fit_narrow_and_wide_navigation(self):
        p = self.page
        self.data.update(can_confirm_week=False, can_vote=True)
        p.evaluate("load()")
        self.mock_queue(16, 2)
        p.locator("#nav #reviewDueBadge").wait_for()
        self.assertEqual(p.inner_text("[data-view=overview]"), "待办")
        self.assertIn("待审 16", p.inner_text("#nav"))
        self.assertIn("待发 2", p.inner_text("#nav"))
        for width in (320, 390, 740, 768, 1024, 1366):
            p.set_viewport_size(dict(width=width, height=780))
            self.assertEqual(self.sections(), list(SECTIONS))
            self.assertTrue(p.evaluate("""() => {
                const nav=document.querySelector('#nav');
                const rect=nav.getBoundingClientRect();
                return nav.scrollWidth<=nav.clientWidth+1 && Array.from(nav.querySelectorAll('button')).every(el=>{
                  const r=el.getBoundingClientRect();
                  return r.right<=rect.right+1 && el.scrollWidth<=el.clientWidth+1 &&
                      el.scrollHeight<=el.clientHeight+1 && parseFloat(getComputedStyle(el).fontSize)>=12;
                });
            }"""), width)
        p.click("#nav [data-section=reply]")
        self.location("reply", "review")
        self.assertIn("待审 16", p.inner_text("#sectionNav [data-view=review]"))
        self.assertEqual(p.locator("#reviewIndicators").count(), 1)
        for width in (1366, 390, 320):
            p.set_viewport_size(dict(width=width, height=780))
            self.assertTrue(p.locator("#sectionNav #reviewIndicators").evaluate(
                "el=>el.clientHeight<=20 && el.scrollWidth<=el.clientWidth"), width)
        p.click("#nav [data-section=desk]")
        self.assertIn("待发 2", p.inner_text("#nav"))

    def mock_queue(self, pending, due=0):
        p = self.page
        rows = [
            dict(id=n + 1, topic_id=str(101 + n), title="Draft " + str(n + 1),
                 topic_bucket="pending", reply_week="2026-12-09", reply_number=1, round_number=1,
                 draft_content="Text", approvals=[], reviewers=[], comments=[], other_reviews=[], history=[],
                 publish_due="逾期" if n < due else "", viewer_status="pending" if n < pending else "reviewed")
            for n in range(max(pending, due))
        ]
        p.route("**/api/drafts?status=pending", lambda r: r.fulfill(
            json={"drafts": rows[:pending], "publication_due": due}))
        p.route("**/api/drafts?work=1", lambda r: r.fulfill(json={"drafts": rows, "undrafted": []}))
        p.route("**/api/drafts/item?*", lambda r: r.fulfill(json=rows[0]))
        p.evaluate("loadReviewBadge()")

    def test_priority_beats_previous_tab_and_stale_review_filters_without_losing_edits(self):
        p = self.page
        p.click("#nav [data-section=reply]")
        p.click("[data-view=templates]")
        p.click("#nav [data-section=projects]")
        p.click("#nav [data-section=reply]")
        self.location("reply", "templates")
        p.click("#nav [data-section=projects]")
        self.mock_queue(1, 1)
        p.evaluate("""() => {
            reviewQueueMode='published'; reviewWeek='2026-12-16'; reviewCategory='in_progress';
            $('#publicationWork').open=true;
        }""")
        p.click("#nav [data-section=reply]")
        self.location("reply", "review")
        p.wait_for_function("reviewDocument?.id===1")
        self.assertEqual(p.evaluate("[reviewQueueMode,reviewWeek,reviewCategory]"), ["pending", "*", ""])
        self.assertFalse(p.locator("#publicationWork").evaluate("el=>el.open"))
        p.click("#reviewEditMode")
        p.fill("#reviewDraft", "Still writing")
        p.click("#nav [data-section=reply]")
        self.location("reply", "review")
        self.assertEqual(p.input_value("#reviewDraft"), "Still writing")

    def test_only_due_opens_publication_instead_of_an_empty_pending_list(self):
        p = self.page
        self.mock_queue(0, 1)
        p.click("#nav [data-section=reply]")
        self.location("reply", "review")
        self.assertTrue(p.locator("#publicationWork[open]").is_visible())
        self.assertIn("逾期 1", p.inner_text("#publicationSummary"))
        self.assertIn("Draft 1", p.inner_text("#publicationList"))

    def test_late_badge_does_not_overwrite_a_newer_dashboard_or_another_identity(self):
        p = self.page
        pending = p.evaluate("""async () => {
            const old=api;
            let finish;
            api=()=>new Promise(resolve=>finish=resolve);
            const loading=loadReviewBadge();
            updatePendingCount(3);
            finish({drafts:[],publication_due:2});
            await loading;
            const pending=document.querySelector('#reviewNavBadge').innerText;
            const stale=loadReviewBadge();
            state.session={...state.session,username:'other'};
            updatePendingCount(1);
            finish({drafts:[],publication_due:4});
            await stale;
            api=old;
            return pending;
        }""")
        self.assertEqual(pending, "待审 3")
        self.assertEqual(p.inner_text("#reviewNavBadge"), "待审 1")
        self.assertEqual(p.inner_text("#reviewDueBadge"), "待发 2")

    def test_desktop_header_and_phrases_clear_the_account_menu_and_navigation(self):
        p = self.page
        p.click("#nav [data-section=more]")
        self.location("more", "settings")
        for width in (900, 1024, 1180, 1280, 1366):
            p.set_viewport_size(dict(width=width, height=768))
            self.assertTrue(p.locator("#accountTools #extensionStoreOpen").is_visible())
            self.assertLess(p.locator(".topbar").bounding_box()["height"], 100, width)
        p.click("#nav [data-section=reply]")
        p.click("[data-view=review]")
        p.click("#reviewPhrases")
        for width in (741, 900, 1001, 1180, 1366):
            p.set_viewport_size(dict(width=width, height=768))
            p.wait_for_function("""() => {
              const bar = document.querySelector('#phraseToolbar').getBoundingClientRect();
              return bar.width>0 && bar.right<=innerWidth &&
                bar.left>=document.querySelector('.sidebar').getBoundingClientRect().right &&
                bar.top>=document.querySelector('.topbar').getBoundingClientRect().bottom;
            }""", timeout=2000)
