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
        p.add_script_tag(path=STATIC / "talk_brief.js")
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

    def test_corven_review_focus_and_newest_first_posts_with_separate_history(self):
        p = self.page
        p.set_default_timeout(8000)
        p.set_viewport_size(dict(width=360, height=780))
        p.evaluate("""() => {
          Object.assign(week.rows[0], {topic_id:'10807', phase:'in_progress', round:'4',
            status:'需回复', reason:'本周需讨论', decision:'', execution:{
              scene:'milestone', request_floor:'28', reason:'申请本期拨款',
              request_summary:'#28 旧版合并摘要', requests:[{floor:'28',summary:'不应重复'}],
              review_items:[
                {floor:'18',kind:'payment',status:'handled',summary:'第二笔款项',reply_floor:'19',
                 payment_floor:'22',resolution:'通过评审'},
                {floor:'28',kind:'payment',status:'open',summary:'请提前拨款'},
                {floor:'23',kind:'question',status:'acknowledged',reply_floor:'24',resolution:'待定论',summary:'计算方式？'},
                {floor:'7',kind:'review',status:'waiting',reply_floor:8,resolution:'待补充说明',summary:'验收'},
                {floor:'44',kind:'progress',status:'reference',
                 summary:'调查问卷 through the event-specific sign-up link (?cohort=<event>). · I would welcome feedback on the survey draft before the event.'},
                {floor:45,kind:'question',status:'open',summary:'Any update? <img src=x>'},
                {floor:'36',kind:'supplement',status:'open',origin_floor:'28',summary:'补件'},
                {floor:'19/x',kind:'question',status:'open',summary:'无效楼层'},
                {floor:'46',topic_id:'9999',kind:'review',status:'open',summary:'其他主题'},
                {floor:'45',kind:'question',status:'open',summary:'重复楼层'}
              ]}});
          render();
        }""")
        p.locator('.wm-row[data-key="ok"] .wm-toggle').click()
        card = p.locator('.execution-card')
        focus = card.locator('.execution-focus')
        self.assertIn('拨款申请', focus.inner_text())
        self.assertIn('申请本期拨款', focus.inner_text())
        self.assertNotIn('本周需讨论', focus.inner_text())
        self.assertEqual(focus.locator('a').get_attribute('href'), 'https://talk.nervos.org/t/10807/28')
        active = card.locator('[data-section="active"]')
        links = active.locator('.execution-post-heading > a:first-child')
        self.assertEqual(links.evaluate_all('a=>a.map(x=>x.href.split("/").pop())'),
                         ['45', '36', '28', '23', '7'])
        for label in ('追问', '补充材料', '原帖 #28', '待处理', '已阶段回复', '等补充', '评审申请'):
            self.assertIn(label, active.inner_text())
        self.assertEqual(card.locator('img').count(), 0)
        self.assertEqual(card.text_content().count('请提前拨款'), 1)
        for text in ('无效楼层', '不应重复', '旧版合并摘要', '重复楼层', '其他主题'):
            self.assertNotIn(text, card.text_content())
        self.assertNotIn('第二笔款项', card.inner_text())
        self.assertNotIn('调查问卷', card.inner_text())
        handled = card.locator('[data-section="handled"]')
        handled.locator('summary').click()
        self.assertIn('通过评审', handled.inner_text())
        self.assertEqual(handled.locator('a').evaluate_all('a=>a.map(x=>x.href.split("/").pop())'),
                         ['18', '19', '22'])
        self.assertTrue(card.evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
        p.evaluate('render()')
        self.assertIn('第二笔款项', card.inner_text())
        self.assertNotIn('调查问卷', card.inner_text())
        card.locator('[data-section="reference"] summary').click()
        self.assertIn('调查问卷', card.inner_text())
        self.assertIn('(?cohort=<event>)', card.inner_text())

    def test_legacy_excerpts_and_ordinary_progress_remain_readable(self):
        p = self.page
        p.evaluate(r"""() => {
          const old = {request_floor:'44',request_summary:'#44 调查问卷\n#28 拨款\n#45 追问',
            requests:[{floor:'44',scene:'milestone',summary:'调查问卷'}]};
          const normal = {request_floor:'13',reason:'普通进展',review_items:[
            {floor:'13',kind:'progress',status:'reference',summary:'本周进展'},
            {floor:'8',kind:'progress',status:'reference',summary:'较早进展'}]};
          document.body.replaceChildren(MinutesTable.reviewCard(old, '10807'),
                                        MinutesTable.reviewCard(normal, '10807'));
        }""")
        old, normal = p.locator('.execution-card').all()
        self.assertEqual(old.locator('.execution-excerpt').all_text_contents(), ['追问', '调查问卷', '拨款'])
        self.assertNotIn('拨款申请', old.inner_text())
        self.assertIn('本周进展', normal.inner_text())
        self.assertNotIn('较早进展', normal.inner_text())
        self.assertNotIn('待处理', normal.inner_text())

    def test_evidence_sections_match_in_weekly_detail_and_editor(self):
        p = self.page
        p.set_default_timeout(8000)
        p.set_viewport_size(dict(width=360, height=780))
        topic = 'https://talk.nervos.org/t/10997'
        info = dict(
            scene='milestone', scenes={'milestone': ['通过评审']}, request_floor='19',
            primary_summary='改进 RPC 和界面', grant_usd='1000', grant_ckb='679348',
            paid_ckb='169838', reserved_ckb=0, grant_source=topic + '/2',
            review_items=[
                dict(floor='7', kind='progress', status='reference', summary='M2 里程碑已完成'),
                dict(floor='15', kind='question', status='open', summary='邀请用户反馈'),
                dict(floor='19', kind='supplement', status='open', summary='改进 RPC 和界面')],
            checklist='测试铸造时间', follow_up='继续跟进使用反馈',
            evidence='\n'.join([
                '#2 委员会立项公告 · 1000 USD / 679348 CKB',
                '#4 链上收款输出 · 135870 CKB', '#6 链上收款输出 · 33968 CKB',
                '#2 委员会范围调整，待核对 · 确认预算', '#1 原提案，须核对最终约定 · 四个里程碑',
                '#7 申请人提交，待核验 · https://demo.invalid/',
                '#15 申请人提交，待核验 · https://demo.invalid/',
                '#19 申请人提交，待核验 · 改进 RPC 和界面',
                '仓库 · https://github.com/owner/seedsong']))
        p.evaluate("""info=>{
          Object.assign(week.rows[0], {topic_id:'10997', project:'Seedsong', phase:'in_progress',
            source:'pending', execution:info, decision:''});
          render();
        }""", info)
        row = p.locator('.wm-row[data-key="ok"]')
        row.locator('.wm-toggle').click()
        card = row.locator('.execution-card details[data-section=evidence]')
        self.assertFalse(card.evaluate('node=>node.open'))
        card.locator('summary').click()
        expected = [topic + '/' + n for n in ('2','6','4','19','15','7','1')]
        self.assertTrue(card.evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
        p.evaluate('render()')
        self.assertTrue(card.evaluate('node=>node.open'))
        row.locator('.wm-edit').click()
        p.locator('.wm-decision').select_option('通过评审')
        summary = p.locator('.wm-request-summary')
        summary.fill('保留手填申请')
        editor = p.locator('.wm-dialog details[data-section=evidence]')
        editor.locator('summary').click()
        for details in (card, editor):
            self.assertEqual(details.locator('[data-evidence-section] > h4').all_text_contents(),
                             ['资金与批准依据', '申请人提交材料', '原提案与跟进要求'])
            self.assertEqual(details.locator('a[href^="https://talk.nervos.org/t/"]').evaluate_all(
                'nodes=>nodes.map(n=>n.href)'), expected)
            funds = details.locator('[data-evidence-section=funds]').inner_text()
            for item in ('1000 USD', '679348 CKB', '实付 169838 CKB', '已批未付 0 CKB',
                         '立项通知', '135870 CKB', '33968 CKB', '链上收款输出'):
                self.assertIn(item, funds)
            self.assertNotIn('待核材料', funds)
            self.assertIn('收款输出合计与实付一致', funds)
            materials = details.locator('[data-evidence-section=materials]').inner_text()
            for item in ('M2 里程碑已完成', '邀请用户反馈', '改进 RPC 和界面'):
                self.assertIn(item, materials)
            originals = details.locator('[data-evidence-section=originals]')
            for item in ('四个里程碑', '测试铸造时间', '继续跟进使用反馈'):
                self.assertIn(item, originals.inner_text())
            self.assertEqual(originals.locator('a[href^="https://github.com/"]').get_attribute('href'),
                             'https://github.com/owner/seedsong')
        self.assertEqual(summary.input_value(), '保留手填申请')
        self.assertEqual(p.locator('.wm-request-floor').input_value(), '19')
        self.assertEqual(p.locator('.wm-paid-ckb').input_value(), '169838')
        self.assertEqual(p.locator('.wm-reserved-ckb').input_value(), '0')
        self.assertEqual(p.evaluate('week.rows[0].execution'), info)

    def test_evidence_without_posts_preserves_final_receipt_and_hides_empty_sections(self):
        p = self.page
        p.evaluate("""() => {
          const settled={review_scene:'final', decision:'通过并结项', grant_usd:'700',
            grant_ckb:'697634', paid_ckb:'139527', reserved_ckb:0,
            settlement_receipt:{amount:'558107',tx_hash:'0x'+'a'.repeat(64)}};
          document.body.replaceChildren(MinutesTable.reviewCard(settled,'10644'),
                                        MinutesTable.reviewCard({follow_up:'补发清单'},'100'));
        }""")
        settled, notes = p.locator('.execution-card details[data-section=evidence]').all()
        self.assertEqual(settled.locator('h4').all_text_contents(), ['资金与批准依据'])
        for text in ('尾款前实付 139527 CKB', '本次实付 558107 CKB', '已批未付 0 CKB'):
            self.assertIn(text, settled.text_content())
        self.assertNotIn('0x', settled.text_content())
        self.assertEqual(notes.locator('h4').all_text_contents(), ['原提案与跟进要求'])
        self.assertIn('补发清单', notes.text_content())

    def test_new_resolution_uses_only_primary_summary_and_edits_keep_the_saved_text(self):
        p = self.page
        p.set_default_timeout(8000)
        p.evaluate("""() => {
          Object.assign(week.rows[0], {phase:'in_progress', source:'pending', decision:'',
            execution:{scene:'milestone',scenes:{milestone:['通过评审']},choices:['通过评审'],review_items:[],
              request_floor:'28',primary_summary:'本期拨款',request_summary:'合并多楼的兼容摘要'}});
          render();
        }""")
        row = p.locator('.wm-row[data-key="ok"]')
        row.locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-request-summary').input_value(), '本期拨款')
        p.keyboard.press('Escape')
        p.locator('.wm-dialog').wait_for(state='detached')
        p.evaluate("""Object.assign(week.rows[0],{review_scene:'milestone',decision:'通过评审',
          request_floor:'18',request_summary:'人工核对的原申请'});render()""")
        row.locator('.wm-toggle').click()
        self.assertIn('人工核对的原申请', row.locator('.wm-detail').inner_text())
        self.assertIn('本期拨款', row.locator('.execution-card').inner_text())
        row.locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-request-floor').input_value(), '18')
        self.assertEqual(p.locator('.wm-request-summary').input_value(), '人工核对的原申请')

    def test_pending_timeout_confirmation_is_an_explicit_non_funding_choice(self):
        p = self.page
        p.set_default_timeout(12000)
        p.evaluate("""Object.assign(week.rows[1], {majority:'', pending_timeout:'checked',
          can_close_timeout:true, timeout_hint:'委员会要求 #2，超过两个月', reason:'请核对'});render()""")
        p.locator(".wm-confirm").click()
        self.assertEqual(p.locator(".wm-decision").input_value(), "")
        p.locator(".wm-decision").select_option("因超时关停")
        self.assertIn("委员会要求 #2", p.locator(".wm-dialog").inner_text())
        self.assertFalse(p.locator(".wm-budget").is_visible())
        self.assertFalse(p.locator(".wm-resubmission").is_visible())
        self.assertIn("关闭本次申请", p.locator(".wm-note").input_value())
        p.locator(".wm-save").click()
        p.locator(".wm-dialog").wait_for(state="detached")
        fields = p.evaluate("calls.find(x=>x[0]==='confirm')[2]")
        self.assertEqual(fields["decision"], "因超时关停")
        self.assertEqual(fields["budget"], "")
        self.assertNotIn("resubmission", fields)

    def test_rejection_permission_defaults_in_confirmation_and_resets_on_change(self):
        p = self.page
        p.evaluate("Object.assign(week.rows[1], {majority:'拒绝', note:'欢迎重提'});render()")
        p.locator(".wm-confirm").click()
        choice = p.locator(".wm-resubmission")
        self.assertEqual(choice.input_value(), "unspecified")
        choice.select_option("deny")
        p.locator(".wm-save").click()
        p.locator(".wm-dialog").wait_for(state="detached")
        self.assertEqual(p.evaluate("calls[1][2].resubmission"), "deny")
        p.evaluate("""Object.assign(week.rows[1], {source:'manual', meeting_id:'m', decision:'拒绝',
                     resubmission:'allow', confirmable:false}); render()""")
        row = p.locator('.wm-row[data-key="check"]')
        self.assertIn("允许邀请重提", row.inner_text())
        row.locator(".wm-edit").click()
        self.assertEqual(choice.input_value(), "allow")
        p.locator(".wm-decision").select_option("待定")
        self.assertTrue(choice.is_hidden())
        p.locator(".wm-decision").select_option("拒绝")
        self.assertEqual(choice.input_value(), "unspecified")
        p.locator(".wm-save").click()
        p.locator(".wm-dialog").wait_for(state="detached")
        self.assertEqual(p.evaluate("calls.at(-2)[2].resubmission"), "unspecified")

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

    def test_active_project_requires_choice_and_retains_edits_on_failure(self):
        p = self.page
        p.evaluate("""()=>{
          opts.canSuggest=false;
          Object.assign(week.rows[1], {phase:'in_progress',note:''});
          opts.onConfirm=async()=>{throw Error('决议已更新')};
          render();
        }""")
        p.locator(".wm-confirm").click()
        self.assertEqual(p.locator(".wm-suggest,.wm-budget:visible").count(), 0)
        self.assertEqual(p.locator(".wm-decision option:enabled").all_text_contents(),
                         ["通过评审", "同意拨款", "完成", "提醒更新", "暂无沟通"])
        self.assertEqual(p.locator(".wm-decision").input_value(), "")
        p.locator(".wm-save").click()
        self.assertIn("请选择", p.locator('[role="alert"]').inner_text())
        p.locator(".wm-decision").select_option("通过评审")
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
        self.assertEqual(p.locator(".wm-decision option").all_text_contents(), ["待定", "暂无沟通"])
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

    def test_staged_edits_keep_legacy_values_but_limit_new_decisions_by_phase(self):
        p = self.page
        approvals = ['通过', '有条件通过', '待定', '拒绝']
        execution = ['通过评审', '未通过评审', '提醒更新', '同意拨款', '暂无沟通', '完成', '关闭']
        for phase, choices in [('pre_review', approvals), ('pending', approvals + ['因超时关停', '暂无沟通']),
                               ('in_progress', execution)]:
            p.evaluate("""phase=>{MinutesTable.editResolution({weekly_phase:phase,project:'Import'},
                        {onSave:fields=>calls.push(fields)})}""", phase)
            self.assertEqual(p.locator('.wm-decision').input_value(), '')
            self.assertEqual(p.locator('.wm-decision option').all_text_contents(), ['未决'] + choices)
            p.locator('.wm-cancel').click()
            p.locator('.wm-dialog').wait_for(state='detached')
        p.evaluate("week.rows[3].phase='in_progress';render()")
        p.locator('.wm-row[data-key="edit"] .wm-edit').click()
        self.assertEqual(p.locator('.wm-decision').input_value(), '反馈')
        p.locator('.wm-note').fill('历史补充')
        p.locator('.wm-save').click()
        self.assertEqual(p.evaluate('calls[1][2].decision'), '反馈')

    def test_no_majority_interim_separate_from_manual_edit_and_reopened_memo(self):
        p = self.page
        p.evaluate("""Object.assign(week.rows[1], {phase:'in_progress', majority:'', needs_reply:true,
                      status:'待定论 · 需回复', note:''}); render()""")
        row = p.locator('.wm-row[data-key="check"]')
        self.assertTrue(row.locator('.wm-select').is_disabled())
        self.assertIn('待定论 · 需回复', row.inner_text())
        row.locator('.wm-confirm').click()
        self.assertEqual(p.locator('.wm-suggest').count(), 0)
        self.assertEqual(p.locator('.wm-decision optgroup').get_attribute('label'), '阶段性回复')
        self.assertEqual(p.locator('.wm-decision option:enabled').all_text_contents(),
                         ['提醒更新', '暂无沟通', '待定论 · 需回复'])
        p.locator('.wm-note').fill('个人意见不得转入待定论')
        p.locator('.wm-decision').select_option('待定论')
        self.assertTrue(p.locator('.wm-note').is_hidden())
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertEqual(p.evaluate('calls[1]'), ['confirm', 'check', dict(decision='待定论', budget='', note='')])
        p.evaluate("Object.assign(week.rows[1],{reopen_required:true,status:'需重新评审'});render()")
        self.assertEqual(row.locator('.wm-confirm').count(), 0)
        row.locator('.wm-edit').click()
        self.assertTrue(p.locator('.wm-decision').is_disabled())
        p.locator('.wm-note').fill('等待新版')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        fields = p.evaluate('calls.at(-2)[2]')
        self.assertEqual((fields['decision'], fields['note']), ('', '等待新版'))
        self.assertNotIn('memo_only', fields)

    def test_failed_assessment_requires_explanation_and_no_disbursement(self):
        p = self.page
        p.evaluate("Object.assign(week.rows[1],{phase:'in_progress',majority:'拒绝',note:''});render()")
        p.locator('.wm-confirm').click()
        self.assertEqual(p.locator('.wm-decision option:enabled').all_text_contents(),
                         ['未通过评审', '关闭', '提醒更新', '暂无沟通'])
        p.locator('.wm-decision').select_option('未通过评审')
        p.locator('.wm-save').click()
        self.assertIn('公开原因', p.locator('[role="alert"]').inner_text())
        self.assertFalse(p.locator('.wm-budget').is_visible())
        p.locator('.wm-note').fill('缺少测试结果')
        p.locator('.wm-save').click()
        self.assertEqual(p.evaluate('calls[1][2]'), dict(decision='未通过评审', budget='', note='缺少测试结果'))

    def test_disbursement_value_format_and_changing_mind(self):
        p = self.page
        for valid in ['40%', '99.99％', '100%', '400', '$400', '400.04 USD', 'USD 20']:
            self.assertTrue(p.evaluate('MinutesTable.validFunding', valid), valid)
        for invalid in ['0', '0%', '100.01%', '$-40', '40.888', '40% USD', '拨款 400', '']:
            self.assertFalse(p.evaluate('MinutesTable.validFunding', invalid), invalid)
        p.evaluate("Object.assign(week.rows[1],{phase:'in_progress',note:''});render()")
        p.locator('.wm-confirm').click()
        p.locator('.wm-decision').select_option('通过评审')
        self.assertFalse(p.locator('.wm-also-pay').is_checked())
        p.locator('.wm-also-pay').check()
        p.locator('.wm-budget').fill('101%')
        p.locator('.wm-save').click()
        self.assertIn('100%', p.locator('[role="alert"]').inner_text())
        p.locator('.wm-budget').fill('400 USD')
        p.locator('.wm-also-pay').uncheck()
        self.assertFalse(p.locator('.wm-budget').is_visible())
        p.locator('.wm-save').click()
        self.assertEqual(p.evaluate('calls[1][2]'), dict(decision='通过评审', budget='', note=''))

    def test_switching_a_staged_grant_never_authorizes_reuse_of_its_amount(self):
        p = self.page
        for phase, choice in [('pending', '暂无沟通'), ('', '通过评审'), ('', '同意拨款')]:
            p.evaluate("""phase=>{MinutesTable.editResolution({weekly_phase:phase, project:'Import',
                        decision:'通过', budget:'400'}, {onSave:fields=>calls.push(fields)})}""", phase)
            p.locator('.wm-decision').select_option(choice)
            if choice == '同意拨款':
                self.assertEqual(p.locator('.wm-budget').input_value(), '')
                p.locator('.wm-budget').fill('40%')
            else:
                self.assertTrue(p.locator('.wm-budget').is_hidden())
            p.locator('.wm-save').click()
            p.locator('.wm-dialog').wait_for(state='detached')
        self.assertEqual(p.evaluate('calls.map(row=>row.budget)'), ['', '', '40%'])
