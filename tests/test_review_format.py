"""Public Talk captures and minimal excerpts. Malicious / malformed inputs are simulated."""
import json
import os
from pathlib import Path
import unittest

from spark_web.review_format import MAX_BYTES, render


def capture(variable, topic, excerpts):
    path = os.getenv(variable)
    if not path:
        return excerpts
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data["post_stream"]["posts"]
    if (data["id"] != topic or [r["id"] for r in rows] != data["post_stream"]["stream"]
            or any(r["topic_id"] != topic for r in rows)):
        raise ValueError("Unexpected Talk capture")
    return {r["post_number"]: r["cooked"] for r in rows}


class DisplayCopy(unittest.TestCase):
    def read(self, body):
        view = render(body)
        self.assertIsNotNone(view)
        self.assertEqual(view["schema"], "spark.review.format.v1")
        self.assertEqual(render(body), view)
        self.assertLessEqual(len(json.dumps(view, ensure_ascii=False).encode()), MAX_BYTES)
        grouped = {}
        for block in view["blocks"]:
            start, end = block["start"], block["end"]
            self.assertTrue(0 <= start < end <= len(view["text"]))
            kind = block["kind"]
            self.assertIn(kind, {"table", "row", "cell", "quote", "image", "link", "strike"})
            self.assertEqual(set(block) - {"kind", "start", "end"}, {"href"} if kind == "link" else set())
            grouped.setdefault(kind, []).append(view["text"][start:end])
        return view, grouped

    def test_tranfr_tables_quotes_images_and_links(self):
        rows = capture("SPARK_TRANFR_TOPIC", 10644, {
            1: "<table><thead><tr><th>Milestone</th><th>Timeline</th><th>Work</th></tr></thead></table>",
            2: "<blockquote><p><strong>Owner authority is determined</strong></p></blockquote>",
            30: '<img alt="image"><a href="https://github.com/salmansarwarr/Tranfr">GitHub</a>'})
        _, first = self.read(rows[1])
        self.assertIn("Milestone", first["cell"])
        self.assertIn("Timeline", first["row"][0])
        self.assertIn("Work", first["table"][0])
        _, second = self.read(rows[2])
        self.assertIn("Owner authority", second["quote"][0])
        last, final = self.read(rows[30])
        self.assertIn("image", final["image"])
        self.assertIn("https://github.com/salmansarwarr/Tranfr", [r.get("href") for r in last["blocks"]])

    def test_cellcat_public_tables_and_thumbnail_description_without_image_source(self):
        rows = capture("SPARK_CELLCAT_TOPIC", 11308, {
            23: '<a href="/u/xingtianchunyan">@xingtianchunyan</a>'
                '<table><tr><th>模块</th><th><code>code_hash</code></th></tr></table>'
                '<img title="Cellcat demo ">'})
        view, contents = self.read(rows[23])
        self.assertIn("code_hash", contents["cell"])
        self.assertIn("Cellcat demo", [s.strip() for s in contents["image"]])
        self.assertIn("https://talk.nervos.org/u/xingtianchunyan", [b.get("href") for b in view["blocks"]])
        self.assertNotIn("youtube-thumbnail", str(view))
        self.assertNotIn("2540917e646d39053f3dbe5f409c91aa8f12638b.jpeg", str(view))

    def test_redaction_across_inline_nodes_and_unicode_offsets(self):
        view, parts = self.read('<p>🙂<del>旧条款</del>新条款</p>'
                                '<blockquote>owner@<strong>example.org</strong> '
                                'sk-<b>abcdefghijk</b> Bearer <span>testvalue</span></blockquote>'
                                '<img src="https://example.org/remote" alt="说明 alice@abc.org">'
                                '<s>100 CKB</s> <strike>200 CKB</strike>')
        for forbidden in ("example.org", "abcdefghijk", "testvalue", "remote", "alice", "abc.org"):
            self.assertNotIn(forbidden, str(view))
        self.assertEqual(parts["strike"], ["旧条款", "100 CKB", "200 CKB"])
        self.assertTrue(parts["image"][0].startswith("说明"))

    def test_drop_active_elements_and_hostile_urls(self):
        bad = ["javascript:alert(1)", "vbscript:abc", "data:text/html,secret", "//example.org/path",
               "https://user:pw@example.org", "https://example.org/?token=private",
               "https://example.org/?%61ccess_token=private", "https://example.org/%0d%0aExample",
               "https://example.org/path#api_key=test", "https://example.org/sk-abcdefgh",
               "https://example.org/a%40domain.test", "https://app.notion.com/p/internal",
               "https://127.0.0.1/hidden", "https://[invalid", "https://example.org:99999/"]
        body = ('<p hidden>removed</p><script>removed</script><svg><title>removed</title></svg>'
                '<iframe src="https://example.org/path">removed</iframe>'
                '<style>removed</style><img src="removed" alt="safe" onerror="removed">'
                '<a href="https://github.com/nervosnetwork/ckb" onclick="removed">CKB</a>'
                '<p>https://example.org/?token=private</p>')
        view, parts = self.read(body + "".join(f'<a href="{url}">label</a>' for url in bad))
        self.assertEqual(parts["link"], ["CKB"])
        for forbidden in ("removed", "private", "<", ">", "example.org", "javascript:", "onerror"):
            self.assertNotIn(forbidden, str(view))

    def test_plain_fallback_on_unsupported_broken_or_oversized_markup(self):
        for body in (None, 14, {}, "", "plain", "<div>text</div>", "<a href='data:x'>x</a>",
                     "<del>unclosed", "<del><i>x</del></i>", "<![bad]>", "<del>\ud800</del>",
                     "<div>" * 33 + "<s>x</s>" + "</div>" * 33, "<img alt='x'>" * 513,
                     "<br>" * 2001 + "<del>test</del>", "<del>" + "a" * 32769 + "</del>",
                     "<del>" + "汉" * 23000 + "</del>", "<del>" + "a" * 100000 + "</del>"):
            self.assertIsNone(render(body))
