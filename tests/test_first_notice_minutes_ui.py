"""Offline weekly minutes checks for first-payment notices and independent replies."""
import unittest

import test_draft_signing
import test_minutes_table as ui


class FirstNoticeMinutesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.MinutesTableTests.doClassCleanups)
        ui.MinutesTableTests.setUpClass()

    def setUp(self):
        fixture = ui.MinutesTableTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.page = fixture.page
        self.page.evaluate("""() => {
          week.rows = [{
            key:'current', project:'ckb-cycle-tools', topic_id:'11446', round:'3', source:'pending',
            phase:'in_progress', status:'无需回复', decision:'', reason:'本周无需主动回复',
            first_notices:[{floor:5,number:1,amount:'61538.4',currency:'CKB',percent:'20'}]
          }];
          render();
        }""")
        self.row = self.page.locator('.wm-row')

    def test_posted_notice_is_separate_from_the_decision(self):
        row = self.row
        self.assertIn("首款已发放 · 20% · 61,538.4 CKB", row.locator(".wm-project").text_content())
        self.assertEqual(row.locator(".wm-project a").get_attribute("href"), "https://talk.nervos.org/t/11446/5")
        self.assertEqual(row.locator(".wm-choice").inner_text(), "未决")
        self.assertEqual(row.locator(".wm-state").inner_text(), "无需回复")
        row.locator(".wm-edit").click()
        p = self.page
        p.locator(".wm-decision").select_option("提醒更新")
        p.locator(".wm-note").fill("请补充进展")
        p.locator(".wm-save").click()
        p.locator(".wm-dialog").wait_for(state="detached")
        self.assertEqual(p.evaluate("calls.at(-2)[2].decision"), "提醒更新")
        p.evaluate("Object.assign(week.rows[0],{decision:'提醒更新',status:'可起草',selectable:true}); render()")
        self.assertEqual(row.locator(".wm-choice").inner_text(), "提醒更新")
        row.locator(".wm-select").check()
        self.assertEqual(p.evaluate("calls.at(-1)"), ["select", "current", True])
        self.assertIn("查看通知 #5", row.locator(".wm-project").inner_text())

    def test_conflict_does_not_present_a_payment_as_verified(self):
        self.page.evaluate("week.rows[0].first_notices[0].conflict = true; render()")
        self.assertIn("首款通知已发布 · 金额待核", self.row.inner_text())
        self.assertNotIn("61,538.4", self.row.inner_text())
        self.assertIn("查看通知 #5", self.row.inner_text())
        self.assertTrue(self.row.locator(".wm-edit").is_enabled())

    def test_unpublished_notice_does_not_claim_a_payment_or_block_confirmation(self):
        self.page.evaluate("""() => {
          week.rows[0].first_notices[0].floor = null;
          Object.assign(week.rows[0], {status:'待核对', confirmable:true});
          render();
        }""")
        self.assertIn("首款通知已起草", self.row.inner_text())
        self.assertNotIn("已发放", self.row.inner_text())
        self.assertEqual(self.row.locator(".wm-project a").count(), 0)
        self.assertTrue(self.row.locator(".wm-confirm").is_enabled())

    def test_following_decision_reply_has_its_own_status_and_history(self):
        self.page.evaluate("""() => {
          Object.assign(week.rows[0], {decision:'提醒更新', status:'已发布', reason:'已有决议回复'});
          const record = {week:week.week, topic_id:'11446', drafts:[
            {number:1, floor:5, first_notice:week.rows[0].first_notices[0]},
            {number:2, floor:9}
          ]};
          MinutesTable.render(document.getElementById('weeklyTable'), week, [record], opts);
        }""")
        self.assertEqual(self.row.locator(".wm-state").inner_text(), "已发布")
        self.assertTrue(self.row.locator(".wm-select").is_disabled())
        self.row.locator(".wm-toggle").click()
        self.row.locator(".wm-history summary").click()
        self.assertIn("首款通知 #1 · 已发布", self.row.inner_text())
        self.assertIn("回复 #2 · 已发布", self.row.inner_text())

    def test_independent_reply_is_visible_in_history_and_leaves_the_decision_editable(self):
        self.page.evaluate("""() => {
          Object.assign(week.rows[0], {decision:'提醒更新', status:'可起草', selectable:true});
          const record = {week:week.week, topic_id:'11446', drafts:[
            {number:1, floor:5, first_notice:week.rows[0].first_notices[0]},
            {number:2, floor:9, standalone:true}
          ],publications:[{floor:9, standalone:true}]};
          MinutesTable.render(document.getElementById('weeklyTable'), week, [record], opts);
        }""")
        self.assertEqual(self.row.locator(".wm-state").inner_text(), "可起草")
        self.assertTrue(self.row.locator(".wm-edit").is_enabled())
        self.assertTrue(self.row.locator(".wm-select").is_enabled())
        self.row.locator(".wm-toggle").click()
        self.row.locator(".wm-history summary").click()
        self.assertIn("独立回复 #2 · 已发布", self.row.inner_text())
        link = self.row.get_by_text("独立回复 · 查看第 9 楼")
        self.assertEqual(link.get_attribute("href"), "https://talk.nervos.org/t/11446/9")

    def test_agenda_badge_and_manual_generation_do_not_consume_first_notice(self):
        fixture = test_draft_signing.RewriteFrontend()
        fixture.browser = ui.MinutesTableTests.browser
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        p = fixture.p
        tags, badges = p.evaluate("""() => {
          const r={topic_id:'11446', alerts:[], formal:[], needs_reply:true, votes:{},
            drafts:[{first_notice:{},number:1,floor:5}],
            publications:[{floor:3,prior_round:true},{floor:5,first_notice:true}]};
          api=async()=>({week:'2026-12-16',drafts:[{id:1,reply_number:1,first_notice:true}]});
          window.choice=chooseDraftGeneration({template:'周报互动-轻柔提醒'});
          return [recordStatus(r),recordBadges(r)];
        }""")
        self.assertEqual(tags, ['待回复'])
        self.assertIn('首款通知 · 5 楼', badges)
        self.assertIn('此前回复 · 3 楼', badges)
        box = p.locator("dialog[open]")
        self.assertTrue(box.locator("[type=submit]").is_disabled())
        self.assertIn("首款通知", box.locator("option[value='1']").text_content())
        box.locator("[data-new]").click()
        self.assertEqual(p.evaluate("choice"), {})

    def test_large_amount_and_long_title_fit_on_mobile_and_desktop(self):
        p = self.page
        p.evaluate("""() => {
          week.rows[0].project = 'FiberContinuity'.repeat(12);
          week.rows[0].first_notices[0].amount = '123456789.12345678';
          render();
        }""")
        self.assertIn("123,456,789.12345678 CKB", self.row.text_content())
        for width in (360, 810, 1240):
            p.set_viewport_size(dict(width=width, height=760))
            self.assertTrue(self.row.locator(".wm-project").evaluate("e => e.scrollWidth <= e.clientWidth"))
            self.assertTrue(self.row.locator(".wm-project a").is_visible())
            self.assertTrue(self.row.locator(".wm-edit").is_visible())
