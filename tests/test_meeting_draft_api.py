from __future__ import annotations

import http.cookiejar
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

import spark_web.server as server
from spark_web import access_codes, draft_templates, drafting_characters, first_payment, meeting_drafts, role_reply_templates, weekly_report
from spark_web.storage import Store


read_local_data = server.legacy.load_data


class MeetingDraftApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(path=Path(self.tmp.name) / "fixture.db")
        self.token = "fixture-session-token"
        self.csrf = "fixture-csrf"
        with self.store.transaction() as db:
            db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                       ("operator", self.store.hash_password("unused"), "operator",
                        "xingtianchunyan", 1, server.utcnow()))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                       (server._team_token_hash(self.token), "operator", self.csrf,
                        "9999-01-01T00:00:00+00:00", server.utcnow()))
        self.meeting = {"id": "m1", "date": "2026-11-27", "title": "测试会议", "resolutions": [
            {"project": "Alpha", "decision": "通过", "round": "R1", "budget": "500",
             "note": "ALPHA_ONLY_REASON", "main_post_url": "https://talk.nervos.org/t/alpha/101"},
            {"project": "Beta", "decision": "待定", "round": "", "budget": "",
             "note": "BETA_ONLY_REASON", "main_post_url": "https://talk.nervos.org/t/beta/202"},
        ]}
        self.data = {"meetings": [self.meeting], "templates": {}, "characters": [],
                     "reply_tone_knowledge": ""}
        self.ai_calls = []

        def call_ai(provider, api_key, prompt, model, timeout=0):
            self.ai_calls.append(prompt)
            if "BETA_ONLY_REASON" in prompt:
                return None, "mock model failure"
            if "EMPTY_RESPONSE" in prompt:
                return "", None
            if "补充演示" in prompt:
                return "Provide a demo.", None
            return "测试草稿正文", None

        self.tracker = SimpleNamespace(
            load_knowledge_chunks=lambda: [],
            TEMPLATES={
                "Approved (通过通知)": {"desc": "通过", "template": "Decision: [本次决议]"},
                "Pending (打回待完善)": {"desc": "待定", "template": "Decision: [本次决议]"},
            },
            PHRASING_SECTION_MAP={}, PHRASING_DEFAULT_SECTIONS=[],
            ZZ_SECTION_MAP={}, ZZ_DEFAULT_SECTIONS=[],
            retrieve_knowledge_context=lambda *args, **kwargs: "",
            route_phrasing_sections=lambda *args, **kwargs: "",
            call_ai_api=call_ai,
        )
        self.patches = [
            patch.object(server, "STORE", self.store),
            patch.object(server, "TEAM_MODE", True),
            patch.object(server, "_LOGIN_ATTEMPTS", {}),
            patch.object(server, "tracker_module", return_value=self.tracker),
            patch.object(server, "load_env", return_value={}),
            patch.object(server.legacy, "load_data", side_effect=lambda: self.data),
            patch.object(server.legacy, "ai_settings", return_value={"provider": "kimi", "model": "test-model"}),
            patch.object(server.legacy, "tracker_module", return_value=self.tracker),
            patch.object(server.legacy, "topic_text",
                         side_effect=lambda value: {"id": server.legacy.topic_id_from_url(value)}),
            patch.object(server.legacy, "fetch_topic", side_effect=self.fetch_topic),
            patch.object(server.legacy, "parse_post_from_topic", side_effect=self.parse_post),
            patch.object(server.legacy, "find_post_by_project_name", return_value=""),
            patch.object(server.legacy, "get_ckb_usd_rate", return_value=(None, None)),
            patch.object(server.grant_quote, "fetch_quote",
                         return_value=dict(rate="0.001171", source="CoinGecko", as_of=int(time.time()))),
        ]
        for item in self.patches:
            item.start()
        self.web_server = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.web_server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.web_server.server_address[1]}"

    def tearDown(self):
        self.web_server.shutdown()
        self.web_server.server_close()
        self.thread.join(timeout=3)
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    @staticmethod
    def fetch_topic(topic_id):
        name = "Alpha" if str(topic_id) == "101" else "Beta"
        return {"id": int(topic_id), "title": name, "tags": ["Pending"]}

    @staticmethod
    def parse_post(topic):
        topic_id = str(topic["id"])
        return {"title": topic["title"], "author": "alice", "content": "已有事实",
                "full_url": f"https://talk.nervos.org/t/{topic['title'].lower()}/{topic_id}",
                "budget_amount": 500}

    def call(self, path, payload=None, *, authenticated=True, csrf=True, token=None):
        headers = {"Content-Type": "application/json"}
        if isinstance(payload, bytes):
            headers["Content-Type"] = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if authenticated:
            headers["Cookie"] = f"spark_session={token or self.token}"
        if csrf is True:
            headers["X-CSRF-Token"] = self.csrf
        elif isinstance(csrf, str):
            headers["X-CSRF-Token"] = csrf
        body = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            self.base + path, data=body,
            headers=headers, method="POST" if payload is not None else "GET")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def plan(self):
        status, result = self.call("/api/ai/meeting-drafts/plan", {"meeting_id": "m1"})
        self.assertEqual(status, 200, result)
        return result

    def draft_payload(self, row):
        return {"template": row["template"], "topic_url": row["main_post_url"],
                "meeting_id": "m1", "resolution_index": row["resolution_index"],
                "resolution_fingerprint": row["resolution_fingerprint"],
                "match_reason": row["match_reason"], "provider": "kimi", "model": "test-model"}

    def test_plan_requires_auth_csrf_and_does_not_call_ai(self):
        self.assertEqual(self.call("/api/ai/meeting-drafts/plan", {"meeting_id": "m1"},
                                   authenticated=False)[0], 403)
        self.assertEqual(self.call("/api/ai/meeting-drafts/plan", {"meeting_id": "m1"},
                                   csrf=False)[0], 403)
        self.assertEqual(self.call("/api/ai/meeting-drafts/plan", {"meeting_id": "m1"},
                                   csrf="wrong")[0], 403)
        result = self.plan()
        self.assertEqual(result["total"], 2)
        self.assertEqual([row["topic_id"] for row in result["items"]], ["101", "202"])
        self.assertEqual(result["items"][0]["current_tags"], ["Pending"])
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.store.review_drafts(), [])

    def test_member_keys_choose_default_style_and_keep_distinct_signed_drafts(self):
        batch = access_codes.issue_batch("https://example.test", store=self.store, secret=server.SESSION_SECRET,
                                         root=Path(self.tmp.name))
        self.data["characters"] = drafting_characters.reconcile_profiles(None)
        payload = {"template": "Approved (通过通知)", "topic_id": "101", "knowledge_mode": "off",
                   "supplement": "按确认的决议说明本次批准", "forum_username": "someone-else"}
        examples = {
            "xingtianchunyan": ("xingtianchunyan", "xingtian", "礼貌简明"),
            "zz_tovarishch": ("zz_tovarishch", "Hongzhou", "已批准待付"),
            "hanssen": ("Hanssen", "Hanssen", "协议、SDK、应用、演示"),
            "yixiu.ckbfans.bit": ("yixiu.ckbfans.bit", "Yixiu", "参与方式"),
        }
        draft_ids = set()
        for account, (character, name, style) in examples.items():
            with self.subTest(account=account):
                jar = http.cookiejar.CookieJar()
                client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
                login = urllib.request.Request(self.base + "/api/login",
                                               data=json.dumps({"access_code": batch["codes"][account]}).encode(),
                                               headers={"Content-Type": "application/json"}, method="POST")
                with client.open(login, timeout=5) as response:
                    csrf = json.load(response)["csrf_token"]
                token = next(cookie.value for cookie in jar if cookie.name == "spark_session")
                status, workbench = self.call("/api/workbench", token=token)
                self.assertEqual(status, 200, workbench)
                self.assertEqual(workbench["session"]["draft_identity"],
                                 {"account": account, "character_id": character, "name": name})
                status, result = self.call("/api/ai/draft", payload, token=token, csrf=csrf)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["draft_context"]["style_character"], character)
                self.assertTrue(result["content"].endswith(f"Best,\n{name}\nOn behalf of the Spark Program Committee"))
                self.assertIn(style, result["prompt"])
                self.assertNotIn("### 公开样本与观察", result["prompt"])
                draft_ids.add(result["draft_id"])
                if account == "hanssen":
                    choices = self.call("/api/ai/drafts/choices", payload, token=token, csrf=csrf)[1]["drafts"]
                    selected = next(item for item in choices if item["id"] == result["draft_id"])
                    self.assertGreater(selected["reply_number"], 1)
                    status, revised = self.call("/api/ai/draft", {
                        **payload, "character": "zz_tovarishch", "target_id": selected["id"],
                        "target_revision": selected["revision"]}, token=token, csrf=csrf)
                    self.assertEqual(status, 200, revised)
                    self.assertEqual(revised["draft_id"], result["draft_id"])
                    self.assertEqual(revised["draft_context"]["style_character"], "zz_tovarishch")
                    self.assertTrue(revised["content"].endswith("Best,\nHanssen\nOn behalf of the Spark Program Committee"))
        self.assertEqual(len(draft_ids), 4)
        self.assertEqual(len(self.store.review_drafts()), 4)

    def test_public_edit_reuses_a_grounded_reply_and_keeps_contribution(self):
        week = "2026-12-09"
        payload = {"topic_id": "101", "opinion_week": week, "knowledge_mode": "off",
                   "template": role_reply_templates.AUTO_TEMPLATE}
        review = ("感谢你分享最初的工具样例。\n\n我们认可自动化的价值，但仍有重叠。\n\n"
                  "目前仅有示例 A，尚未验证实际需求。\n\n鼓励向已有仓库贡献用例。")
        for name, vote, note in (
                ("hanssen", "拒绝", "独立工具的维护成本尚不明确。"),
                ("yixiu.ckbfans.bit", "拒绝", review),
                ("zz_tovarishch", "待定", "补充私有验证清单")):
            self.store.save_meeting_opinion("101", week, name, vote, note)
        body = ("[[thanks]] Thank you for sharing the initial examples.\n[[basis:C2]]\n\n"
                "Example A has not yet demonstrated demand.\n[[basis:C2]]\n\n"
                "Maintenance costs remain unclear.\n[[basis:C1]]\n\n"
                "[[closing]] We encourage you to contribute verified cases to existing repositories.\n[[basis:C2]]")
        with (patch.object(server.legacy, "fetch_topic", return_value=self.pre_review_fixture()),
              patch.object(server.legacy.project_tracking, "stage_history", return_value=[]),
              patch.object(self.tracker, "call_ai_api", return_value=(body, None)) as ai):
            for role in ("xingtianchunyan", "yixiu.ckbfans.bit", "Hanssen", "zz_tovarishch"):
                status, result = self.call("/api/ai/draft", {**payload, "character": role})
                self.assertEqual(status, 200, result)
                w = result["draft_context"]["writing"]
                self.assertEqual((w["mode"], w["base"]), ("edit", "yixiu.ckbfans.bit"))
                self.assertEqual(result["prompt"].count("维护成本尚不明确"), 1)
                self.assertNotIn("补充私有验证清单", result["prompt"])
                self.assertNotIn("如果你愿意继续", result["prompt"])
                text = result["content"]
                self.assertTrue(text.index("initial examples") < text.index("regrets to reject"))
                self.assertEqual(text.index("regrets to reject") > text.index("not yet"),
                                 role in ("Hanssen", "yixiu.ckbfans.bit"))
                self.assertIn("contribute verified cases", text)
                self.assertIn("Best,\nxingtian", text)
                self.assertNotIn("[[", text)
                self.assertEqual(text.count("Thank you"), 1)
                self.assertIn("C2", result["draft_basis"]["paragraph_evidence"]["sources"])
            self.assertEqual(ai.call_count, 4)
            status, result = self.call("/api/ai/draft", {**payload, "writing_mode": "edit",
                                                        "writing_base": "zz_tovarishch"})
            self.assertEqual(status, 400)
            self.assertEqual(ai.call_count, 4)
            status, result = self.call("/api/ai/draft", {**payload, "writing_mode": "compose"})
            self.assertEqual(result["draft_context"]["writing"]["mode"], "compose")

    def test_two_explicit_votes_required_to_invite_a_new_application(self):
        week = "2026-12-09"
        payload = {"topic_id": "101", "opinion_week": week, "knowledge_mode": "off",
                   "template": role_reply_templates.AUTO_TEMPLATE}
        self.store.save_meeting_opinion("101", week, "hanssen", "拒绝 · 可重提", "缺少使用场景")
        body = "Please consider contributing to existing repositories. You may resubmit the proposal."
        with (patch.object(server.legacy, "fetch_topic", return_value=self.pre_review_fixture()),
              patch.object(self.tracker, "call_ai_api", return_value=(body, None))):
            for vote in ("拒绝", "拒绝 · 可重提"):
                self.store.save_meeting_opinion("101", week, "zz_tovarishch", vote, "已有工具覆盖")
                status, result = self.call("/api/ai/draft", payload)
                self.assertEqual(status, 200, result)
                self.assertEqual(result["draft_context"]["writing"]["mode"], "compose")
                self.assertIn("contributing", result["content"])
                self.assertEqual("may resubmit" in result["content"], vote != "拒绝")

    def test_edit_selection_short_names_and_private_material(self):
        from spark_web import committee_writing as cw
        for title, expected in [("Tool-kit: Long Title", "Tool-kit"), ("A-B — Description", "A-B"),
                                ("Spark Program | A-B C", "A-B C"), ("App｜简介", "App")]:
            self.assertEqual(draft_templates.reply_project_name(title), expected)
        profile = drafting_characters.public_profile(None)
        note = "感谢你提交完整的案例。\n我们认可这个方向的价值。\n不过目前的工具已经能解决问题。"
        rows = [{"username": user, "decision": "拒绝", "note": note + "\n仅供内部：秘密"}
                for user in ("hanssen", "zz_tovarishch")]
        for user in ("hanssen", "zz_tovarishch"):
            material, info = cw.prepare({"items": rows, "votes": {"拒绝": 2}}, "拒绝", {},
                                        {"account": user}, profile, "")
            self.assertEqual(info["base"], user)
            self.assertNotIn("秘密", str(material))
        rows[0]["note"] = "范围不符"
        rows[1]["note"] = ""
        _, info = cw.prepare({"items": rows, "votes": {"拒绝": 2}}, "拒绝", {}, None, profile, "")
        self.assertEqual(info["mode"], "brief")

    def confirmed_notice(self, payload, **updates):
        status, result = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 409, result)
        terms = dict(result["approval_confirmation"], **updates)
        return self.call("/api/ai/draft", dict(payload, approval_terms=terms))

    def assert_grant_notice(self, text, usd, rate, total):
        """Verify the opening and the three sections independently of Markdown emphasis."""
        plain = text.replace("**", "")
        for title in ("1. Funding & Wallet Address", "2. Weekly Sync", "3. Proposal Content Lock"):
            self.assertEqual(plain.count(title), 1, plain)
        opening, funding = plain.split("1. Funding & Wallet Address")
        funding, weekly = funding.split("2. Weekly Sync")
        weekly, lock = weekly.split("3. Proposal Content Lock")
        self.assertIn(f"{usd} USD (100% paid in CKB at {rate} USD/CKB, approximately {total} CKB)", opening)
        self.assertIn(f"{usd} USD", funding)
        self.assertIn(f"{total} CKB", funding)
        self.assertRegex(funding.lower(), r"fixed|remains? unchanged|will not change")
        self.assertIn("exchange rate", funding.lower())
        self.assertIn("week", weekly.lower())
        self.assertTrue(lock.strip())
        self.assertNotRegex(plain, r"(?m)^4\. ")
        return opening, funding

    def test_opinion_plan_keeps_other_topics_when_execution_requires_confirmation(self):
        from spark_web import agenda_rounds

        week = "2026-12-23"
        def fetch(topic_id):
            return dict(id=int(topic_id), title=f"Example {topic_id}",
                        tags=["In-Progress"] if str(topic_id) == "101" else [])
        with self.store.transaction() as conn:
            agenda_rounds.write(conn, "101", week, dict(number=1, bucket="in_progress",
                                                       execution_override="milestone"))
        for user in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("202", week, user, "拒绝", "需求缺少独立验证")
        with patch.object(server.legacy, "fetch_topic", side_effect=fetch):
            for user in ("hanssen", "zz_tovarishch"):
                self.store.save_meeting_opinion("101", week, user, "通过评审", "同意", review_scene="milestone")
                status, plan = self.call("/api/ai/opinion-drafts/plan", {"week": week})
                self.assertEqual(status, 200, plan)
                rows = {row["topic_id"]: row for row in plan["items"]}
                self.assertEqual((plan["ready"], rows["202"]["selected"]), (1, True))
                row = rows["101"]
                self.assertEqual((row["status"], row["selected"]), ("needs_review", False))
                self.assertIn("周纪要", row["error"])
                status, err = self.call("/api/ai/draft", dict(topic_id="101", opinion_week=week,
                                        template=role_reply_templates.AUTO_TEMPLATE, opinion_batch=True,
                                        opinion_fingerprint=row["committee_opinions"]["fingerprint"]))
                self.assertEqual(status, 400, err)
        self.assertFalse(self.ai_calls)

    def test_opinion_execution_reuses_the_confirmed_milestone_and_automatic_progress_minutes(self):
        from spark_web import agenda_rounds, weekly_minutes

        week = "2026-12-23"
        cases = (("101", "milestone", "通过评审", "M2 的演示与交付物均已核对。"),
                 ("202", "progress", "提醒更新", "请更新测试进展。"))
        for topic, scene, decision, note in cases:
            with self.store.transaction() as conn:
                agenda_rounds.write(conn, topic, week, dict(number=1, bucket="in_progress",
                                    title="Project " + topic, execution_override=scene, execution_scene=scene))
            for user in ("hanssen", "zz_tovarishch"):
                self.store.save_meeting_opinion(topic, week, user, decision, note, review_scene=scene)
        with self.store.transaction() as conn:
            self.assertEqual([r["decision"] for r in weekly_minutes.resolutions(conn, week)], ["提醒更新"])
            weekly_minutes.confirm(conn, "101", week, "xingtianchunyan",
                                   dict(decision="通过评审", review_scene="milestone",
                                        milestone_id="M2", note=cases[0][3]), server.utcnow())
        with patch.object(server.legacy, "fetch_topic", side_effect=lambda t: dict(
                id=int(t), title="Project " + str(t), tags=["In-Progress"])):
            status, plan = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, plan)
            rows = {row["topic_id"]: row for row in plan["items"]}
            for topic, scene, decision, _ in cases:
                row = rows[topic]
                self.assertTrue(row["selected"], row)
                self.assertEqual(row["draft_situation"]["recorded_decision"], decision)
                status, result = self.call("/api/ai/draft", dict(topic_id=topic, opinion_week=week,
                    opinion_fingerprint=row["committee_opinions"]["fingerprint"],
                    template=row["template"], opinion_batch=True, knowledge_mode="off"))
                self.assertEqual(status, 200, result)
                self.assertEqual(result["draft_context"]["draft_situation"], row["draft_situation"])
                basis = self.store.review_document(result["draft_id"])["basis"]
                self.assertEqual(basis["meeting_id"], "async-" + week)
                self.assertEqual(basis["resolution"]["review_scene"], scene)
                self.assertEqual(basis["resolution"]["funding_action"], "none")
                self.assertTrue(result["content"].strip())
                if topic == "101":
                    self.assertIn("M2", result["content"])

    def test_skipped_or_deferred_ballots_cannot_create_a_formal_draft_without_a_host(self):
        from spark_web import agenda_rounds, weekly_minutes

        week = "2026-12-23"
        with self.store.transaction() as conn:
            for topic in ("101", "202"):
                agenda_rounds.write(conn, topic, week, dict(number=1, bucket="pre_review", title="Example"))
        for topic in ("101", "202"):
            for user in ("hanssen", "zz_tovarishch"):
                self.store.save_meeting_opinion(topic, week, user, "拒绝", "缺少独立使用场景。")
        with self.store.transaction() as conn:
            weekly_minutes.preserve_skipped_ballot(conn, "101", week)
            weekly_minutes.defer(conn, "202", week)
        with patch.object(server.legacy, "fetch_topic", side_effect=lambda t: dict(self.pre_review_fixture(), id=int(t))):
            status, plan = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, plan)
            self.assertEqual(plan["total"], 2)
            for row in plan["items"]:
                self.assertEqual((row["status"], row["selected"]), ("needs_review", False))
                status, err = self.call("/api/ai/draft", dict(topic_id=row["topic_id"], opinion_week=week,
                    template=role_reply_templates.AUTO_TEMPLATE))
                self.assertEqual(status, 400, err)
                self.assertIn("主持人", err["error"])
        self.assertFalse(self.ai_calls)

    def test_opinion_plan_and_generation_reject_contrary_minutes_for_the_same_round(self):
        from spark_web import agenda_rounds

        week = "2026-11-25"
        row = self.meeting["resolutions"][0]
        for user in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("101", week, user, "拒绝", "需求缺少独立验证")
        with patch.object(server.legacy, "fetch_topic", return_value=self.pre_review_fixture()):
            status, plan = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, plan)
            current = plan["items"][0]
            self.assertEqual((current["status"], current["selected"]), ("needs_review", False))
            self.assertIn("冲突", current["error"])
            payload = dict(topic_id="101", opinion_week=week, template=role_reply_templates.AUTO_TEMPLATE,
                           opinion_fingerprint=current["committee_opinions"]["fingerprint"])
            for batch in (False, True):
                status, err = self.call("/api/ai/draft", dict(payload, opinion_batch=batch))
                self.assertEqual(status, 400, err)
                self.assertIn("冲突", err["error"])
            self.assertEqual(self.ai_calls, [])
            self.assertEqual(self.store.review_drafts(), [])
            with self.store.transaction() as conn:
                agenda_rounds.write(conn, "101", week, dict(number=2, bucket="pre_review"))
            self.assertEqual(row["round"], "R1")
            status, plan = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertTrue(plan["items"][0]["selected"], plan)
            def save_current_minutes(*args, **kwargs):
                row["round"] = "第 2 轮"
                return "Do not save this result.", None
            with patch.object(self.tracker, "call_ai_api", side_effect=save_current_minutes):
                status, err = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 409, err)
            self.assertIn("纪要", err["error"])
            self.assertEqual(self.store.review_drafts(), [])

    def test_formal_opinion_requires_confirmation_and_a_public_reason_on_the_same_side(self):
        week = "2026-12-23"
        path = "/api/ai/opinion-drafts/plan"
        with patch.object(server.legacy, "fetch_topic", return_value=self.pre_review_fixture()):
            self.store.save_meeting_opinion("101", week, "hanssen", "拒绝", "只有一票")
            status, err = self.call("/api/ai/draft", dict(topic_id="101", opinion_week=week,
                                    template=role_reply_templates.AUTO_TEMPLATE, draft_outcome="rejected"))
            self.assertEqual(status, 400, err)
            self.assertIn("review_confirmation", err)
            for decision in ("拒绝", "待定"):
                self.store.save_meeting_opinion("101", week, "hanssen", decision, "")
                self.store.save_meeting_opinion("101", week, "zz_tovarishch", decision, "仅供内部：不要外传")
                self.store.save_meeting_opinion("101", week, "yixiu.ckbfans.bit", "通过", "已有两个实际客户。")
                self.store.save_meeting_opinion("101", week, "xingtianchunyan", "", "参考其他产品")
                row = self.call(path, {"week": week})[1]["items"][0]
                self.assertEqual((row["status"], row["selected"]), ("needs_review", False), row)
                self.assertIn("理由", row["error"])
                payload = dict(topic_id="101", opinion_week=week, template=role_reply_templates.AUTO_TEMPLATE,
                               opinion_fingerprint=row["committee_opinions"]["fingerprint"])
                for batch in (False, True):
                    status, err = self.call("/api/ai/draft", dict(payload, opinion_batch=batch))
                    self.assertEqual(status, 400, err)
                    self.assertIn("理由", err["error"])
            self.assertEqual(self.ai_calls, [])
            self.assertEqual(self.store.review_drafts(), [])

    def test_initial_review_uses_same_formal_template_for_single_and_batch(self):
        topic = self.pre_review_fixture()
        week = "2026-12-09"
        payload = {"topic_id": "101", "opinion_week": week, "knowledge_mode": "off"}
        self.store.save_meeting_opinion("101", week, "hanssen", "通过", "有条件通过，条件是补充演示。")
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            key, original = self.seed_archived_review("101", week, "直接拒绝")
            status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual((status, preview["items"][0]["status"]), (200, "needs_review"))
            self.assertEqual(self.call("/api/ai/draft", {
                **payload, "template": role_reply_templates.AUTO_TEMPLATE})[0], 400)
            self.store.save_meeting_opinion("101", week, "zz_tovarishch", "通过", "同意现有条件。")
            status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            row = preview["items"][0]
            self.assertEqual((status, row["template"], row["selected"]), (200, "立项 · 有条件通过", True))
            self.assertIn("条件是补充演示", row["match_evidence"][0]["text"])
            status, single = self.confirmed_notice({**payload, "template": role_reply_templates.AUTO_TEMPLATE},
                                                   amount="450", scope="补充演示。")
            self.assertEqual(status, 200, single)
            status, batch = self.confirmed_notice({
                **payload, "template": row["template"], "opinion_batch": True,
                "opinion_fingerprint": row["committee_opinions"]["fingerprint"]}, amount="450", scope="补充演示。")
            self.assertEqual(status, 200, batch)
            self.assertEqual(single["prompt"], batch["prompt"])
            for notice in (single,batch):
                self.assert_grant_notice(notice["content"], "450", "0.001171", "384,287")
                self.assertNotIn("0.001171",notice["prompt"])
            self.assertIn("初次正式立项评审", single["prompt"])
            self.assertIn("有条件通过", single["prompt"])
            self.assertNotIn("INTERNAL_AI_ONLY", single["prompt"])
            for notice in (single, batch):
                self.assertNotIn("pre_review_recommendation", notice["draft_context"])
            self.assertEqual(self.store.get_meta(key), original)
            self.assertIn("On behalf of the Spark Program Committee", batch["content"])
            self.store.save_meeting_opinion("101", week, "zz_tovarishch", "拒绝", "需复核。")
            status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual((status, preview["items"][0]["status"]), (200, "needs_review"))
            self.assertEqual(self.call("/api/ai/draft", {
                **payload, "template": role_reply_templates.AUTO_TEMPLATE, "draft_outcome": "approved"})[0], 400)
            self.assertEqual(len(self.ai_calls), 2)

    def test_initial_review_selects_rejection_with_two_votes_against_one_pending(self):
        week = "2026-12-09"
        topic = self.pre_review_fixture()
        payload = {"topic_id": "101", "opinion_week": week, "knowledge_mode": "off",
                   "template": role_reply_templates.AUTO_TEMPLATE}
        self.store.save_meeting_opinion("101", week, "hanssen", "待定", "先核对验收方式")
        self.store.save_meeting_opinion("101", week, "yixiu.ckbfans.bit", "拒绝", "需求尚未验证")
        self.store.save_meeting_opinion("101", week, "zz_tovarishch", "拒绝 · 可重提", "如有新的使用场景可重提")
        self.store.save_meeting_opinion("101", week, "xingtianchunyan", "待定", "请附项目地址")
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            status, planned = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, planned)
            row = planned["items"][0]
            self.assertEqual((row["decision"], row["template"], row["selected"]), ("拒绝", "立项 · 拒绝", True))
            self.assertEqual(row["committee_opinions"]["votes"], {"拒绝": 2, "待定": 1})
            self.assertIn("请附项目地址", next(item["note"] for item in row["committee_opinions"]["items"]
                                                  if item["username"] == "xingtianchunyan"))
            status, generated = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, generated)
        self.assertIn("初次正式立项评审结论为「拒绝」", generated["prompt"])
        self.assertNotIn("如赞成拒绝的委员有明确的重提建议", generated["prompt"])
        self.assertNotIn("先核对验收方式", generated["prompt"])
        self.assertEqual(generated["draft_context"]["selected_template"], row["template"])
        self.assertEqual(len(self.ai_calls), 1)

    def test_plain_committee_rejection_removes_template_echo_and_resubmission_invitation(self):
        week = "2026-12-09"
        title = "Alpha Sync: Portable Notes Across Devices"
        topic = {**self.pre_review_fixture(), "title": title}
        self.store.save_meeting_opinion("101", week, "hanssen", "拒绝", "已有工具能完成相同工作。")
        self.store.save_meeting_opinion("101", week, "yixiu.ckbfans.bit", "拒绝", "暂不需要扩展到更多平台。")
        self.store.save_meeting_opinion("101", week, "zz_tovarishch", "待定", "请补充离线模式的测试记录。")
        first = draft_templates.PROPOSAL_REJECTION_FIRST
        decision = draft_templates.PROPOSAL_REJECTION_DECISION
        echo = "\n\n".join((
            first.replace("[project name]", "Alpha Sync"),
            decision.replace("[project name]", title),
            decision.replace("[project name]", "Alpha Sync"),
            "After reviewing the proposal, the committee has decided not to approve the project for funding "
            "at this time. The decision is based on the following reasons:\n"
            "1. The proposal does not explain why this work is necessary.\n[[basis:C1]]",
            "The committee has decided not to fund the proposal because the expected benefit is unclear.\n[[basis:C1]]",
            "The committee rejected the assumption that the existing tools had no equivalent feature.\n[[basis:C1]]",
            "The committee believes it is too early to expand to more platforms, and suggests revisiting the idea "
            "once there is more evidence of demand.\n[[basis:C2]]",
            "Should you wish to proceed, please provide a demonstration before resubmitting.",
        ))
        payload = {"topic_id": "101", "opinion_week": week, "knowledge_mode": "off",
                   "template": role_reply_templates.AUTO_TEMPLATE}
        with (patch.object(server.legacy, "fetch_topic", return_value=topic),
              patch.object(server.legacy.project_tracking, "stage_history", return_value=[]),
              patch.object(self.tracker, "call_ai_api", return_value=(echo, None))):
            status, drafted = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, drafted)
        content = drafted["content"]
        self.assertEqual(content.count("Thank you for your continued interest"), 1)
        self.assertEqual(content.count("regrets to reject"), 1)
        self.assertIn("does not explain why this work is necessary", content)
        self.assertIn("too early to expand to more platforms", content)
        self.assertNotIn("has decided not to approve", content)
        self.assertNotIn("decision is based", content)
        self.assertNotIn("has decided not to fund", content)
        self.assertIn("The expected benefit is unclear.", content)
        self.assertIn("rejected the assumption", content)
        self.assertNotIn("最多两条已确认的理由", drafted["prompt"])
        self.assertIn("suggests revisiting", content)
        self.assertTrue(drafted["draft_context"]["writing"]["warnings"])
        self.assertNotIn("Should you wish to proceed", content)
        self.assertNotIn("离线模式", drafted["prompt"])
        self.assertIn("禁止邀请补件、重提或复审", drafted["prompt"])

    def test_initial_review_suggests_pending_from_comment_without_counting_it(self):
        week = "2026-12-09"
        topic = self.pre_review_fixture()
        payload = {"topic_id": "101", "opinion_week": week, "knowledge_mode": "off",
                   "template": role_reply_templates.AUTO_TEMPLATE}
        self.store.save_meeting_opinion("101", week, "hanssen", "待定 · 需补证", "偏向拒绝，除非有实际探索")
        self.store.save_meeting_opinion("101", week, "zz_tovarishch", "拒绝", "现有工具已覆盖")
        self.store.save_meeting_opinion("101", week, "yixiu.ckbfans.bit", "", "我倾向于 Pending，理由是需具体 API 场景")
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            status, response = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 400, response)
            choice = response["review_confirmation"]
            self.assertEqual(choice["votes"], {"待定": 1, "拒绝": 1})
            self.assertEqual(choice["suggested_decision"], "待定")
            self.assertEqual(len(self.ai_calls), 0)
            confirmed = {**payload, "draft_outcome": "deferred", "confirm_formal_review": True,
                         "opinion_fingerprint": choice["fingerprint"]}
            status, drafted = self.call("/api/ai/draft", confirmed)
            self.assertEqual(status, 200, drafted)
            self.assertEqual(drafted["draft_context"]["selected_template"], "立项 · 待补材料")
            self.assertIn("列出当前提案需补的证据，避免承诺补齐即通过", drafted["prompt"])
            self.assertIn("需具体 API 场景", drafted["prompt"])
            self.assertEqual(self.store.review_document(drafted["draft_id"])["reply_category"]["id"], "deferred")
            self.store.save_meeting_opinion("101", week, "yixiu.ckbfans.bit", "待定", "需具体 API 场景")
            self.assertEqual(self.call("/api/ai/draft", confirmed)[0], 409)
            status, drafted = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, drafted)
            self.assertEqual(drafted["draft_context"]["selected_template"], "立项 · 待补材料")
            self.assertEqual(len(self.ai_calls), 2)

    def test_active_funding_waits_without_applying_the_proposal_pending_template(self):
        old_name = "Pending (打回待完善)"
        status, catalog = self.call("/api/templates")
        self.assertEqual(status, 200)
        original = catalog["templates"][old_name]
        self.meeting["resolutions"][0].update(decision="待定", note="M2 拨款申请暂缓，请补复现记录。")
        with patch.object(server.legacy, "fetch_topic", return_value={
                "id": 101, "title": "Alpha", "tags": ["In-Progress"]}):
            status, planned = self.call("/api/ai/meeting-drafts/plan",
                                        {"meeting_id": "m1", "use_role_templates": True, "role_author": "hanssen"})
            self.assertEqual(status, 200, planned)
            row = planned["items"][0]
            self.assertIn("xingtianchunyan", row["template"])
            self.assertIn("拨款批准或暂缓", row["template"])
            expected = row["draft_situation"]
            self.assertEqual(expected["project_stage"]["id"], "in_progress")
            self.assertEqual(expected["request"]["ids"], ["funding"])
            self.assertEqual(expected["conclusion"]["id"], "deferred")
            for template in (role_reply_templates.AUTO_TEMPLATE, row["template"], old_name):
                status, reply = self.call("/api/ai/draft", {**self.draft_payload(row), "template": template})
                self.assertEqual(status, 200, reply)
                self.assertEqual(reply["draft_context"]["draft_situation"], expected)
                self.assertEqual(reply["draft_context"]["selected_template"],
                                 row["template"] if template == role_reply_templates.AUTO_TEMPLATE else template)
                self.assertNotIn(original["structure"]["sections"]["decision"], reply["prompt"])
                saved = self.store.review_document(reply["draft_id"])
                self.assertEqual(saved["basis"]["draft_context"]["draft_situation"], expected)
        self.assertEqual(self.call("/api/templates")[1]["templates"][old_name], original)

    def test_applicant_reply_helps_identify_a_funding_request_without_deciding_it(self):
        topic = {"id": 101, "title": "Alpha", "tags": ["In-Progress"], "post_stream": {"posts": [
            {"id": 1, "post_number": 1, "username": "alice", "cooked": "Proposal"},
            {"id": 2, "post_number": 2, "username": "alice", "cooked": "Could you approve the M2 funding request?"},
        ]}}
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            status, result = self.call("/api/ai/draft", {
                "template": role_reply_templates.AUTO_TEMPLATE, "topic_id": "101", "knowledge_mode": "off"})
        self.assertEqual(status, 200, result)
        context = result["draft_context"]
        self.assertEqual(context["draft_situation"]["request"]["ids"], ["funding"])
        self.assertEqual(context["draft_situation"]["request"]["floor"], 2)
        self.assertEqual(context["draft_situation"]["conclusion"]["id"], "unknown")
        self.assertEqual(context["selected_template"], "拨款审批")
        self.assertIn("M2 funding request", result["prompt"])

    def test_meeting_plan_honors_selected_role_template_and_uses_the_single_prompt(self):
        self.meeting["resolutions"][0].update(decision="待定", note="M2 拨款申请暂缓，请补交演示。")
        self.meeting["resolutions"][1].update(decision="待定", note="本轮需补充技术澄清。")
        template = next(name for name in role_reply_templates.library()
                        if "xingtianchunyan" in name and "拨款批准或暂缓" in name)
        with patch.object(server.legacy, "fetch_topic", return_value={
                "id": 101, "title": "Alpha", "tags": ["In-Progress"]}):
            status, planned = self.call("/api/ai/meeting-drafts/plan", {"meeting_id": "m1", "template": template})
            self.assertEqual(status, 200, planned)
            alpha, beta = planned["items"]
            self.assertEqual(alpha["template"], template)
            self.assertNotEqual(beta["template"], template)
            self.assertTrue(any("本项材料不符" in warning for warning in beta["warnings"]))
            payload = {**self.draft_payload(alpha), "knowledge_mode": "off"}
            status, batch = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, batch)
            status, single = self.call("/api/ai/draft", {
                key: value for key, value in payload.items()
                if key not in {"resolution_index", "resolution_fingerprint", "match_reason"}})
            self.assertEqual(status, 200, single)
        self.assertEqual(batch["prompt"], single["prompt"])

    def test_opinion_plan_and_single_auto_use_the_same_applicant_reply(self):
        week = "2026-12-02"
        self.store.save_meeting_opinion("101", week, "hanssen", "通过", "核对演示。")
        topic = {"id": 101, "title": "Alpha", "tags": ["In-Progress"], "post_stream": {"posts": [
            {"id": 1, "post_number": 1, "username": "alice", "cooked": "Proposal"},
            {"id": 2, "post_number": 2, "username": "alice", "cooked": "Please review my M2 funding request."},
        ]}}
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            status, planned = self.call("/api/ai/opinion-drafts/plan", {
                "week": week, "template": role_reply_templates.AUTO_TEMPLATE})
            self.assertEqual(status, 200, planned)
            row = planned["items"][0]
            self.assertIn("拨款批准或暂缓", row["template"])
            self.assertEqual(row["draft_situation"]["request"]["floor"], 2)
            shared = {"topic_id": "101", "knowledge_mode": "off", "opinion_week": week}
            status, single = self.call("/api/ai/draft", {**shared, "template": role_reply_templates.AUTO_TEMPLATE})
            self.assertEqual(status, 200, single)
            status, batch = self.call("/api/ai/draft", {**shared, "template": row["template"], "opinion_batch": True,
                "opinion_fingerprint": row["committee_opinions"]["fingerprint"]})
            self.assertEqual(status, 200, batch)
            status, selected = self.call("/api/ai/opinion-drafts/plan", {
                "week": week, "template": meeting_drafts.SIMPLE_TEMPLATE})
            self.assertEqual(status, 200, selected)
            self.assertEqual(selected["items"][0]["template"], meeting_drafts.SIMPLE_TEMPLATE)
        self.assertEqual(row["draft_situation"], single["draft_context"]["draft_situation"])
        self.assertEqual(batch["prompt"], single["prompt"])

    def test_cellcat_first_payment_keeps_the_facts_once_in_single_and_batch(self):
        wallet = ("ckb1qrg6n7rh4mfltcruh8zjkcdtjmgx7fg2u6yre3ls5fprmvyhdlyzzqvmyhr4"
                  "mge5cz0rfgtqfqyygvku2mkfcnsqw0g8f")
        tx_hash = "0xc2d2b4129cf5bf5ac0195b51ee9cb53dc0f85b66aad6d5c02bf8395ac59447d3"
        # Public reply 11308/16 used "multi-signature wallet" twice.
        wallet_line = ("The funding has been transferred to the project’s multi-signature wallet, "
                       f"multi-signature wallet address : `{wallet}` .")
        original = (
            "The first installment (20%, 129,032 CKB) has been disbursed.\n\n"
            f"{wallet_line}\n\n"
            f"Transaction hash [{tx_hash}](https://explorer.nervos.org/en/transaction/{tx_hash}).\n\n"
            "Please confirm receipt of the funds and we look forward to your first update."
        )
        body = original.replace(wallet_line, f"Project multi-signature wallet: `{wallet}`.")
        expected = ("Hi [@cool007zqw](https://talk.nervos.org/u/cool007zqw),\n\n" + body
                    + "\n\nBest,\\\nxingtian\\\nOn behalf of the Spark Program Committee")
        topic = {"id": 11308, "title": "CellCat", "tags": ["In-Progress"]}
        post = {**self.parse_post(topic), "author": "cool007zqw"}
        week = "2026-12-09"
        with patch.object(server.legacy, "fetch_topic", return_value=topic), \
             patch.object(server.legacy, "parse_post_from_topic", return_value=post):
            status, single = self.call("/api/ai/draft", {
                "topic_id": "11308", "template": role_reply_templates.AUTO_TEMPLATE,
                "supplement": original, "opinion_week": week})
            self.assertEqual(status, 200, single)
            self.assertEqual(single["content"], expected)
            self.assertEqual(single["content"].count("multi-signature wallet"), 1)
            self.assertEqual(single["content"].count(wallet), 1)
            self.store.save_meeting_opinion("11308", week, "xingtianchunyan", "", original)
            status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, preview)
            row = preview["items"][0]
            self.assertEqual(row["template"], first_payment.NAME)
            status, batch = self.call("/api/ai/draft", {
                "topic_id": "11308", "template": row["template"], "opinion_week": week, "opinion_batch": True,
                "opinion_fingerprint": row["committee_opinions"]["fingerprint"]})
            self.assertEqual(status, 200, batch)
            self.assertEqual(batch["content"], expected)
        self.assertEqual(self.ai_calls, [])
        mapping = self.store.review_document(batch["draft_id"])["basis"]["paragraph_evidence"]
        self.assertEqual(len(mapping["paragraphs"]), 3)
        self.assertIn(tx_hash, mapping["sources"]["PAY"]["url"])

    def test_first_payment_missing_fields_blocks_only_the_affected_row(self):
        week = "2026-12-09"
        self.store.save_meeting_opinion("101", week, "hanssen", "", "首笔资助已打款 20%，129,032 CKB。")
        self.store.save_meeting_opinion("202", week, "hanssen", "通过", "")
        status, planned = self.call("/api/ai/opinion-drafts/plan", {"week": week})
        self.assertEqual(status, 200, planned)
        rows = {row["topic_id"]: row for row in planned["items"]}
        self.assertEqual(rows["101"]["status"], "needs_review")
        self.assertIn("多签地址", rows["101"]["error"])
        self.assertNotEqual(rows["202"]["template"], first_payment.NAME)
        self.assertEqual(rows["202"]["status"], "pending")

    def test_later_payment_uses_one_fixed_notice_in_single_and_batch(self):
        week = "2026-12-09"
        tx_hash = "0x" + "a3" * 32
        note = f"第二笔已打款 45,000 CKB。交易哈希：{tx_hash}"
        self.store.save_meeting_opinion("101", week, "hanssen", "", note)
        status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
        self.assertEqual(status, 200, preview)
        row = preview["items"][0]
        self.assertIn("已打款与查收", row["template"])
        shared = {"topic_id": "101", "opinion_week": week}
        status, single = self.call("/api/ai/draft", {**shared, "template": role_reply_templates.AUTO_TEMPLATE})
        self.assertEqual(status, 200, single)
        status, batch = self.call("/api/ai/draft", {**shared, "template": row["template"], "opinion_batch": True,
            "opinion_fingerprint": row["committee_opinions"]["fingerprint"]})
        self.assertEqual(status, 200, batch)
        self.assertEqual(single["content"], batch["content"])
        self.assertIn("The second installment (45,000 CKB) has been disbursed.", batch["content"])
        self.assertIn(f"[{tx_hash}](https://explorer.nervos.org/en/transaction/{tx_hash})", batch["content"])
        self.assertIn("Please confirm receipt.", batch["content"])
        self.assertNotIn("wallet", batch["content"])
        self.assertNotIn("%", batch["content"])
        self.assertNotIn("next progress update", batch["content"])
        self.assertEqual(self.ai_calls, [])

    def test_payment_approval_or_ambiguous_amount_cannot_generate_a_paid_notice(self):
        wallet_example = "0x" + "b4" * 32
        with patch.dict(self.tracker.TEMPLATES, {
            "打款通知": {"desc": "", "template": "Payment template"},
        }):
            for note, error in (
                (f"第二笔已批准，45,000 CKB。拟交易：{wallet_example}", "已打款"),
                (f"第二笔已打款，45,000 CKB 或 48,000 CKB。交易：{wallet_example}", "实际金额"),
            ):
                with self.subTest(note=note):
                    status, result = self.call("/api/ai/draft", {
                        "topic_id": "101", "template": "打款通知", "supplement": note})
                    self.assertEqual(status, 400, result)
                    self.assertIn(error, result["error"])
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.store.review_drafts(), [])

    def test_template_guard_rechecks_the_new_template_for_the_same_signer_and_week(self):
        week = "2026-12-09"
        self.store.save_meeting_opinion("101", week, "hanssen", "待定", "补充交付说明。")
        status, plan = self.call("/api/ai/opinion-drafts/plan", {"week": week})
        self.assertEqual(status, 200, plan)
        row = plan["items"][0]
        payload = {"topic_url": row["main_post_url"], "template": row["template"], "opinion_week": week,
                   "opinion_batch": True, "opinion_fingerprint": row["committee_opinions"]["fingerprint"]}
        status, draft = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, draft)
        doc = self.store.review_document(draft["draft_id"], "operator")
        self.store.edit_review_draft(doc["id"], doc["revision"], "保留人工修改", "operator")
        guard = "/api/ai/drafts/template-guard"
        self.assertEqual(self.call(guard, payload)[1]["requires_confirmation"], False)
        other = "简洁决议通知" if row["template"] != "简洁决议通知" else "里程碑评审"
        self.assertEqual(self.call(guard, {**payload, "template": other})[1],
                         {"selected": True, "requires_confirmation": False,
                          "warnings": ["生成前可选择新建回复或重新生成已有草稿"]})

    def test_sequential_partial_failure_preserves_success_and_audits_errors(self):
        rows = self.plan()["items"]
        status, success = self.confirmed_notice(self.draft_payload(rows[0]))
        self.assertEqual(status, 200, success)
        self.assertGreater(success["draft_id"], 0)
        self.assertEqual(success["draft_basis"]["resolution"]["note"], "ALPHA_ONLY_REASON")
        self.assertNotIn("BETA_ONLY_REASON", success["prompt"])
        status, failure = self.call("/api/ai/draft", self.draft_payload(rows[1]))
        self.assertEqual(status, 500)
        self.assertIn("mock model failure", failure["error"])
        documents = self.store.review_drafts()
        self.assertEqual(len(documents), 1)
        saved = self.store.review_document(success["draft_id"])
        self.assertEqual(saved["basis"]["current_tags"], ["Pending"])
        self.assertEqual(saved["basis"]["resolution_index"], 0)
        audits = self.store.query("SELECT action,details_json FROM audit_events ORDER BY id")
        planned = next(row for row in audits if row["action"] == "ai_meeting_draft_planned")
        generated = next(row for row in audits if row["action"] == "ai_draft_generated")
        failed = next(row for row in audits if row["action"] == "ai_draft_failed")
        self.assertEqual(json.loads(planned["details_json"])["total"], 2)
        self.assertEqual(json.loads(generated["details_json"])["resolution_index"], 0)
        self.assertEqual(json.loads(failed["details_json"])["resolution_index"], 1)
        self.assertEqual(json.loads(failed["details_json"])["error_type"], "RuntimeError")
        self.assertNotIn("ALPHA_ONLY_REASON", failed["details_json"])
        self.assertNotIn("api_key", failed["details_json"])

    def test_opening_uses_thread_history_for_single_draft_and_saved_basis(self):
        def thread(topic_id, replied=False):
            posts = [{"post_number": 1, "username": "alice", "cooked": "<p>Proposal</p>"}]
            if replied:
                posts.extend([{"post_number": 2, "username": "Hanssen", "cooked": "Please clarify."},
                              {"post_number": 3, "username": "alice", "cooked": "Here are the details."}])
            return {"id": int(topic_id), "title": "Alpha", "post_stream": {"posts": posts}}

        self.tracker.TEMPLATES["Rejection (拒绝通知)"] = {
            "desc": "拒绝", "template": "Thank you for submitting the proposal."}
        for template, replied, old_opening, new_opening in [
            ("Pending (打回待完善)", False, "Thank you for revising the proposal.", "Thank you for submitting your proposal."),
            ("Rejection (拒绝通知)", True, "Thank you for submitting the proposal.", "Thank you for your reply."),
        ]:
            with self.subTest(template=template), \
                 patch.object(server.legacy, "fetch_topic", side_effect=lambda topic_id: thread(topic_id, replied)), \
                 patch.object(self.tracker, "call_ai_api", return_value=(
                     old_opening + "\n\n本次决定。\n\nThank you for submitting.\n\nBest,\nOld signer", None)):
                status, result = self.call("/api/ai/draft", {
                    "template": template, "topic_id": "101",
                    "supplement": "按记录说明本次决定", "knowledge_mode": "off"})
                self.assertEqual(status, 200, result)
                ending_key = "reply" if replied else "first"
                ending = draft_templates.ENDINGS["en"][ending_key]
                decision = (draft_templates.PROPOSAL_REJECTION_DECISION.replace("[project name]", "Alpha") + "\n\n"
                            if replied else "")
                self.assertEqual(result["content"],
                                 f"Hi @alice,\n\n{new_opening}\n\n{decision}本次决定。\n\n{ending}\n\n"
                                 + draft_templates.LIAISON_SIGNATURE)
                self.assertNotIn(old_opening, result["prompt"])
                self.assertEqual(result["draft_context"]["history"]["committee_replies"], int(replied))
                self.assertEqual(result["draft_context"]["ending_key"], ending_key)
                saved = self.store.review_document(result["draft_id"])
                self.assertEqual(saved["basis"]["draft_context"], result["draft_context"])

    def test_formal_proposal_rejection_uses_the_same_fixed_lines_in_single_and_batch(self):
        self.meeting["resolutions"][0].update(decision="拒绝", note="用途与现有项目重复。")
        topic = {"id": 101, "title": "Spark Program Proposal: Alpha", "tags": [], "post_stream": {"posts": [
            {"post_number": 1, "username": "alice", "cooked": "Proposal"},
        ]}}
        first = "Thank you for your continued interest in the Spark Program and for submitting the Alpha proposal."
        decision = ("The committee has completed its review and, after careful discussion, "
                    "regrets to reject the Alpha proposal at this time.")
        echo = f"**{first}**\n\n{decision}\n[[basis:D]]\n\nThe use case overlaps with existing work.\n[[basis:N1]]"
        with (patch.object(server.legacy, "fetch_topic", return_value=topic),
              patch.object(server.legacy.project_tracking, "stage_history", return_value=[]),
              patch.object(self.tracker, "call_ai_api", return_value=(echo, None))):
            row = self.plan()["items"][0]
            self.assertEqual(row["template"], "立项 · 拒绝")
            single = {"template": role_reply_templates.AUTO_TEMPLATE, "topic_id": "101", "meeting_id": "m1"}
            for payload in (single, self.draft_payload(row)):
                status, generated = self.call("/api/ai/draft", payload)
                self.assertEqual(status, 200, generated)
                self.assertTrue(generated["content"].startswith(f"Hi @alice,\n\n{first}\n\n{decision}\n\n"))
                self.assertEqual(generated["content"].count(first), 1)
                self.assertEqual(generated["content"].count(decision), 1)
                saved = self.store.review_document(generated["draft_id"])
                self.assertEqual(saved["basis"]["paragraph_evidence"]["paragraphs"], [
                    {"text": decision, "source_ids": ["D"]},
                    {"text": "The use case overlaps with existing work.", "source_ids": ["N1"]},
                ])
            week = "2026-12-09"
            self.store.save_meeting_opinion("101", week, "hanssen", "拒绝", "用途与现有项目重复。")
            self.store.save_meeting_opinion("101", week, "zz_tovarishch", "拒绝", "同意。")
            status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, preview)
            item = preview["items"][0]
            self.assertEqual(item["template"], "立项 · 拒绝")
            status, generated = self.call("/api/ai/draft", {
                "template": item["template"], "topic_id": "101", "opinion_week": week, "opinion_batch": True,
                "opinion_fingerprint": item["committee_opinions"]["fingerprint"]})
            self.assertEqual(status, 200, generated)
            self.assertTrue(generated["content"].startswith(f"Hi @alice,\n\n{first}\n\n{decision}\n\n"))
            saved = self.store.review_document(generated["draft_id"])
            self.assertEqual(saved["basis"]["paragraph_evidence"]["paragraphs"][0],
                             {"text": decision, "source_ids": ["C1", "C2"]})
            topic["tags"] = ["Rejection"]
            with patch.object(server.legacy.project_tracking, "stage_history", return_value=[
                    {"status": "Rejection", "summary": "当前 Talk 分类标签"}]):
                status, generated = self.call("/api/ai/draft", single)
            self.assertEqual(status, 200, generated)
            self.assertIn(first, generated["content"])
            topic["_fetch_incomplete"] = True
            status, generated = self.call("/api/ai/draft", single)
            self.assertEqual(status, 200, generated)
            self.assertNotIn(first, generated["content"])
            self.assertIn(decision, generated["content"])

    def test_executing_project_funding_rejection_does_not_reject_its_proposal(self):
        self.meeting["resolutions"][0].update(decision="拒绝", note="本次拒绝 M2 拨款申请。")
        topic = {"id": 101, "title": "Alpha", "tags": ["In-Progress"]}
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            status, generated = self.call("/api/ai/draft", {
                "template": role_reply_templates.AUTO_TEMPLATE, "topic_id": "101", "meeting_id": "m1"})
        self.assertEqual(status, 200, generated)
        self.assertEqual(generated["draft_context"]["draft_situation"]["request"]["ids"], ["funding"])
        self.assertNotIn("regrets to reject the Alpha proposal", generated["content"])

    def test_pagepay_pending_uses_public_review_history_and_compact_drafting(self):
        self.meeting["resolutions"][0].update(project="PagePay", decision="待定", note="立项待定。")
        self.store.save_meeting_opinion("101", "2026-11-25", "yixiu.ckbfans.bit", "待定",
                                        "原型已在 Fiber Devnet 运行。核对真实打印机、试点场地、付款与信任假设。")
        self.store.save_meeting_opinion("101", "2026-11-25", "zz_tovarishch", "待定",
                                        "演示用的是模拟打印机。先确认一台具体打印机和一处场地，"
                                        "核对正常打印、卡纸和取消的出纸记录与 Fiber 账单。")
        posts = [{"post_number": 1, "username": "Rendevor", "cooked": "<p>PagePay</p>"},
                 {"post_number": 2, "username": "xingtianchunyan", "cooked": "I have set the status to Submitted."}]
        topic = {"id": 101, "title": "PagePay", "tags": ["Pending"], "post_stream": {"posts": posts}}
        body = (
            "Hi @Rendevor,\n\nThank you for submitting PagePay.\n\nDear Rendevor,\n\n"
            "Thank you for sharing the proposal.\n\n**Committee Decision**\n\n"
            "Following the initial review, the committee has decided to **hold the grant approval pending additional information**. "
            "This is not a rejection.\n\n**Main Revision Recommendations:**\n\n"
            "1. Please test one real printer and compare printed pages with Fiber invoices.\n[[basis:C2]]\n\n"
            "2. Please confirm one pilot venue.\n\nWe appreciate your interest in the Spark Program.\n\nBest,\nOld signer"
        )
        with (patch.object(server.legacy, "fetch_topic", return_value=topic),
              patch.object(server.legacy.project_tracking, "stage_history", return_value=[]),
              patch.object(self.tracker, "call_ai_api", return_value=(body, None))):
            row = self.plan()["items"][0]
            self.assertEqual(row["template"], "立项 · 待补材料")
            single = {"topic_id": "101", "meeting_id": "m1", "template": role_reply_templates.AUTO_TEMPLATE}
            first = "After review by the Spark Program committee, your proposal has been assigned a status of **Pending**."
            again = "Your proposal remains **Pending**."
            for payload in (single, self.draft_payload(row)):
                status, generated = self.call("/api/ai/draft", payload)
                self.assertEqual(status, 200, generated)
                self.assertTrue(generated["content"].startswith(f"Hi @alice,\n\n{first}\n\n1. Please test"))
                self.assertIn("一台具体打印机", generated["prompt"])
                self.assertIn("把重复或重叠的委员意见合成", generated["prompt"])
                for duplicate in ("Dear Rendevor", "Committee Decision", "Main Revision Recommendations",
                                  "hold the grant approval", "Thank you for", "We appreciate"):
                    self.assertNotIn(duplicate, generated["content"])
            posts.append({"post_number": 3, "username": "xingtianchunyan", "cooked": first})
            status, generated = self.call("/api/ai/draft", single)
            self.assertEqual(status, 200, generated)
            self.assertIn(again, generated["content"])
            self.assertNotIn(first, generated["content"])
            self.assertEqual(generated["draft_context"]["history"]["pending_posts"], [3])
            posts.pop()
            topic["_fetch_incomplete"] = True
            status, generated = self.call("/api/ai/draft", single)
            self.assertEqual(status, 200, generated)
            self.assertIn(draft_templates.PROPOSAL_PENDING_UNCERTAIN, generated["content"])
            self.assertNotIn(first, generated["content"])

    def test_template_sections_save_without_original_and_survive_reload(self):
        path = Path(self.tmp.name) / "template-data.json"
        template_name = "分段测试"
        structure = {"kind": "reply", "opening": "en", "knowledge": "off",
                     "sections": {"decision": "只能写本轮决定"}, "ending_language": "en",
                     "endings": {"first": "Thank you for considering Spark."}}
        with patch.object(server.legacy, "DATA_PATH", path), \
             patch.object(server.legacy, "load_data", read_local_data):
            status, result = self.call("/api/templates/save", {
                "name": template_name, "original": "", "desc": "", "template": "", "structure": structure})
            self.assertEqual(status, 200, result)
            self.assertEqual(result["templates"][template_name]["structure"], structure)
            self.assertEqual(result["templates"][template_name]["source_text"], "")
            status, templates = self.call("/api/templates")
            self.assertEqual(status, 200)
            self.assertEqual(templates["templates"][template_name], result["templates"][template_name])
            structure["sections"]["decision"] = "只写已明确的本轮决定和金额"
            status, result = self.call("/api/templates/save", {
                "name": template_name, "original": template_name, "template": "", "structure": structure})
            self.assertEqual(status, 200, result)
            self.assertEqual(result["templates"][template_name]["structure"], structure)

    def test_tracking_evidence_is_scoped_to_topic_and_stored_with_generated_draft(self):
        actual_topic = {
            "id": 101, "title": "Alpha", "post_stream": {"posts": [
                {"post_number": 1, "username": "alice", "cooked": "Proposal"},
                {"post_number": 2, "username": "Hanssen", "cooked": "Pending; please clarify"},
                {"post_number": 3, "username": "alice", "cooked": "Reply"},
            ]},
        }
        tracking = {
            "projects": [
                {"topic_id": "202", "stages": [{"post_number": 99, "status": "Pending"}]},
                {"topic_id": "101", "stages": [{"post_number": 2, "status": "Pending"}]},
            ],
        }
        with patch.object(server.legacy, "fetch_topic", return_value=actual_topic), \
             patch.object(server.project_tracking, "load", return_value=tracking):
            status, result = self.call("/api/ai/draft", {"template": "Pending (打回待完善)", "topic_id": "101"})
        self.assertEqual(status, 200, result)
        status, saved = self.call(f"/api/drafts/item?id={result['draft_id']}&proposal=0")
        self.assertEqual(status, 200, saved)
        history = saved["basis"]["draft_context"]["history"]
        self.assertEqual(history["tracking_check"]["matched"], [{"post_number": 2, "statuses": ["Pending"]}])
        self.assertEqual(history["tracking_check"]["unconfirmed"], [])
        self.assertEqual(history["applicant_reply"], 3)
        self.assertIn("Thank you for your reply.", saved["draft_content"])

    def test_sample_ci_accepted_correction_and_explicit_scope_before_funding(self):
        topic = dict(id=70101, tags=[], title="Spark Program | sample-ci: a sample CI check",
                     post_stream={"posts":[{"username":"test_builder", "post_number":1, "cooked":"Budget: $1200"}]})
        week = "2026-12-09"
        for user, note in (("zz_tovarishch", "建议 $750，原申请 $1200。只资助基础测试，删去扩展目录和仪表板。"),
                           ("hanssen", "同意。"), ("yixiu.ckbfans.bit", "ANOTHER_VIEW")):
            self.store.save_meeting_opinion("70101", week, user, "待定" if user.startswith("yixiu") else "通过", note)
        draft_id = self.store.save_review_draft("70101", topic["title"], "", "立项 · 通过",
                                                  "Grant: $750, payable in CKB.", reply_week=week)
        doc = self.store.review_document(draft_id)
        doc = self.store.comment_on_review_draft(draft_id, doc["revision"], 7, 12, "620", "operator")
        self.store.change_round(draft_id, doc["round_token"], "zz_tovarishch",
                                comment_id=doc["comments"][0]["id"], disposition="已采纳")
        payload = dict(topic_id="70101", template="立项 · 通过", opinion_week=week,
                       target_id=draft_id, target_revision=doc["revision"], approval_preview=True)
        with patch.object(server.legacy,"fetch_topic",return_value=topic), patch.object(
                server.legacy,"parse_post_from_topic",return_value=dict(
                    title=topic["title"], author="test_builder", content="Budget: $1200", budget_amount=1200)):
            status, result = self.call("/api/ai/draft", payload)
            self.assertEqual(status,409,result)
            self.assertFalse(self.ai_calls)
            terms = result["approval_confirmation"]
            self.assertTrue(terms["conditional"])
            self.assertFalse(terms["budget_only"])
            self.assertEqual(terms["scope"], "")
            self.assertEqual(terms["amount"],"620")
            self.assertNotIn("ANOTHER_VIEW",str(terms))
            self.assertFalse(terms["amount_locked"])
            self.assertEqual(self.store.review_document(draft_id)["draft_content"], doc["draft_content"])
            terms.update(scope="完成基础测试，交运行记录。不含扩展目录或仪表板。")
            response = ("Run one CI test on the sample project. "
                        "Share the run log. "
                        "The catalog and dashboard are outside this grant.")
            with patch.object(self.tracker,"call_ai_api",return_value=(response,None)) as model:
                status, result = self.call("/api/ai/draft", dict(payload,approval_terms=terms))
            self.assertEqual(status,200,result)
            self.assertEqual(model.call_count,1)
            self.assertNotRegex(result["prompt"],r"750|1200|ANOTHER_VIEW|已采纳|\[\[basis")
            self.assertEqual(result["draft_id"],draft_id)
            text = result["content"]
            self.assertTrue(text.startswith("Hi @test_builder,"))
            opening, funding = self.assert_grant_notice(text, "620", "0.001171", "529,462")
            self.assertIn("sample-ci", opening)
            self.assertIn("conditionally approved", opening)
            self.assertIn(response, opening)
            self.assertIn("20%", funding)
            self.assertIn("80%", funding)
            self.assertNotRegex(text,r"750|1200|video call|\[\[|感谢")
            self.assertEqual(text.count("catalog"),1)
            self.assertTrue(text.endswith("Best,\nxingtian\nOn behalf of the Spark Program Committee"))
            saved=self.store.review_document(draft_id)
            self.assertEqual(saved["template"],"立项 · 有条件通过")
            self.assertEqual(len(saved["history"]),1)
            self.assertFalse(saved["comments"])
            self.assertIn(response, str(saved["basis"]["paragraph_evidence"]["paragraphs"]))
            self.assertIn("620 USD",saved["basis"]["draft_context"]["minutes_summary"])
            self.assertTrue(saved["basis"]["draft_context"]["liaison_style"]["sources"])

    def test_budget_only_regeneration_uses_confirmed_comment_not_suggested_scope(self):
        week = "2026-12-09"
        for user, vote, note in (("zz_tovarishch", "通过", "建议 $500，原申请 $900。只做 ONE_PR，删去 DASHBOARD。"),
                                 ("hanssen", "通过", "同意。"),
                                 ("yixiu.ckbfans.bit", "待定", "OTHER_VIEW")):
            self.store.save_meeting_opinion("101", week, user, vote, note)
        original = "Grant: **$500, paid in CKB**.\n\nLegacy text."
        draft_id = self.store.save_review_draft("101", "Alpha", "", "立项 · 通过", original, reply_week=week)
        draft = self.store.review_document(draft_id)
        pos = original.index("$500,")
        note = self.store.comment_on_review_draft(draft_id, draft["revision"], pos, pos+5, "400", "operator")
        comment_id = note["comments"][0]["id"]
        self.store.change_round(draft_id, note["round_token"], "zz_tovarishch",
                                comment_id=comment_id, disposition="已采纳")
        self.store.comment_on_review_draft(draft_id, draft["revision"], 0, 5, "REVIEW_ONLY", "hanssen", kind="rewrite")
        rejected = self.store.comment_on_review_draft(draft_id, draft["revision"], original.index("Legacy"),
                                                       len(original), "REJECTED_TEXT", "hanssen")
        self.store.change_round(draft_id, rejected["round_token"], "operator",
                                comment_id=rejected["comments"][-1]["id"], disposition="不采纳")
        item = self.call(f"/api/drafts/item?id={draft_id}&proposal=0")[1]
        apply = {k: item[k] for k in ("id", "revision", "round_token", "decision_stamp")}
        status, updated = self.call("/api/drafts/comment/apply", dict(
            apply, comment_id=comment_id, manual=True, kind="replace", body="400",
            usd_confirmation=item["comments"][0]["usd_change"]))
        self.assertEqual(status, 200, updated)
        self.assertIn("$400,", updated["draft_content"])
        self.assertIsNone(updated["comments"][0]["start_offset"])

        payload = dict(topic_id="101", template="立项 · 通过", opinion_week=week, target_id=draft_id,
                       target_revision=updated["revision"], approval_preview=True)
        with patch.object(server.legacy, "fetch_topic", return_value=self.pre_review_fixture()):
            status, preview = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 409, preview)
            terms = preview["approval_confirmation"]
            self.assertTrue(terms["conditional"])
            self.assertFalse(terms["budget_only"])
            self.assertEqual((terms["amount"], terms["scope"], terms["schedule"]), ("400", "", "milestone"))
            self.assertEqual(len(terms["review_notes"]), 1)
            self.assertIn("REVIEW_ONLY", str(terms["review_notes"]))
            self.assertEqual(self.call("/api/ai/draft", dict(payload, approval_terms=terms))[0], 400)
            self.assertEqual(self.store.review_document(draft_id)["draft_content"], updated["draft_content"])
            terms.update(budget_only=True, scope="残留范围 STALE_SCOPE", rate="0.00130398", quote=None)
            status, result = self.call("/api/ai/draft", dict(payload, approval_terms=terms))
        self.assertEqual(status, 200, result)
        self.assertEqual(result["draft_id"], draft_id)
        self.assertFalse(self.ai_calls)
        opening, funding = self.assert_grant_notice(result["content"], "400", "0.00130398", "306,753")
        self.assertIn("conditionally approved", opening)
        self.assertIn("accept the revised grant amount", opening)
        self.assertNotIn("scope", opening.lower())
        self.assertIn("20%", funding)
        self.assertIn("80%", funding)
        self.assertIn("milestone", funding.lower())
        self.assertNotRegex(result["prompt"] + result["content"],
                            r"500 USD|900 USD|\$500|\$900|ONE_PR|DASHBOARD|OTHER_VIEW|REVIEW_ONLY|STALE_SCOPE")
        saved = self.store.review_document(draft_id)
        approval = saved["basis"]["draft_context"]["approval"]
        self.assertTrue(approval["budget_only"])
        self.assertEqual((approval["amount"], approval["scope"], approval["ckb_total"]), ("400", "", "306753"))
        evidence = saved["basis"]["paragraph_evidence"]
        self.assertNotRegex(str(evidence), "ONE_PR|DASHBOARD|OTHER_VIEW|REVIEW_ONLY|STALE_SCOPE")
        self.assertIn("306,753 CKB", evidence["sources"]["FX"]["text"])
        self.assertIn("ONE_PR", str(saved["basis"]["committee_opinions"]))
        self.assertEqual(saved["history"][0]["final"], updated["draft_content"])
        self.assertEqual(saved["history"][0]["comments"][0]["applied_text"], "$400,")
        self.assertFalse(saved["comments"])

    def test_recheck_older_conditional_grant_with_split_vote_and_reference_comments(self):
        week = "2026-12-09"
        topic = self.pre_review_fixture()
        topic["title"] = "Spark Program | sample-ci: CI for an external project"
        for user, vote, note in (("hanssen", "待定", "保留差分火焰图。"),
                                 ("yixiu.ckbfans.bit", "拒绝", "超时。"),
                                 ("zz_tovarishch", "通过", "建议 $500，原申请 $900。删去 Marketplace 和差分火焰图。")):
            self.store.save_meeting_opinion("101", week, user, vote, note)
        payload = dict(topic_id="101", template=role_reply_templates.AUTO_TEMPLATE,
                       opinion_week=week, approval_preview=True)
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            status, result = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 400, result)
            payload.update(confirm_formal_review=True, draft_outcome="approved",
                           opinion_fingerprint=result["review_confirmation"]["fingerprint"])
            status, result = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 409, result)
            form = result["approval_confirmation"]
            form.update(amount="400", rate="0.00130398", quote=None, conditional=True,
                        scope="Exclude Marketplace and differential flame graphs.", schedule="standard")
            status, original = self.call("/api/ai/draft", dict(payload, approval_terms=form))
            self.assertEqual(status, 200, original)
            doc = self.store.review_document(original["draft_id"])
            self.assertIn("Marketplace", doc["draft_content"])
            legacy = doc["basis"]["draft_context"]["approval"]
            legacy.pop("budget_only")
            legacy.pop("first_percent")
            with self.store.transaction() as db:
                db.execute("UPDATE review_drafts SET basis_json=? WHERE id=?", (json.dumps(doc["basis"]), doc["id"]))
            doc = self.store.review_document(doc["id"])
            for keyword, instruction in [("Exclude", "删除第1部分，委员意见不一致。"),
                                         ("400 USD", "参考其他项目：580 USD at 0.000899 USD/CKB, 645,160 CKB.")]:
                pos = doc["draft_content"].index(keyword)
                doc = self.store.comment_on_review_draft(doc["id"], doc["revision"], pos, pos+len(keyword),
                                                         instruction, "operator", kind="rewrite")
            payload.update(target_id=doc["id"], target_revision=doc["revision"], template=doc["template"])
            status, preview = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 409, preview)
            terms = preview["approval_confirmation"]
            self.assertEqual((terms["amount"], terms["scope"], terms["schedule"]), ("400", "", "standard"))
            self.assertEqual((terms["previous_rate"], terms["previous_total"]), ("0.00130398", "306753"))
            self.assertTrue(terms["conditional"])
            self.assertEqual(len(terms["review_notes"]), 2)
            self.assertEqual(self.store.review_document(doc["id"])["draft_content"], doc["draft_content"])
            terms.update(rate=terms["previous_rate"], quote=None, budget_only=True, schedule="milestone")
            status, result = self.call("/api/ai/draft", dict(payload, approval_terms=terms))
            self.assertEqual(status, 200, result)
        intro, funding = self.assert_grant_notice(result["content"], "400", "0.00130398", "306,753")
        self.assertIn("conditionally approved", intro)
        self.assertIn("milestone", funding)
        self.assertNotRegex(result["content"], r"Marketplace|flame|580 USD|645,160|0\.000899|500 USD|900 USD")
        self.assertFalse(self.ai_calls)
        saved = self.store.review_document(doc["id"])
        self.assertEqual(len(saved["history"][-1]["comments"]), 2)
        self.assertEqual(saved["history"][-1]["final"], doc["draft_content"])

    def test_schedule_only_requires_explicit_terms_and_does_not_add_delivery_conditions(self):
        self.meeting["resolutions"][0].update(decision="有条件通过", budget="400", note="按里程碑拨款。")
        payload = self.draft_payload(self.plan()["items"][0])
        status, result = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 409, result)
        terms = result["approval_confirmation"]
        self.assertFalse(terms["schedule_only"])
        terms.update(schedule_only=True, scope="残留范围 STALE_SCOPE", first_percent=35)
        for bad in (dict(amount="500"), dict(schedule_only="true"), dict(conditional=False),
                    dict(budget_only=True), dict(schedule="unspecified")):
            status, result = self.call("/api/ai/draft", dict(payload, approval_terms={**terms, **bad}))
            self.assertEqual(status, 400, result)
        self.assertFalse(self.store.review_drafts())
        for schedule in ("standard", "milestone"):
            terms.update(schedule=schedule)
            status, result = self.call("/api/ai/draft", dict(payload, approval_terms=terms))
            self.assertEqual(status, 200, result)
            approved = result["draft_context"]["approval"]
            self.assertTrue(approved["schedule_only"])
            self.assertFalse(approved["budget_only"])
            self.assertEqual(approved["scope"], "")
            self.assertIn("revised payment schedule", result["content"])
            self.assertNotRegex(result["content"], "STALE_SCOPE|revised grant amount")
            _, funding = self.assert_grant_notice(result["content"], "400", "0.001171", "341,588")
            self.assertIn("35%", funding)
            self.assertIn("65%", funding)
            self.assertEqual("milestone" in funding.lower(), schedule == "milestone")
        self.assertFalse(self.ai_calls)

    def test_budget_only_preserves_formal_amount_and_allows_schedule_choice(self):
        self.meeting["resolutions"][0].update(budget="$400", note="有条件通过，原申请 $900，核准 $400。")
        payload = self.draft_payload(self.plan()["items"][0])
        status, result = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 409, result)
        terms = result["approval_confirmation"]
        self.assertTrue(terms["amount_locked"] and terms["conditional_locked"])
        self.assertEqual(terms["amount"], "400")
        terms.update(budget_only=True, scope="")
        self.assertEqual(terms["first_percent"], 20)
        for bad in (dict(amount="500"), dict(budget_only="true"), dict(conditional=False),
                    *(dict(first_percent=x) for x in (True, 0, 100, 1.5, "1", None))):
            status, result = self.call("/api/ai/draft", dict(payload, approval_terms={**terms, **bad}))
            self.assertEqual(status, 400, result)
        self.assertFalse(self.store.review_drafts())
        for schedule in ("standard", "milestone", "unspecified"):
            with self.subTest(schedule=schedule):
                terms.update(schedule=schedule, first_percent=35)
                status, result = self.call("/api/ai/draft", dict(payload, approval_terms=terms))
                self.assertEqual(status, 200, result)
                _, funding = self.assert_grant_notice(result["content"], "400", "0.001171", "341,588")
                self.assertEqual("35%" in funding, schedule != "unspecified")
                self.assertEqual("65%" in funding, schedule != "unspecified")
                self.assertNotRegex(funding, r"20%|80%")
                self.assertEqual("milestone" in funding.lower(), schedule == "milestone")
                self.assertEqual(result["draft_context"]["approval"]["first_percent"],
                                 None if schedule == "unspecified" else 35)
                self.assertEqual(result["draft_context"]["approval"]["schedule"], schedule)
        self.assertFalse(self.ai_calls)

    def test_live_minutes_draft_only_confirmed_topics_once(self):
        from spark_web import agenda_rounds, weekly_minutes
        week = "2026-12-16"
        meeting_id = "async-" + week
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, week, {
                "101": dict(title="Alpha", bucket="pending"),
                "202": dict(title="Beta", bucket="in_progress"),
            }, [], server.utcnow())
        for user in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("101", week, user, "通过", "建议预算 500 美元")
            self.store.save_meeting_opinion("202", week, user, "通过", "不应打款 PRIVATE_ONLY")
        with self.store.transaction() as conn:
            weekly_minutes.confirm(conn, "101", week, "xingtianchunyan",
                                   dict(decision="有条件通过", budget="400", note="仅压缩预算"), server.utcnow())
            weekly_minutes.confirm(conn, "202", week, "xingtianchunyan",
                                   dict(decision="反馈", note="请补充周报。"), server.utcnow())

        plan_url = "/api/ai/meeting-drafts/plan"
        def lookup(topic):
            return {**self.fetch_topic(topic), "tags": ["Pending" if str(topic) == "101" else "In-Progress"]}
        with patch.object(server.legacy, "fetch_topic", side_effect=lookup):
            status, plan = self.call(plan_url, dict(meeting_id=meeting_id, only_topics=["202"],
                                                    template=role_reply_templates.AUTO_TEMPLATE))
            self.assertEqual(status, 200, plan)
            self.assertEqual(plan["total"], 1)
            item = plan["items"][0]
            self.assertEqual((item["resolution_index"], item["decision"], item["selected"]), (1, "反馈", True))
            payload = dict(self.draft_payload(item), meeting_id=meeting_id,
                           opinion_fingerprint=item["committee_opinions"]["fingerprint"])
            self.data["meetings"].append({**self.meeting, "date": week})
            self.assertEqual(self.call(plan_url, dict(meeting_id=meeting_id))[1]["skipped"], 2)
            self.assertEqual(self.call("/api/ai/draft", payload)[0], 400)
            self.data["meetings"].pop()
            self.assertFalse(self.ai_calls)
            status, reply = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, reply)
            self.assertIn("请补充周报", reply["prompt"])
            self.assertNotIn("PRIVATE_ONLY", reply["prompt"])
            self.assertNotEqual(self.call("/api/ai/draft", payload)[0], 200)
            status, plan = self.call(plan_url, dict(meeting_id=meeting_id))
            self.assertEqual(status, 200, plan)
            self.assertEqual([i["action"] for i in plan["items"]], ["generate", "skip"])
            offer = dict(self.draft_payload(plan["items"][0]), meeting_id=meeting_id)
            status, approved = self.confirmed_notice(offer, budget_only=True, scope="")
            self.assertEqual(status, 200, approved)
            self.assert_grant_notice(approved["content"], "400", "0.001171", "341,588")
            self.assertNotIn("500 USD", approved["content"])
            self.assertEqual(self.call(plan_url, dict(meeting_id=meeting_id))[1]["skipped"], 2)
        self.assertEqual(len(self.store.review_drafts()), 2)
        self.assertEqual(len(self.data["meetings"]), 1)

    def test_same_week_approval_preview_protects_record_and_stale_terms(self):
        week = "2026-11-25"
        for user in ("hanssen","zz_tovarishch"):
            self.store.save_meeting_opinion("101", week, user,"通过","同意 $500。")
        resolution = self.meeting["resolutions"][0]
        resolution.update(budget="$400",note="有条件通过，仅资助首轮接入。")
        payload = dict(topic_id="101", template=role_reply_templates.AUTO_TEMPLATE,
                       opinion_week=week, approval_preview=True)
        status,result = self.call("/api/ai/draft",payload)
        self.assertEqual(status,409,result)
        terms=result["approval_confirmation"]
        self.assertEqual(terms["amount"],"400")
        self.assertTrue(terms["amount_locked"] and terms["conditional_locked"])
        terms.update(scope="Use one external repository.", schedule="milestone",rate="0.001",quote=None,
                     wallet_needed=False,time_known=True)
        for bad in (dict(amount="500"),dict(scope="Set up a weekly video call."),dict(conditional=False),
                    dict(rate="nan"),dict(scope="Pay $100."),dict(scope="")):
            self.assertEqual(self.call("/api/ai/draft",dict(payload,approval_terms={**terms,**bad}))[0],400)
        self.assertEqual(self.store.review_drafts(),[])
        resolution["budget"] = "$450"
        self.assertEqual(self.call("/api/ai/draft",dict(payload,approval_terms=terms))[0],400)
        resolution["budget"] = "$400"
        status,result=self.call("/api/ai/draft",dict(payload,approval_terms=terms))
        self.assertEqual(status,200,result)
        self.assertFalse(self.ai_calls)
        opening, funding = self.assert_grant_notice(result["content"], "400", "0.001", "400,000")
        self.assertIn(terms["scope"], opening)
        self.assertIn("80%", funding)
        self.assertIn("milestone", funding.lower())
        self.assertNotIn("wallet address", funding.lower())
        self.assertNotIn("which day",result["content"])
        self.assertEqual(result["draft_basis"]["meeting_id"],"m1")

    def test_ordinary_approval_confirms_live_quote_without_calling_the_model(self):
        row=self.plan()["items"][0]
        payload={**self.draft_payload(row),"approval_preview":True}
        terms=self.call("/api/ai/draft",payload)[1]["approval_confirmation"]
        self.assertFalse(terms["conditional"])
        self.assertEqual(terms["schedule"], "milestone")
        self.assertEqual(terms["amount"],"500")
        status,result=self.call("/api/ai/draft",dict(payload,approval_terms=terms))
        self.assertEqual(status,200,result)
        self.assertFalse(self.ai_calls)
        _, funding = self.assert_grant_notice(result["content"], "500", "0.001171", "426,985")
        self.assertIn("wallet address", funding.lower())
        self.assertIn("20%", funding)
        self.assertIn("80%", funding)
        self.assertIn("milestone", funding.lower())
        self.assertNotRegex(result["content"],r"conditionally|500,000")
        server.legacy.get_ckb_usd_rate.assert_not_called()
        server.grant_quote.fetch_quote.assert_called_once()
        saved = self.store.review_document(result["draft_id"])["basis"]
        self.assertIn("CoinGecko",saved["paragraph_evidence"]["sources"]["FX"]["text"])
        self.assertEqual(saved["draft_context"]["approval"]["ckb_total"], "426985")
        self.assertNotIn(terms["quote"]["signature"], str(saved))
        doc = self.store.review_document(result["draft_id"])
        with patch.object(server.grant_quote, "fetch_quote", return_value=None):
            target=dict(payload,target_id=result["draft_id"],target_revision=doc["revision"])
            code, fresh=self.call("/api/ai/draft",target)
            self.assertEqual(code,409)
            self.assertEqual(fresh["approval_confirmation"]["rate"], "")
            self.assertEqual(fresh["approval_confirmation"]["previous_rate"], "0.001171")
            self.assertEqual(str(fresh["approval_confirmation"]["previous_total"]).replace(",", ""), "426985")
            self.assertEqual(self.store.review_document(result["draft_id"])["draft_content"], doc["draft_content"])

    def test_confirmed_grant_uses_verified_amount_across_styles_and_reply_templates(self):
        self.tracker.TEMPLATES["[zz] 通过通知"] = {"template": "Historical example $750"}
        row = self.plan()["items"][0]
        for template, character in (
                (role_reply_templates.AUTO_TEMPLATE, "Hanssen"),
                ("立项 · 有条件通过", "yixiu.ckbfans.bit"),
                ("[zz] 通过通知", "xingtianchunyan"),
                ("角色 · zz_tovarishch · 立项 · 批准范围与资助条件", "zz_tovarishch"),
                ("简洁决议通知", "Hanssen")):
            with self.subTest(template=template, character=character):
                payload = dict(self.draft_payload(row), template=template, character=character)
                before = len(self.store.review_drafts())
                with patch.object(server.grant_quote, "fetch_quote", return_value=None):
                    status, preview = self.call("/api/ai/draft", payload)
                    self.assertEqual(status, 409)
                    terms = preview["approval_confirmation"]
                    self.assertEqual((terms["amount"], terms["rate"]), ("500", ""))
                    self.assertEqual(self.call("/api/ai/draft", dict(payload, approval_terms=terms))[0], 400)
                self.assertEqual(len(self.store.review_drafts()), before)
                status, result = self.confirmed_notice(payload, scope="Test one external repository.")
                self.assertEqual(status, 200, result)
                content = result["content"]
                self.assertEqual("conditionally approved" in content, template == "立项 · 有条件通过")
                self.assert_grant_notice(content, "500", "0.001171", "426,985")
                self.assertNotIn("750", content)
                self.assertTrue(content.endswith("Best,\nxingtian\nOn behalf of the Spark Program Committee"))
        self.assertFalse(self.ai_calls)

    def test_role_template_uses_same_week_record_over_earlier_vote(self):
        week = "2026-11-25"
        for user in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("101", week, user, "通过", "建议 $500。")
        self.meeting["resolutions"][0].update(budget="$400", note="有条件通过，核准 $400，按里程碑拨款。")
        payload = dict(topic_id="101", opinion_week=week, character="Hanssen",
                       template="角色 · zz_tovarishch · 立项 · 批准范围与资助条件")
        status, preview = self.call("/api/ai/draft", payload)
        self.assertEqual(status, 409)
        terms = preview["approval_confirmation"]
        self.assertEqual(terms["amount"], "400")
        self.assertTrue(terms["amount_locked"] and terms["conditional"] and terms["conditional_locked"])
        terms.update(scope="Use one external repository.", rate="0.0012", quote=None)
        status, result = self.call("/api/ai/draft", dict(payload, approval_terms=terms))
        self.assertEqual(status, 200, result)
        _, funding = self.assert_grant_notice(result["content"], "400", "0.0012", "333,333")
        self.assertNotIn("500 USD", result["content"])
        self.assertIn("20%", funding)
        self.assertIn("80%", funding)
        self.assertEqual(result["draft_basis"]["meeting_id"], "m1")

    def test_missing_or_inconsistent_quote_never_creates_an_incomplete_notice(self):
        payload=self.draft_payload(self.plan()["items"][0])
        with patch.object(server.grant_quote,"fetch_quote",return_value=None):
            code, result=self.call("/api/ai/draft",payload)
            self.assertEqual(code,409)
            terms=result["approval_confirmation"]
            self.assertEqual(terms["rate"], "")
            self.assertEqual(self.call("/api/ai/draft",dict(payload,approval_terms=terms))[0],400)
            self.assertFalse(self.store.review_drafts())
        self.assertEqual(self.call("/api/ai/approval-quote",{},csrf=False)[0],403)
        code,quote=self.call("/api/ai/approval-quote",{})
        self.assertEqual(code,200)
        terms.update(quote,rate="0.01")
        self.assertEqual(self.call("/api/ai/draft",dict(payload,approval_terms=terms))[0],400)
        self.assertFalse(self.store.review_drafts())
        terms.update(quote=None,rate="0.002",ckb_total="9")
        code,saved=self.call("/api/ai/draft",dict(payload,approval_terms=terms))
        self.assertEqual(code,200,saved)
        self.assertIn("250,000 CKB",saved["content"])
        self.assertEqual(saved["draft_context"]["approval"]["rate_source"],"手动核对")

    def test_model_cannot_change_terms_and_changed_review_does_not_overwrite(self):
        week="2026-11-25"
        self.meeting["resolutions"][0].update(note="有条件通过，条件是补充测试。")
        draft=self.store.save_review_draft("101","Alpha","","立项 · 通过","Original",reply_week=week)
        doc=self.store.review_document(draft)
        payload=dict(self.draft_payload(self.plan()["items"][0]),target_id=draft,
                     target_revision=doc["revision"],approval_preview=True)
        status,preview=self.call("/api/ai/draft",payload)
        self.assertEqual(status,409,preview)
        payload["approval_terms"]=dict(preview["approval_confirmation"],scope="只交付测试报告。")
        for bad in ["The committee has approved this project.", "$700", "Arrange an online meeting.",
                    "Set up a video call.", "[[minutes]]untrusted[[/minutes]]", "Send 20% to me."]:
            with patch.object(self.tracker,"call_ai_api",return_value=(bad,None)):
                self.assertEqual(self.call("/api/ai/draft",payload)[0],400,bad)
        def concurrent(*args, **kw):
            self.store.comment_on_review_draft(draft,doc["revision"],0,3,"New comment","operator")
            return "Provide the test report.",None
        with patch.object(self.tracker,"call_ai_api",side_effect=concurrent):
            self.assertEqual(self.call("/api/ai/draft",payload)[0],409)
        saved=self.store.review_document(draft)
        self.assertEqual(saved["draft_content"],"Original")
        self.assertEqual(len(saved["comments"]),1)
        self.assertEqual(saved["history"],[])

    def test_review_item_shows_original_inputs_for_all_body_sections(self):
        row = self.plan()["items"][0]
        reply = ("The proposal is approved.\n[[basis:D,FX]]\n\n"
                 "This fills an existing gap.\n\n[[basis:N1,UNDECLARED]]\n\n"
                 "Please follow the agreed plan.[[basis:S1]]")
        with (patch.object(server.legacy, "get_ckb_usd_rate", return_value=(0.01, 100)),
              patch.object(self.tracker, "call_ai_api", return_value=(reply, None))):
            status, generated = self.call("/api/ai/draft", {
                **self.draft_payload(row), "draft_matter": "funding", "template": "Approved (通过通知)",
                "supplement": "保留本轮原有要求", "knowledge_mode": "off"})
        self.assertEqual(status, 200, generated)
        status, saved = self.call(f"/api/drafts/item?id={generated['draft_id']}&proposal=0")
        self.assertEqual(status, 200, saved)
        decision = saved["basis"]["resolution"]
        self.assertEqual((decision["decision"], decision["budget"]), ("通过", "500"))
        self.assertEqual(decision["note"], "ALPHA_ONLY_REASON")
        self.assertNotIn("BETA_ONLY_REASON", str(saved["basis"]))
        materials = saved["basis"]["draft_context"]["materials"]
        self.assertEqual(materials["supplement"], "保留本轮原有要求")
        self.assertIn("On behalf of the Spark Program Committee", materials["closing"])
        self.assertEqual(materials["ckb_price_usd"], "0.01")
        self.assertIn("1 CKB = 0.01 USD", generated["prompt"])
        self.assertNotIn("ALPHA_ONLY_REASON", saved["draft_content"])
        self.assertNotIn("[[basis:", generated["content"])
        self.assertEqual(generated["content"], saved["draft_content"])
        evidence = saved["basis"]["paragraph_evidence"]
        self.assertEqual(evidence["paragraphs"], [
            {"text": "The proposal is approved.", "source_ids": ["D", "FX"]},
            {"text": "This fills an existing gap.", "source_ids": ["N1"]},
            {"text": "Please follow the agreed plan.", "source_ids": ["S1"]},
        ])
        self.assertEqual(evidence["sources"]["N1"]["text"], "ALPHA_ONLY_REASON")
        self.assertEqual(evidence["sources"]["S1"]["text"], "保留本轮原有要求")
        self.assertNotIn("UNDECLARED", evidence["sources"])

    def test_word_roundup_import_and_draft_use_only_match_current_topic(self):
        document = """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
            <w:body>
                <w:p><w:r><w:t>论坛巡查周报</w:t></w:r></w:p>
                <w:p><w:r><w:t>2026 年 11 月 24 日至 11 月 30 日</w:t></w:r></w:p>
                <w:p><w:r><w:t>优先级 2：子区主帖</w:t></w:r></w:p>
                <w:p><w:r><w:t>Beta：BETA_WEEKLY https://talk.nervos.org/t/beta/202</w:t></w:r></w:p>
                <w:p><w:r><w:t>优先级 4：子区跟帖</w:t></w:r></w:p>
                <w:p><w:hyperlink r:id="rId1"><w:r><w:t>Alpha</w:t></w:r></w:hyperlink>
                    <w:r><w:t>：ALPHA_WEEKLY</w:t></w:r></w:p>
            </w:body></w:document>"""
        relationships = """<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
                          Target="https://talk.nervos.org/t/101/12" TargetMode="External"/>
            </Relationships>"""
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", document)
            archive.writestr("word/_rels/document.xml.rels", relationships)
        self.assertEqual(self.call("/api/forum-weekly", buffer.getvalue(), csrf=False)[0], 403)
        status, value = self.call("/api/forum-weekly", buffer.getvalue())
        self.assertEqual(status, 200, value)
        self.assertEqual(
            [(item["topic_id"], item["priority"], item["links"][0]["floor"]) for item in value["report"]["entries"]],
            [("202", 2, None), ("101", 4, 12)])
        self.assertEqual(self.call("/api/forum-weekly", b"invalid file")[0], 400)
        self.assertEqual(self.call("/api/forum-weekly"), (200, value))

        payload = {**self.draft_payload(self.plan()["items"][0]),
                   "draft_matter": "progress", "template": "简洁决议通知"}
        with patch.object(self.tracker, "call_ai_api",
                          return_value=("We have noted your recent progress.\n[[basis:W1]]", None)):
            status, generated = self.call("/api/ai/draft", {**payload, "use_weekly_report": True})
        self.assertEqual(status, 200, generated)
        self.assertIn("ALPHA_ONLY_REASON", generated["prompt"])
        self.assertIn("ALPHA_WEEKLY", generated["prompt"])
        self.assertNotIn("BETA_WEEKLY", generated["prompt"])
        saved = self.store.review_document(generated["draft_id"])
        weekly = saved["basis"]["draft_context"]["materials"]["forum_weekly"]
        self.assertEqual(weekly["entries"][0]["topic_id"], "101")
        self.assertEqual(saved["basis"]["paragraph_evidence"]["sources"]["W1"]["url"],
                         "https://talk.nervos.org/t/101/12")

        status, excluded = self.call("/api/ai/draft", {**payload, "use_weekly_report": False})
        self.assertEqual(status, 200, excluded)
        self.assertNotIn("ALPHA_WEEKLY", excluded["prompt"])

    def pre_review_fixture(self):
        return {"id": 101, "title": "Alpha", "tags": [], "post_stream": {"posts": [
            {"post_number": 1, "username": "alice", "cooked": "Project plan"},
        ]}}

    def seed_archived_review(self, topic, week, outcome, *, legacy=False):
        # Simulate the two storage layouts used before committee-only review.
        key = server.PRE_REVIEW_META_PREFIX + (topic if legacy else f"{week}:{topic}")
        data = dict(id=f"old-{topic}", topic_id=topic, title=f"Topic {topic}", source="board",
                    url=f"https://talk.nervos.org/t/{topic}", created_at=week + "T03:00:00Z",
                    report_version="", report_period=week, outcome=outcome, template="预审反馈",
                    reason="INTERNAL_AI_ONLY", analysis="INTERNAL_AI_ONLY")
        if not legacy:
            data["week"] = week
        raw = json.dumps(data, ensure_ascii=False, indent=2)
        self.store.set_meta(key, raw)
        return key, raw

    def isolate_agenda(self, board, *, cached=None, stamp="2026-12-17T02:00:00Z"):
        self.data["meetings"] = []
        self.enterContext(patch.object(server.legacy, "load_cache", return_value=board))
        self.enterContext(patch.object(server.legacy, "meeting_items_get", return_value=cached or {}))
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server.legacy, "ai_credentials", return_value=("kimi", "", "test-model")))
        return self.enterContext(patch.object(server, "utcnow", return_value=stamp))

    def agenda_topics(self, week):
        status, result = self.call("/api/business-records")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["agenda"]["week"], week)
        return {name: [str(row["post_id"]) for row in rows] for name, rows in result["agenda"]["items"].items()}

    def test_archived_reviews_are_read_only_even_for_stale_clients(self):
        original = dict((self.seed_archived_review("101", "2026-12-02", "建议优化", legacy=True),
                         self.seed_archived_review("202", "2026-12-09", "直接拒绝")))
        original["pre_review_import:board"] = '{"running":true,"items":[{"status":"failed"}]}'
        self.store.set_meta("pre_review_import:board", original["pre_review_import:board"])
        read = "/api/meeting-items/pre-review"
        self.assertEqual(self.call(read, authenticated=False)[0], 401)
        status, archive = self.call(read)
        self.assertEqual(status, 200, archive)
        self.assertTrue(archive["archived"])
        self.assertEqual(archive["imports"], {})
        self.assertEqual({(d["topic_id"], d["week"], d["outcome"]) for d in archive["items"]},
                         {("101", "2026-12-02", "建议优化"), ("202", "2026-12-09", "直接拒绝")})
        for path, body in [
                ("/api/ai/weekly-pre-review/plan", {}),
                ("/api/ai/pre-review/decision", {"topic_id": "101", "template": "预审反馈",
                                                 "opinion_week": "2026-12-02"}),
                (read + "/retry", {"source": "board"}), (read + "/retry", {"source": "weekly"})]:
            with self.subTest(path=path, body=body):
                self.assertEqual(self.call(path, body, csrf=False)[0], 403)
                self.assertEqual(self.call(path, body)[0], 410)
        self.assertEqual(self.call(read), (200, archive))
        for key, raw in original.items():
            self.assertEqual(self.store.get_meta(key), raw)
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(self.store.review_drafts())

    def test_old_template_or_decision_cannot_be_used_as_a_public_reply(self):
        self.data["templates"] = {
            "预审反馈": {"template": "My old text", "structure": draft_templates.defaults("reply")},
            "旧样稿": {"template": "Private review", "structure": draft_templates.defaults("预审反馈")},
        }
        templates = self.call("/api/templates")[1]["templates"]
        with patch.object(server.legacy, "save_data") as save:
            for name, old in self.data["templates"].items():
                item = templates[name]
                self.assertEqual((item["template_group"], item["source_text"]), ("archive", old["template"]))
                self.assertFalse(item["can_edit"] or item["can_select"] or item["can_batch_select"])
                status, _ = self.call("/api/templates/save", {"name": name, "original": name, "template": "new"})
                self.assertEqual(status, 400)
            save.assert_not_called()
        key, raw = self.seed_archived_review("101", "2026-12-09", "直接拒绝")
        for fields in ({"template": "预审反馈"}, {"template": "旧样稿"}, {"pre_review_decision_id": "old-101"},
                       {"board_pre_review": True}, {"draft_matter": "pre_review"},
                       {"topic_id": "202", "pre_review_decision_id": "old-101"},
                       {"weekly_pre_review": "2026-12-09"}):
            with self.subTest(fields=fields):
                status, result = self.call("/api/ai/draft", {"topic_id": "101", "knowledge_mode": "off",
                                                            "template": role_reply_templates.AUTO_TEMPLATE, **fields})
                self.assertEqual(status, 400, result)
        self.assertEqual(self.store.get_meta(key), raw)
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(self.store.review_drafts())

    def test_new_candidates_do_not_duplicate_legacy_feedback_tasks(self):
        import spark_task_tracker as desktop
        classified = {"spark_program": {"pre_review": [{"title": "Alpha"}]}}
        existing = {"title": "【预审】Previous", "type": "预审", "note": "Keep original"}
        with patch.object(self.store, "export_legacy_status"), patch.object(server.legacy, "load_cache",
                                                                            return_value={"classified": classified}):
            saved = self.store.create_task(existing)
            self.assertEqual(server.legacy.auto_create_review_tasks(self.store), [])
            self.assertEqual(self.store.query("SELECT * FROM tasks WHERE id=?", (saved["id"],)), [saved])
        data = {"tasks": [existing.copy()]}
        with patch.object(desktop, "save_data") as save:
            self.assertEqual(desktop.auto_create_tasks_from_classified(classified, data), [])
            save.assert_not_called()
        self.assertEqual(data, {"tasks": [existing]})

    @staticmethod
    def weekly_entry(topic, floor=None):
        return dict(topic_id=topic, title="Topic " + topic, priority=2 if floor is None else 4,
                    summary="申请 700 美元，以端到端测试验证交付。",
                    links=[{"url": "https://talk.nervos.org/t/" + topic, "floor": floor}])

    def test_weekly_candidates_arrive_without_ai_and_preserve_previous_report(self):
        self.isolate_agenda({"classified": {"pending": [{"id": 202, "title": "Beta"}]}})
        original = json.dumps(dict(title="旧周报", period="2026-12-02", imported_at="2026-12-02T10:00:00Z",
                                   entries=[self.weekly_entry("404")], pre_review_template="预审反馈"), indent=2)
        self.store.set_meta(weekly_report.META_KEY, original)
        report = dict(title="巡查", period="2026 年 12 月 16 日至 12 月 22 日",
                      entries=[self.weekly_entry("101"), self.weekly_entry("101", 3),
                               self.weekly_entry("202"), self.weekly_entry("303", 2)])
        with patch.object(weekly_report, "parse_docx", return_value=report):
            status, value = self.call("/api/forum-weekly?model=selected-model&knowledge_mode=off", b"report")
        self.assertEqual(status, 200, value)
        self.assertEqual(value["report"]["agenda_week"], "2026-12-16")
        self.assertNotIn("pre_review_template", value["report"])
        self.assertEqual([(r["topic_id"], r["bucket"], len(r["entries"])) for r in value["agenda"]],
                         [("101", "pre_review", 2), ("202", "pending", 1)])
        self.assertEqual(self.agenda_topics("2026-12-16"), {"in_progress": [], "pending": ["202"],
                                                          "pre_review": ["101"]})
        self.assertEqual(self.store.query("SELECT value FROM meta WHERE key GLOB 'forum_weekly_archive:*'"),
                         [{"value": original}])
        self.assertFalse(self.call("/api/meeting-items/pre-review")[1]["items"])
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(self.store.review_drafts())

    def test_weekly_ai_only_identifies_proposals_and_does_not_issue_decisions(self):
        self.isolate_agenda({})
        report = dict(title="巡查", period="2026-12-16", entries=[self.weekly_entry("101"), self.weekly_entry("202")])
        result = json.dumps({"items": [{"topic_id": "101", "kind": "proposal"}, {"topic_id": "202", "kind": "other"}]})
        with (patch.object(weekly_report, "parse_docx", return_value=report),
              patch.object(server.legacy, "ai_credentials", return_value=("kimi", "fixture", "test-model")),
              patch.object(server, "_call_ai", return_value=(result, None)) as ai):
            for _ in range(2):
                status, value = self.call("/api/forum-weekly", b"report")
                self.assertEqual(status, 200, value)
                self.assertEqual([row["topic_id"] for row in value["agenda"]], ["101"])
            ai.assert_called_once()
            self.assertEqual(ai.call_args.args[0], "weekly_report_classification")
        self.assertEqual(self.agenda_topics("2026-12-16")["pre_review"], ["101"])
        self.assertFalse(self.call("/api/meeting-items/pre-review")[1]["items"])
        self.assertFalse(self.store.review_drafts())

    def test_board_import_uses_beijing_operation_week_and_deduplicates_within_week(self):
        board = {"classified": {"spark_program": {"pre_review": [{"id": 101, "title": "Alpha"}],
                                                  "non_proposal": [{"id": 202, "title": "Beta"}]}}}
        clock = self.isolate_agenda(board, stamp="2026-12-08T15:59:59Z")
        payload = {"ids": ["101", "101"]}
        path = "/api/meeting-items/pre-review/import"
        self.assertEqual(self.call(path, payload, csrf=False)[0], 403)
        self.assertEqual(self.call(path, {"ids": ["101", "202"]})[0], 400)
        self.assertEqual(server._board_candidates("2026-12-02"), {})
        self.assertEqual(self.call(path, payload), (200, {"week": "2026-12-02", "count": 1}))
        self.assertEqual(self.call(path, payload), (200, {"week": "2026-12-02", "count": 0}))
        self.assertEqual(self.agenda_topics("2026-12-02")["pre_review"], ["101"])
        clock.return_value = "2026-12-08T16:00:00Z"
        self.assertEqual(self.call(path, payload), (200, {"week": "2026-12-09", "count": 1}))
        self.assertEqual(self.agenda_topics("2026-12-09")["pre_review"], ["101"])
        for week in ("2026-12-02", "2026-12-09"):
            self.assertEqual(server._board_candidates(week), {"101": "Alpha"})
        self.assertFalse(self.call("/api/meeting-items/pre-review")[1]["items"])
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(self.store.review_drafts())

    def test_selected_candidate_with_only_a_category_tag_requires_formal_committee_review(self):
        week = "2026-12-16"
        self.isolate_agenda({"classified": {"spark_program": {"pre_review": [{"id": 101, "title": "Alpha"}]}}})
        status, value = self.call("/api/meeting-items/pre-review/import", {"ids": ["101"]})
        self.assertEqual(status, 200, value)
        self.assertFalse(self.call("/api/meeting-items/pre-review")[1]["items"])
        topic = dict(self.pre_review_fixture(), tags=["Spark-Program"])
        payload = dict(topic_id="101", opinion_week=week, template=role_reply_templates.AUTO_TEMPLATE,
                       knowledge_mode="off")
        with patch.object(server.legacy, "fetch_topic", return_value=topic):
            self.assertEqual(self.call("/api/ai/draft", payload)[0], 400)
            self.assertFalse(self.ai_calls)
            for member in ("hanssen", "zz_tovarishch"):
                self.store.save_meeting_opinion("101", week, member, "拒绝", "范围过大。")
            status, preview = self.call("/api/ai/opinion-drafts/plan", {"week": week})
            self.assertEqual(status, 200, preview)
            row, = preview["items"]
            self.assertEqual((row["template"], row["selected"]), ("立项 · 拒绝", True))
            status, reply = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, reply)
            self.assertEqual(reply["draft_context"]["selected_template"], row["template"])
            self.assertNotIn("pre_review_recommendation", reply["draft_context"])
        self.assertEqual(len(self.ai_calls), 1)

    def test_previous_weeks_and_legacy_ai_results_never_add_duplicate_agenda_cards(self):
        # Two projects advanced, one is Pending. Both the stale source and
        # the archived reviews still contain these same three topic IDs.
        topics = [str(n) for n in range(101, 113)]
        board = {"classified": {"in_progress": [dict(id=int(t), title=t) for t in topics[:10]],
                                "pending": [dict(id=int(t), title=t) for t in topics[10:]],
                                "spark_program": {"pre_review": [dict(id=int(t), title=t) for t in topics[:3]]}}}
        duplicates = [topics[0], topics[1], topics[-1]]
        cached = dict(updated_at="2026-12-17T02:00:00Z", items={
            "in_progress": [dict(post_id=int(t), title=t) for t in topics[:10]],
            "pending": [dict(post_id=int(t), title=t) for t in topics[10:]],
            "pre_review": [dict(post_id=t, title=t) for t in duplicates]})
        self.isolate_agenda(board, cached=cached)
        previous = dict(title="巡查", period="2026-12-02", imported_at="2026-12-02T10:00:00Z",
                        entries=[self.weekly_entry(t) for t in duplicates + ["707"]])
        self.store.set_meta(weekly_report.META_KEY, json.dumps(previous))
        archives = [self.seed_archived_review(t, "2026-12-09", outcome)
                    for t, outcome in zip(duplicates, ("建议优化", "直接上会", "直接拒绝"))]
        self.assertEqual(self.call("/api/meeting-items/continuity", {})[0], 200)
        actual = self.agenda_topics("2026-12-16")
        self.assertEqual(actual, {"in_progress": topics[:10], "pending": topics[10:], "pre_review": []})
        for key, raw in archives:
            self.assertEqual(self.store.get_meta(key), raw)
        self.assertEqual(self.call("/api/meeting-items/pre-review/import", {"ids": ["101"]})[0], 400)
        self.assertEqual(self.ai_calls, [])
        self.assertFalse(self.store.review_drafts())

    def test_committee_opinions_are_shared_and_bound_to_member_and_week(self):
        token = "second-committee-user"
        with self.store.transaction() as db:
            db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                       ("second", "unused", "viewer", "Hanssen", 1, server.utcnow()))
            db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                       (server._team_token_hash(token), "second", self.csrf,
                        "9999-01-01T00:00:00+00:00", server.utcnow()))
        path = "/api/meeting-items/opinions"
        payload = {"topic_id": "101", "week": "2026-12-02"}
        self.assertEqual(self.call(path, {**payload, "decision": "通过"}, csrf=False)[0], 403)
        self.assertEqual(self.call(path, {**payload, "decision": "完成"})[0], 400)
        self.assertEqual(self.call(path, {**payload, "week": "2026-12-08", "decision": "通过"})[0], 400)
        self.store.save_meeting_opinion("101", payload["week"], "xingtianchunyan", "通过", "早前留言")
        previous = self.call(path + "?topic_id=101&week=2026-12-02")[1]
        self.assertFalse(previous["can_vote"])
        self.assertEqual(previous["items"][0]["decision"], "")
        self.assertEqual(self.call(path, {**payload, "decision": "通过", "note": "认可验证方式"})[0], 403)
        self.assertEqual(self.call(path, {**payload, "budget": "40%", "note": "模拟金额"})[0], 403)
        self.assertEqual(self.call(path, {**payload, "note": "无版本的旧页面"})[0], 409)
        status, message = self.call(path, {**payload, "note": "认可验证方式", "material": previous["material"]})
        self.assertEqual((status, message["votes"]), (200, {}))
        old = {**payload, "decision": "待定 · 需补证"}
        self.assertEqual(self.call(path, old, token=token)[0], 400)
        self.store.save_meeting_opinion("101", payload["week"], "hanssen", old["decision"], "旧记录")
        url = path + "?topic_id=101&week=2026-12-02"
        fresh = self.call(url, token=token)[1]
        status, kept = self.call(path, {**old, "note": "保留原选择", "material": fresh["material"]}, token=token)
        self.assertEqual((status, kept["votes"]), (200, {"待定": 1}))
        status, second = self.call(path, {**payload, "decision": "待定 · 偏拒绝", "counted_as": "通过",
                                          "material": kept["material"]}, token=token)
        self.assertEqual(second["votes"], {"拒绝": 1})
        self.assertEqual(second["leaning_votes"], {"拒绝": 1})
        self.assertEqual(second["majority"], "")
        self.assertEqual(second["ballot_rules"]["options"]["拒绝"]["choice"], "拒绝 · 偏 Pending")
        self.assertEqual(status, 200, second)
        self.assertTrue(second["can_vote"])
        status, third = self.call(path, {**payload, "decision": "待定", "note": "请核对预算",
                                         "material": second["material"], "username": "xingtianchunyan"}, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(self.call(path, {**payload, "decision": "拒绝", "note": "验收不清楚",
                                         "material": third["material"]}, token=token)[0], 200)
        self.assertEqual(self.call(url, authenticated=False)[0], 401)
        status, data = self.call(url)
        self.assertEqual(status, 200)
        self.assertEqual(data["username"], "xingtianchunyan")
        self.assertEqual({row["username"]: (row["decision"], row["note"]) for row in data["items"]},
                         {"xingtianchunyan": ("", "认可验证方式"), "hanssen": ("拒绝", "验收不清楚")})
        self.assertEqual(self.call(path + "?topic_id=101&week=2026-12-09")[1]["items"], [])
        self.assertEqual(self.store.review_drafts(), [])

    def test_side_panel_requires_bound_wallet_and_filters_agenda(self):
        path = "/api/review-panel"
        self.assertEqual(self.call(path, authenticated=False)[0], 401)
        self.assertEqual(self.call(path)[0], 401)
        self.isolate_agenda({"classified": {"submitted": [{"id": 102, "title": "Other"}]}},
                            cached={"items": {"pre_review": [dict(post_id=t, title=f"Topic {t}")
                                                             for t in ("101", "102")]}})
        self.seed_archived_review("103", "2026-12-16", "直接上会")
        self.assertEqual(self.call("/api/meeting-items/continuity", {})[0], 200)
        session = dict(username="operator", forum_username="xingtianchunyan", auth_method="wallet",
                       csrf_token=self.csrf, role="operator")
        with patch.object(server.Handler, "_session", return_value=session):
            status, panel = self.call(path)
        self.assertEqual(status, 200)
        self.assertEqual([c["topic_id"] for c in panel["projects"]], ["101"])
        self.assertEqual(panel["meeting_topics"], self.agenda_topics("2026-12-16")["pre_review"])
        self.assertFalse(panel["can_vote"])
        self.assertEqual(panel["member"], "xingtianchunyan")
        self.assertNotIn("config", panel)

    def test_opinion_batch_uses_saved_current_topic_and_week_and_classifies_drafts(self):
        week = "2026-11-25"
        self.store.save_meeting_opinion("101", week, "zz_tovarishch", "通过", "请说明验证路径 TOPIC_ALPHA")
        self.store.save_meeting_opinion("202", week, "zz_tovarishch", "通过", "同意讨论")
        self.store.save_meeting_opinion("202", week, "hanssen", "拒绝", "请复核 TOPIC_BETA_ONLY")
        self.store.save_meeting_opinion("101", "2026-11-18", "hanssen", "拒绝", "PRIOR_WEEK_ONLY")
        path = "/api/ai/opinion-drafts/plan"
        self.assertEqual(self.call(path, {"week": week}, csrf=False)[0], 403)
        status, planned = self.call(path, {"week": week})
        self.assertEqual(status, 200, planned)
        self.assertEqual(planned["ready"], 2)
        self.assertEqual(self.ai_calls, [])
        first, second = planned["items"]
        self.assertEqual(first["decision"], "通过")
        self.assertEqual(second["decision"], "意见待协调")
        self.assertTrue(second["committee_opinions"]["conflict"])
        self.assertEqual(second["draft_situation"]["conclusion"]["id"], "unknown")
        for row, category in ((first, "approved"), (second, "disputed")):
            payload = {"topic_id": row["topic_id"], "opinion_week": week, "opinion_batch": True,
                       "opinion_fingerprint": row["committee_opinions"]["fingerprint"], "template": row["template"],
                       "committee_opinions": {"items": [{"note": "UNTRUSTED_PAYLOAD"}]}}
            status, result = self.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, result)
            self.assertIn("最高优先级参考", result["prompt"])
            self.assertLess(result["prompt"].index("最高优先级参考"), result["prompt"].index("## 项目事实"))
            self.assertNotIn("PRIOR_WEEK_ONLY", result["prompt"])
            self.assertNotIn("UNTRUSTED_PAYLOAD", result["prompt"])
            if row == first:
                self.assertIn("TOPIC_ALPHA", result["prompt"])
                self.assertNotIn("TOPIC_BETA_ONLY", result["prompt"])
                self.assertNotIn("On behalf of", result["content"])
            doc = self.store.review_document(result["draft_id"])
            self.assertEqual(doc["basis"]["committee_opinions"], row["committee_opinions"])
            self.assertEqual(doc["reply_category"]["id"], category)
        self.assertEqual({row["reply_category"]["id"] for row in self.store.review_drafts()}, {"approved", "disputed"})
        self.assertEqual(self.call("/api/ai/opinion-drafts/weeks")[1]["weeks"], [week, "2026-11-18"])

    def test_stale_opinions_require_reloading_before_and_during_generation(self):
        week = "2026-11-25"
        self.store.save_meeting_opinion("101", week, "hanssen", "待定", "初次意见")
        path = "/api/ai/opinion-drafts/plan"
        row = self.call(path, {"week": week})[1]["items"][0]
        payload = {"topic_id": "101", "opinion_week": week, "opinion_batch": True,
                   "opinion_fingerprint": row["committee_opinions"]["fingerprint"], "template": row["template"]}
        self.store.save_meeting_opinion("101", week, "hanssen", "拒绝", "更新后的意见")
        self.assertEqual(self.call("/api/ai/draft", payload)[0], 409)
        self.assertEqual(len(self.ai_calls), 0)
        payload["opinion_fingerprint"] = self.call(path, {"week": week})[1]["items"][0]["committee_opinions"]["fingerprint"]

        def ai(*args, **kwargs):
            self.store.save_meeting_opinion("101", week, "hanssen", "待定", "生成期间的新意见")
            return "Draft that must be regenerated.", None

        with patch.object(self.tracker, "call_ai_api", side_effect=ai):
            self.assertEqual(self.call("/api/ai/draft", payload)[0], 409)
        self.assertEqual(self.store.review_drafts(), [])

    def test_meeting_draft_includes_same_week_opinions_and_keeps_formal_decision(self):
        self.store.save_meeting_opinion("101", "2026-11-25", "hanssen", "待定", "本轮请核对 DEMO_REFERENCE")
        row = self.plan()["items"][0]
        self.assertEqual(row["committee_opinions"]["decision"], "待定")
        status, result = self.confirmed_notice(self.draft_payload(row))
        self.assertEqual(status, 200, result)
        # A minority suggestion remains verifiable, but cannot enter a binding grant notice.
        stored = self.store.review_document(result["draft_id"])["basis"]
        self.assertIn("DEMO_REFERENCE", stored["committee_opinions"]["items"][0]["note"])
        self.assertNotIn("DEMO_REFERENCE", result["prompt"] + result["content"])
        self.assertIn("500 USD", result["content"])
        self.assertEqual(result["draft_context"]["draft_situation"]["conclusion"]["id"], "approved")
        self.assertEqual(self.store.review_document(result["draft_id"])["reply_category"]["id"], "approved")
        for tags, template, expected in ((["In-Progress"], "简洁决议通知", "in_progress"),
                                          ([], "Rejection (拒绝通知)", "rejected"), ([], "", "other")):
            draft_id = self.store.save_review_draft("202", "Legacy", "", template, "Draft",
                                                   basis={"current_tags": tags}, replace_untouched=False)
            self.assertEqual(self.store.review_document(draft_id)["reply_category"]["id"], expected)

    def test_stale_plan_and_empty_ai_response_never_write_drafts(self):
        row = self.plan()["items"][0]
        self.meeting["resolutions"][0]["note"] = "CHANGED_AFTER_PREVIEW"
        status, result = self.call("/api/ai/draft", self.draft_payload(row))
        self.assertEqual(status, 400)
        self.assertIn("指纹", result["error"])
        self.assertEqual(self.ai_calls, [])
        self.assertEqual(self.store.review_drafts(), [])

        self.meeting["resolutions"][0]["note"] = "EMPTY_RESPONSE"
        fresh = self.plan()["items"][0]
        status, result = self.confirmed_notice(self.draft_payload(fresh),scope="补充测试 EMPTY_RESPONSE")
        self.assertEqual(status, 500)
        self.assertIn("空草稿", result["error"])
        self.assertEqual(self.store.review_drafts(), [])


if __name__ == "__main__":
    unittest.main()
