"""Public template catalog, archival data, and manual draft choices in Chromium."""
import os
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit

STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"


def sample_catalog():
    # Deliberately use display names that differ from storage keys.
    cores = ["立项通过通知", "待定及补充说明", "拒绝通知", "进展回应与鼓励", "更新提醒",
             "交付评审回复", "实际拨款通知", "结项确认通知", "正式结项报告", "项目关停通知"]
    groups = ["立项前"]*3 + ["日常跟进"]*2 + ["交付评审", "资金"] + ["项目结束"]*3
    catalog = {}
    for i in reversed(range(len(cores))):
        catalog[f"key{i}"] = dict(template_group="core", order=i+1, category=groups[i], display_name=cores[i],
            hints="按会议确认内容起草。", variants=["通过", "有条件通过"] if not i else [],
            locked_fields=["name", "kind", "source_text", "closing", "decision", "ending_language", "endings"],
            section_labels={"format": "立项通知三节标题"} if not i else {}, source_text="原模板",
            structure=dict(kind="reply", opening="en", sections=dict(decision="决议来自周纪要。", format="原格式"),
                           endings={"first": "原收尾"}))
    catalog["待定旧版"] = dict(template_group="archive", core_key="key1", source_text="历史措辞", display_name="待定旧版",
                                can_edit=False, can_select=False, can_batch_select=False)
    catalog["自定义"] = dict(template_group="other", structure=dict(kind="reply", sections={"format": "<i>正文</i>"}))
    # A stale catalog can still mark the retired pre-review template as selectable.
    catalog["预审反馈"] = dict(template_group="other", structure=dict(kind="pre_review"),
                               source_text="保留的预审指引", can_select=True, can_batch_select=True)
    catalog["限自动"] = dict(template_group="other", can_select=False, can_batch_select=False)
    catalog["仅单帖"] = dict(template_group="other", can_select=True, can_batch_select=False)
    for account in ["hanssen", "xingtianchunyan"]:
        catalog["签名-"+account] = dict(template_group="personal", structure=dict(kind="reply"),
              role_template=dict(author=account, title=account+" 的措辞", sources=[dict(label="参考", topic_id=123, floor=4)]))
    return catalog


class TemplateCatalogBrowser(unittest.TestCase):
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
        self.page = page = self.browser.new_page(offline=True)
        self.addCleanup(page.close)
        self.catalog = sample_catalog()
        self.errors, self.saved = [], []
        page.set_default_timeout(3000)
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route("**/*", self.serve)
        page.goto("https://workbench.invalid/")
        js = (STATIC / "app.js").read_text("utf-8")
        page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        page.evaluate("""templates=>{
           state={session:{role:'operator', draft_identity:{name:'xingtian',account:'xingtianchunyan'}},templates};
           renderTemplates();renderDraftOptions();switchView('templates');
        }""", self.catalog)

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/":
            html = (STATIC / "index.html").read_text("utf-8")
            return route.fulfill(body=re.sub(r'<script.*?</script>', '', html), content_type="text/html")
        if path == "/static/style.css":
            return route.fulfill(path=STATIC / "style.css")
        if path == "/api/ai/opinion-drafts/weeks":
            return route.fulfill(json=dict(weeks=[], current_week="2026-12-16"))
        if path == "/api/ai/drafts/template-guard":
            return route.fulfill(json=dict(selected=True))
        if path == "/api/templates/save":
            data = route.request.post_data_json
            self.saved.append(data)
            self.catalog[data["name"]].update(data)
            return route.fulfill(json=dict(name=data["name"], templates=self.catalog))
        return route.fulfill(json={})

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_grouping_edit_and_original_keys(self):
        page, find = self.page, self.page.locator
        self.assertEqual(find("#templateList button").count(), 10)
        self.assertEqual(find("#templateList h3").all_text_contents(), ["立项前","日常跟进","交付评审","资金","项目结束"])
        self.assertEqual(find("#templateModeTitle").text_content(), "立项通过通知")
        self.assertIn("有条件通过", find("#templateGuide").inner_text())
        find("#editTemplate").click()
        for selector in ["#templateName", "#templateDecision", "#templateClosing", "#templateOriginal", "#templateKind"]:
            self.assertFalse(find(selector).is_visible(), selector)
        self.assertIn("立项通知三节标题", find("#templateFormatLabel").inner_text())
        find("#templateFormat").fill("更新后格式")
        find("#saveTemplate").click()
        find("#draftFromTemplate").click()
        self.assertEqual(self.saved[0]["name"], "key0")
        self.assertEqual(self.saved[0]["structure"]["sections"], dict(decision="决议来自周纪要。", format="更新后格式"))
        self.assertEqual(self.saved[0]["structure"]["endings"], dict(first="原收尾"))
        self.assertEqual(find("#draftTemplate").input_value(), "key0")
        self.assertIn("立项前", find("#draftTemplateHint").inner_text())
        self.assertIn("立项通过通知", find("#draftTemplate").text_content())
        options = find("#draftTemplate option").evaluate_all("opts=>opts.map(o=>o.value)")
        self.assertEqual(options[0], "__role_auto__")
        self.assertIn("自定义", options)
        self.assertIn("签名-xingtianchunyan", options)
        self.assertNotIn("签名-hanssen", options)
        self.assertNotIn("待定旧版", options)
        self.assertNotIn("限自动", options)
        self.assertIn("仅单帖", options)
        self.assertNotIn("预审反馈", options)
        self.assertEqual(find("#generateDraft").text_content(), "生成单帖草稿")
        self.assertEqual(find('#templateKind option[value="pre_review"]').count(), 0)

    def test_completion_example_is_plain_text_and_never_submitted(self):
        page, find = self.page, self.page.locator
        page.evaluate("state.templates.key7.preview_text = 'Hi @申请人,\\n\\n<em>Example</em>'")
        find('#templateList [data-template="key7"]').click()
        self.assertIn("尾款已付示例", find("#templatePreview").inner_text())
        self.assertIn("<em>Example</em>", find("#templatePreview").inner_text())
        self.assertEqual(find("#templatePreview em").count(), 0)
        find("#editTemplate").click()
        find("#saveTemplate").click()
        find("#templatePreview").wait_for(state="visible")
        self.assertNotIn("Example", str(self.saved[0]))

    def test_archive_roles_readonly_and_narrow(self):
        page, find = self.page, self.page.locator
        page.set_viewport_size({"width":375, "height":760})
        find("#archiveTemplateTab").click()
        self.assertEqual(find("#templateList button").all_text_contents(), ["待定旧版", "预审反馈"])
        find('#templateList [data-template="预审反馈"]').click()
        self.assertTrue(find("#draftFromTemplate").is_hidden())
        self.assertTrue(find("#editTemplate").is_hidden())
        self.assertEqual(find("#templateContent").input_value(), "保留的预审指引")
        find('#templateList [data-template="待定旧版"]').click()
        self.assertTrue(find("#draftFromTemplate").is_hidden())
        self.assertTrue(find("#editTemplate").is_hidden())
        find("#templateOriginal summary").click()
        self.assertEqual(find("#templateContent").input_value(), "历史措辞")
        find("#templateJumpCore").click()
        self.assertEqual(find("#templateModeTitle").text_content(), "待定及补充说明")
        find("#roleTemplateTab").click()
        self.assertEqual(find("#templateList button").all_text_contents(), ["xingtianchunyan 的措辞"])
        self.assertEqual(find("#roleTemplateSources a").get_attribute("href"), "https://talk.nervos.org/t/123/4")
        find("#legacyTemplateTab").click()
        self.assertEqual(find("#templatePreview i").count(), 0)
        find("#templateList button").filter(has_text="限自动").click()
        self.assertTrue(find("#draftFromTemplate").is_hidden())
        find("#minutesTemplateTab").click()
        find("#editTemplate").click()
        self.assertTrue(find("#view-templates").evaluate("e=>e.scrollWidth<=e.clientWidth+1"))
        find("#cancelTemplate").click()
        page.evaluate("state.session.role='viewer'; renderTemplates()")
        self.assertTrue(find("#newTemplate").is_hidden())
        self.assertTrue(find("#editTemplate").is_hidden())

    def test_batch_keeps_preselected_history_only_in_its_own_row(self):
        page, find = self.page, self.page.locator
        page.evaluate("""()=>{
          switchView("draft");
          meetingDraftPlan={items:['待定旧版','key0'].map(template=>({template,action:'generate',status:'pending'}))};
          renderMeetingDraftPlan();
        }""")
        rows = find(".meeting-draft-template")
        self.assertEqual(rows.nth(0).input_value(), "待定旧版")
        self.assertTrue(rows.nth(0).locator("option:checked").is_disabled())
        self.assertEqual(rows.nth(1).input_value(), "key0")
        rows.nth(0).select_option("key1")
        rows.nth(0).select_option("待定旧版")
        page.wait_for_function("!meetingDraftBusy")
        self.assertEqual(page.evaluate("meetingDraftPlan.items[0].template"), "待定旧版")
        for option in ["限自动", "待定旧版", "仅单帖", "预审反馈", "签名-hanssen"]:
            self.assertEqual(rows.nth(1).locator('option[value="'+option+'"]').count(), 0)
