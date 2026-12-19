"""Two independent logins replay public proposal IDs using only synthetic notes and offline model output."""
import http.cookiejar
import json
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import test_meeting_draft_api as api
from spark_web import access_codes, drafting_characters, liaison_corpus, role_reply_templates


WEEK = "2026-12-02"
LIAISON, MEMBER = "xingtianchunyan", "hanssen"
BASE = "yixiu.ckbfans.bit"


class CommitteeReplayTests(unittest.TestCase):
    def setUp(self):
        self.app = api.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        root = Path(self.app.tmp.name)
        self.enterContext(patch.object(liaison_corpus.config, "DATA_DIR", root))
        tracking = api.server.legacy.project_tracking
        self.enterContext(patch.object(tracking, "stage_history", return_value=[]))
        self.enterContext(patch.object(tracking, "load", return_value={}))
        self.app.data["characters"] = drafting_characters.reconcile_profiles(None)
        codes = access_codes.issue_batch("https://example.test", store=self.app.store,
                                         secret=api.server.SESSION_SECRET, root=root)["codes"]
        self.sessions = {}
        for account in (LIAISON, MEMBER):
            cookies = http.cookiejar.CookieJar()
            client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
            request = urllib.request.Request(self.app.base + "/api/login",
                                             data=json.dumps({"access_code": codes[account]}).encode(),
                                             headers={"Content-Type": "application/json"})
            with client.open(request, timeout=5) as response:
                csrf = json.load(response)["csrf_token"]
            token = next(cookie.value for cookie in cookies if cookie.name == "spark_session")
            self.sessions[account] = dict(token=token, csrf=csrf)
        self.assertNotEqual(self.sessions[LIAISON]["token"], self.sessions[MEMBER]["token"])

    def prepare(self, topic_id, title, first, second):
        topic = dict(self.app.pre_review_fixture(), id=int(topic_id), title=title)
        self.enterContext(patch.object(api.server.legacy, "fetch_topic", return_value=topic))
        for account, vote, note in (
            (MEMBER, "拒绝", first + "\n内部备注：PRIVATE_SENTINEL"),
            (BASE, "拒绝", second),
            ("zz_tovarishch", "待定", "请补交 PENDING_SENTINEL"),
        ):
            self.app.store.save_meeting_opinion(topic_id, WEEK, account, vote, note)
        return dict(topic_id=topic_id, opinion_week=WEEK, knowledge_mode="off",
                    template=role_reply_templates.AUTO_TEMPLATE)

    def draft(self, account, payload, body):
        with patch.object(self.app.tracker, "call_ai_api", return_value=(body, None)) as model:
            status, result = self.app.call("/api/ai/draft", payload, **self.sessions[account])
        self.assertEqual(status, 200, result)
        model.assert_called_once()
        self.assertEqual(result["draft_context"]["signer"]["account"], account)
        self.assertNotRegex(result["prompt"] + result["content"], "PRIVATE_SENTINEL|PENDING_SENTINEL")
        return result

    def replay(self, payload, mode, paragraphs):
        # Hold source, wording and citations constant. Only the authenticated user changes.
        body = "\n\n".join(f"{tag}{text}\n[[basis:{source}]]" for source, tag, text in paragraphs)
        drafts = []
        for account, role, position, name in ((LIAISON, LIAISON, "first", "xingtian"),
                                              (MEMBER, "Hanssen", "last", "Hanssen")):
            result = self.draft(account, payload, body)
            drafts.append(result)
            context = result["draft_context"]
            writing = context["writing"]
            self.assertTrue(context["template_automatic"])
            self.assertEqual(context["language"], "en")
            self.assertEqual((context["style_character"], writing["position"]), (role, position))
            self.assertFalse(context["style_manual"])
            self.assertEqual((writing["mode"], writing["base"]), (mode, BASE if mode == "edit" else ""))
            self.assertFalse(writing["manual"])
            self.assertEqual(writing["votes"], {"拒绝": 2, "待定": 1})
            self.assertEqual(writing["outcome"], "拒绝")
            self.assertFalse(writing["invitation"])
            self.assertIn("zz_tovarishch", writing["excluded"])
            self.assertIn("内部内容已排除", str(writing["warnings"]))
            self.assertNotRegex(str(writing["warnings"]), "遗漏|压缩|否定含义")
            text, decision = result["content"], context["fixed_decision"]
            self.assertIn("regrets to reject", decision)
            self.assertEqual(text.count(decision), 1)
            self.assertEqual(text.count("Best,"), 1)
            self.assertTrue(text.endswith(f"Best,\n{name}\nOn behalf of the Spark Program Committee"), text)
            self.assertNotRegex(text, r"(?i)resubmit|reapply|re-review|please provide|\[\[")
            evidence = result["draft_basis"]["paragraph_evidence"]
            self.assertNotRegex(str(evidence), "PRIVATE_SENTINEL|PENDING_SENTINEL")
            citations = {row["text"]: row["source_ids"] for row in evidence["paragraphs"]}
            self.assertCountEqual(citations[decision], ["C1", "C2"])
            for source, tag, fact in paragraphs:
                self.assertEqual(text.count(fact), 1, text)
                self.assertEqual(citations[fact], [source])
                self.assertEqual(evidence["sources"][source]["label"].split(" · ")[-1],
                                 MEMBER if source == "C1" else BASE)
                before = tag == "[[thanks]] " or (not tag and position == "last")
                self.assertEqual(text.index(fact) < text.index(decision), before, text)
        first, last = drafts
        self.assertEqual(first["draft_context"]["selected_template"], last["draft_context"]["selected_template"])
        self.assertEqual(first["draft_context"]["fixed_decision"], last["draft_context"]["fixed_decision"])
        self.assertEqual(first["draft_basis"]["paragraph_evidence"], last["draft_basis"]["paragraph_evidence"])
        self.assertNotEqual(first["draft_id"], last["draft_id"])
        self.assertEqual(len(self.app.store.review_drafts()), 2)
        for result in drafts:
            saved = self.app.store.review_draft(result["draft_id"])
            self.assertEqual(saved["draft_content"], result["content"])

    def test_ed25519_ccc(self):
        payload = self.prepare("11437", "ed25519-ccc", "适配样例值得肯定，尚无应用方需求。",
                               "现阶段投入过早，若生态变化，未来判断可能不同。")
        self.replay(payload, "compose", [
            ("C1", "[[thanks]] ", "Thank you for the adapter example."),
            ("C1", "", "No application team has yet demonstrated a need for this adapter."),
            ("C2", "", "It is too early to invest. Future ecosystem changes could alter that assessment."),
        ])

    def test_validating_fiber_signer(self):
        payload = self.prepare("11426", "validating-fiber-signer", "上游已有相似工作，建议与上游团队协调。",
                               "单独维护的必要性不清楚，社区用户可能面临两套配置。")
        self.replay(payload, "compose", [
            ("C1", "", "The upstream implementation already covers comparable work."),
            ("C2", "", "The need for independent maintenance is unclear."),
            ("C2", "", "Community users could face two different setup procedures."),
            ("C1", "[[closing]] ", "We suggest coordinating with the upstream team."),
        ])

    def test_ckb_script_regression_fixtures(self):
        payload = self.prepare("11264", "CKB Script Regression Fixtures", "独立维护还会增加版本同步成本。",
                               "谢谢你整理测试样本。\n我们认可复现边界行为的价值。\n"
                               "但现有测试目录已有类似覆盖。\n例如空输入案例可在原测试中复用。\n"
                               "目前尚无证据说明独立维护有额外收益。\n建议向现有仓库贡献验证过的样本。")
        self.replay(payload, "edit", [
            ("C2P1", "[[thanks]] ", "Thank you for collecting the test cases."),
            ("C2P2", "", "Reproducing edge cases has real value."),
            ("C2P3", "", "Existing test suites already cover similar behavior."),
            ("C2P4", "", "For example, the empty input case could be reused in the original tests."),
            ("C2P5", "", "The added benefit of independent maintenance has not yet been demonstrated."),
            ("C1", "", "Keeping separate versions in sync would add costs."),
            ("C2P6", "[[closing]] ", "We encourage contributing verified cases to existing repositories."),
        ])

    def test_switching_voice_does_not_switch_the_author_or_their_preferred_base(self):
        # Both notes qualify for editing. The liaison picks the more complete one;
        # the member's own complete note wins even under someone else's style.
        payload = self.prepare("101", "Example",
                               "我们认可这套工具的用途。\n但目前试用规模很小。维护成本也不确定。",
                               "感谢你展示工具原型。\n我们了解它的应用方向。\n"
                               "目前试用仅限小范围。\n后续维护成本尚不明确。")
        body = ("The tool is useful but the pilot is small.\n[[basis:C1,C2]]\n\n"
                "Maintenance costs remain uncertain.\n[[basis:C1,C2]]")
        for account, role, base, signer in ((LIAISON, "Hanssen", BASE, "xingtian"),
                                            (MEMBER, LIAISON, MEMBER, "Hanssen"),
                                            (MEMBER, "Hanssen", MEMBER, "Hanssen")):
            with self.subTest(account=account, role=role):
                result = self.draft(account, dict(payload, character=role, forum_username=BASE), body)
                context = result["draft_context"]
                self.assertTrue(context["style_manual"])
                self.assertEqual(context["style_character"], role)
                self.assertEqual(context["writing"]["base"], base)
                self.assertIn(f"Best,\n{signer}\n", result["content"])

    def test_disabled_voice_falls_back_to_the_authenticated_profile(self):
        profile = next(p for p in self.app.data["characters"] if p["id"] == LIAISON)
        profile["enabled"] = False
        payload = self.prepare("101", "Example", "未见使用场景。", "成本高。")
        result = self.draft(MEMBER, dict(payload, character=LIAISON),
                            "The use case is unclear and costs are high.\n[[basis:C1,C2]]")
        context = result["draft_context"]
        self.assertFalse(context["style_manual"])
        self.assertEqual(context["style_character"], "Hanssen")
        self.assertEqual(context["writing"]["position"], "last")
        self.assertIn("Best,\nHanssen\n", result["content"])
