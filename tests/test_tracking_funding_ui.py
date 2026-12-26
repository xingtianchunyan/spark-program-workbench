"""Offline funding dialog, permissions, source labels and preview tests."""
import json

from test_tracking_date_ui import TrackingBrowserCase


def project(topic=11, status="In-Progress", **changes):
    funding = dict(
        approved=dict(value="400", unit="USD", display="400 USD", source="已确认立项", manual=False),
        paid=dict(value="129032", unit="CKB", display="129,032 CKB", extra="20%", source="发放记录", manual=False),
        version="private-revision", editable=True, references=[dict(floor=3, label="立项")],
        notes=["只修改跟踪记录"])
    funding.update(changes)
    return dict(topic_id=topic, name="示例项目", current_status=status, funding=funding)


class TrackingFundingUI(TrackingBrowserCase):
    def load(self, rows, role="operator", can_review=True):
        self.requests = []
        self.status = 200
        self.response = dict(projects=rows, can_review=can_review)

        def respond(route):
            request = route.request
            self.requests.append((request.method, request.url.split("/")[-1], request.post_data_json))
            response = self.response if self.status == 200 else dict(error="已变化")
            route.fulfill(status=self.status, json=response)

        self.p.route("**/api/project-tracking/**", respond)
        self.p.evaluate("""([data,role])=>{
          state={config:{},session:{role},board:{},weeks:[],project_tracking:data};
          document.querySelector('#trackingStatus').value='';
          switchView('timeline');
          switchTimelineTab('tracking');
        }""", [self.response, role])
        self.dialog = self.p.locator("#trackingFunding")
        self.save = self.dialog.locator("#fundingSave")

    def money(self, topic=11):
        return self.p.locator(f'#trackingRows tr[data-topic="{topic}"] .tracking-money')

    def open(self, topic=11):
        self.money(topic).locator(".funding-open").click()

    def test_display_and_export_only_public_values(self):
        self.load([project(references=[dict(floor=3, label="依据"), dict(floor="3/?bad", label="无效")],
                           notes=["<img onerror='bad'>", "private annotation"]),
                   project(12, "Completion"), project(13, "Closure"), project(14, "Rejection"),
                   project(15, "申请人有话说"), project(16, "Submitted")], role="viewer")
        for topic in (11, 12, 13):
            cell = self.money(topic).inner_text()
            for text in ("已发放 129,032 CKB", "查看来源"):
                self.assertIn(text, cell)
            for text in ("批准 400 USD", "20%"):
                self.assertEqual(text in cell, topic == 11)
        for topic in (14, 15, 16):
            self.assertEqual(self.money(topic).locator(".funding-open").count(), 0)
        self.open()
        self.assertIn("发放记录", self.dialog.inner_text())
        self.assertEqual(self.dialog.locator("img,input,select").count(), 0)
        self.assertEqual(self.dialog.locator("a").get_attribute("href"), "https://talk.nervos.org/t/11/3")
        self.assertFalse(self.save.is_visible())
        self.p.keyboard.press("Escape")
        with self.p.expect_download() as download:
            self.p.locator("#exportTracking").click()
        report = json.loads(download.value.path().read_text("utf-8"))
        self.assertNotIn("private", str(report))
        self.assertNotIn("editable", str(report))
        by_id = {row["topic_id"]: row for row in report["projects"]}
        self.assertEqual(by_id[11]["funding"]["paid"]["display"], "129,032 CKB")
        self.assertIn("approved", by_id[11]["funding"])
        for topic in (12, 13):
            self.assertEqual(set(by_id[topic]["funding"]), {"paid"})
        self.assertNotIn("funding", by_id[14])
        self.assertEqual(self.requests, [])

    def test_missing_approval_fallback_distinguishes_conflicts_and_settlement(self):
        rows = [project(11, approved={}, paid={}),
                project(12, approved=dict(conflict=True), paid=dict(display="20%", conflict=True)),
                project(13, "Completion", approved={}, paid={})]
        for row in rows:
            row.update(proposed_amount="600", proposed_amount_source="fund_allocations.amount",
                       actual_amount="800", actual_amount_source="completed_projects.funding_amount")
        self.load(rows)
        self.p.evaluate("""()=>{
          state.weeks=[{rows:[11,12].map(topic_id=>({topic_id,source:'manual',decision:'通过',budget:'$500'}))}];
          renderProjectTracking();
        }""")
        self.assertIn("批准 $500", self.money().inner_text())
        self.assertIn("已发放 待核", self.money().inner_text())
        self.assertIn("已发放 20% 待核", self.money(12).inner_text())
        self.assertNotIn("$500", self.money(12).inner_text())
        self.assertIn("已发放 待核", self.money(13).inner_text())
        self.assertNotIn("拟资助 600", self.money(13).inner_text())
        self.assertNotIn("结项表 800", self.money(13).inner_text())
        self.assertNotIn("已发放 800", self.money(13).inner_text())
        self.assertNotIn("批准 600", self.money(13).inner_text())

    def test_historical_mixed_assets_public_projection_and_safe_cross_topic_links(self):
        assets = [dict(value="1400", unit="USDI"), dict(value="600", unit="USDT")]
        display = "1,400 USDI + 600 USDT"
        tx = "0x" + "a4" * 32
        row = project(12, "Completion", round_id="11",
                      paid=dict(value="", unit="", display=display, assets=assets, source="结项报告"),
                      references=[dict(topic_id="11", floor=1, label="结项报告"),
                                  dict(topic_id="11?bad", floor=1, label="无效")],
                      receipts=[dict(chain="ethereum", topic_id="11", tx_hash=tx, floor=1,
                                     status="仅核付款端", display="600 USDT"),
                                dict(chain="bad", topic_id="11?bad", floor=1, tx_hash=tx, display="<img>")])
        row.update(proposed_amount="750", proposed_amount_source="fund_allocations.amount",
                   actual_amount="800", actual_amount_source="completed_projects.funding_amount",
                   review=dict(signals=[dict(kind="grant", label="提案申请金额", value="900 USD")]))
        self.p.set_viewport_size(dict(width=350, height=720))
        self.load([row, project(15), project(16, "Closure", round_id="16"), project(17, "Closure", round_id="16")])
        header = self.p.locator("th.tracking-money")
        self.assertEqual(header.inner_text(), "资金")
        for status, label in (("In-Progress", "已批准 / 已发放"), ("Closure", "已发放"), ("Completion", "已发放")):
            self.p.select_option("#trackingStatus", status)
            self.assertEqual(header.inner_text(), label)
            if status == "Closure":
                self.assertIn("已关停 2 个主题，去重后 1 轮申请", self.p.inner_text("#trackingStatusText"))
        self.assertIn("与 #11 同一轮", self.money(12).inner_text())
        detail = self.open_detail(12)
        detail.locator(".funding-open").click()
        for location in (self.money(12), detail, self.dialog):
            self.assertIn(display, location.inner_text())
            for text in ("批准", "提案申请金额", "立项决议", "拟资助", "Notion", "900 USD", "结项表"):
                self.assertNotIn(text, location.inner_text())
        self.assertFalse(self.save.is_visible())
        self.assertTrue(self.dialog.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertEqual(self.dialog.locator("input,select,img").count(), 0)
        self.assertEqual([a.get_attribute("href") for a in self.dialog.locator("a").all()], [
            "https://talk.nervos.org/t/11/1", "https://etherscan.io/tx/" + tx, "https://talk.nervos.org/t/11/1"])
        self.assertIn("仅核付款端", self.dialog.inner_text())
        self.p.keyboard.press("Escape")
        self.p.keyboard.press("Escape")
        with self.p.expect_download() as download:
            self.p.locator("#exportTracking").click()
        record = json.loads(download.value.path().read_text("utf-8"))["projects"][0]
        self.assertEqual(record["funding"]["round_id"], "11")
        self.assertEqual(record["funding"]["paid"]["assets"], assets)
        self.assertEqual(record["review"]["signals"], [])
        self.assertNotIn("approved", record["funding"])
        self.assertNotIn("private", str(record))
        self.assertEqual(self.requests, [])

    def test_closed_legacy_missing_and_token_values_never_coerce_to_default_unit(self):
        legacy = dict(topic_id=14, current_status="Closure", actual_amount="450",
                      actual_amount_source="completed_projects.funding_amount")
        self.load([project(11, "Closure", applicable=False, paid={}),
                   project(12, "Completion", paid=dict(unit="USDI", value="700", display="700 USDI")),
                   project(13, "Closure", paid=dict(value="0", unit="CKB", display="0 CKB", manual=True),
                           reset_only=True), legacy])
        self.assertEqual(self.money(14).inner_text(), "已发放 待核")
        for topic, expected in ((11, "不适用"), (12, "700 USDI")):
            self.assertIn(expected, self.money(topic).inner_text())
            self.open(topic)
            self.assertFalse(self.save.is_visible())
            self.assertEqual(self.dialog.locator("input,select").count(), 0)
            self.p.keyboard.press("Escape")
        self.open(13)
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(self.dialog.locator("input:not([type=checkbox]),select").count(), 0)
        self.dialog.locator('input[name="paidReset"]').check()
        self.save.click()
        self.dialog.wait_for(state="hidden")
        self.assertEqual(self.requests, [("POST", "funding", dict(
            topic_id=13, version="private-revision", changes=dict(paid=None)))])

    def test_closure_can_manual_edit_only_paid(self):
        self.load([project(17, "Closure")])
        self.open(17)
        self.assertEqual(self.dialog.locator('[name="approved"],[name="approvedUnit"]').count(), 0)
        self.dialog.locator('[name="paid"]').fill("120.653")
        self.save.click()
        self.dialog.wait_for(state="hidden")
        self.assertEqual(self.requests, [("POST", "funding", dict(
            topic_id=17, version="private-revision", changes=dict(paid=dict(value="120.653", unit="CKB"))))])

    def test_receipts_constrain_links_escape_text_and_never_write(self):
        valid = "0x" + "ab" * 32
        receipts = [
            dict(tx_hash=valid, floor=7, status="已核", source="链上", display="129,032 CKB"),
            dict(tx_hash="0x" + "c" * 64, floor=None, status="金额不符", display="公告 10 CKB · 链上 9 CKB"),
            dict(tx_hash="0x" + "d" * 64, floor=15, status="待核", display="公告 20%"),
            dict(tx_hash=valid + "?url=bad", floor="2?bad", status="已核", display="<img src=x>"),
            dict(tx_hash=valid.upper(), floor=0, status="已核", display=""),
            dict(tx_hash=valid[:-1], floor=-8, status="已核", display=""),
        ]
        self.p.set_viewport_size(dict(width=350, height=720))
        self.load([project(receipts=receipts, references=[])], role="viewer")
        self.open()
        items = self.dialog.locator(".funding-receipts li")
        self.assertEqual(items.count(), len(receipts))
        self.assertIn("链上 · 129,032 CKB", items.first.inner_text())
        self.assertEqual(items.first.locator("a").first.get_attribute("href"), "https://talk.nervos.org/t/11/7")
        self.assertEqual(items.first.locator("a").last.get_attribute("href"),
                         "https://explorer.nervos.org/en/transaction/" + valid)
        self.assertEqual(items.locator("strong").all_text_contents(),
                         ["已核", "金额不符", "待核", "未核验", "未核验", "未核验"])
        self.assertEqual(items.locator("a").count(), 5)
        self.assertEqual(items.locator("img").count(), 0)
        self.assertIn("Notion 金额仅供比对", self.dialog.inner_text())
        self.assertTrue(self.dialog.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertEqual(self.requests, [])

    def test_notion_is_only_for_comparison_on_new_rows(self):
        row = project(paid={}, notes=["Notion 进行中表已发放 50%"])
        row.update(actual_amount_source="ongoing_projects.distributed", actual_amount="50%")
        legacy = dict(row, topic_id=12)
        legacy.pop("funding")
        self.load([row, legacy])
        self.assertIn("已发放 待核", self.money(11).inner_text())
        self.assertNotIn("50%", self.money(11).inner_text())
        self.assertIn("已发放 50%", self.money(12).inner_text())
        self.assertEqual(self.p.locator("#syncTrackingFunding").text_content(), "更新 Notion 对照")
        self.open(11)
        self.assertIn("Notion 进行中表已发放 50%", self.dialog.inner_text())
        self.assertEqual(self.requests, [])

    def test_save_explicit_zero_then_reset_only_that_field(self):
        row = project(paid={})
        self.load([row])
        self.money().locator(".funding-open").press("Enter")
        self.assertTrue(self.save.is_disabled())
        self.dialog.locator('[name="paid"]').fill("0")
        row["funding"].update(version="next", paid=dict(value="0", unit="CKB", display="0 CKB", manual=True))
        self.save.click()
        self.dialog.wait_for(state="hidden")
        self.assertIn("已发放 0 CKB 手填", self.money().inner_text())
        self.open()
        self.dialog.locator('[name="paid"]').fill("")
        self.assertTrue(self.save.is_disabled())
        self.assertIn("勾选恢复自动读取", self.dialog.inner_text())
        self.dialog.locator('[name="paidReset"]').check()
        self.assertTrue(self.dialog.locator('[name="paid"]').is_disabled())
        row["funding"].update(version="after", paid={})
        self.save.click()
        self.dialog.wait_for(state="hidden")
        self.assertIn("已发放 待核", self.money().inner_text())
        self.assertEqual(self.requests, [
            ("POST", "funding", dict(topic_id=11, version="private-revision",
                                     changes=dict(paid=dict(value="0", unit="CKB")))),
            ("POST", "funding", dict(topic_id=11, version="next", changes=dict(paid=None)))])

    def test_precision_invalid_values_and_conflict_keep_current_amounts(self):
        self.p.set_viewport_size(dict(width=350, height=720))
        self.load([project()], role="administrator")
        self.status = 409
        self.open()
        self.assertTrue(self.dialog.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        approved, paid = self.dialog.locator('input[name="approved"]'), self.dialog.locator('input[name="paid"]')
        for bad in ["-3", "1,000", "1e5", "1.111", "1234567890"]:
            approved.fill(bad)
            self.assertTrue(self.save.is_disabled())
        approved.fill("450.50")
        paid.fill("0.123456789")
        self.assertTrue(self.save.is_disabled())
        paid.fill("0.12345678")
        self.assertTrue(self.save.is_enabled())
        self.dialog.locator('select[name="approvedUnit"]').select_option("CKB")
        approved.fill("123456789.12345677")
        paid.fill("123456789.12345678")
        self.assertTrue(self.save.is_disabled())
        self.assertIn("超过批准金额", self.dialog.inner_text())
        approved.fill("123456789.12345678")
        self.assertTrue(self.save.is_enabled())
        self.dialog.locator('select[name="approvedUnit"]').select_option("USD")
        approved.fill("450.50")
        self.dialog.locator('select[name="paidUnit"]').select_option("%")
        for value in ["100.01", "1.111"]:
            paid.fill(value)
            self.assertTrue(self.save.is_disabled())
        paid.fill("20.25")
        self.save.click()
        self.dialog.get_by_text("本次修改未保存", exact=False).wait_for()
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(paid.input_value(), "20.25")
        self.assertEqual(self.requests, [("POST", "funding", dict(
            topic_id=11, version="private-revision",
            changes=dict(approved=dict(value="450.50", unit="USD"), paid=dict(value="20.25", unit="%"))))])
        self.p.once("dialog", lambda d: d.accept())
        self.p.keyboard.press("Escape")
        self.assertIn("129,032 CKB", self.money().inner_text())
        self.assertEqual(self.dialog.locator("input").count(), 0)

    def test_detail_and_table_refresh_together_after_edit_cancel_clears_draft(self):
        row = project()
        self.load([row])
        detail = self.open_detail(11)
        detail.locator(".funding-open").click()
        approved = self.dialog.locator('[name="approved"]')
        approved.fill("800")
        self.p.once("dialog", lambda d: d.dismiss())
        self.p.keyboard.press("Escape")
        self.assertEqual(approved.input_value(), "800")
        self.assertTrue(self.p.evaluate("SparkEdits.hasUnsaved()"))
        self.p.once("dialog", lambda d: d.accept())
        self.p.keyboard.press("Escape")
        self.assertFalse(self.p.evaluate("SparkEdits.hasUnsaved()"))
        detail.locator(".funding-open").click()
        self.assertEqual(approved.input_value(), "400")
        self.assertEqual(self.requests, [])
        approved.fill("500")
        row["funding"]["approved"].update(display="500 USD", value="500", manual=True)
        self.save.click()
        self.dialog.wait_for(state="hidden")
        for location in (self.money(), detail):
            self.assertIn("批准 500 USD 手填", location.inner_text())
        self.assertEqual(self.requests[0][2]["changes"], {"approved": dict(value="500", unit="USD")})

    def test_recheck_permissions_version_and_sign_in_before_posting(self):
        self.load([project(), project(12, editable=False), project(13, version="")])
        for topic in (12, 13):
            self.open(topic)
            self.assertFalse(self.save.is_visible())
            self.p.keyboard.press("Escape")
        for qualifier in ("state.session.role='approver'", "state.project_tracking.can_review=false",
                          "state.project_tracking.projects[0].funding.version='changed'",
                          "state.session={role:'operator'}"):
            self.p.evaluate("""()=>{
              state.session.role='operator';state.project_tracking.can_review=true;
              state.project_tracking.projects[0].funding.version='original';renderProjectTracking();
            }""")
            self.open()
            self.dialog.locator('[name="approved"]').fill("150")
            self.p.evaluate(qualifier)
            self.save.click()
            if "version" in qualifier:
                self.assertTrue(self.save.is_disabled())
                self.assertEqual(self.dialog.locator('[name="approved"]').input_value(), "150")
                self.p.once("dialog", lambda d: d.accept())
                self.p.keyboard.press("Escape")
            self.assertFalse(self.dialog.is_visible())
        self.assertEqual(self.requests, [])
