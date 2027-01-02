"""Offline browser checks for the existing opinion endpoints and versioned citations."""
import unittest

import test_review_reader_ui as reader


class ReferenceUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(reader.ReviewReaderUI.doClassCleanups)
        reader.ReviewReaderUI.setUpClass()

    def setUp(self):
        self.r = r = reader.ReviewReaderUI()
        self.addCleanup(r.doCleanups)
        r.setUp()
        self.p, self.ui = r.p, r.ui
        self.article = r.article.locator(".mi-reader-text")
        self.mine = r.reader.locator(".mi-ref-own")
        self.items = self.mine.locator(".mi-ref-item")
        self.refs, self.history, self.others = [], [], []
        self.context = "a" * 64
        self.member = r.view["username"]
        for row in r.rows:
            row["revision"] = f"{row['floor']:064x}"
        r.change = self.metadata

    def metadata(self, data):
        rows = list(self.others)
        if self.refs:
            rows.append(dict(username=self.member, references=self.refs, primary=True, subject="30/final"))
        for item in data["evidence"]["items"]:
            item["revision"] = f"{item['floor']:064x}"
        data.update(source="forum_intake", stale=False, reference_context=self.context,
                    reference_capabilities=dict(schema="spark.review.references.v1", offsets="unicode_code_points",
                                                max_items=12, max_length=1000),
                    reference_reviews=rows, reference_history=self.history)

    def saved(self):
        post = self.r.rows[3]
        return dict(topic_id="101", post_id=714, floor=14, revision=post["revision"], start=0, end=3,
                    current_revision=post["revision"], status="current", username="committee", text="请提交")

    def select(self, text, *, root=None, last=False):
        (self.article if root is None else root).evaluate("""(body,[part,last])=>{
            const walker=document.createTreeWalker(body,NodeFilter.SHOW_TEXT);
            const text=body.textContent, at=last?text.lastIndexOf(part):text.indexOf(part);
            if(at<0)throw Error('Missing selection');
            let pos=0,node;const range=new Range();
            while((node=walker.nextNode())){
              const end=pos+node.length;
              if(at>=pos&&at<end)range.setStart(node,at-pos);
              if(at+part.length<=end){range.setEnd(node,at+part.length-pos);break}
              pos=end;
            }
            const sel=getSelection();sel.removeAllRanges();sel.addRange(range);
        }""", [text, last])

    def quote(self, text, **kwargs):
        self.select(text, **kwargs)
        self.r.reader.locator(".mi-ref-quote:visible").click()

    def test_exact_offsets_across_duplicate_text_blank_lines_links_and_emoji(self):
        r = self.r
        prefix = "重复 😀\n重复\n\n\n\n🔗 "
        end = "https://example.org/w?i=1"
        raw = prefix + end + " 已发"
        r.rows[5]["text"] = raw
        r.expand()
        self.quote("重复\n\n🔗 " + end)
        self.assertEqual(self.items.locator("blockquote").text_content(), raw[5:-3])
        self.assertTrue(self.ui.note.evaluate("e=>e===document.activeElement"))
        self.ui.note.fill("我的独立判断")
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual(post["note"], "我的独立判断")
        self.assertEqual(post["reference_context"], self.context)
        self.assertEqual(post["references"], [dict(topic_id="101", floor=30, post_id=730, start=5,
                                                 end=len(raw)-3, revision=r.rows[5]["revision"])])
        self.assertNotIn("decision", post)
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))

    def test_a_part_of_the_first_post_and_a_long_statement_keep_their_place_in_the_original(self):
        r = self.r
        plan = "录屏样本 😀\n\n\n\n1. 背景\n\n手抄收据\n\n2. 交付\n\n请核对录屏样本。\n\n3. 预算\n\n800 USD" + "。" * 500
        comment = "核对记录 😀\n" + "感谢更新。" * 50 + "\n\n\n\n请提供核对记录。"
        r.rows[0]["text"] = plan
        r.rows.append(reader.post(33, comment, "committee"))
        r.rows[-1]["revision"] = f"{33:064x}"
        r.expand()
        part = r.basis.locator("details").filter(has=self.p.locator("summary", has_text="2. 交付"))
        part.locator("summary").click()
        self.quote("录屏样本", root=part.locator(".mi-reader-text"))
        self.quote("请提供核对记录", root=r.basis.locator(".mi-reader-text", has_text="请提供核对记录"))
        self.ui.note.fill("查看演示")
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        saved, = self.ui.posts
        self.assertEqual(saved["note"], "查看演示")
        self.assertEqual([(i["floor"], i["start"], i["end"]) for i in saved["references"]],
                         [(1, plan.rindex("录屏样本"), plan.rindex("录屏样本") + 4),
                          (33, comment.rindex("请提供"), len(comment) - 1)])

    def test_left_source_and_main_draft_do_not_follow_the_payment_on_the_same_floor(self):
        r = self.r
        r.expand()
        body = r.basis.locator(".mi-reader-text").filter(has_text="请提交")
        self.quote("可复现", root=body)
        self.ui.note.fill("验收")
        r.pick("30/payment")
        r.article.wait_for()
        self.assertEqual(self.items.count(), 0)
        self.quote("请款")
        self.ui.comment.fill("分开核对")
        r.pick("primary")
        r.article.wait_for()
        self.assertEqual(self.items.locator("blockquote").text_content(), "可复现")
        self.items.locator(".mi-ref-return").click()
        r.article.locator("mark").wait_for()
        self.assertEqual(r.article.locator("mark").inner_text(), "可复现")
        r.pick("30/payment")
        r.article.wait_for()
        self.assertEqual(self.items.locator("blockquote").text_content(), "请款")
        self.ui.dialog.locator("[type=submit]").click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual((post["action"], post["id"], post["note"]), ("vote", "30/payment", "分开核对"))
        self.assertNotIn("decision", post)
        self.assertNotIn("suggested_amount", post)
        self.assertEqual([ref["floor"] for ref in post["references"]], [30])
        self.assertTrue(self.p.evaluate("SparkReferences.any()"))

    def test_hidden_draft_does_not_reveal_text_and_stops_a_write(self):
        r = self.r
        r.expand()
        r.read(28)
        self.quote("手机试过一次")
        self.ui.note.fill("保留这句")
        self.assertNotIn("手机试过", self.p.evaluate("JSON.stringify(sessionStorage)"))
        r.rows[4]["restricted"] = True
        r.reload()
        self.assertIn("不可见", self.mine.inner_text())
        self.assertNotIn("手机试过", r.reader.text_content())
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.assertEqual(self.ui.note.input_value(), "保留这句")
        self.mine.locator(".mi-ref-remove").click()
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))

    def test_plain_note_omits_unchanged_saved_references(self):
        self.refs = [self.saved()]
        self.r.expand()
        self.assertIn("请提交", self.mine.inner_text())
        self.ui.note.fill("改留言")
        self.ui.save.click()
        self.r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertFalse({"references", "reference_context", "reference_confirmations"} & post.keys())

    def test_only_explicit_removal_sends_empty_list_and_does_not_recast(self):
        self.refs = [self.saved()]
        self.r.view["items"] = [dict(username=self.member, decision="通过并结项", note="已有意见")]
        self.r.expand()
        self.mine.locator(".mi-ref-remove").click()
        self.ui.save.click()
        self.r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual(post["references"], [])
        self.assertEqual(post["note"], "已有意见")
        self.assertNotIn("decision", post)

    def test_changed_quote_requires_inspection_and_matching_revision(self):
        self.refs = [dict(self.saved(), status="changed", revision="f"*64, confirmed=False, text="原版要求")]
        self.r.expand()
        self.quote("本次交付")
        self.ui.note.fill("已核对两楼")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.mine.locator(".mi-ref-check").click()
        self.mine.locator(".mi-ref-inspect").get_by_text("请提交可复现的步骤").wait_for()
        self.mine.locator(".mi-ref-confirm").click()
        self.ui.save.click()
        self.r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual(post["reference_confirmations"], [self.refs[0]["current_revision"], None])
        self.assertEqual([r["revision"] for r in post["references"]], ["f"*64, self.r.rows[5]["revision"]])

    def test_history_record_loaded_only_on_request_without_reusing_live_snapshot(self):
        record = dict(id="f"*64, username="other", number=1, subject="30/final", primary=True,
                      updated_at="2026-12-18T11:00:00Z")
        self.history = [record]
        self.others = [dict(record, references=[dict(status="unavailable", text="不可回显")])]

        def history(data):
            self.metadata(data)
            if self.r.queries[-1].get("reference_revision"):
                data.update(snapshot="archived", reference_record=dict(record, references=[self.saved()]))

        self.r.change = history
        self.r.expand()
        self.assertNotIn("不可回显", self.r.reader.text_content())
        self.assertFalse(any("reference_revision" in args for args in self.r.queries))
        panel = self.r.reader.locator(".mi-ref-history")
        panel.locator("summary").click()
        panel.locator("button").click()
        panel.locator("blockquote").wait_for()
        self.assertEqual(panel.locator("blockquote").inner_text(), "请提交")
        request, = [args for args in self.r.queries if "reference_revision" in args]
        self.assertNotIn("snapshot", request)
        self.assertEqual(self.r.queries[-1]["snapshot"], "s-primary")
        self.assertFalse(self.ui.posts)

    def test_changed_context_does_not_rebase_local_removals_on_a_new_opinion(self):
        self.refs = [self.saved()]
        self.r.expand()
        self.mine.locator(".mi-ref-remove").click()
        self.context = "c"*64
        self.refs = [dict(self.saved(), start=2, end=6, text="另一份")]
        self.r.reload()
        self.assertIn("另一份", self.mine.inner_text())
        self.ui.note.fill("继续核对")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.mine.locator(".mi-ref-revert").click()
        self.assertEqual(self.ui.note.input_value(), "继续核对")
        self.assertIn("另一份", self.mine.inner_text())

    def test_old_server_only_marks_locally_and_never_sends_references(self):
        r = self.r
        r.change = lambda data: None
        r.expand()
        self.select("本次交付")
        r.reader.locator(".mi-ref-mark:visible").click()
        self.assertEqual(r.reader.locator(".mi-ref-quote").count(), 0)
        self.assertIn("仅供本页", r.reader.locator(".mi-ref-panel").inner_text())
        self.ui.note.fill("旧版留言")
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.assertFalse({"references", "reference_context", "reference_confirmations"} & self.ui.posts[0].keys())

    def test_keyboard_dialog_on_phone_and_duplicate_selection(self):
        r = self.r
        self.p.set_viewport_size({"width": 390, "height": 844})
        r.expand()
        r.article.locator(".mi-ref-select").click()
        area = r.reader.get_by_label("选段原文")
        chooser = r.reader.get_by_role("dialog", name="选择原文")
        chooser.locator(".mi-ref-quote").click()
        self.assertIn("请选择", chooser.get_by_role("alert").inner_text())
        self.assertEqual(self.items.count(), 0)
        area.press("x")
        self.assertEqual(area.input_value(), r.rows[5]["text"])
        area.press("Home")
        area.press("Shift+ArrowRight")
        area.press("Shift+ArrowRight")
        area.press("Tab")
        self.p.keyboard.press("Enter")
        self.assertEqual(self.items.locator("blockquote").inner_text(), "本次")
        r.reader.locator('[data-tab="material"]').first.click()
        self.quote("本次")
        self.assertEqual(self.items.count(), 1)
        self.assertFalse(self.ui.posts)

    def test_conflict_does_not_retry_submission_or_discard_the_draft(self):
        r = self.r
        r.expand()
        self.quote("本次交付")
        self.ui.note.fill("保留原文位置")
        sent = []

        def reject(route):
            if route.request.method == "POST":
                sent.append(route.request.post_data_json)
                route.fulfill(status=409, json=dict(error="引用版本已变"))
            else:
                route.fallback()

        self.p.route("**/api/meeting-items/opinions", reject)
        self.ui.save.click()
        r.material.get_by_role("alert").wait_for()
        self.assertTrue(self.p.evaluate("SparkReferences.any()"))
        self.assertEqual(self.ui.note.input_value(), "保留原文位置")
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.items.count(), 0)

    def test_round_change_never_inherits_an_unsubmitted_reference(self):
        r = self.r
        r.expand()
        self.quote("本次交付")
        self.assertTrue(self.p.evaluate("SparkReferences.any()"))
        r.view.update(number=3)
        r.reload()
        self.assertEqual(self.items.count(), 0)
        old = r.reader.locator(".mi-ref-past")
        old.locator("summary").click()
        self.assertIn("第 2 轮", old.inner_text())
        self.p.once("dialog", lambda prompt: prompt.accept())
        old.locator("button").click()
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))
        self.assertFalse(self.ui.posts)

    def test_a_collapsed_page_submits_the_opinion_and_keeps_the_citation_for_later(self):
        r = self.r
        r.expand()
        self.quote("交付")
        self.ui.note.fill("请检查交付")
        r.reader.locator(".mi-reader-close").click()
        self.assertIn("引用尚未提交", self.p.locator(".mi-refs-left").inner_text())
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        post, = self.ui.posts
        self.assertEqual(post["note"], "请检查交付")
        self.assertNotIn("decision", post)
        self.assertFalse({"references", "reference_context", "reference_confirmations"} & post.keys())
        self.assertIn("引用尚未提交", self.p.locator(".mi-refs-left").inner_text())
        r.opener.click()
        self.assertEqual(self.items.locator("blockquote").inner_text(), "交付")
        self.ui.save.click()
        self.p.wait_for_function("()=>!SparkReferences.any()")
        self.assertEqual([ref["floor"] for ref in self.ui.posts[-1]["references"]], [30])

    def test_the_matter_dialog_submits_without_the_citation_and_says_so_beforehand(self):
        r = self.r
        r.expand()
        r.pick("30/payment")
        r.article.wait_for()
        self.quote("请款")
        self.ui.comment.fill("分开核对")
        r.reader.locator(".mi-reader-close").click()
        self.ui.edit_payment()
        self.assertIn("引用尚未提交", self.ui.dialog.get_by_role("alert").inner_text())
        self.ui.dialog.locator("[type=submit]").click()
        self.ui.dialog.wait_for(state="detached")
        post, = self.ui.posts
        self.assertEqual((post["id"], post["note"]), ("30/payment", "分开核对"))
        self.assertFalse({"references", "reference_context"} & post.keys())
        self.assertTrue(self.p.evaluate("SparkReferences.any()"))
        row = self.p.locator('.mi-matter[data-matter="30/payment"]')
        self.assertIn("引用待补交", row.text_content())

    def test_discard_in_a_collapsed_matter_dialog_leaves_the_other_citation_alone(self):
        r = self.r
        r.expand()
        self.quote("交付")
        r.pick("30/payment")
        r.article.wait_for()
        self.quote("请款")
        r.reader.locator(".mi-reader-close").click()
        self.ui.edit_payment()
        self.p.once("dialog", lambda prompt: prompt.dismiss())
        self.ui.dialog.locator(".live-cancel").click()
        self.assertEqual(self.p.evaluate("SparkReferences.entries().length"), 2)
        self.p.once("dialog", lambda prompt: prompt.accept())
        self.ui.dialog.locator(".live-cancel").click()
        self.ui.dialog.wait_for(state="detached")
        self.assertEqual(self.p.evaluate("SparkReferences.entries().map(x=>x.subject)"), ["primary"])
        self.assertFalse(self.ui.posts)

    def test_discarding_the_draft_takes_its_citations_along(self):
        r = self.r
        r.p.on("dialog", lambda prompt: prompt.accept())
        for collapsed in False, True:
            with self.subTest(collapsed=collapsed):
                if collapsed:
                    r.opener.click()
                else:
                    r.expand()
                r.article.locator(".mi-reader-text").wait_for()
                self.quote("本次交付")
                self.ui.note.fill("改主意了")
                if collapsed:
                    r.reader.locator(".mi-reader-close").click()
                self.p.locator(".mi-discard-opinion:visible").click()
                self.assertFalse(self.p.evaluate("SparkReferences.any()"))
                if not collapsed:
                    self.assertEqual(self.items.count(), 0)
                    r.reader.locator(".mi-reader-close").click()
        self.assertFalse(self.ui.posts)

    def test_leaving_and_logging_out_know_about_an_unsent_citation(self):
        r = self.r
        r.expand()
        leaving = "()=>{const e=new Event('beforeunload',{cancelable:true});dispatchEvent(e);return e.defaultPrevented}"
        self.assertFalse(self.p.evaluate(leaving))
        self.quote("本次交付")
        self.assertTrue(self.p.evaluate(leaving))
        self.p.route("**/api/logout", lambda route: route.fulfill(json={}))
        asked = []
        self.p.once("dialog", lambda prompt: (asked.append(prompt.message), prompt.accept()))
        with self.p.expect_response("**/api/logout"):
            self.p.evaluate("document.querySelector('#logout').click()")
        self.p.wait_for_function("()=>!Object.keys(sessionStorage).some(k=>k.startsWith('spark.references'))")
        self.assertIn("未保存", asked[0])

    def test_a_saved_answer_that_got_lost_is_recognised_after_a_reload(self):
        r = self.r
        r.expand()
        self.quote("本次交付")
        ref = self.p.evaluate("""()=>JSON.parse(sessionStorage[
            Object.keys(sessionStorage).find(k=>k.startsWith('spark.references'))]).rows[0]""")
        self.refs = [dict(ref, current_revision=ref["revision"], status="current", username="applicant", text="本次交付")]
        self.context = "c" * 64
        r.reload()
        self.assertIn("已保存", self.mine.inner_text())
        self.assertEqual(self.items.count(), 1)
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))

    def test_a_note_saved_elsewhere_does_not_block_a_waiting_citation(self):
        self.refs = [self.saved()]
        r = self.r
        r.expand()
        self.quote("本次交付")
        self.context = "c" * 64
        r.reload()
        self.assertEqual(self.items.locator("blockquote").all_text_contents(), ["请提交", "本次交付"])
        self.ui.note.fill("两处一起看")
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual(post["reference_context"], "c" * 64)
        self.assertEqual([ref["floor"] for ref in post["references"]], [14, 30])

    def test_a_read_only_interlude_keeps_the_draft_until_editing_resumes(self):
        r = self.r
        r.expand()
        r.pick("30/payment")
        r.article.wait_for()
        self.quote("请款")
        item = next(i for i in r.view["matters"]["items"] if i["id"] == "30/payment")
        item["read_only"] = True
        r.reload()
        self.assertIn("草稿仍保留", self.mine.inner_text())
        self.assertNotIn("引用版本已变化", self.mine.inner_text())
        self.assertTrue(self.p.evaluate("SparkReferences.any()"))
        item["read_only"] = False
        r.reload()
        self.assertEqual(self.items.locator("blockquote").text_content(), "请款")
        self.assertFalse(self.ui.posts)

    def test_a_running_meeting_does_not_hold_back_the_main_opinion_or_its_citation(self):
        r = self.r
        r.expand()
        self.quote("交付")
        # The server reports every matter as read-only then, yet accepts main opinions.
        for item in r.view["matters"]["items"]:
            item["read_only"] = True
        r.reload()
        self.assertEqual(self.items.locator("blockquote").text_content(), "交付")
        self.ui.note.fill("会上补一句")
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual((post["note"], [ref["floor"] for ref in post["references"]]), ("会上补一句", [30]))
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))

    def test_a_draft_whose_matter_is_gone_within_the_round_can_be_found_and_discarded(self):
        r = self.r
        r.expand()
        self.quote("交付")
        r.pick("30/payment")
        r.article.wait_for()
        self.quote("请款")
        r.pick("primary")
        r.article.wait_for()
        self.assertEqual(r.reader.locator(".mi-ref-past").count(), 0)
        # Merged, dismissed as a misreading, or replaced by a newer report. The round stays.
        r.view["matters"]["items"] = [i for i in r.view["matters"]["items"] if i.get("primary")]
        r.reload()
        self.assertEqual(self.items.locator("blockquote").text_content(), "交付")
        old = r.reader.locator(".mi-ref-past")
        old.locator("summary").click()
        self.assertIn("独立事项 · #30", old.inner_text())
        self.p.once("dialog", lambda prompt: prompt.accept())
        old.locator("button").click()
        self.assertEqual(old.count(), 0)
        self.assertEqual(self.p.evaluate("SparkReferences.entries().map(x=>x.subject)"), ["primary"])
        self.assertFalse(self.ui.posts)

    def test_hidden_references_are_not_equal_across_note_versions(self):
        self.refs = [dict(status="unavailable")]
        self.r.expand()
        self.mine.locator(".mi-ref-remove").click()
        self.context = "b" * 64
        self.r.reload()
        self.assertIn("引用版本已变化", self.mine.inner_text())
        self.ui.note.fill("保留这段话")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)

    def test_updated_confirmation_cannot_be_overwritten_by_a_pending_removal(self):
        self.refs = [dict(self.saved(), status="changed", revision="f" * 64, confirmed=False)]
        self.r.expand()
        self.mine.locator(".mi-ref-remove").click()
        self.context = "b" * 64
        self.refs[0]["confirmed"] = True
        self.r.reload()
        self.assertIn("引用版本已变化", self.mine.inner_text())
        self.assertIn("已核对", self.mine.inner_text())
        self.ui.note.fill("请复查")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)

    def test_compact_quotes_keep_their_line_numbers_and_can_expand_in_place(self):
        r = self.r
        r.rows[5]["text"] = "相同句子\n第一条\n相同句子"
        r.expand()
        self.quote("相同句子")
        self.quote("相同句子", last=True)
        for i, line in enumerate((1, 3)):
            row = self.items.nth(i)
            self.assertTrue(row.get_by_text(f"第 {line} 行", exact=True).is_visible())
            self.assertTrue(row.locator(".mi-ref-byline a").is_visible())
            button = row.locator(".mi-ref-expand")
            button.click()
            self.assertEqual(button.get_attribute("aria-expanded"), "true")
            button.click()
            self.assertEqual(button.get_attribute("aria-expanded"), "false")
        self.assertFalse(self.ui.posts)

    def test_edited_draft_does_not_reveal_unverified_historical_text(self):
        r = self.r
        old = dict(r.rows[5])
        r.expand()
        self.quote("本次交付")

        def restricted(data):
            self.metadata(data)
            if r.queries[-1].get("revision") == old["revision"]:
                data["posts"] = [dict(old, restricted=True, current_revision=r.rows[5]["revision"])]

        r.change = restricted
        r.rows[5].update(text="改写", revision="e" * 64)
        r.reload()
        self.mine.get_by_text("来源当前不可见", exact=False).wait_for()
        self.assertNotIn("本次交付", self.mine.text_content())
        self.assertFalse(self.ui.posts)

    def test_an_unsent_citation_keeps_its_words_after_the_source_was_edited(self):
        r = self.r
        old = dict(r.rows[5])
        r.expand()
        self.quote("本次交付")

        def edited(data):
            self.metadata(data)
            if r.queries[-1].get("revision") == old["revision"]:
                data["posts"] = [dict(old, current_revision=r.rows[5]["revision"])]

        r.change = edited
        r.rows[5].update(text="这一版改写了", revision="d" * 64)
        r.reload()
        self.assertEqual(self.items.locator("blockquote").text_content(), "本次交付")
        self.assertIn("请重新选取", self.items.inner_text())
        r.rows[5].update(text="本次交付，本次交付", revision="b" * 64)
        r.reload()
        self.assertIn("请重新选取", self.items.inner_text())
        self.assertEqual(self.items.get_by_role("button", name="改引当前原文").count(), 0)
        r.rows[5].update(text="更正：本次交付与请款", revision="e" * 64)
        r.reload()
        self.ui.note.fill("核对过")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.items.get_by_role("button", name="改引当前原文").click()
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        post, = self.ui.posts
        self.assertEqual([(ref["revision"], ref["start"], ref["end"]) for ref in post["references"]], [("e" * 64, 3, 7)])

    def test_history_is_read_only_across_rounds_even_when_both_matters_are_primary(self):
        r = self.r
        self.history = [dict(id=k * 64, username=self.member, number=1, subject=subject, primary=True,
                             updated_at="2026-12-18T11:00:00Z")
                        for k, subject in (("e", "30/milestone"), ("f", "30/final"))]

        def history(data):
            self.metadata(data)
            revision = r.queries[-1].get("reference_revision")
            if revision:
                record = next(row for row in self.history if row["id"] == revision)
                data.update(snapshot="archived", reference_record=dict(record, references=[self.saved()]))

        r.change = history
        r.expand()
        box = r.reader.locator(".mi-ref-history")
        box.locator("summary").click()
        for index in range(2):
            box.locator("button.mi-read-link:not(.mi-ref-return)").nth(index).click()
            box.locator("blockquote").nth(index).wait_for()
        self.assertEqual(self.items.count(), 0)
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))
        self.assertNotIn("带入我", r.reader.inner_text())
        self.ui.note.fill("独立核对本轮")
        self.ui.save.click()
        r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.assertNotIn("references", self.ui.posts[0])

    def test_everyday_mouse_selections_offer_the_quote_next_to_the_text(self):
        r = self.r
        r.rows[5]["text"] = "第一段\n最后一段请款"
        r.expand()
        tools = r.reader.locator(".mi-ref-tools")
        where = """(body,word)=>{const t=body.firstChild,i=body.textContent.indexOf(word),r=new Range();
            r.setStart(t,i);r.setEnd(t,i+word.length);const b=r.getBoundingClientRect();return [b.left+4,b.top+b.height/2,b.bottom]}"""
        x, y, bottom = self.article.evaluate(where, "最后一段请款")
        before = self.article.bounding_box()
        self.p.mouse.click(x, y, click_count=3)
        tools.locator(".mi-ref-quote").wait_for()
        box = tools.bounding_box()
        self.assertTrue(bottom <= box["y"] < bottom + 20, box)
        self.assertLess(abs(box["x"] - x), 20)
        self.assertEqual(self.article.bounding_box(), before)
        tools.locator(".mi-ref-quote").click()
        self.assertEqual(self.items.locator("blockquote").text_content(), "最后一段请款")
        self.p.evaluate("""()=>{const b=document.querySelector('.mi-reader-article .mi-reader-text'),r=new Range(),s=getSelection();
            r.setStart(b.firstChild,0);r.setEndAfter(document.querySelector('.mi-reader-context .mi-reader-text'));
            s.removeAllRanges();s.addRange(r)}""")
        tools.get_by_text("请只选同一楼的正文").wait_for()
        self.assertEqual(tools.locator("button").count(), 0)

    def test_the_mark_of_a_shortened_post_is_not_part_of_the_quote(self):
        r = self.r
        r.rows[4]["text"] = "手机试过" + "很多次" * 100
        r.expand()
        body = r.material.locator('[data-context="28"] .mi-reader-text')
        self.assertTrue(body.text_content().endswith("…"))
        body.evaluate("e=>getSelection().selectAllChildren(e)")
        r.reader.locator(".mi-ref-quote:visible").click()
        self.assertEqual(self.items.locator("blockquote").text_content(), body.text_content()[:-1])

    def test_only_the_current_version_and_only_ones_own_links_can_be_submitted(self):
        r = self.r
        old = dict(r.rows[5], text="上一版交付", revision="d" * 64)
        self.others = [dict(username="other", references=[self.saved()], primary=True, subject="30/final")]

        def versions(data):
            self.metadata(data)
            if "floor" in r.queries[-1]:
                post = old if r.queries[-1].get("revision") == old["revision"] else r.rows[5]
                data["posts"] = [dict(post, current_revision=r.rows[5]["revision"],
                                      revisions=[dict(revision=v["revision"]) for v in (r.rows[5], old)])]

        r.change = versions
        r.expand()
        self.assertEqual(self.items.count(), 0)
        self.assertIn("其他委员的引用 · 1 人", r.reader.locator(".mi-ref-others").inner_text())
        r.article.get_by_role("button", name="核对版本").click()
        r.article.get_by_label("原楼版本").select_option(old["revision"])
        self.article.get_by_text("上一版交付").wait_for()
        self.select("上一版")
        r.reader.locator(".mi-ref-mark:visible").wait_for()
        self.assertEqual(r.reader.locator(".mi-ref-quote").count(), 0)

    def test_an_unsent_citation_never_takes_the_words_of_an_edited_source(self):
        r = self.r
        r.expand()
        self.quote("本次交付")
        r.rows[5].update(text="完全改写的一段", revision="d" * 64)
        r.reload()
        self.assertEqual(self.items.count(), 1)
        self.assertNotIn("完全改写", self.items.inner_text())
        self.ui.note.fill("核对过")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)

    def test_the_link_of_a_changed_quote_opens_the_quoted_version(self):
        self.refs = [dict(self.saved(), status="changed", revision="f" * 64, confirmed=False)]
        r = self.r

        def quoted(data):
            self.metadata(data)
            if r.queries[-1].get("revision") == "f" * 64:
                data["posts"] = [dict(data["posts"][0], text="请提交原版", revision="f" * 64)]

        r.change = quoted
        r.expand()
        self.items.locator(".mi-ref-return").click()
        r.article.locator("mark").wait_for()
        self.assertEqual((r.queries[-1]["floor"], r.queries[-1]["revision"]), ("14", "f" * 64))
        self.assertEqual(r.article.locator("mark").inner_text(), "请提交")
        self.mine.locator(".mi-ref-check").click()
        self.mine.get_by_text("这段引文仍在当前原文中").wait_for()
        self.assertEqual(self.mine.locator(".mi-ref-inspect mark").inner_text(), "请提交")

    def test_stale_archive_and_partial_sources_do_not_offer_to_save(self):
        def stale(data):
            self.metadata(data)
            data.update(stale=True)

        self.r.change = stale
        self.r.expand()
        self.select("本次交付")
        self.r.reader.locator(".mi-ref-mark:visible").wait_for()
        self.assertEqual(self.r.reader.locator(".mi-ref-quote").count(), 0)
        self.r.change = self.metadata
        self.r.rows[5]["partial"] = True
        self.r.reload()
        self.assertEqual(self.r.article.locator(".mi-ref-select").count(), 0)
        self.assertFalse(self.ui.posts)

    def test_more_than_a_thousand_characters_are_not_truncated_or_sent(self):
        self.r.rows[5].update(text="🍇" * 1001)
        self.r.expand()
        self.quote("🍇" * 1001)
        self.assertEqual(self.items.count(), 0)
        self.assertFalse(self.p.evaluate("SparkReferences.any()"))
        self.quote("🍇" * 1000)
        self.assertEqual(self.items.locator("blockquote").text_content(), "🍇" * 1000)
        self.assertFalse(self.ui.posts)
