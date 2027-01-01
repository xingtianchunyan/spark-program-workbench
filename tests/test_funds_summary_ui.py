"""T16. Committee-only grant sources on the funds page, without network writes."""
import json
import os
from pathlib import Path
import unittest

import test_committee_tasks_frontend as ui
from spark_web import tracking_review


def funding_rows():
    # The same public references can be replayed with saved Talk topics or offline in CI.
    rows = []
    for topic, title, floor, usd, fixed in (
        ("10644", "Tranfr", 9, "700 USD", "697,634 CKB"),
        ("10562", "Sail", 34, "1,000 USD", "1,204,820 CKB"),
        ("11453", "Quantum", 4, "400 USD", "310,078 CKB"),
    ):
        quantum = topic == "11453"
        if root := os.getenv("SPARK_PUBLIC_DIR"):
            data = json.loads((Path(root) / (topic + ".json")).read_text(encoding="utf-8"))
            assert str(data["id"]) == topic and title in data["title"]
            title = data["title"]
            posts = {p["post_number"]: p["cooked"] for p in data["post_stream"]["posts"]}
            assert usd.split()[0] in posts[floor] and fixed.split()[0] in posts[floor]
            if quantum:
                assert "62,015.6" in posts[6]
        rows.append(dict(topic_id=topic, name=title, current_status="Pending" if quantum else "Completion"))
    rows.append(dict(topic_id="10789", name="DAO Cycle Alerts", current_status="Closure"))
    board = dict(board_whitelist={}, classified=dict(
        in_progress=[dict(id=11453, title="Quantum", tags=["In-Progress"])]))
    data = tracking_review.preview(dict(projects=rows), board, include_funds=True, can_review=True)
    return json.loads(json.dumps(data["projects"]))


class FundsSummaryUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.CommitteeWeb.doClassCleanups)
        ui.CommitteeWeb.setUpClass()

    def setUp(self):
        web = self.web = ui.CommitteeWeb()
        self.addCleanup(web.doCleanups)
        web.setUp()
        self.addCleanup(web.tearDown)
        self.p = web.p
        self.p.add_script_tag(path=ui.ROOT / "funds_view.js")
        self.dialog = self.p.locator("#view-funds .fv-summary[open]")

    def load(self, rows, user="member0", role="operator"):
        self.p.evaluate("""([rows,username,role])=>{
          switchView("board");
          state.session={username,role,committee_member:true,forum_username:username};
          state.project_tracking={projects:rows,can_review:true};
          switchView("funds");
        }""", [rows, user, role])
        self.p.locator("#view-funds button.fv-past").click()

    def row(self, topic):
        return self.p.locator("#view-funds .fv-projects tbody tr").filter(has_text="#" + topic)

    def sources(self, topic):
        self.row(topic).get_by_role("button", name="看来源").click()
        self.assertFalse(self.dialog.locator("input, select, textarea").count())
        return self.dialog.inner_text()

    def test_four_members_see_closed_grants_and_the_same_first_payment(self):
        rows = funding_rows()
        for index, role in enumerate(("operator", "approver", "approver", "approver")):
            with self.subTest(member=index):
                self.load(rows, "member" + str(index), role)
                for topic, usd, fixed in (("10644", "700 USD", "697,634 CKB"),
                                          ("10562", "1,000 USD", "1,204,820 CKB"),
                                          ("11453", "400 USD", "310,078 CKB")):
                    approved = self.row(topic).locator(".fv-amount").first.inner_text()
                    self.assertIn(usd, approved)
                    self.assertIn(fixed, approved)
                self.assertIn("62,016 CKB", self.row("11453").inner_text())
                self.assertIn("阶段待核", self.row("11453").inner_text())
                text = self.sources("11453")
                self.assertNotIn("查看原跟踪记录", text)
                for expected in ("公示拨款", "62,015.6 CKB", "申请人实收", "62,016 CKB", "链上收款输出"):
                    self.assertIn(expected, text)
                for label in ("已批未付", "未使用额度"):
                    self.assertIn("待核", self.dialog.locator("dl div").filter(has_text=label).inner_text())
                links = self.dialog.locator("a").evaluate_all("els=>els.map(e=>e.href)")
                for floor in (4, 6):
                    self.assertIn(f"https://talk.nervos.org/t/11453/{floor}", links)
                self.assertIn("https://explorer.nervos.org/en/transaction/"
                              "0x7c1a9a909ca0e6b2c744c2d959becc1daa8df841d9cbdfc1c557fb815cfaab8a", links)
                self.assertIn("未导入离线台账", text)
                self.p.keyboard.press("Escape")
                self.assertEqual(self.p.evaluate("state.project_tracking.projects"), rows)
        self.p.evaluate("state.session.committee_member=false;SparkFunds.refresh()")
        self.assertEqual(self.p.inner_text("#view-funds"), "")
        self.assertNotIn("/api/project-tracking/funding", self.web.urls)

    def test_previous_receipts_stay_read_only_and_mobile_sources_fit(self):
        rows = funding_rows()
        self.load(rows)
        self.p.set_viewport_size(dict(width=320, height=760))
        text = self.sources("10562")
        self.assertIn("结项报告", text)
        self.assertIn("1,204,820 CKB", text)
        self.assertNotIn(rows[1]["funding"]["version"], text)
        self.assertTrue(self.dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
        self.dialog.get_by_text("查看原跟踪记录及凭证").click()
        raw = self.p.locator("#trackingFunding[open]")
        self.assertIn("只读", raw.inner_text())
        self.assertFalse(raw.locator("input, select").count())
        self.assertTrue(self.p.evaluate("canEditFunding(state.project_tracking.projects[1])"))

    def test_no_grant_missing_evidence_conflict_and_zero_remain_distinct(self):
        rows = funding_rows()
        rows[0]["funding"]["approved"] = dict(display="700 USD")
        rows[0]["funds_summary"] = dict(state="unknown", paid=dict(display="0 CKB"), review_payment=True)
        rows[1]["funds_summary"].update(state="conflict", reasons=["依据不同 <img>"],
            references=[dict(topic_id="javascript:alert(1)", floor=2, label="错误链接"),
                        dict(topic_id="10562", floor=34, label="<img>")])
        self.load(rows)
        self.assertIn("未立项", self.row("10789").inner_text())
        missing = self.row("10644").inner_text()
        self.assertIn("待核", missing)
        self.assertIn("0 CKB", missing)
        self.assertIn("勿重复付款", missing)
        self.assertNotIn("700 USD", missing)
        self.assertIn("冲突", self.row("10562").inner_text())
        self.assertIn("依据不同 <img>", self.sources("10562"))
        self.assertFalse(self.dialog.locator("img").count())
        self.assertEqual(self.dialog.locator("a").count(), 1)
        self.assertEqual(self.dialog.locator("a").get_attribute("href"), "https://talk.nervos.org/t/10562/34")
