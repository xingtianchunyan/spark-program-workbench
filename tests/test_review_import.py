import unittest

from spark_web.review_import import parse_review_drafts


class ReviewImportParserTests(unittest.TestCase):
    def test_parses_chinese_and_aliases_and_preserves_markdown(self):
        rows = parse_review_drafts(
            "标题：A\r\n链接：https://talk.nervos.org/t/a/101\r\n正文：\r\n"
            "Hi,\r\n\r\n**Body**\r\n  indented\r\n---\r\n"
            "URL: 202\ncontent:\nSecond"
        )

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "A")
        self.assertEqual(
            [row["topic_url"] for row in rows],
            ["https://talk.nervos.org/t/101", "https://talk.nervos.org/t/202"],
        )
        self.assertEqual(rows[0]["content"], "Hi,\n\n**Body**\n  indented")
        self.assertEqual(rows[1]["content"], "Second")
        self.assertTrue(all(row["selected"] for row in rows))
        self.assertTrue(all(row["error"] == "" for row in rows))

    def test_title_is_optional_and_all_topic_url_aliases_work(self):
        rows = parse_review_drafts(
            "帖子 URL：https://talk.nervos.org/t/301\n内容：甲\n---\n"
            "topic_url: /t/slug/302\n回复草稿：乙"
        )

        self.assertEqual([row["title"] for row in rows], ["", ""])
        self.assertEqual(
            [row["topic_url"] for row in rows],
            ["https://talk.nervos.org/t/301", "https://talk.nervos.org/t/302"],
        )
        self.assertTrue(all(row["selected"] for row in rows))

    def test_field_names_and_colons_are_case_insensitive(self):
        rows = parse_review_drafts(
            "TITLE: Demo\nUrL：/t/303\nCoNtEnT: Body"
        )

        self.assertEqual(rows[0]["title"], "Demo")
        self.assertEqual(rows[0]["topic_url"], "https://talk.nervos.org/t/303")
        self.assertEqual(rows[0]["content"], "Body")

    def test_content_keeps_field_like_lines_and_trims_only_boundary_blanks(self):
        rows = parse_review_drafts(
            "标题：Demo\n链接：304\n正文：\n\n"
            "  first\n标题：这是正文，不是字段\n\nlast  \n\n"
        )

        self.assertEqual(
            rows[0]["content"],
            "  first\n标题：这是正文，不是字段\n\nlast  ",
        )

    def test_empty_blocks_are_ignored(self):
        rows = parse_review_drafts("---\n\n---\n链接：305\n正文：Body\n---\n")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["topic_url"], "https://talk.nervos.org/t/305")

    def test_unparseable_nonempty_input_returns_visible_error(self):
        rows = parse_review_drafts("这不是一个可识别的草稿")

        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["selected"])
        self.assertIn("正文", rows[0]["error"])

    def test_markdown_headings_split_drafts_and_preserve_body(self):
        rows = parse_review_drafts(
            "说明：这段前言不是草稿。\n\n## In-Progress\n\n"
            "### 1. MeterNet\n\nHi @Timilehin_Olowu,\n\nApproved update.\n\nBest,\nxingtian\n\n"
            "## Pending\n\n### 6. CKB Escrow Security Test Kit\n\nHi,\n\nRejected proposal.\n\nBest,\nxingtian"
        )

        self.assertEqual(
            [row["title"] for row in rows],
            ["MeterNet", "CKB Escrow Security Test Kit"],
        )
        self.assertEqual(
            rows[0]["content"],
            "Hi @Timilehin_Olowu,\n\nApproved update.\n\nBest,\nxingtian",
        )
        self.assertEqual(
            rows[1]["content"], "Hi,\n\nRejected proposal.\n\nBest,\nxingtian")
        self.assertTrue(all("缺少正文" not in row["error"] for row in rows))
        self.assertTrue(all("缺少帖子链接" in row["error"] for row in rows))

    def test_field_format_keeps_markdown_headings_inside_body(self):
        rows = parse_review_drafts(
            "标题：Demo\n链接：305\n正文：\nIntro\n\n### Details\n\nBody")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Demo")
        self.assertEqual(rows[0]["content"], "Intro\n\n### Details\n\nBody")
        self.assertTrue(rows[0]["selected"])

    def test_batch_keeps_nested_headings_and_code_in_each_draft(self):
        body = "主体说明\n\n### 验证方式\n核查内容\n\n\x60\x60\x60md\n正文：示例\n### 2. 示例\n\x60\x60\x60"
        rows = parse_review_drafts(
            f"### 1. Demo\n{body}\n\n## Pending\n\n### 2. Beta\n后续安排",
            [{"project": "Demo", "main_post_url": "https://talk.nervos.org/t/demo/101/15"},
             {"project": "Beta", "main_post_url": "https://talk.nervos.org/t/202/3?u=reviewer"}])
        self.assertEqual([(row["title"], row["content"], row["topic_url"]) for row in rows], [
            ("Demo", body, "https://talk.nervos.org/t/101"),
            ("Beta", "后续安排", "https://talk.nervos.org/t/202"),
        ])
        self.assertTrue(all(row["selected"] for row in rows))

    def test_field_format_keeps_horizontal_rules_and_normalizes_floor_links(self):
        raw = "链接：/t/example/101/15\n正文：\n开头\n---\n下一段\n---\n链接：/t/202/7\n正文：下一份"
        rows = parse_review_drafts(raw)
        self.assertEqual([row["content"] for row in rows], ["开头\n---\n下一段", "下一份"])
        self.assertEqual([row["topic_url"] for row in rows],
                         ["https://talk.nervos.org/t/101", "https://talk.nervos.org/t/202"])

    def test_invalid_links_are_rejected(self):
        cases = {
            "http://talk.nervos.org/t/401": "HTTPS",
            "https://example.com/t/401": "Talk",
            "https://talk.nervos.org/latest": "Topic",
            "https://talk.nervos.org/t/slug/not-a-number": "Topic",
        }
        for link, message in cases.items():
            with self.subTest(link=link):
                row = parse_review_drafts(f"链接：{link}\n正文：Body")[0]
                self.assertFalse(row["selected"])
                self.assertIn(message, row["error"])

    def test_missing_link_is_rejected(self):
        row = parse_review_drafts("标题：Demo\n正文：Body")[0]

        self.assertFalse(row["selected"])
        self.assertIn("链接", row["error"])

    def test_duplicate_fields_are_rejected(self):
        row = parse_review_drafts(
            "标题：A\n标题：B\n链接：501\n正文：Body"
        )[0]

        self.assertFalse(row["selected"])
        self.assertIn("重复", row["error"])
        self.assertIn("标题", row["error"])

    def test_unknown_field_before_content_is_rejected(self):
        row = parse_review_drafts("标签：测试\n链接：502\n正文：Body")[0]

        self.assertFalse(row["selected"])
        self.assertIn("未知字段", row["error"])

    def test_missing_and_empty_content_are_rejected(self):
        missing = parse_review_drafts("标题：A\n链接：503")[0]
        empty = parse_review_drafts("标题：A\n链接：503\n正文：\n \n")[0]

        self.assertFalse(missing["selected"])
        self.assertIn("正文", missing["error"])
        self.assertFalse(empty["selected"])
        self.assertIn("正文", empty["error"])

    def test_every_duplicate_topic_in_batch_is_unselectable(self):
        rows = parse_review_drafts(
            "标题：A\n链接：https://talk.nervos.org/t/a/601\n正文：One\n---\n"
            "标题：B\n链接：601\n正文：Two\n---\n"
            "标题：C\n链接：602\n正文：Three"
        )

        self.assertEqual(
            [row["error"] for row in rows],
            ["同一批次存在重复 Topic", "同一批次存在重复 Topic", ""],
        )
        self.assertEqual([row["selected"] for row in rows], [False, False, True])

    def test_duplicate_topic_is_reported_even_when_a_row_has_another_error(self):
        rows = parse_review_drafts(
            "链接：603\n正文：\n---\n链接：/t/slug/603\n正文：Valid"
        )

        self.assertTrue(all("同一批次存在重复 Topic" in row["error"] for row in rows))
        self.assertFalse(any(row["selected"] for row in rows))


if __name__ == "__main__":
    unittest.main()
