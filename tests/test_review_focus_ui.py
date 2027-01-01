"""Offline browser verification of actual workbench follow and pause handling."""
import unittest
from urllib.parse import urlsplit, parse_qs

import test_talk_follow_ui as popup


class FocusWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(popup.TalkPopup.doClassCleanups)
        popup.TalkPopup.setUpClass()

    def setUp(self):
        self.panel = panel = popup.TalkPopup()
        self.addCleanup(panel.doCleanups)
        panel.setUp()
        self.p, self.child = panel.main, panel.popup
        self.focus = self.child.locator('.mi-focus-summary')
        self.version = 'a'
        self.p.route("**/api/meeting-items/focus?*", self.focus_request)
        self.p.add_script_tag(path=popup.live.STATIC / 'review_focus.js')
        self.p.evaluate("SparkReviewFocus.attach('11308','2026-12-23')")
        self.focus.filter(has_text='#23').wait_for()

    def focus_request(self, route):
        data = parse_qs(urlsplit(route.request.url).query)
        floor = int(data.get('floor', ['23'])[0])
        route.fulfill(json=dict(schema='spark.review.focus.v1', topic_id=data['topic_id'][0],
                                week=data['week'][0], subject=data.get('subject', ['primary'])[0],
                                floor=floor, basis_floor=23, version=self.version * 64,
                                subjects=[dict(floor=23, label='最终交付评审')]))

    def test_floor_and_edit_never_replace_local_input(self):
        editor = self.child.locator('.mi-own-opinion')
        editor.fill('保持我的意见')
        self.assertIn('旧扩展', self.focus.inner_text())
        self.panel.bridge(type='available', kind='review-panel', version='2.11.0', windowScoped=True)
        self.panel.topic(floor='20')
        self.focus.filter(has_text='采用依据 #23').wait_for()
        self.assertNotIn('旧扩展', self.focus.inner_text())
        self.version = 'b'
        self.p.evaluate("SparkReviewFocus.schedule()")
        self.focus.filter(has_text='保留输入').wait_for()
        self.panel.topic("10644", "30")
        self.child.locator('#miFollowStatus').filter(has_text='未提交').wait_for()
        self.assertEqual(editor.input_value(), '保持我的意见')
        self.assertEqual(self.child.locator('#miDetailBody').get_attribute('data-topic'), '11308')

    def test_stale_reply_and_invalid_coordinates_are_discarded(self):
        p = self.p
        p.evaluate("""()=>{
          const original=api;
          api=(path,options)=>path.includes('focus?')&&path.includes('floor=20')?
            new Promise(resolve=>window.lateFocus=resolve):original(path,options);
        }""")
        self.panel.topic(floor='20')
        p.wait_for_function('!!window.lateFocus')
        self.panel.topic(floor='22')
        self.focus.filter(has_text='#22').wait_for()
        p.evaluate("""()=>lateFocus({schema:'spark.review.focus.v1',topic_id:'11308',week:'2026-12-23',
                    subject:'primary',floor:20,version:'late'})""")
        self.panel.topic("000", "1")
        self.panel.topic("10644", "0")
        p.evaluate("window.dispatchEvent(new Event('online'))")
        p.wait_for_function("fixture.sent.some(m=>m.type==='hello')")
        self.assertIn('#22', self.focus.inner_text())
        self.assertNotIn('late', self.focus.get_attribute('data-version'))

    def test_no_extension_directs_host_to_request_floor(self):
        ui = self.panel.ui
        ui.queue[0]['focus_floor'] = 23
        ui.start()
        self.p.evaluate("miFollowAvailable=false")
        url = 'https://talk.nervos.org/t/11308/23'
        self.p.context.route("https://talk.nervos.org/**", lambda route: route.fulfill(body="offline"))
        with self.p.context.expect_page() as page:
            self.p.locator('#liveEnter').click()
        page.value.wait_for_url(url, timeout=4000)
        page.value.close()

    def test_host_preempts_personal_follow_only_after_join(self):
        ui = self.panel.ui
        ui.queue[0]['focus_floor'] = 23
        ui.start()
        self.panel.bridge(type='available', kind='review-panel', version='2.11.0', windowScoped=True)
        self.panel.topic('10644', '30')
        self.child.locator('#miDetailBody[data-topic="10644"]').wait_for()
        self.p.locator('#liveEnter').click()
        self.p.wait_for_function('SparkMeeting.locked()')
        self.panel.topic('10644', '30')
        self.child.locator('#miDetailBody[data-topic="11308"]').wait_for()
        self.assertTrue(self.child.locator('#miFollowTalk').is_disabled())
        self.p.wait_for_function("fixture.talk.some(v=>v.url==='https://talk.nervos.org/t/11308/23')")
        self.focus.filter(has_text='跟随主持人').wait_for()
