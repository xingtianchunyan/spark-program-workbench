"""Offline Chromium with separate adopted, same-week and cross-week baselines."""
import unittest
from urllib.parse import parse_qs, urlsplit

import test_review_reader_ui as reader


class CompareUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(reader.ReviewReaderUI.doClassCleanups)
        reader.ReviewReaderUI.setUpClass()

    def setUp(self):
        self.page = r = reader.ReviewReaderUI()
        self.addCleanup(r.doCleanups)
        r.setUp()
        self.summary = r.material.locator(".mi-read-changes")
        self.cross = self.summary.locator(".mi-cross-week")
        self.diff = r.article.locator(".mi-version-diff")
        self.prior = dict(r.rows[5], revision="a" * 64, text="试用 📌 12 人\n相同一行\n付款 100 USD",
                          updated_at="2026-12-18T00:00:00Z")
        r.rows[5].update(text="试用 📌 14 人\n相同一行\n付款 150 USD", updated_at="2026-12-20T00:00:00Z")
        self.previous = dict(available=True, subject="30/final", history=[], added=[28], edited=[14],
                             unavailable=[27], start=dict(week="2026-12-09", version="b" * 64),
                             end=dict(week=r.view["week"], version="c" * 64))
        r.change = self.versions

    def versions(self, data):
        args = self.page.queries[-1]
        if args["subject"] != "primary":
            return
        data.update(cross_week=self.previous, observed_at="2026-12-20T03:00:00Z")
        data["personal"].update(available=True, at="2026-12-19T05:00:00Z", added=[31],
                                edited=[30], unavailable=[])
        for i, row in enumerate(data["posts"]):
            if row["floor"] != 30:
                continue
            if args.get("revision") == self.prior["revision"]:
                post = self.prior.copy()
            else:
                post = dict(row, previous_revision=self.prior["revision"])
            if "floor" in args:
                post.update(current_revision=row["revision"], revisions=[dict(revision=row["revision"]),
                                                                         dict(revision=self.prior["revision"])])
            data["posts"][i] = post

    def test_compare_on_demand_keeps_the_current_text_and_the_unsent_opinion(self):
        r = self.page
        r.expand()
        r.ui.note.fill("核实金额")
        self.assertFalse(any("revision" in q for q in r.queries))
        self.diff.locator("summary").press("Enter")
        self.diff.get_by_text("2 组改动").wait_for()
        self.assertEqual(self.diff.locator("del").all_text_contents(), ["12", "100"])
        self.assertEqual(self.diff.locator("ins").all_text_contents(), ["14", "150"])
        self.assertNotIn("相同一行", self.diff.inner_text())
        self.assertIn("付款 150 USD", r.article.locator(".mi-reader-text").inner_text())
        request = r.queries[-1]
        self.assertEqual((request["floor"], request["revision"]), ("30", self.prior["revision"]))
        self.assertEqual((request["subject"], request["snapshot"]), ("primary", "s-primary"))
        self.assertTrue(all(q.get("compare") == "previous" for q in r.queries))
        self.assertEqual(r.ui.note.input_value(), "核实金额")
        self.assertFalse(r.ui.posts)

    def test_cross_week_is_distinct_and_jumps_to_current_floors_without_guessing_revisions(self):
        r = self.page
        r.expand()
        self.assertIn("跨周有变化", self.summary.locator("summary").inner_text())
        self.summary.locator("summary").click()
        self.assertIn("本轮采用的材料", self.summary.inner_text())
        self.assertIn("我上次表态后（本周", self.summary.inner_text())
        text = self.cross.inner_text()
        for value in ["2026-12-09", r.view["week"], "新增 1 楼 #28", "编辑 1 楼 #14", "无法核对 1 楼 #27"]:
            self.assertIn(value, text)
        self.assertNotIn("#31", text)
        self.cross.get_by_role("button", name="#14").click()
        r.article.get_by_text("请提交可复现的步骤").wait_for()
        self.assertEqual(r.queries[-1]["subject"], "primary")
        self.assertNotIn("revision", r.queries[-1])
        self.assertFalse(self.diff.count())
        self.assertFalse(r.ui.posts)

    def test_no_cross_week_basis_does_not_mean_no_changes(self):
        r = self.page
        self.previous = dict(subject="30/final", available=False, reason="原表态未绑定可靠的整帖版本，无法比较",
                             history=[dict(week="2026-12-09", floor=14)])
        r.expand()
        self.summary.locator("summary").click()
        self.assertIn("无法比较", self.cross.inner_text())
        self.assertIn("2026-12-09", self.cross.inner_text())
        self.assertIn("#14", self.cross.inner_text())
        self.assertNotIn("未发现变化", self.cross.inner_text())
        self.assertNotIn("跨周有变化", self.summary.locator("summary").inner_text())

    def test_each_same_week_edit_link_opens_the_exact_post_revision(self):
        r = self.page
        r.expand()
        r.ui.note.fill("请说明金额变化")
        notice = r.reader.locator(".mi-reader-later")
        notice.get_by_role("button", name="#30", exact=True).click()
        self.diff.get_by_text("2 组改动").wait_for()
        self.assertEqual(r.queries[-1]["revision"], self.prior["revision"])
        self.assertEqual(self.diff.locator("ins").all_text_contents(), ["14", "150"])
        r.p.set_viewport_size(dict(width=390, height=844))
        self.summary.locator("summary").click()
        self.summary.locator("p").filter(has_text="编辑").get_by_role("button", name="#30").click()
        self.diff.get_by_text("2 组改动").wait_for()
        self.assertEqual(len([q for q in r.queries if "revision" in q]), 2)
        self.assertFalse(self.summary.evaluate("e=>e.open"))
        self.assertTrue(self.diff.locator("summary").evaluate(
            "e=>e.getBoundingClientRect().bottom<=e.closest('.mi-reader-material').getBoundingClientRect().bottom"))
        self.assertEqual(r.ui.note.input_value(), "请说明金额变化")
        self.assertFalse(r.ui.posts)

    def test_cross_week_on_the_same_floor_never_uses_the_current_weeks_previous_revision(self):
        r = self.page
        self.previous.update(edited=[30], history=[dict(week="2026-12-09", at="2026-12-11T00:00:00Z")])
        self.prior.update(updated_at="2026-12-10T00:00:00Z")
        r.expand()
        self.summary.locator("summary").click()
        self.cross.get_by_role("button", name="#30").click()
        r.article.get_by_text("跨周记录未指定").wait_for()
        self.assertFalse(self.diff.count())
        self.assertFalse(any("revision" in q for q in r.queries))
        r.article.get_by_label("原楼版本").select_option(self.prior["revision"])
        self.diff.get_by_text("将这个历史版本与当前原文对照").click()
        self.diff.get_by_text("2 组改动").wait_for()
        self.assertFalse(r.ui.posts)

    def test_no_version_guess_when_the_exact_ballot_revision_is_missing(self):
        r = self.page

        def no_basis(data):
            self.versions(data)
            for post in data["posts"]:
                post.pop("previous_revision", None)

        r.change = no_basis
        r.expand()
        r.reader.locator(".mi-reader-later").get_by_role("button", name="#30").click()
        r.article.get_by_label("原楼版本").wait_for()
        self.assertIn("缺少表态时的原文版本", r.article.inner_text())
        self.assertFalse(self.diff.count())
        self.assertFalse(any("revision" in q for q in r.queries))

    def test_unrelated_or_incomplete_cross_week_record_is_not_used(self):
        r = self.page
        self.previous.update(subject="30/payment", history=[dict(week="2026-12-09", floor=28)])
        r.expand()
        self.summary.locator("summary").click()
        self.assertNotIn("#28", self.cross.inner_text())
        self.assertIn("无法比较", self.cross.inner_text())
        self.previous.update(subject="30/final", history=[], end=dict(week=r.view["week"]))
        r.reload()
        self.summary.locator("summary").click()
        self.assertNotIn("#14", self.cross.inner_text())
        self.assertIn("无法比较", self.cross.inner_text())

    def test_a_hidden_floor_alone_is_not_proof_of_a_change(self):
        r = self.page
        self.previous.update(added=[], edited=[])
        r.expand()
        self.assertIn("跨周有楼层无法核对", self.summary.locator("summary").inner_text())
        self.summary.locator("summary").click()
        self.assertNotIn("未发现变化", self.cross.inner_text())
        self.assertEqual(self.cross.get_by_role("button").count(), 0)

    def test_manual_comparison_is_labelled_as_history_and_does_not_switch_the_active_post(self):
        r = self.page
        r.expand()
        r.article.get_by_role("button", name="核对版本").click()
        r.article.get_by_label("原楼版本").select_option(self.prior["revision"])
        self.diff.get_by_text("将这个历史版本与当前原文对照").click()
        self.diff.get_by_text("2 组改动").wait_for()
        self.assertEqual(r.article.get_by_label("原楼版本").input_value(), self.prior["revision"])
        self.assertIn("付款 100 USD", r.article.locator(".mi-reader-text").inner_text())
        r.pick("30/payment")
        r.article.wait_for()
        self.assertFalse(self.cross.count())
        self.assertFalse(self.diff.count())
        self.assertNotIn("付款 100 USD", r.material.inner_text())

    def test_missing_or_hidden_version_never_reuses_the_old_text(self):
        r = self.page
        r.expand()
        self.diff.locator("summary").click()
        self.diff.locator("del").first.wait_for()
        self.diff.locator("summary").click()
        self.diff.locator("del").first.wait_for(state="detached")
        self.prior.update(restricted=True, text="已限制的原文")
        self.diff.locator("summary").click()
        self.diff.get_by_text("无法核实两版原文").wait_for()
        self.assertNotIn("已限制的原文", r.material.text_content())
        self.assertFalse(self.diff.locator("del").count())
        self.assertFalse(r.ui.posts)

    def test_unavailable_history_is_local_and_the_current_floor_remains_readable(self):
        r = self.page
        r.expand()
        r.p.route("**/api/meeting-items/thread?*", lambda route: route.fulfill(status=404, json={}))
        self.diff.locator("summary").click()
        self.diff.get_by_text("原文版本缺失或不可见").wait_for()
        self.assertIn("付款 150 USD", r.article.locator(".mi-reader-text").inner_text())
        self.assertFalse(self.diff.locator("del").count())
        self.assertFalse(r.ui.posts)

    def test_two_unrelated_post_ids_are_never_compared_even_on_the_same_floor(self):
        r = self.page
        self.prior.update(post_id=900, text="另一份申请")
        r.expand()
        self.diff.locator("summary").click()
        self.diff.get_by_text("无法核实两版原文").wait_for()
        self.assertNotIn("另一份申请", r.material.text_content())
        self.assertFalse(self.diff.locator("del").count())

    def test_long_mobile_insertions_and_deletions_are_literal_and_wrap(self):
        r = self.page
        r.p.set_viewport_size(dict(width=320, height=640))
        base = "重复行\n" * 800
        self.prior.update(text=base + "<img src=x>删除\n保留\n再保留")
        r.rows[5].update(text=base + "保留\n再保留\n" + "x" * 600)
        r.expand()
        self.diff.locator("summary").click()
        self.diff.locator("ins").wait_for()
        self.assertEqual(self.diff.locator("del").inner_text(), "<img src=x>删除")
        self.assertFalse(self.diff.locator("img").count())
        self.assertEqual(self.diff.locator("ins").inner_text(), "x" * 600)
        self.assertTrue(r.material.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertTrue(self.diff.locator(".mi-diff-text").last.evaluate(
            "el=>el.scrollHeight>el.clientHeight && el.clientHeight<=el.closest('.mi-reader-material').clientHeight*.61"))
        self.assertIn("可在框内滚动", self.diff.inner_text())
        self.assertEqual(self.diff.locator(".mi-diff-text").last.get_attribute("tabindex"), "0")

    def test_widely_separated_changes_in_a_large_post_fall_back_to_one_range(self):
        r = self.page
        base = "相同一行\n" * 600
        self.prior.update(text="第一处旧文\n" + base + "第二处旧文")
        r.rows[5].update(text="第一处修订\n" + base + "第二处修订")
        r.expand()
        self.diff.locator("summary").click()
        self.diff.get_by_text("原文较长").wait_for()
        self.assertEqual(self.diff.locator(".mi-diff-region").count(), 1)
        self.assertIn("第一处修订", self.diff.inner_text())
        self.assertIn("第二处修订", self.diff.inner_text())

    def test_an_old_server_retries_without_compare_and_still_uses_the_accepted_snapshot(self):
        r = self.page
        r.change = lambda data: None
        rejected = []

        def legacy(route):
            args = parse_qs(urlsplit(route.request.url).query)
            if "compare" in args:
                rejected.append(args)
                return route.fulfill(status=400, json={})
            route.fallback()

        r.p.route("**/api/meeting-items/thread?*", legacy)
        r.expand()
        r.read(28)
        self.assertEqual(len(rejected), 1)
        self.assertNotIn("compare", r.queries[-1])
        self.assertEqual(r.queries[-1]["snapshot"], "s-primary")
        self.assertFalse(self.cross.count())
        self.assertFalse(r.ui.posts)

    def compare(self, prior, latest):
        self.prior.update(text=prior)
        self.page.rows[5].update(text=latest)
        self.page.expand()
        self.diff.locator("summary").click()
        self.diff.locator("p").first.wait_for()

    def test_a_hidden_address_is_never_reported_as_unchanged(self):
        self.compare("付款 100 USD\n地址 [已隐藏]", "付款 100 USD\n地址 [已隐藏]")
        self.assertIn("无法比较", self.diff.locator(".mi-diff-masked").inner_text())
        self.assertNotIn("归档纯文字相同", self.diff.inner_text())
        self.assertFalse(self.diff.locator("ins,del").count())

    def test_an_amount_or_a_date_is_marked_as_a_whole_on_both_sides(self):
        self.compare("请付 200,000 CKB，共 40%，1 月 17 日前", "请付 20,000 CKB，共 40%，2 月 11 日前")
        self.assertEqual(self.diff.locator("del").all_text_contents(), ["200,000", "1 月 17"])
        self.assertEqual(self.diff.locator("ins").all_text_contents(), ["20,000", "2 月 11"])

    def test_a_visible_change_does_not_suppress_the_masking_warning(self):
        self.compare("收款地址 [已隐藏]\n支付 20,000 CKB", "收款地址 [已隐藏]\n支付 2,000 CKB")
        self.assertIn("收款地址", self.diff.locator(".mi-diff-masked").inner_text())
        self.assertEqual(self.diff.locator("del").inner_text(), "20,000")
        self.assertEqual(self.diff.locator("ins").inner_text(), "2,000")
