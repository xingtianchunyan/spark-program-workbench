"""Exercise the existing project dialog without any external connections."""
import unittest
import test_committee_tasks_frontend as ui


class ProjectDetail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.CommitteeWeb.doClassCleanups)
        ui.CommitteeWeb.setUpClass()

    def setUp(self):
        web = self.web = ui.CommitteeWeb()
        self.addCleanup(web.doCleanups)
        web.setUp()
        self.addCleanup(web.tearDown)
        p = self.page = web.p
        p.add_script_tag(path=ui.ROOT / 'project_lifecycle.js')
        web.responses['/api/projects/lifecycle'] = dict(
            topic_id='11308', stage='在研', warnings=[], contact=dict(source_floors=[1]),
            forum=dict(complete=False), events=[
                dict(id='a', title='原意见', kind='opinion', detail='<svg onload="bad()">', related=['b']),
                dict(id='b', title='结项申请', kind='post', floor=23, url='javascript:bad()',
                     at='2026-12-29T04:55:00Z')])
        self.open('11308')
        self.box = p.locator('#trackingDetailBody > details').filter(has_text='项目时间线')

    def open(self, topic):
        self.page.evaluate("id=>openTrackingDetail({topic_id:id,name:'Spark',stages:[]})", topic)

    def test_read_and_links(self):
        p = self.page
        self.assertNotIn('/api/projects/lifecycle', self.web.urls)
        self.box.locator('summary').click()
        self.box.get_by_text('原意见', exact=False).wait_for()
        self.assertIn('12:55', self.box.inner_text())
        self.assertIn('不完整', self.box.inner_text())
        self.assertIn('线索待核实', self.box.inner_text())
        self.box.locator('select').select_option(index=2)
        self.box.locator('summary').filter(has_text='原意见').click()
        self.assertEqual(self.box.locator('svg').count(), 0)
        self.box.get_by_role('button', name='关联 · 结项申请').click()
        self.assertEqual(self.box.locator('a').get_attribute('href'), 'https://talk.nervos.org/t/11308/23')
        self.assertEqual(p.evaluate('document.activeElement.tagName'), 'SUMMARY')

    def test_board_without_tracking_row(self):
        p = self.page
        p.evaluate("""()=>{
            document.getElementById('trackingDetail').close();
            boardBucket='pending';
            state.board.classified.pending=[{id:11308,title:'CellCat'}];
            renderBoard();
            document.querySelector('#boardGrid .actions .secondary').click();
        }""")
        self.box.get_by_text('原意见', exact=False).wait_for()
        self.assertIn('CellCat', p.locator('#trackingDetailName').inner_text())
        self.assertTrue(self.box.is_visible())

    def test_wrong_project_and_guest(self):
        self.open('10644')
        self.box.locator('summary').click()
        self.box.get_by_text('无法核对', exact=False).wait_for()
        self.assertNotIn('原意见', self.box.inner_text())
        self.page.evaluate("state.session.role='guest'")
        self.open('11308')
        self.assertEqual(self.box.count(), 0)

    def test_old_response_is_discarded(self):
        p = self.page
        p.evaluate("()=>{api=()=>new Promise(resolve=>window.finish=resolve)}")
        self.box.locator('summary').click()
        p.wait_for_function("!!window.finish")
        self.open('10644')
        p.evaluate("d=>window.finish(d)", self.web.responses['/api/projects/lifecycle'])
        self.assertNotIn('原意见', self.box.text_content())
