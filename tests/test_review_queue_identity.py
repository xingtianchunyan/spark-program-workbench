"""Offline Chromium regressions for draft identity during asynchronous queue changes."""
import os
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit, parse_qs

STATIC = Path(__file__).resolve().parents[1] / 'spark_web' / 'static'


def draft(key, topic, category):
    return dict(id=key, title=f'Draft {key}', topic_id=str(topic), topic_bucket=category,
                reply_number=key, reply_week='2026-12-23', viewer_status='pending',
                draft_content=f'Body {key}', revision=f'r{key}', round_token=f't{key}', round_number=1,
                approvals=[], reviewers=[], comments=[], history=[], other_reviews=[])


A = draft(1, 101, 'pre_review')
B = draft(2, 202, 'in_progress')
C = draft(3, 101, 'pre_review')


class ReviewQueueIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Playwright required')
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get('SPARK_TEST_CHROMIUM', pw.chromium.executable_path)
        if not Path(exe).is_file():
            raise unittest.SkipTest('Chromium required')
        cls.browser = pw.chromium.launch(executable_path=exe, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.rows, self.posts, self.errors = [A], [], []
        ctx = self.browser.new_context(offline=True, service_workers='block')
        self.addCleanup(ctx.close)
        ctx.route('**/*', self.serve)
        p = self.p = ctx.new_page()
        p.set_default_timeout(15000)
        p.on('pageerror', lambda e: self.errors.append(str(e)))
        p.goto('https://workbench.invalid/')
        p.add_script_tag(path=STATIC / 'talk_brief.js')
        js = (STATIC / 'app.js').read_text('utf-8')
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        p.add_script_tag(path=STATIC / 'publication_work.js')
        p.evaluate("""async () => {
          state={session:{username:'tester',role:'operator'},records:[],meetings:[],board:{classified:{}}};
          miPreferPictureInPicture=false;
          await openReviewQueue();
        }""")
        self.assertEqual(p.evaluate('reviewDocument?.id'), 1)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.netloc != 'workbench.invalid':
            return route.abort()
        if url.path == '/':
            html = (STATIC / 'index.html').read_text('utf-8')
            return route.fulfill(body=re.sub(r'<script.*?</script>', '', html), content_type='text/html')
        if url.path == '/static/style.css':
            return route.fulfill(path=STATIC / 'style.css')
        if url.path == '/api/drafts/item':
            key = int(parse_qs(url.query)['id'][0])
            doc = next(d for d in self.rows if d['id'] == key)
            return route.fulfill(json=dict(doc, proposal=dict(posts=[dict(post_number=1, text=f'Proposal {key}')])))
        if route.request.method == 'POST' and url.path.startswith('/api/drafts'):
            body = route.request.post_data_json
            self.posts.append((url.path, body))
            if url.path == '/api/drafts/plan':
                updated = dict(A, publish_on=body['publish_on'])
                self.rows = [C, updated, B]
                return route.fulfill(json=updated)
            if url.path == '/api/drafts':
                self.rows.append(B)
                return route.fulfill(json=B)
            if url.path == '/api/drafts/reviewed':
                self.rows = [d for d in self.rows if d['id'] != body['id']]
                return route.fulfill(json={})
        return route.fulfill(json={'records': [], 'drafts': self.rows})

    def test_publication_reorder_keeps_exact_draft_link_popup_and_navigation(self):
        p = self.p
        p.fill('#publishOn', '2026-12-26')
        p.click('#publicationPlan button[type=submit]')
        p.wait_for_function("!reviewBusy&&reviewDocument?.publish_on==='2026-12-26'")
        self.assertEqual(p.evaluate('[reviewIndex,reviewList[reviewIndex]?.id,reviewDocument.id]'), [2, 1, 1])
        self.assertEqual(p.inner_text('#reviewCounter'), '3 / 3')
        self.assertTrue(p.is_disabled('#reviewNext'))
        self.assertTrue(p.is_enabled('#reviewPrev'))
        self.assertIn('/t/101', p.get_attribute('#reviewOpenOriginal', 'href'))
        p.click('[data-review-mode=proposal]')
        p.wait_for_function("document.querySelector('#reviewProposal').textContent.includes('Proposal 1')")
        with p.expect_popup() as child:
            p.click('#reviewFloat')
        popup = child.value
        popup.wait_for_selector('#miDetailBody[data-topic="101"]')
        self.assertIn('/t/101', popup.get_attribute('#miDetailTopic', 'href'))
        p.click('#reviewPrev')
        p.wait_for_function('reviewDocument?.id===3')
        self.assertEqual(p.input_value('#reviewDraft'), 'Body 3')
        p.click('#reviewMark')
        p.wait_for_function('!reviewBusy&&reviewDocument?.id===1')
        self.assertEqual(self.posts[-1][1]['id'], 3)

    def test_batch_import_reorders_and_preserves_dirty_editor(self):
        p = self.p
        p.click('#reviewEditMode')
        p.fill('#reviewDraft', 'Unsaved edits to 1')
        p.evaluate("""async()=>{
          manualImportItems=[{selected:true,title:'Beta',topic_url:'https://talk.nervos.org/t/202',content:'Body 2'}];
          await saveSelectedManualImports();
        }""")
        self.assertEqual(self.posts[-1][0], '/api/drafts')
        self.assertEqual(p.evaluate('[reviewIndex,reviewList[reviewIndex]?.id,reviewDocument.id,reviewDirty()]'),
                         [1, 1, 1, True])
        self.assertEqual(p.input_value('#reviewDraft'), 'Unsaved edits to 1')
        self.assertEqual(p.inner_text('#reviewCounter'), '2 / 2')

    def test_removed_item_keeps_local_text_and_ignores_late_proposal(self):
        p = self.p
        p.click('#reviewEditMode')
        p.fill('#reviewDraft', 'Keep me')
        p.evaluate("""()=>{
          const real=api;
          api=(path,...args)=>path==='/api/drafts/item?id=1'
            ?new Promise(resolve=>window.late=resolve):real(path,...args);
          reviewMode='proposal';window.waiting=loadReviewProposal();
        }""")
        self.rows = [B]
        p.evaluate('refreshReviewQueues()')
        p.evaluate("late({id:1,topic_id:'101',proposal:{posts:[{text:'stale'}]}});waiting")
        self.assertEqual(p.evaluate('[reviewDocument,reviewIndex,SparkEdits.hasUnsaved()]'), [None, -1, True])
        self.assertEqual(p.input_value('#reviewDraft'), 'Keep me')
        self.assertTrue(p.evaluate("reviewEditor().readOnly&&!reviewEditor().disabled"))
        self.assertEqual(p.text_content('#reviewProposal'), '')
        self.assertIsNone(p.get_attribute('#reviewOpenOriginal', 'href'))
        for selector in ('#reviewSave', '#reviewMark', '#reviewDelete', '#reviewApprove'):
            self.assertTrue(p.is_disabled(selector))
        p.once('dialog', lambda d: d.dismiss())
        p.click('#reviewNext')
        self.assertEqual(p.input_value('#reviewDraft'), 'Keep me')
        p.once('dialog', lambda d: d.accept())
        p.click('#reviewNext')
        p.wait_for_function('reviewDocument?.id===2')
        self.assertEqual(p.input_value('#reviewDraft'), 'Body 2')
        self.assertFalse(self.posts)

    def test_delayed_open_cannot_pull_user_back(self):
        p = self.p
        p.evaluate("""()=>{
          const real=api;
          api=(path,...args)=>path==='/api/drafts?work=1'
            ?new Promise(resolve=>window.finish=resolve):real(path,...args);
          window.waiting=openReviewQueue();
          switchView('overview');
        }""")
        p.evaluate('d=>{finish({drafts:[d]});return waiting}', B)
        self.assertTrue(p.is_visible('#view-overview'))
        self.assertEqual(p.evaluate('reviewList[0].id'), 1)

    def test_older_queue_reply_is_ignored_and_missing_target_never_uses_index_zero(self):
        p = self.p
        p.evaluate("""()=>{
          const real=api;
          api=(path,...args)=>new Promise(resolve=>window.finish=resolve);
          window.waiting=refreshReviewQueues();
          api=real;
        }""")
        self.rows = [A, B]
        p.evaluate('refreshReviewQueues()')
        p.evaluate('d=>{finish({drafts:[d]});return waiting}', C)
        self.assertEqual(p.evaluate('[reviewDocument.id,reviewList[reviewIndex].id,reviewIndex]'), [1, 1, 1])
        self.assertFalse(p.evaluate("selectReviewQueue('pending',0,3)"))
        self.assertIsNone(p.evaluate('reviewDocument'))
        self.assertEqual(p.input_value('#reviewDraft'), '')
        self.assertTrue(p.is_disabled('#reviewMark'))
        self.assertIn('重新选择', p.inner_text('#reviewEditStatus'))

    def test_inflight_item_survives_reorder_but_not_removal(self):
        p = self.p
        p.evaluate("""()=>{
          const real=api;
          api=(path,...args)=>path.startsWith('/api/drafts/item?')
            ?new Promise(resolve=>window.finish=resolve):real(path,...args);
          window.waiting=showReviewItem();
        }""")
        self.rows = [A, B]
        p.evaluate('refreshReviewQueues()')
        p.evaluate('d=>{finish(d);return waiting}', A)
        self.assertEqual(p.evaluate('[reviewDocument?.id,reviewList[reviewIndex]?.id,reviewIndex]'), [1, 1, 1])
        p.evaluate('()=>{window.waiting=showReviewItem()}')
        self.rows = [B]
        p.evaluate('refreshReviewQueues()')
        p.evaluate('d=>{finish(d);return waiting}', A)
        self.assertIsNone(p.evaluate('reviewDocument'))
        self.assertTrue(p.is_disabled('#reviewMark'))
