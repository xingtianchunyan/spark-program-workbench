"""Acceptance of preview-before-replace, complete minutes and explicit source selection."""
import json
import unittest
from unittest.mock import patch

import test_payment_switch_ui as editor
import test_panel_meeting_guard as panel
import test_unified_minutes_api as minutes
from spark_web import server

PARSE = '/api/meetings/parse'


class MinutesCoverage(unittest.TestCase):
    def setUp(self):
        self.f = f = minutes.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(server.legacy,'ai_credentials', return_value=('kimi','demo','')))
        self.provider = self.enterContext(patch.object(server,'_call_ai',return_value=(json.dumps(dict(resolutions=[])),None)))
        self.text = '火'*7999+'🌍尾'

    def test_ai_does_not_silently_omit_tail(self):
        for extra in ({},dict(allow_partial='true'),dict(allow_partial=1)):
            status, data = self.f.call(PARSE,dict(mode='ai',text=self.text,**extra))
            self.assertEqual(status,400,data)
            self.assertIn('8001',data['error'])
        self.provider.assert_not_called()

    def test_explicit_partial_and_exact_boundary(self):
        for text,partial in ((self.text,True),(self.text[:-1],False)):
            status,data=self.f.call(PARSE,dict(mode='ai',text=text,allow_partial=partial))
            self.assertEqual(status,200,data)
            self.assertEqual((data['truncated'],data['total_chars'],data['read_chars']),(partial,len(text),8000))
            prompt=self.provider.call_args.args[3]
            self.assertIn('🌍',prompt)
            self.assertNotIn('🌍尾',prompt)

    def test_regex_gets_the_complete_text(self):
        with patch.object(server.legacy,'parse_meeting_text',return_value={}) as read:
            status,data=self.f.call(PARSE,dict(mode='regex',text=self.text))
        read.assert_called_once_with(self.text)
        self.assertEqual((status,data['truncated'],data['read_chars']),(200,False,8001))
        self.provider.assert_not_called()


class SearchScope(unittest.TestCase):
    def setUp(self):
        self.f=f=panel.PanelMeetingTests()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def test_query_only_bound_committee(self):
        uri='/api/knowledge/ecosystem?query=CKB'
        with patch('spark_web.mcp_tools.ecosystem',create=True,return_value=dict(references_only=True,items=[])) as find:
            self.assertIn(self.f.app.call(uri,token='absent')[0],(401,403))
            for bad in ['&offset=-1','&offset=abc','&query=abc','x'*130]:
                self.assertEqual(self.f.app.call(uri+bad,token=self.f.token)[0],400)
            find.assert_not_called()
            code,data=self.f.app.call(uri,token=self.f.token)
            self.assertEqual(code,200,data)
            self.assertEqual(find.call_args.args[1],{'member':'hanssen'})
            self.assertEqual(data['member'],'hanssen')


class WritingReviewUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(editor.PaymentSwitchUI.doClassCleanups)
        editor.PaymentSwitchUI.setUpClass()

    def setUp(self):
        self.fixture=base=editor.PaymentSwitchUI()
        self.addCleanup(base.doCleanups)
        base.setUp()
        self.p=p=base.page
        self.errors=[]
        p.on('pageerror',lambda e:self.errors.append(str(e)))
        p.add_script_tag(path=editor.STATIC/'writing_review.js')
        p.evaluate("""() => {
            state.session.committee_member=true;state.session.forum_username='hanssen';
            WritingReview.bindSession();
            api=async()=>({content:'<img src=bad> $400 https://b.invalid'});
            window.calls=[];
            SparkEdits.sync=()=>{};
        }""")
        self.original='Grant $500 https://a.invalid'
        self.out=base.output
        self.out.fill(self.original)

    def tearDown(self):
        self.assertEqual(self.errors,[])

    def preview(self):
        self.p.click('#translateDraft')
        self.p.locator('#translationPreview').wait_for()

    def test_change_marking_cancel_then_explicit_overwrite(self):
        p=self.p
        self.preview()
        self.assertEqual(self.out.input_value(),self.original)
        self.assertEqual(p.locator('#translationPreview img').count(),0)
        self.assertEqual(p.locator('#translationPreview mark').count(),4)
        p.click('#translationPreview button:text("保留原文")')
        self.assertEqual(self.out.input_value(),self.original)
        self.preview()
        p.click('#translationPreview button.primary')
        self.assertEqual(self.out.input_value(),'<img src=bad> $400 https://b.invalid')

    def test_change_during_preview_blocks_replace(self):
        self.preview()
        self.p.evaluate("document.querySelector('#draftOutput').value='corrected locally'")
        self.p.click('#translationPreview button.primary')
        self.assertEqual(self.out.input_value(),'corrected locally')
        self.assertTrue(self.p.locator('#translationPreview button.primary').is_disabled())
        self.p.keyboard.press('Escape')

    def test_ai_notes_are_side_material_and_stale_after_manual_edit(self):
        p=self.p
        p.evaluate("""showDraftContext({evidence_review:{needs_review:true,rows:[{label:'金额',status:'待人工核对',
            source_ids:['N1'],detail:'<img src=bad>'}]}})""")
        self.assertIn('N1',p.inner_text('#draftContextContent'))
        self.assertEqual(p.locator('#draftContextContent img').count(),0)
        self.assertEqual(self.out.input_value(),self.original)
        self.out.fill('edited')
        self.assertIn('不再适用',p.inner_text('.writing-evidence'))

    def test_preview_never_opens_after_leaving_and_returning(self):
        p=self.p
        p.evaluate("""async () => {
          api=path=>path==='/api/ai/translate'?new Promise(resolve=>window.done=resolve):{weeks:[]};
          const waiting=$('#translateDraft').onclick();
          switchView('board'); switchView('draft');
          done({content:'late'});
          await waiting;
        }""")
        self.assertEqual(self.out.input_value(),self.original)
        self.assertEqual(p.locator('#translationPreview').count(),0)

    def test_manual_save_does_not_pull_reader_back_to_review(self):
        p=self.p
        p.evaluate("""async () => {
          $('#manualDraftDialog').showModal();
          $('#manualDraftUrl').value='https://talk.nervos.org/t/118';
          $('#manualDraftContent').value='manual';
          api=()=>new Promise(resolve=>window.finishSaving=resolve);
          const saved=$('#manualDraftSave').onclick();
          switchView('board');
          finishSaving({id:2});
          await saved;
        }""")
        self.assertEqual(p.evaluate("$('.view.active').id"),'view-board')
        self.assertEqual(p.input_value('#manualDraftContent'),'manual')

    def test_partial_import_requires_opt_in_each_time_text_changes(self):
        p=self.p
        p.evaluate("""() => {
          api=async(path,r)=>{calls.push(JSON.parse(r.body));return {parsed:{resolutions:[]},truncated:true}};
          openMeetingDialog()
        }""")
        raw=p.locator('#importMeetingRaw')
        raw.fill('🌍'*8000)
        self.assertTrue(p.locator('#parseAi').is_enabled())
        raw.fill('🌍'*8000+'尾')
        self.assertIn('8001',p.inner_text('#importCoverage'))
        self.assertTrue(p.locator('#parseAi').is_disabled())
        self.assertTrue(p.locator('#parseRegex').is_enabled())
        p.check('#acceptPartialImport')
        p.click('#parseAi')
        self.assertTrue(p.evaluate('calls[0].allow_partial'))
        self.assertTrue(p.is_visible('#importPreview'))
        raw.fill('x'*8002)
        self.assertTrue(p.is_hidden('#importPreview'))
        self.assertFalse(p.is_checked('#acceptPartialImport'))

    def test_candidate_only_search_never_changes_topic_or_interprets_html(self):
        p=self.p
        before=self.fixture.url.input_value()
        p.evaluate("""async () => {
          api=async()=>({references_only:true,total:1,member:'hanssen',items:[
           {topic_id:'11212',title:'<b>project</b>',source:'Nervos Talk',match:'别名',link:'https://wrong.invalid'}]});
          $('#ecoQuery').value='spark';
          $('#ecoForm').requestSubmit();
        }""")
        self.assertEqual(p.locator('#ecoResults b').count(),0)
        self.assertEqual(p.get_attribute('#ecoResults a','href'),'https://talk.nervos.org/t/11212')
        self.assertEqual(self.fixture.url.input_value(),before)
        self.assertIn('别名',p.text_content('#ecoResults'))
