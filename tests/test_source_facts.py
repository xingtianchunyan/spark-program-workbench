"""Public evidence, no user directory, database, private archive or HTTP access."""
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest

from spark_web import chain, storage
from tools.source_facts import analyze


def post(number, text, user="writer", uid=123, **attrs):
    return dict(id=7000+number, post_number=number, topic_id=44, user_id=uid, username=user,
                created_at="2026-12-26T12:00:00Z", cooked=text, **attrs)


def topic(*rows):
    return {"44": dict(id=44, title="Spark", post_stream=dict(posts=list(rows), stream=[r["id"] for r in rows]))}


def select(result, kind, floor=None, key=None):
    return [row for row in result["facts"] if row["kind"] == kind and
            (floor is None or row["floor"] == floor) and (key is None or row["topic_id"] == key)]


class PublicFacts(unittest.TestCase):
    def test_complete_index_and_hidden_floor(self):
        snapshots = topic(post(1, "Weekly update"), post(2, "contact: hidden@example.org", hidden=True))
        result = analyze(snapshots)
        self.assertEqual([i["code"] for i in result["issues"]], ["restricted_post"])
        self.assertNotIn("hidden@", json.dumps(result))
        snapshots["44"]["post_stream"]["stream"].append(7003)
        result = analyze(snapshots)
        self.assertEqual(result["issues"][0]["code"], "invalid_topic_or_index")
        self.assertFalse(result["facts"])

    def test_public_clues_are_not_assignments_or_private_contacts(self):
        p = post(1, "<h1>项目名称</h1><p>团队联系方式 writer@example.org，每周三</p>"
                    "<p>交付物及里程碑</p><p>补充材料</p>", version=2)
        first = topic(p)
        original = deepcopy(first)
        result = analyze(first)
        self.assertEqual(first, original)
        self.assertEqual(result, analyze(original))
        self.assertLessEqual({"topic", "proposal", "revision", "team", "contact", "schedule",
                              "deliverable", "milestone", "supplement"}, set(result["counts"]))
        self.assertNotIn("writer@", json.dumps(result))
        clue = select(result, "contact")[0]
        self.assertEqual((clue["role"], clue["version"], clue["status"], clue["digest"]),
                         ("starter", 2, "candidate", storage.checksum(p["cooked"])))
        self.assertEqual(clue["url"], "https://talk.nervos.org/t/44/1")
        p["cooked"] = "Thanks!"
        self.assertNotEqual(select(analyze(first), "post")[0]["digest"], clue["digest"])

    def test_quotes_code_and_author_vs_committee(self):
        quote = '<aside class="quote" data-topic="45" data-post="2">我们决定批准该项目。 100 CKB</aside>'
        example = f"<pre><code>我们决定批准该项目。 {chain.MAIN_WALLET_ADDRESS}</code></pre>"
        result = analyze(topic(post(1, "我们决定批准该项目。"),
                               post(2, quote + example, "hanssen", 42),
                               post(3, "The committee has approved your proposal.", "Hanssen", 42)))
        self.assertEqual(select(result, "quote")[0]["target_topic"], "45")
        self.assertFalse(select(result, "amount"))
        self.assertEqual(select(result, "address")[0]["value"], chain.MAIN_WALLET_ADDRESS)
        self.assertEqual([(d["floor"], d["status"]) for d in select(result, "decision")], [(3, "candidate")])
        conflict = analyze(topic(post(1, "We approved your project.", "hanssen", 42),
                                 post(2, "We approved your project.", "Hanssen", 43)))
        self.assertFalse(select(conflict, "decision"))
        self.assertEqual({i["code"] for i in conflict["issues"]}, {"unresolved_author"})

    def test_old_notice_is_not_a_new_application(self):
        text = "项目公示。申请模板 和 会议纪要。季度报告汇率更正。"
        result = analyze(topic(post(1, text, "zz_tovarishch", 21), post(2, "谢谢！")))
        self.assertLessEqual({"announcement", "rule", "meeting", "statistic", "rate", "correction"},
                             set(result["counts"]))
        self.assertFalse(select(result, "proposal") or select(result, "request") or select(result, "amount"))
        self.assertEqual(select(result, "unclassified")[0]["floor"], 2)

    def test_compound_request_and_amount_precision(self):
        result = analyze(topic(post(1, "项目名称"), post(2, "请验收本阶段，并按原约定拨付 30,000 CKB。"),
                               post(3, "申请发放 20,000 CKB。$400.00 USD。62,015.60 CKB。")))
        self.assertEqual({r["value"] for r in select(result, "request", 2)}, {"review", "payment"})
        self.assertEqual([(r["value"], r["unit"]) for r in select(result, "amount")],
                         [("30000", "CKB"), ("20000", "CKB"), ("400.00", "USD"), ("62015.60", "CKB")])
        self.assertFalse(select(result, "decision"))

    def test_links_are_only_locators_and_raw_hash_has_no_assumed_chain(self):
        tx = "0x" + "aa" * 32
        raw = "0x" + "bb" * 32
        html = ('<img src="/uploads/demo.png"><a href="https://github.com/demo/repo?token=never">demo</a>'
                '<a href="https://u:p@example.com/secret">demo</a>'
                f'<aside class="onebox" data-onebox-src="https://etherscan.io/tx/{tx}">Preview</aside>'
                f'<pre>{raw}</pre>')
        result = analyze(topic(post(1, html)))
        self.assertEqual({e["value"]: e["network"] for e in select(result, "tx")}, {tx: "eth", raw: "unknown"})
        self.assertEqual(len(select(result, "link")), 2)
        self.assertNotIn("never", str(result))
        self.assertNotIn("u:p", str(result))

    def test_real_talk_snapshots_when_present(self):
        root = os.getenv("SPARK_PUBLIC_DIR")
        if root:
            sources = {k: json.loads((Path(root) / f"{k}.json").read_text(encoding="utf-8"))
                       for k in ("11308", "11421", "10098", "9844", "9700", "11041")}
        else:
            # CI: short excerpts from the public replies, with simulated metadata.
            sources = topic(post(1, "项目名称"), post(2, "请委员会审阅并确认 M4 结项验收。"))
        result = analyze(sources)
        self.assertIn("final", {r["value"] for r in select(result, "request", 23 if root else 2)})
        if root:
            self.assertTrue(select(result, "proposal", 1, "11421"))
            self.assertTrue(select(result, "address", 10, "10098"))
            self.assertEqual(len(select(result, "tx", 13, "9700")), 4)
            self.assertLessEqual({"review", "payment"},
                                 {e["value"] for e in select(result, "request", 19, "11041")})
            self.assertTrue(any(i["code"] == "disclosed_amount_conflict" and i["topic_id"] == "9844"
                                and i["amounts"] == ["34453", "35453"] for i in result["issues"]))
