"""Render the real tracking table in an offline browser with synthetic project records."""
import os
from pathlib import Path
import re
import unittest


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"


class TrackingBrowserCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=path, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        p = self.p = self.browser.new_page(offline=True)
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        html = (STATIC / "index.html").read_text("utf-8")
        p.route("**/*", lambda route: route.fulfill(json={}))
        p.route("https://workbench.invalid/", lambda route: route.fulfill(
            body=re.sub(r"<script.*?</script>", "", html), content_type="text/html"))
        p.goto("https://workbench.invalid/")
        p.add_style_tag(path=STATIC / "style.css")
        p.add_script_tag(path=STATIC / "talk_brief.js")
        js = (STATIC / "app.js").read_text("utf-8")
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))

    def open_detail(self, topic):
        self.p.locator(f'#trackingRows tr[data-topic="{topic}"] .tracking-open').click()
        return self.p.locator("#trackingDetail")


class TrackingDateUI(TrackingBrowserCase):
    def render(self, rows, classified=None):
        self.p.evaluate("""([rows, classified]) => {
          state={config:{}, session:{role:'operator'}, weeks:[], board:{classified},
                 project_tracking:{projects:rows}};
          document.querySelector('#trackingStatus').value='';
          switchView('timeline');
          switchTimelineTab('tracking');
        }""", [rows, classified or {}])
        self.assertEqual(self.p.evaluate("state.project_tracking.projects"), rows)

    def cell(self, topic, column):
        return self.p.locator(f'#trackingRows tr[data-topic="{topic}"] td[data-field="{column}"]')

    def test_legacy_dates_stay_visible_and_manual_weekday_remains_editable(self):
        self.render([dict(topic_id=11, current_status="In-Progress", start_date="2026-12-07",
                          planned_completion="2027-01-04", actual_completion="2026-12-17",
                          update_schedule=[dict(text="每周更新", weekday="周一")])])
        for col, date in [("start_date", "2026-12-07"), ("planned_completion", "2027-01-04"),
                          ("actual_completion", "2026-12-17")]:
            self.assertIn(date, self.cell(11, col).inner_text())
            self.assertTrue(self.cell(11, col).get_by_text("待核对").is_visible())
        self.assertIn("进行中", self.cell(11, "actual_completion").locator("[title]").get_attribute("title"))
        weekday = self.p.locator("#trackingRows select.tracking-weekday")
        self.assertEqual(weekday.input_value(), "周一")
        self.assertTrue(weekday.is_enabled())

    def test_committee_source_must_match_date_reply_and_effective_status(self):
        date = "2026-12-17"
        stage = dict(status="Completion", date=date, post_number=3)
        source = dict(kind="committee", value=date, post_number=3)
        row = dict(current_status="Completion", actual_completion=date, stages=[stage],
                   date_sources={"actual_completion": source})
        self.render([dict(row, topic_id=21), dict(row, topic_id=22), dict(row, topic_id=23),
                     dict(row, topic_id=24, stages=[dict(stage, post_number=5)]),
                     dict(row, topic_id=25, stages=[dict(stage, status="Closure")]),
                     dict(row, topic_id=26, stages=[dict(stage, date="2026-12-16")]),
                     dict(row, topic_id=27, actual_completion="2026-12-18"),
                     dict(row, topic_id=28, start_date="2026-12-18"),
                     dict(row, topic_id=29, stages=[stage, dict(stage, status="Closure", post_number=4)])],
                    {"in_progress": [{"id": 22}], "closure": [{"id": 23}]})
        self.assertIn("委员会 #3", self.cell(21, "actual_completion").inner_text())
        for topic in range(22, 30):
            self.assertIn("待核对", self.cell(topic, "actual_completion").inner_text())
        for topic, reason in [(22, "进行中"), (23, "关停"), (28, "早于开始")]:
            self.assertIn(reason, self.cell(topic, "actual_completion").locator("[title]").get_attribute("title"))

    def test_estimate_requires_approval_and_never_replaces_an_import(self):
        stage = dict(status="In-Progress", date="2026-12-17", post_number=3)
        estimate = dict(value="2027-01-14", anchor=stage["date"], post_number=3, duration="4 周")
        row = dict(current_status="In-Progress", planned_estimate=estimate, stages=[stage])
        imported = dict(kind="import", value="2027-01-18")
        self.render([dict(row, topic_id=31), dict(row, topic_id=32, current_status="Completion"),
                     dict(row, topic_id=33, stages=[dict(stage, post_number=None)]),
                     dict(row, topic_id=34, stages=[dict(stage, date="2026-12-16")]),
                     dict(row, topic_id=35, planned_completion=imported["value"],
                          date_sources={"planned_completion": imported}),
                     dict(row, topic_id=36, planned_completion="2027-01-19",
                          date_sources={"planned_completion": imported}),
                     dict(row, topic_id=37, stages=[dict(stage, conditional=True)]),
                     dict(row, topic_id=38, start_date="2027-01-16")])
        self.assertEqual(self.cell(31, "start_date").inner_text(), "—")
        self.assertIn("估算", self.cell(31, "planned_completion").inner_text())
        self.assertIn("2027-01-14", self.cell(31, "planned_completion").inner_text())
        self.assertIn("2026-12-17 + 4 周", self.cell(31, "planned_completion").locator("[title]").get_attribute("title"))
        for topic in (32, 33, 34, 37, 38):
            self.assertEqual(self.cell(topic, "planned_completion").inner_text(), "—")
        self.assertIn("导入", self.cell(35, "planned_completion").inner_text())
        self.assertNotIn("估算", self.cell(35, "planned_completion").inner_text())
        self.assertIn("待核对", self.cell(36, "planned_completion").inner_text())

    def test_import_source_does_not_override_conflicting_dates(self):
        values = dict(start_date="2026-12-18", planned_completion="2026-12-17",
                      actual_completion="2026-12-19")
        sources = {key: dict(kind="import", value=value) for key, value in values.items()}
        self.render([dict(topic_id=51, current_status="Completion", date_sources=sources, **values),
                     dict(topic_id=52, current_status="In-Progress", date_sources=sources,
                          proposal_date="2026-12-20", start_date=values["start_date"])])
        for topic, column in ((51, "start_date"), (51, "planned_completion"), (52, "start_date")):
            self.assertIn("待核对", self.cell(topic, column).inner_text())
        self.assertIn("导入值", self.cell(51, "actual_completion").inner_text())

    def test_retracted_completion_is_visible_but_not_confirmed(self):
        date = "2026-12-17"
        stages = [dict(status="In-Progress", date="2026-12-08", post_number=2, conditional=True),
                  dict(status="Completion", date=date, post_number=3, disputed=True)]
        self.render([dict(topic_id=61, current_status="Completion", actual_completion=date, stages=stages,
                          date_sources={"actual_completion": dict(kind="committee", value=date, post_number=3)})])
        self.assertIn("待核对", self.cell(61, "actual_completion").inner_text())
        history = self.open_detail(61).locator(".tracking-history")
        history.locator("summary").click()
        self.assertIn("有条件通过", history.inner_text())
        self.assertIn("后续有更正", history.inner_text())

    def test_labels_are_undated_and_untrusted_text_cannot_create_markup(self):
        text = '"><img src=x onerror=alert(1)>'
        stages = [dict(status="Pending", date="2026-12-17", post_number=None),
                  dict(status="Pending", date="2026-12-12", post_number=2, summary=text,
                       url="javascript:alert(1)")]
        self.render([dict(topic_id=41, current_status="In-Progress", stages=stages,
                          pending_rounds=stages, start_date=text)])
        history = self.open_detail(41).locator(".tracking-history")
        history.locator("summary").click()
        self.assertIn("Pending 1 次", history.inner_text())
        self.assertIn("仅标签", history.inner_text())
        self.assertNotIn("2026-12-17", history.inner_text())
        self.assertIn("2026-12-12", history.inner_text())
        self.assertIn(text, self.cell(41, "start_date").inner_text())
        self.assertEqual(self.p.locator("#trackingRows img, .tracking-history a").count(), 0)
