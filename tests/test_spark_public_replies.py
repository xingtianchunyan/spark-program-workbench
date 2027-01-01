"""Replay the liaison's 50 replies for all five Oct 2–Jan 2 completions.

Default CI uses distilled findings, simulated minutes, model strings and receipts.
For full captures set SPARK_REPLY_TOPICS to an offline directory containing
history<TOPIC>.json (Talk JSON with the full post_stream) and run this module.
Target posts are oracles only. They never supply topic context, receipts or model
output. No attempt is made to infer historic votes from prose or to score a model.
"""
from datetime import datetime, timedelta, timezone
from html import unescape
import json
import os
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import test_first_payment as receipts
import test_meeting_draft_api as api
from spark_web import draft_templates, grant_history, grant_quote, legacy, role_reply_templates, timeline_funding_history


# Topic → project, original USD, locked CKB, prior paid CKB, displayed quote.
# Missing balance and the historical 2 CKB discrepancy must stop settlement.
GRANTS = {
    10338: ("Wallet Behaviour Intelligence", "900", "947369", "189474", "0.000950"),
    10448: ("zk-Lock", "900", "1084338", "216868", "0.00083"),
    10562: ("CKB-VM Sail", "1000", "1204820", "", "0.00083"),
    10644: ("Tranfr", "700", "697634", "139527", "0.001003"),
    11041: ("MeterNet", "680", "580700", "348420", "0.001171"),
}
# Public topic/floor, Beijing date, route, reconstructed note, substitute model
# body, independently checked marker in the public response (not a prompt).
CASES = (
    ("10338/2", "2026-06-06", "archived", "缺少核验说明。", "", "个人看法"),
    ("10338/4", "2026-06-20", "pending", "请解释周任务价值，并检查验证方法。", "Please review the weekly tasks and their value.", "weekly tasks"),
    ("10338/6", "2026-07-04", "approve", "申请范围涵盖行为数据和接口。", "", "947,369 CKB"),
    ("10338/8", "2026-07-07", "first", "首笔款项已支付。", "", "first installment"),
    ("10338/11", "2026-07-25", "remind", "近期未见进度，请告知目前情况，主动说明可能的延期。", "Could you share a progress update and flag any delays?", "progress"),
    ("10338/13", "2026-07-30", "answer", "停止以自建机器人模拟，转向真实主网钱包，说明现有做法的风险。", "Please stop using bots and base the analysis on real mainnet data.", "mainnet"),
    ("10338/20", "2026-08-26", "remind", "询问近况，简短更新也可以。", "Even a brief progress update would help.", "brief"),
    ("10338/22", "2026-09-08", "remind", "了解主网数据采集进度。", "How is the mainnet collection going?", "mainnet"),
    ("10338/24", "2026-09-18", "question", "请将 GitHub 中的最终研究结论同步至论坛。", "Please post the findings from GitHub on Talk.", "GitHub"),
    ("10338/26", "2026-09-24", "answer", "肯定已补交的研究结果，建议说明发现的分组。", "Please explain the observed groups and their interpretation.", "groups"),
    ("10338/27", "2026-09-30", "remind", "请分享最新进展。", "Could you send a short progress update?", "progress"),
    ("10338/29", "2026-10-10", "question", "请用通俗语言解释 5.1 节的各项特征和计算方法。", "Could you explain the feature definitions in Section 5.1 in plain language?", "5.1"),
    ("10338/31", "2026-10-20", "complete", "已完成特征定义评审。", "", "GitHub"),
    ("10338/33", "2026-10-31", "report", "核对钱包主网研究和分类标签。", "", "结项评价"),
    ("10448/4", "2026-08-01", "pending", "请修改预算以匹配范围。", "Please reconsider the budget for this work.", "budget"),
    ("10448/11", "2026-08-26", "first_reminder", "首份周报未发布，询问项目是否已开始。", "How is the project going? Please share the first update.", "first"),
    ("10448/14", "2026-09-03", "encourage", "表扬已连续两周按时更新。", "Two consecutive updates are great to see.", "consecutive"),
    ("10448/15", "2026-09-10", "encourage", "鼓励第三里程碑，可以先公布部分工作。", "Best wishes on your third milestone.", "third"),
    ("10448/17", "2026-09-10", "encourage", "肯定坚持，提醒照顾自己的健康。", "Take good care of your health.", "health"),
    ("10448/19", "2026-09-24", "answer", "说明对代码合并保持中立。", "We remain neutral on merging this PR.", "neutral"),
    ("10448/20", "2026-09-30", "question", "项目尚不满足结项条件，请说明如何让社区参与。", "请说明社区成员还有哪些参与机会。", "社区"),
    ("10448/22", "2026-10-10", "answer", "建议补充面向非开发者的使用说明。", "Please explain the practical uses for non-developers.", "non-developers"),
    ("10448/23", "2026-10-20", "encourage", "祝对方参会顺利。", "Enjoy CKCon!", "CKCon"),
    ("10448/25", "2026-10-30", "encourage", "关心近况，庆祝参会收获。", "很高兴你在 CKCon 收获很多。", "CKCon"),
    ("10448/30", "2026-11-18", "paid", "通过最终评审并有付款记录。", "", "867,472"),
    ("10448/32", "2026-12-18", "report", "核对集成路径和演示文档。", "", "结项评价"),
    ("10562/15", "2026-08-27", "remind", "请说明现有进展与困难。", "Could you share a progress update?", "progress"),
    ("10562/18", "2026-08-27", "personal", "祝对方保持健康。", "请优先照顾自己的健康。", "健康"),
    ("10562/20", "2026-09-10", "personal", "给对方鼓励，允许分享部分进展。", "进展暂缓时也可以先分享阶段成果。", "分享"),
    ("10562/24", "2026-09-24", "change", "允许延期，新的交付日期仍需对方回复。", "同意延期，请提供调整后的交付日期。", "延期"),
    ("10562/25", "2026-10-09", "encourage", "关心对方近况。", "祝你早日康复。", "康复"),
    ("10562/27", "2026-10-20", "question", "请补充给非技术人员阅读的文档。", "请补充一份面向非技术社区成员的文档。", "非技术"),
    ("10562/31", "2026-11-03", "personal", "还在评审中，暂未形成结论。", "评审仍在进行，请耐心等待。", "评审"),
    ("10562/33", "2026-11-06", "paid", "最终付款已有交易记录。", "", "963,856"),
    ("10562/34", "2026-11-18", "report", "技术交付已确认，首笔金额尚待核实。", "", "结项评价"),
    ("10644/7", "2026-08-27", "pending", "需提供可验证的界面。", "Please include a working front-end UI.", "front-end"),
    ("10644/9", "2026-09-03", "approve", "请落实恢复功能和 SDK。", "", "697,634 CKB"),
    ("10644/14", "2026-09-17", "first", "首笔付款已经完成，验收包含两项交付。", "", "139,527"),
    ("10644/15", "2026-09-30", "first_reminder", "首周更新尚未收到，请反馈。", "Could you share the first update?", "first"),
    ("10644/17", "2026-10-09", "encourage", "肯定首周进展。", "It is good to see the first update.", "first"),
    ("10644/45", "2026-12-04", "question", "打开演示页后点击 Try the sandbox 无反应，报告测试现象。", "测试时，点击 Try the sandbox 没有反应。", "sandbox"),
    ("10644/48", "2026-12-17", "paid", "项目已验收，记录交易凭据。", "", "558,107"),
    ("11041/2", "2026-10-31", "pending", "请增加一个社区可以验证的 MVP。", "Please include a community-testable MVP.", "MVP"),
    ("11041/4", "2026-11-05", "conditional", "请在报告中补充真实用户反馈。", "", "user feedback"),
    ("11041/6", "2026-11-06", "first", "首次打款完成。", "", "116,140"),
    ("11041/10", "2026-11-18", "answer", "额外测试硬件不在本次资助范围。", "测试硬件不在资助范围内。", "硬件"),
    ("11041/13", "2026-11-28", "defer", "先提供 M3 演示视频，观看后再考虑拨款。", "Could you provide the M3 demo video for review before we consider the interim request?", "video"),
    ("11041/16", "2026-12-04", "second", "第二笔款项已付。", "", "40%"),
    ("11041/20", "2026-12-17", "question", "请解释参与人数为何未达标，包括招募工作和实际效果。", "Could you explain the trial participation gap and what you did to recruit testers?", "trial"),
    ("11041/24", "2026-12-24", "partial", "仅按已验证技术部分验收，承认真实测试不足。", "", "partial completion"),
)
DECISIONS = {
    "pending": "待定", "approve": "通过", "conditional": "有条件通过",
    "answer": "回应问题", "encourage": "肯定与鼓励", "remind": "提醒更新", "first_reminder": "提醒更新",
    "question": "待补充说明", "defer": "待补充说明", "complete": "通过并结项",
    "paid": "通过并结项", "report": "通过并结项", "partial": "部分通过并结项",
}
STANDALONE = {"archived": "预审反馈", "personal": "进展 · 日常回应",
              "change": "预算、范围或工期变更", "first": "打款通知", "second": "打款通知"}
BLOCKED = {
    "10338/2": (400, "预审"), "10644/14": (409, "确认"),
    "10448/30": (400, "尾款"), "10448/32": (400, "尾款"),
    "10562/33": (400, "已发放"), "10562/34": (400, "已发放"),
}
# Bad model amount must be discarded in favour of the recorded settlement.
REPORT = """## 1. 结项评价 / Final Evaluation
已完成对照检查。

## 2. 评审过程 / Review Process
申请人补交材料后进行了复核。

## 3. 资金发放详情 / Funding Details
错误数字 9999998 CKB。

## 4. 委员会复盘 / Spark Committee Reflection
研究类项目应提前定义可核验的分类目标。

## 5. 总结 / Conclusion
应记录分类结果的使用限制。

## 交付物链接
https://talk.nervos.org/t/10338"""


def history(topic, floor, rows, pending):
    if rows:
        until = rows[floor]["created_at"]
        posts = []
        for key, post in sorted(rows.items()):
            if key >= floor or post["created_at"] >= until or post.get("hidden") or post.get("deleted_at"):
                continue
            # Older versions are not in this capture. Never feed later edits,
            # present-day Completion tags or unfiltered sidebars into a prior round.
            cooked = post["cooked"] if (post.get("updated_at") or post["created_at"]) < until else ""
            posts.append(dict(id=post["id"], username=post["username"], created_at=post["created_at"],
                              post_number=key, cooked=cooked))
    else:
        posts = [dict(id=topic, username="applicant", post_number=1, cooked=GRANTS[topic][0])]
    return dict(id=topic, title=GRANTS[topic][0], tags=["Pending" if pending else "In-Progress"],
                posts_count=len(posts), highest_post_number=posts[-1]["post_number"],
                post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))


def transaction(topic, floor):
    # The registry rejects a different receipt on an already verified first transfer.
    payment = timeline_funding_history.HISTORY.get(str(topic), {}).get(str(floor), {}).get("payment")
    return payment["tx_hash"] if payment else f"0x{topic:056x}{floor:08x}"


def resolution(topic, action, note, pending, tx):
    name, usd, locked, paid, _ = GRANTS[topic]
    row = dict(project=name, decision=DECISIONS[action], note=note,
               weekly_phase="pending" if pending else "in_progress",
               main_post_url=f"https://talk.nervos.org/t/{topic}")
    if pending:
        if action != "pending":
            row.update(budget=usd)
        return row
    row.update(review_scene="progress", internal_note="PRIVATE_TEST_NOTE")
    if action in ("first_reminder", "remind"):
        row.update(reminder_level="first" if action == "first_reminder" else "gentle")
    elif action in ("defer", "question"):
        row.update(review_scene="milestone" if action == "defer" else "final")
    elif action in ("complete", "paid", "partial", "report"):
        row.update(review_scene="final", grant_usd=usd, grant_ckb=locked, paid_ckb=paid,
                   reserved_ckb="0", grant_source="公开立项通知", funding_action="all", notice_format="short")
        if action == "report" and topic == 10338:
            # Reconstructed public notes from floors 25, 28–32. No target report text.
            row["checklist"] = (
                "第 25、28 楼申请人公布主网行为分析流程及观察结果，不足以验证钱包真实身份。\n"
                "第 29 楼委员会追问分组指标。第 30 楼申请人补充六个特征的定义和计算方法。\n"
                "第 31 楼要求文档同步，第 32 楼申请人提供特征定义链接 https://talk.nervos.org/t/10338/32 。\n"
                "本次复盘要区分可复现的行为分组与有独立标签证据的身份分类。")
        if action == "complete":
            row.update(follow_up="请先将最终特征定义文档同步到 GitHub，委员会确认后再发放剩余资助。",
                       settlement_status="approved")
        elif action == "partial":
            row.update(follow_up="请补正 H3 的测试环境和局限，并列明资助用途和每项金额。",
                       settlement_status="approved", settlement_basis="total", settlement_input="600",
                       settlement_condition="after", funding_action="approve", budget="192")
        else:
            amount = {10338: "757895", 10448: "867472", 10562: "963856", 10644: "558107"}[topic]
            row.update(settlement_status="paid", settlement_tx=tx, settlement_ckb=amount)
    return row


class PublicReplyRegression(unittest.TestCase):
    def setUp(self):
        parser = legacy.parse_post_from_topic
        self.app = api.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.enterContext(patch.object(legacy, "parse_post_from_topic", parser))
        self.enterContext(patch.object(legacy.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(legacy.project_tracking, "stage_history", return_value=[]))
        self.enterContext(patch.object(legacy, "load_cache", return_value={}))

    def captures(self):
        folder = os.getenv("SPARK_REPLY_TOPICS")
        if not folder:
            return {}
        data, expected = {}, {case[0] for case in CASES}
        seen = set()
        for topic in GRANTS:
            item = json.loads((Path(folder) / f"history{topic}.json").read_text(encoding="utf-8"))
            self.assertEqual(item["id"], topic)
            stream = item["post_stream"]
            self.assertEqual(stream["stream"], [p["id"] for p in stream["posts"]])
            data[topic] = {p["post_number"]: p for p in stream["posts"]}
            for key, post in data[topic].items():
                self.assertEqual(post["topic_id"], topic)
                if post["username"].casefold() == "xingtianchunyan" and post["created_at"] < "2027-01-02T16:00:00":
                    seen.add(f"{topic}/{key}")
        self.assertEqual(seen, expected)
        return data

    def replay(self, topic, floor, history_rows, date, action, note, stub):
        app = self.app
        pending = action in ("archived", "pending", "approve", "conditional")
        prior = history(topic, floor, history_rows, pending)
        tx = transaction(topic, floor)
        legacy.fetch_topic.side_effect = lambda tid: prior
        app.data.update(meetings=[], core_templates={}, templates={})
        payload = dict(topic_id=str(topic), knowledge_mode="off", manual_destination=True,
                       template=role_reply_templates.AUTO_TEMPLATE)
        if action == "complete":
            app.data["core_templates"]["结项 · 确认完成"] = {"fields": {"opening": "zh"}}
        if action == "change":
            key = STANDALONE[action]
            structure = draft_templates.defaults(key, builtin=True)
            structure.update(opening="zh", ending_language="zh")
            app.data["templates"][key] = dict(structure=structure, template="变更说明")
        elif re.search("[一-鿿]", stub):
            key = "里程碑评审" if action == "question" else "进展 · 日常回应"
            app.data["core_templates"][key] = {"fields": {"opening": "zh"}}
        if action in STANDALONE:
            if action == "first":
                amount = {10338: "189474", 10644: "139527", 11041: "116140"}[topic]
                wallet = "" if topic == 10644 else receipts.WALLET
                note = f"首笔款项已发放 20%，{amount} CKB，多签地址 {wallet}，交易哈希 {tx}"
            elif action == "second":
                note = f"通知语言：中文\n第二笔已打款 40%，232,280 CKB。交易哈希 {tx}"
            payload.update(standalone=True, supplement=note, template=STANDALONE[action])
        else:
            app.meeting.update(date=date, resolutions=[resolution(topic, action, note, pending, tx)])
            app.data["meetings"] = [app.meeting]
            payload.update(meeting_id="m1")
            if action == "report":
                payload.update(template="结项报告模板")
                stub = REPORT
        with patch.object(app.tracker, "call_ai_api", return_value=(stub, None)) as model:
            if action in ("approve", "conditional"):
                code, preview = app.call("/api/ai/draft", dict(payload, approval_preview=True))
                self.assertEqual(code, 409)
                terms = preview["approval_confirmation"]
                terms.pop("quote", None)
                scope = "Include a summary of actual user feedback." if action == "conditional" else ""
                payload.update(approval_terms=dict(terms, rate=GRANTS[topic][-1], scope=scope))
            code, result = app.call("/api/ai/draft", payload)
            if model.called:
                self.assertEqual(model.call_args.args[2], result["prompt"])
            return code, result, model.call_count

    def check_output(self, key, action, marker, result):
        doc = self.app.store.review_document(result["draft_id"])
        body = doc["draft_content"]
        self.assertEqual(body, result["content"])
        self.assertNotIn("PRIVATE_TEST_NOTE", result["prompt"] + body)
        self.assertNotIn("[[basis:", body)
        self.assertNotRegex(body, r"(?im)^\s*cc\s*[:：@]")
        if action == "report":
            self.assertEqual(body.count("## 3. 资金发放详情 / Funding Details"), 1)
            self.assertIn("757,895 CKB", body)
            self.assertIn("947,369 CKB", body)
            self.assertIn("189,474 CKB", body)
            self.assertNotIn("947,368 CKB", body)
            self.assertNotIn("9999998", body)
            self.assertIn("六个特征", result["prompt"])
            self.assertIn("身份分类", result["prompt"])
            return
        self.assertRegex(body, r"^(?:Hi |Hello |@|你好)")
        self.assertEqual(body.count("xingtian"), 1)
        if action in ("approve", "conditional"):
            project = int(key.split("/")[0])
            self.assertIn(GRANTS[project][1] + " USD", body)
            recalculated = grant_quote.total_ckb(GRANTS[project][1], GRANTS[project][-1])
            self.assertIn(f"{recalculated:,} CKB", body)
            self.assertEqual(recalculated - int(GRANTS[project][2]), {10338: -1, 10644: 272}.get(project, 0))
            if action == "conditional":
                self.assertIn("user feedback", body)
                self.assertIn("580,700 CKB", body)
            # A new quote cannot reproduce two printed historical totals.
            # Later settlement must use the locked terms, not these fresh conversions.
            return
        if action in ("first", "second", "paid"):
            self.assertIn(transaction(*map(int, key.split("/"))), body)
            self.assertEqual(body.count(receipts.WALLET), int(action == "first"))
            self.assertIn({"10338/8": "189,474", "10644/48": "558,107",
                           "11041/6": "116,140", "11041/16": "232,280"}[key], body)
            if action == "second":
                for term in ("第二笔资助", "40%", "已发放", "交易哈希", "请及时查收"):
                    self.assertIn(term, body)
                self.assertNotRegex(body, r"通知语言|(?i:please confirm|on behalf of|has been disbursed)")
            self.assertNotIn("published separately", body)
            return
        if action == "partial":
            self.assertRegex(body, "accepted work|accepted portion|partial completion")
        else:
            self.assertIn(marker.casefold(), body.casefold())
        self.assertNotRegex(body, r"(?i)has been disbursed|confirm receipt|交易哈希|请查收")
        if action == "pending":
            self.assertEqual(body.count("Pending"), 1)
        if action == "defer":
            self.assertIn("M3", body)
            self.assertNotRegex(body, r"(?i)has approved|will (?:pay|reimburse)")
        if action == "partial":
            for term in ("H3", "amount", "163,962", "192 USD"):
                self.assertIn(term, body)
            self.assertNotIn("Congratulations", body)
        if action == "complete":
            self.assertIn("委员会确认后再发放", body)
            self.assertIn("757,895 CKB", body)

    def test_final_inputs_agree_with_published_grants_not_repriced_totals(self):
        for topic, (_, usd, locked, _, _) in GRANTS.items():
            record = grant_history.GRANTS[str(topic)]
            self.assertEqual((usd, locked), (record["usd"], record["ckb"]))
            self.assertEqual(record["conflict"], topic in (10448, 10562))

    def test_all_public_turns_with_a_distinct_history_cut(self):
        captures = self.captures()
        self.assertEqual(len({row[0] for row in CASES}), 50)
        self.assertEqual(sum("2026-10-02" <= row[1] <= "2027-01-02" for row in CASES), 24)
        for key, date, action, note, stub, marker in CASES:
            with self.subTest(source="https://talk.nervos.org/t/" + key):
                topic, floor = map(int, key.split("/"))
                rows = captures.get(topic, {})
                if rows:
                    target = rows[floor]
                    published = datetime.fromisoformat(target["created_at"].replace("Z", "+00:00"))
                    self.assertEqual(str(published.astimezone(timezone(timedelta(hours=8))).date()), date)
                    text = unescape(re.sub(r"<[^>]+>", "", target["cooked"]))
                    self.assertIn(marker.casefold(), text.casefold())
                before = len(self.app.store.review_drafts())
                code, result, calls = self.replay(topic, floor, rows, date, action, note, stub)
                if key in BLOCKED:
                    status, reason = BLOCKED[key]
                    self.assertEqual((code, calls), (status, 0))
                    self.assertIn(reason, result["error"])
                    self.assertEqual(len(self.app.store.review_drafts()), before)
                    continue
                self.assertEqual(code, 200, result.get("error"))
                self.assertEqual(calls, int(bool(stub) or action == "report"))
                if calls:
                    # The test double cannot rescue missing input. Validate the
                    # actual provider prompt as well as the saved response.
                    self.assertIn(note.rstrip("。"), result["prompt"])
                    if stub:
                        self.assertNotIn(stub, result["prompt"])
                if rows:
                    self.assertNotIn(text, result["prompt"])
                    self.assertEqual(bool(re.search("[一-鿿]{4}", text)),
                                     bool(re.search("[一-鿿]{4}", result["content"])))
                    if action == "report":
                        for heading in ("结项评价", "评审过程", "资金发放详情", "委员会复盘", "总结", "交付物链接"):
                            self.assertIn(heading, text)
                            self.assertIn(heading, result["content"])
                self.check_output(key, action, marker, result)
        self.assertEqual(len(self.app.store.review_drafts()), 50 - len(BLOCKED))

    def test_missing_wallet_rechecks_the_same_transfer_before_creating_any_draft(self):
        # Tranfr #14 lacks a wallet in the public text. This test address is
        # supplied by an isolated operator, never attributed to the project.
        case = next(c for c in CASES if c[0] == "10644/14")
        code, result, calls = self.replay(10644, 14, self.captures().get(10644, {}), *case[1:5])
        self.assertEqual((code, calls), (409, 0))
        confirmation = result["first_payment_confirmation"]
        self.assertFalse(confirmation["wallet"])
        approved = dict(confirmation, confirmed=True, wallet=receipts.WALLET)
        tx = transaction(10644, 14)
        data = dict(topic_id="10644", template="打款通知", standalone=True, manual_destination=True,
                    knowledge_mode="off", supplement=f"首笔款项已发放 20%，139527 CKB，多签地址 ，交易哈希 {tx}")
        with patch.object(self.app.tracker, "call_ai_api", side_effect=AssertionError):
            code, _ = self.app.call("/api/ai/draft", dict(
                data, first_payment_confirmation=dict(approved, amount="99")))
            self.assertEqual(code, 400)
            self.assertFalse(self.app.store.review_drafts())
            code, notice = self.app.call("/api/ai/draft", dict(data, first_payment_confirmation=approved))
            self.assertEqual(code, 200, notice)
            self.assertIn("139,527 CKB", notice["content"])
            self.assertIn(tx, notice["content"])
            self.assertEqual(len(self.app.store.review_drafts()), 1)

    def test_reconciled_prior_payment_allows_a_retry_only_on_an_independent_fixture(self):
        # Never invent a correction to zk-Lock or CKB-VM. Use separate fictional
        # records for both failures and both document types.
        for index, prior in enumerate(("", "202")):
            for report, template in enumerate(("结项 · 确认完成", "结项报告模板")):
                topic = 90010 + 2 * index + report
                name = f"Independent{topic}"
                discussion = dict(id=topic, title=name, tags=["In-Progress"], post_stream=dict(
                    posts=[dict(id=1, post_number=1, username="tester", cooked="Independent demo")]))
                legacy.fetch_topic.side_effect = lambda tid: discussion
                row = dict(project=name, decision="通过并结项", weekly_phase="in_progress",
                           main_post_url=f"https://talk.nervos.org/t/{topic}", review_scene="final",
                           note="已核对交付结果。", grant_usd="100", grant_ckb="1000", paid_ckb=prior,
                           reserved_ckb="0", grant_source="隔离测试项目", settlement_status="paid",
                           settlement_tx=transaction(topic, 99), settlement_ckb="800")
                self.app.meeting.update(date="2026-12-23", resolutions=[row])
                self.app.data.update(meetings=[self.app.meeting], templates={}, core_templates={})
                data = dict(topic_id=str(topic), meeting_id="m1", template=template,
                            knowledge_mode="off", manual_destination=True)
                before = len(self.app.store.review_drafts())
                model_body = REPORT.replace("10338", str(topic))
                with self.subTest(template=template, prior=prior), patch.object(
                        self.app.tracker, "call_ai_api", return_value=(model_body, None)) as model:
                    code, error = self.app.call("/api/ai/draft", data)
                    self.assertEqual(code, 400, error)
                    self.assertIn("尾款" if prior else "已发放", error["error"])
                    self.assertEqual(len(self.app.store.review_drafts()), before)
                    model.assert_not_called()
                    row["paid_ckb"] = "200"
                    code, result = self.app.call("/api/ai/draft", data)
                    self.assertEqual(code, 200, result)
                    self.assertEqual(len(self.app.store.review_drafts()), before + 1)
                    self.assertEqual(model.call_count, int(report))
                    self.assertIn("800 CKB", result["content"])
                    self.assertIn(row["settlement_tx"], result["content"])
                    self.assertNotIn("9999998", result["content"])
