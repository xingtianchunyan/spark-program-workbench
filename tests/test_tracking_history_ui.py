"""Historical annotations and grouped counts in the offline tracking UI."""
from test_tracking_date_ui import TrackingBrowserCase


class TrackingHistoryUI(TrackingBrowserCase):
    def render(self, rows, classified=None, review=False):
        self.p.evaluate("""([rows, classified, review]) => {
          state={config:{},session:{role:'operator'},weeks:[],board:{classified},
                 project_tracking:{projects:rows,can_review:review}};
          document.querySelector('#trackingStatus').value='';
          switchView('timeline');
          switchTimelineTab('tracking');
        }""", [rows, classified or {}, review])
        self.assertEqual(self.p.evaluate("state.project_tracking.projects"), rows)
        self.summary = self.p.locator("#trackingStatusText")

    def test_counts_follow_visible_classification_and_filters_without_hiding_topics(self):
        group = dict(group_id="3")
        rows = [
            dict(topic_id=1, current_status="Completion", name="A",
                 historical=dict(group, kind="立项公示"), review=dict(issues=["日期待核"])),
            dict(topic_id=2, current_status="Completion", name="A",
                 historical=dict(group, kind="结项报告")),
            dict(topic_id=3, current_status="Completion", name="A"),
            dict(topic_id=4, current_status="Completion", name="B", historical=dict(group_id=" ")),
            dict(topic_id=5, current_status="Completion", name="C", historical=group),
            dict(topic_id=6, current_status="Rejection", name="D"),
        ]
        self.render(rows, {"closure": [{"id": 5}]})
        self.assertIn("6 / 6 个主题 · 已结项 4 个主题，去重后 3 个项目", self.summary.inner_text())
        p = self.p
        p.select_option("#trackingStatus", "Completion")
        self.assertIn("4 / 6 个主题", self.summary.inner_text())
        self.assertEqual(p.locator("#trackingRows tr[data-topic]").count(), 4)
        p.fill("#trackingSearch", "A")
        self.assertIn("已结项 3 个主题，去重后 2 个项目", self.summary.inner_text())
        p.select_option("#trackingDifference", "issues")
        self.assertIn("已结项 1 个主题，去重后 1 个项目 · 1 条有差异", self.summary.inner_text())
        p.select_option("#trackingDifference", "")
        p.fill("#trackingSearch", "#2")
        self.assertIn("结项报告", p.locator("#trackingRows").inner_text())
        p.fill("#trackingSearch", "")
        p.select_option("#trackingStatus", "Closure")
        self.assertNotIn("已结项", self.summary.inner_text())
        self.assertIn("1 / 6 个主题", self.summary.inner_text())
        p.fill("#trackingSearch", "#999")
        self.assertIn("0 / 6 个主题", self.summary.inner_text())
        self.assertEqual(p.evaluate("state.project_tracking.projects"), rows)

    def test_event_is_distinct_from_completion_and_undo_remains_available(self):
        field = dict(field="actual_completion", label="实际结项", current="", status="manual")
        history = dict(id="edit", field=field["field"], can_undo=True, before="2026-02-02",
                       after="", action="manual", reason="旧规则误判")
        self.render([dict(topic_id=22, current_status="Rejection",
                          stages=[dict(status="Completion", post_number=2)],
                          review=dict(fields=[field], history=[history]),
                          historical=dict(event_label="拒绝通知", event_date="2026-02-03",
                                          note="已核对第 3 楼", evidence_url="https://talk.nervos.org/t/22/3"))],
                    review=True)
        p = self.p
        self.assertIn("拒绝通知 · 2026-02-03", p.locator("#trackingRows").inner_text())
        self.assertNotIn("2026-02-03", p.locator('#trackingRows [data-field="actual_completion"]').inner_text())
        detail = self.open_detail(22)
        self.assertIn("历史识别（仅供参考）", detail.inner_text())
        self.assertIn("已核对第 3 楼", detail.inner_text())
        self.assertEqual(detail.locator(".tracking-historical a").get_attribute("href"),
                         "https://talk.nervos.org/t/22/3")
        detail.locator('[data-action="undo"]').click()
        self.assertIn("2026-02-02", p.locator("#trackingConfirm").inner_text())

    def test_related_ids_are_unique_and_link_targets_are_restricted_to_talk(self):
        text = '<img src=x onerror=alert(1)>'
        malicious = ["javascript:alert(1)", "https://talk.nervos.org.evil.test/t/7",
                     "https://talk.nervos.org@evil.test/t/7", "https://talk.nervos.org/t/../redirect",
                     "http://talk.nervos.org/t/7", "https://talk.nervos.org/redirect?url=evil"]
        self.render([dict(topic_id=7, current_status="Completion", historical=dict(
            group_id="x", related_ids=["9", "7", "9", text, "90/2"], kind=text, note=text,
            event_label="终止资助", event_date="2026-02-30",
            evidence_url="https://talk.nervos.org/t/sample-article/7/12"))])
        detail = self.open_detail(7)
        rendered = detail.locator(".tracking-historical")
        self.assertIn(text, rendered.inner_text())
        self.assertNotIn("2026-02-30", detail.inner_text())
        self.assertEqual(self.p.locator("#trackingRows img, #trackingDetail img").count(), 0)
        self.assertEqual([a.get_attribute("href") for a in rendered.locator("a").all()],
                         ["https://talk.nervos.org/t/sample-article/7/12", "https://talk.nervos.org/t/9"])
        for url in malicious:
            with self.subTest(url=url):
                self.p.evaluate("""url=>openTrackingDetail({topic_id:7,
                                   historical:{evidence_url:url,event_label:'终止资助'}})""", url)
                self.assertEqual(rendered.locator("a").count(), 0)
                self.assertIn("终止资助", rendered.inner_text())
