"""Offline Chromium coverage of the weekly minutes list and its review dialog."""
import os
from pathlib import Path
import unittest


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
WEEK = "2026-12-09"
RAW = "  预算 $400\n  <img src=x onerror=alert(1)>  "


class MinutesTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        executable = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(executable).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=executable, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = p = self.browser.new_page(offline=True)
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        self.errors = []
        p.on("pageerror", lambda err: self.errors.append(str(err)))
        p.set_content('<meta charset="UTF-8"><div class="panel"><div id="weeklyTable"></div></div>')
        for name in ("style.css", "minutes_table.css"):
            p.add_style_tag(path=STATIC / name)
        p.add_script_tag(path=STATIC / "minutes_table.js")
        rows = [
            dict(key="ok", project="Corven", topic_id="10", source="async", status="可起草",
                 round="1", decision="拒绝", note="理由", selectable=True),
            dict(key="check", project="CellCat <script>test</script>", topic_id="11", source="pending",
                 phase="pending", round="2", status="待核对", majority="通过", decision="", note="原始说明",
                 reason="请审核金额与条件。", confirmable=True, main_post_url="javascript:alert(1)"),
            dict(key="old", project="CellCat", topic_id="11", source="pending", round="1",
                 past_round=True, status="已归档"),
            dict(key="edit", project="MeterNet", topic_id="12", source="manual", meeting_id="m",
                 decision="反馈", status="已起草"),
            dict(key="carry", project="SeedSong", topic_id="13", source="carried", status="已沿用")
        ]
        records = [
            dict(week="2026-12-02", topic_id="11", opinions=[dict(username="错周", note="上周意见")]),
            dict(week=WEEK, topic_id="11", round_number=2, opinions=[
                dict(username="zz", decision="通过", note=RAW), dict(username="h", decision="拒绝", note="再议")],
                history=[dict(at="12-10", outcome="待定", opinions=[dict(username="zz", note="曾经的意见")])],
                drafts=[dict(number=2, count=1)], past_rounds=[
                    dict(number=1, reason="主帖有更新", items=[dict(username="zz", note="第一轮意见")])]),
            dict(week=WEEK, topic_id="12", opinions=[dict(username="另一项", note="另一项的意见")]),
        ]
        p.evaluate("""([week, rows, records])=>{
          window.week={week, rows};
          window.calls=[];
          window.opts={
            canEdit:true, canManage:true, canDraft:true, busy:false,
            selected:new Set(), results:new Map(),
            onSelect:(row,checked)=>calls.push(['select',row.key,checked]),
            onEdit:(row, fields)=>calls.push(['edit',row.key,fields]),
            onConfirm:async(row,fields)=>calls.push(['confirm',row.key,fields]),
            onSuggest:async row=>{calls.push(['suggest',row.key]);return '核对预算 $500 <b>建议</b>'},
            onDirty:value=>calls.push(['dirty',value])
          };
          window.render=()=>MinutesTable.render(document.getElementById('weeklyTable'),window.week,records,opts);
          render();
        }""", [WEEK, rows, records])

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_selection_manual_and_read_only(self):
        p = self.page
        self.assertEqual(p.locator(".wm-select:enabled").count(), 1)
        p.locator('[data-key="ok"].wm-select').check()
        self.assertEqual(p.locator(".wm-edit:enabled").count(), 5)
        p.locator('.wm-row[data-key="edit"] .wm-edit').click()
        self.assertIn("已有草稿", p.locator(".wm-dialog").inner_text())
        p.keyboard.press("Escape")
        p.wait_for_selector(".wm-dialog", state="detached")
        self.assertEqual(p.evaluate("calls"), [["select", "ok", True], ["dirty", True], ["dirty", False]])
        p.evaluate("opts.selected.add('ok');opts.busy=true;render()")
        self.assertTrue(p.locator(".wm-select:checked").is_disabled())
        self.assertEqual(p.locator(".wm-edit:disabled").count(), 5)
        p.evaluate("opts.busy=false;opts.results.set('ok',{status:'success',message:'已入队'});render()")
        self.assertEqual(p.locator(".wm-select:enabled,.wm-select:checked").count(), 0)
        self.assertIn("已入队", p.locator(".wm-list").inner_text())
        p.evaluate("opts.canManage=opts.canDraft=opts.canEdit=false; opts.results.clear();render()")
        self.assertEqual(p.locator(".wm-select:enabled,.wm-confirm,.wm-edit").count(), 0)
        self.assertTrue(p.locator(".wm-toggle").first.is_enabled())

    def test_preserve_original_text_and_distinguish_topic_week_and_round(self):
        p = self.page
        row = p.locator('.wm-row[data-key="check"]')
        self.assertIn("分歧", row.inner_text())
        self.assertIn("待核金额", row.inner_text())
        row.locator(".wm-toggle").click()
        p.evaluate("render()")
        self.assertEqual(row.locator(".wm-opinion .wm-text").first.text_content(), RAW)
        self.assertEqual(row.locator("img,script,b").count(), 0)
        self.assertEqual(row.locator("a").get_attribute("href"), "https://talk.nervos.org/t/11")
        row.locator(".wm-history summary").click()
        p.evaluate("render()")
        self.assertIn("曾经的意见", row.inner_text())
        self.assertIn("回复 #2", row.inner_text())
        for text in ("上周意见", "另一项的意见", "第一轮意见"):
            self.assertNotIn(text, row.inner_text())
        old = p.locator('.wm-row[data-key="old"]')
        old.locator(".wm-toggle").click()
        self.assertIn("第一轮意见", old.inner_text())
        self.assertNotIn("$400", old.inner_text())
        self.assertEqual(p.evaluate("calls"), [])

    def test_prior_memo_is_collapsed_and_editable_without_hiding_current_work(self):
        p = self.page
        p.evaluate("""()=>{
          const pub={reply_week:'2026-12-02',floor:9,post_id:2020};
          Object.assign(week.rows[4], {prior_publication:pub,status:'此前已发布',memo:'旧记录'});
          Object.assign(week.rows[3], {prior_publication:pub}); // This week already has a draft.
          render();
        }""")
        active = p.locator('#weeklyTable > .wm-list')
        self.assertEqual(active.locator('.wm-row').count(), 4)
        self.assertIn('已起草', active.inner_text())
        self.assertNotIn('SeedSong', active.inner_text())
        archive = p.locator('.wm-prior')
        self.assertFalse(archive.evaluate('el=>el.open'))
        archive.locator('summary').click()
        self.assertEqual(archive.locator('.wm-select:enabled,.wm-confirm').count(), 0)
        self.assertEqual(archive.locator('.wm-state a').get_attribute('href'), 'https://talk.nervos.org/t/13/9')
        archive.locator('.wm-toggle').click()
        p.evaluate("render()")
        self.assertTrue(archive.locator('.wm-detail').is_visible())
        archive.locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-note').input_value(), '旧记录')
        self.assertIn('不会重复起草', p.locator('.wm-help').inner_text())
        p.locator('.wm-note').fill('补充备注')
        p.locator('.wm-save').click()
        p.wait_for_selector('.wm-dialog', state='detached')
        self.assertEqual(p.evaluate('calls[1][2].note'), '补充备注')
        p.evaluate("opts.canEdit=opts.canManage=false;week.week='2026-12-16';week.rows=week.rows.slice(-1);render()")
        self.assertFalse(archive.evaluate('el=>el.open'))
        self.assertEqual(archive.locator('.wm-edit').count(), 0)
        self.assertTrue(active.locator('.wm-empty').is_visible())

    def test_ai_preview_explicit_approval_and_amount(self):
        p = self.page
        p.locator(".wm-confirm").click()
        p.locator(".wm-save").click()
        self.assertIn("美元", p.locator('[role="alert"]').inner_text())
        p.locator(".wm-decision").select_option("有条件通过")
        p.locator(".wm-budget").fill("400")
        p.locator(".wm-budget").press("Enter")
        p.locator(".wm-suggest").click()
        self.assertIn("$500", p.locator(".wm-preview").inner_text())
        self.assertEqual(p.locator(".wm-preview b").count(), 0)
        self.assertEqual(p.locator(".wm-note").input_value(), "原始说明")
        p.locator(".wm-adopt").click()
        self.assertEqual(p.locator(".wm-note").input_value(), "核对预算 $500 <b>建议</b>")
        self.assertEqual(p.locator(".wm-budget").input_value(), "400")
        self.assertEqual(p.evaluate("calls"), [["dirty", True], ["suggest", "check"]])
        p.locator(".wm-note").fill("以 $400 为准")
        p.locator(".wm-save").click()
        p.wait_for_selector(".wm-dialog", state="detached")
        self.assertEqual(p.evaluate("calls.slice(-2)"), [
            ["confirm", "check", dict(decision="有条件通过", budget="400", note="以 $400 为准")], ["dirty", False]])

    def test_active_project_requires_feedback_and_retains_edits_on_failure(self):
        p = self.page
        p.evaluate("""()=>{
          opts.canSuggest=false;
          Object.assign(week.rows[1], {phase:'in_progress',note:''});
          opts.onConfirm=async()=>{throw Error('决议已更新')};
          render();
        }""")
        p.locator(".wm-confirm").click()
        self.assertEqual(p.locator(".wm-suggest,.wm-budget").count(), 0)
        self.assertEqual(p.locator(".wm-decision option").all_text_contents(), ["反馈", "完成"])
        p.locator(".wm-save").click()
        self.assertIn("进展反馈", p.locator('[role="alert"]').inner_text())
        p.locator(".wm-note").fill("本周进展正常")
        p.locator(".wm-save").click()
        self.assertIn("决议已更新", p.locator('[role="alert"]').inner_text())
        self.assertEqual(p.locator(".wm-note").input_value(), "本周进展正常")
        p.keyboard.press("Escape")
        p.wait_for_selector(".wm-dialog", state="detached")
        self.assertEqual(p.evaluate("calls"), [["dirty", True], ["dirty", False]])

    def test_close_during_ai_suggestion_and_confirm_pending_separately(self):
        p = self.page
        p.evaluate("""()=>{
          opts.onSuggest=()=>new Promise(resolve=>window.complete=resolve);
          Object.assign(week.rows[1], {key:'["topic","11","2"]', majority:'待定'});
          render();
        }""")
        p.locator(".wm-confirm").click()
        p.locator(".wm-suggest").click()
        self.assertTrue(p.locator(".wm-save").is_disabled())
        p.locator(".wm-cancel").click()
        p.wait_for_selector(".wm-dialog", state="detached")
        p.locator(".wm-confirm").click()
        p.evaluate("complete('上一弹窗的建议')")
        self.assertTrue(p.locator(".wm-preview").is_hidden())
        self.assertEqual(p.locator(".wm-note").input_value(), "原始说明")
        self.assertEqual(p.locator(".wm-decision option").all_text_contents(), ["待定"])
        p.locator(".wm-save").click()
        p.wait_for_selector(".wm-dialog", state="detached")
        self.assertEqual(p.evaluate("calls.slice(-2)"), [
            ["confirm", '["topic","11","2"]', dict(decision="待定", budget="", note="原始说明")], ["dirty", False]])

    def test_weekly_edit_cancel_and_failure_preserve_notes(self):
        p = self.page
        p.evaluate("opts.onEdit=async()=>{throw Error('条目已更新')};render()")
        p.locator('.wm-row[data-key="carry"] .wm-edit').click()
        self.assertEqual(p.locator('.wm-decision').input_value(), '')
        self.assertTrue(p.locator('.wm-main').evaluate("el=>el.readOnly"))
        p.locator('.wm-note').fill('原始意见不变')
        p.locator('.wm-save').click()
        self.assertIn('条目已更新', p.locator('.wm-dialog [role="alert"]').inner_text())
        self.assertEqual(p.locator('.wm-note').input_value(), '原始意见不变')
        for width in (320, 480, 800):
            p.set_viewport_size(dict(width=width, height=650))
            self.assertTrue(p.locator(".wm-dialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.locator('.wm-cancel').click()
        p.wait_for_selector(".wm-dialog", state="detached")
        self.assertEqual(p.evaluate('calls'), [['dirty', True], ['dirty', False]])

    def test_narrow_panel_long_title_and_text(self):
        p = self.page
        p.evaluate("week.rows[1].project='x'.repeat(500); render()")
        p.locator('.wm-row[data-key="check"] .wm-toggle').click()
        for width in (320, 480, 800, 1200):
            p.set_viewport_size(dict(width=width, height=800))
            self.assertTrue(p.evaluate("""() => [...document.querySelectorAll('.wm-list, .wm-grid, .wm-detail')]
                .every(e=>e.scrollWidth<=e.clientWidth)"""), width)
