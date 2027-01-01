"""Offline popup bridge regression using CellCat #11308/23 (Talk post 28799)."""
import unittest

import test_live_meeting_frontend as live
from spark_web.execution_scenes import SCENES


class TalkPopup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        self.ui = ui = live.MeetingUI()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.addCleanup(ui.tearDown)
        self.main = p = ui.page
        ui.queue[0].update(topic_id="11308", title="CellCat", floor=23)
        ui.queue[1].update(topic_id="10644", title="Tranfr")
        ui.show(popup=True)
        p.evaluate("""() => {
          state.agenda.week='2026-12-23';
          state.agenda.items.in_progress=[{post_id:'11308',title:'CellCat',latest_op_floor:23,
            latest_op_content:'请委员会审阅并确认 M4 结项验收。',materials:{version:'28799-1'},
            execution:{scene:'progress'}}];
          state.agenda.items.pending=[{post_id:'10644',title:'Tranfr'}];
          renderMeetingItems();
          fixture.sent=[];
          window.addEventListener('message', event=>{
            if(event.data?.source==='spark-workbench')fixture.sent.push(event.data);
          });
        }""")
        p.locator('#mi-in_progress [data-topic="11308"]').click()
        with p.context.expect_page(timeout=5000) as detached:
            p.locator('#miDetailFloat').click()
        self.popup = popup = detached.value
        self.addCleanup(popup.close)
        popup.set_default_timeout(3800)
        popup.on("pageerror", lambda err: ui.errors.append(str(err)))
        self.topic()
        popup.locator(".mi-current-floor").wait_for()
        popup.locator(".mi-own-opinion:enabled").wait_for()

    def bridge(self, **payload):
        self.main.evaluate("data=>window.postMessage(data,location.origin)",
                           dict(source="spark-talk-extension", **payload))

    def topic(self, topic_id="11308", floor="23"):
        self.bridge(type="active-topic", topic=dict(topicId=topic_id, floor=floor))

    def test_same_post_edit_and_scene_refresh_preserve_draft_and_cursor(self):
        p, popup = self.main, self.popup
        editor = popup.locator(".mi-own-opinion")
        editor.fill("请补充 M4 证明材料")
        editor.evaluate("e=>e.setSelectionRange(2,4)")
        self.topic(floor="20")
        popup.locator(".mi-current-floor").filter(has_text="#20").wait_for()
        self.assertEqual(editor.evaluate("e=>[e.selectionStart,e.selectionEnd]"), [2, 4])
        # Simulate an edit to the same post while someone is typing.
        p.evaluate("""() => {
          state.agenda.items.in_progress[0].materials.version='28799-2';
          renderMeetingItems();
          refreshOpenReview();
        }""")
        popup.locator("#miFollowStatus").filter(has_text="未提交").wait_for()
        self.topic("10644", "30")
        p.wait_for_function("miFollowTopic?.topicId==='10644'")
        self.assertEqual(popup.locator("#miDetailBody").get_attribute("data-topic"), "11308")
        self.assertEqual(editor.input_value(), "请补充 M4 证明材料")
        editor.fill("")
        with p.expect_request("**/api/meeting-items/opinions*"):
            self.topic()
        editor.wait_for()
        self.ui.queue[0]["execution"] = dict(scene="final", choices=SCENES["final"], has_evidence=True)
        p.evaluate("""() => {
          state.agenda.items.in_progress[0].execution.scene='final';
          renderMeetingItems();
        }""")
        popup.locator(".execution-card").wait_for()
        self.assertEqual(popup.locator(".mi-opinion-buttons button").all_text_contents(), SCENES["final"])

    def test_historical_review_stays_pinned_only_while_reading_the_draft(self):
        p, popup = self.main, self.popup
        p.evaluate("""() => {
          $('#view-meeting-items').classList.remove('active');
          $('#view-review').classList.add('active');
          showMiDetail({post_id:'11308',title:'CellCat',detailWeek:'2026-12-16',
            fromReview:true,archived:true},'In-Progress');
        }""")
        self.topic(floor="20")
        popup.locator(".mi-current-floor").filter(has_text="#20").wait_for()
        p.evaluate("renderMeetingItems()")
        self.assertIn("仅供核对", popup.locator("#miDetailBody").inner_text())
        p.evaluate("""() => {
          $('#view-review').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          renderMeetingItems();
        }""")
        popup.locator(".mi-own-opinion:enabled").wait_for()
        self.assertIn("M4 结项验收", popup.locator(".mi-update").inner_text())

    def test_subscription_failure_recovers_on_visibility_and_respects_voice(self):
        p, popup = self.main, self.popup
        self.bridge(type="failed", request="subscribe")
        popup.locator("#miFollowStatus").filter(has_text="连接中断").wait_for()
        p.evaluate("""() => {
          fixture.sent=[];
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        p.wait_for_function("fixture.sent.some(m=>m.type==='hello')")
        self.bridge(type="available", kind="review-panel", version="2.11.0")
        p.wait_for_function("fixture.sent.some(m=>m.type==='subscribe'&&m.enabled)")
        p.evaluate("fixture.speech=true")
        self.topic("10644", "30")
        popup.locator("#miFollowStatus").filter(has_text="语音").wait_for()
        self.assertEqual(popup.locator("#miDetailBody").get_attribute("data-topic"), "11308")
        p.evaluate("fixture.speech=false")
        self.topic("10644", "30")
        popup.locator('#miDetailBody[data-topic="10644"]').wait_for()
        self.assertEqual(popup.locator(".mi-current-floor").get_attribute("href"),
                         "https://talk.nervos.org/t/10644/30")
