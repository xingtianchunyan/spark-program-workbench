"""Single-topic drafting must keep the review period, exact decision and document separate."""
import json
import unittest
from unittest.mock import patch

import test_execution_workflow as workflow
import test_payment_switch_ui as browser
from spark_web import role_reply_templates, server

AUTO = role_reply_templates.AUTO_TEMPLATE


class CompletionPickerAPI(unittest.TestCase):
    def setUp(self):
        flow = workflow.ExecutionWorkflow()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        self.api, self.store = flow.api, flow.store
        flow.act("scene", review_scene="final")
        for member in (workflow.A, workflow.B):
            flow.vote(member, "final", "部分通过并结项")
        flow.act("next", review_scene="final", decision="部分通过并结项", force=True,
                 request_floor="30", grant_usd="680", grant_ckb="580700", paid_ckb="348420", reserved_ckb="0",
                 grant_source="立项第 4 楼", funding_action="approve", settlement_status="approved",
                 note="现场测试不足，仅认可技术部分", follow_up="补正 H3", internal_note="PRIVATE_SCOPE",
                 settlement_basis="total", settlement_input="600", settlement_condition="after", budget="192")

    def sources(self, topic="101"):
        status, result = self.api.call("/api/ai/drafts/completions", dict(topic_id=topic))
        self.assertEqual(status, 200, result)
        self.assertNotIn("PRIVATE_SCOPE", str(result))
        return result["sources"]

    def create(self, kind="short"):
        if kind == "report":  # This and the replacement test replay the pre-existing English profile.
            self.api.data["core_templates"] = {"结项报告模板": {"fields": {"format": "报告语言：英文"}}}
        source, = self.sources()
        self.assertNotIn("blocked", source)
        payload = {k: source[k] for k in ("meeting_id", "resolution_index", "resolution_fingerprint", "opinion_fingerprint")}
        status, result = self.api.call("/api/ai/draft", dict(
            payload, topic_id="101", template=AUTO if kind == "short" else "结项报告模板",
            opinion_week=source["week"], notice_format=kind, knowledge_mode="off"))
        self.assertEqual(status, 200, result)
        return self.store.review_document(result["draft_id"])

    def test_original_week_and_document_round_survive_regeneration_without_meeting(self):
        self.assertEqual(self.sources("202"), [])
        source, = self.sources()
        self.assertEqual((source["week"], source["budget"], source["payout_ckb"]),
                         (workflow.WEEK, "192", "163962.35294117"))
        short = self.create()
        with patch.object(server, "_call_ai", return_value=("Recovery demo verified.\n[[basis:V1]]", None)):
            report = self.create("report")
        source, = self.sources()
        self.assertEqual([d["notice_format"] for d in source["drafts"]], ["short", "report"])
        request = dict(topic_id="101", template=AUTO, meeting_id="", target_id=short["id"],
                       target_revision=short["revision"], target_round_token=short["round_token"])
        self.store.comment_on_review_draft(short["id"], short["revision"], 0, 4, "核对 H3", "operator")
        self.assertEqual(self.api.call("/api/ai/draft", request)[0], 409)
        request["target_round_token"] = self.sources()[0]["drafts"][0]["round_token"]
        for wrong in (dict(topic_id="202"), dict(opinion_week="2026-12-23"), dict(resolution_index=1),
                      dict(template="结项报告模板"), dict(meeting_id="other"), dict(template="打款通知")):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.api.call("/api/ai/draft", dict(request, **wrong))[0], 409)
        status, result = self.api.call("/api/ai/draft", request)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["draft_id"], short["id"])
        new = self.store.review_document(short["id"])
        self.assertEqual(new["reply_week"], workflow.WEEK)
        self.assertEqual(new["basis"]["resolution"], short["basis"]["resolution"])
        self.assertEqual(new["history"][0]["comments"][0]["body"], "核对 H3")
        self.assertEqual(self.store.review_document(report["id"])["revision"], report["revision"])

    def update_saved_resolution(self, edit):
        with self.store.transaction() as conn:
            row = conn.execute("SELECT id,opinions FROM async_minutes WHERE topic_id='101' ORDER BY id DESC LIMIT 1").fetchone()
            saved = json.loads(row["opinions"])
            edit(saved["resolution"])
            conn.execute("UPDATE async_minutes SET opinions=? WHERE id=?", (json.dumps(saved), row["id"]))

    def test_2383_unlinked_client_and_legacy_meter_net_without_settlement_condition(self):
        def legacy_resolution(row):
            for field in ("settlement_condition", "settlement_basis", "settlement_input", "follow_up"):
                row.pop(field, None)
            row.update(project="MeterNet", note="建议认可技术部分，要求修正 H3 的验收结论并补充资金使用明细。")

        self.update_saved_resolution(legacy_resolution)
        short = self.create()
        original = short["basis"]["resolution"]
        self.assertNotIn("settlement_condition", original)
        # The 2.38.3 single-topic form only supplied target_id and target_revision
        # after the user chose a draft. No meeting, format, index or fingerprints.
        payload = dict(topic_url="https://talk.nervos.org/t/101", meeting_id="", template=AUTO,
                       opinion_week=workflow.WEEK, character="", supplement="", draft_matter="", draft_outcome="")
        status, choices = self.api.call("/api/ai/drafts/choices", payload)
        self.assertEqual(status, 200, choices)
        target, = choices["drafts"]
        status, result = self.api.call("/api/ai/draft", dict(payload, target_id=target["id"],
                                                           target_revision=target["revision"]))
        self.assertEqual(status, 200, result)
        self.assertEqual(result["draft_id"], short["id"])
        self.assertEqual(result["draft_basis"]["resolution"], original)
        self.assertIn("163,962.35294117 CKB (192 USD)", result["content"])
        self.assertIn("H3", result["content"])
        self.assertIn("after closure", result["content"])

    def test_changed_decision_remains_viewable_but_cannot_be_rewritten(self):
        short = self.create()
        self.update_saved_resolution(lambda row: row.update(note="会议补充新条件"))
        sources = self.sources()
        self.assertTrue(all(s["blocked"] for s in sources))
        self.assertEqual([d["id"] for s in sources for d in s["drafts"]], [short["id"]])
        with patch.object(server, "_call_ai", side_effect=AssertionError("stale decision")):
            status, result = self.api.call("/api/ai/draft", dict(topic_id="101", template=AUTO,
                                          target_id=short["id"], target_revision=short["revision"]))
        self.assertEqual(status, 409, result)
        self.assertIn("决议", result["error"])
        self.assertEqual(self.store.review_document(short["id"])["revision"], short["revision"])


class CompletionPickerUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        browser.PaymentSwitchUI.setUpClass.__func__(cls)

    def setUp(self):
        browser.PaymentSwitchUI.setUp(self)
        self.p = p = self.page
        self.extra.fill("")
        p.evaluate("""()=>{
          const base=api;
          window.choiceRequests=[];window.edits=[];
          window.source={week:'2026-12-16',meeting_id:'async-2026-12-16',meeting_title:'周纪要',
            resolution_index:2,resolution_fingerprint:'case-v1',opinion_fingerprint:'votes-v1',
            decision:'部分通过并结项',round:'4',budget:'192',payout_ckb:'163962.35294117',
            drafts:[{id:15,reply_number:2,revision:'rev1',round_token:'round1',status:'pending',notice_format:'short'}]};
          api=async (path,request)=>{
            if(path.endsWith('/choices')){
              choiceRequests.push(JSON.parse(request.body));
              return {week:'2026-12-23',drafts:window.existingDrafts||[]};
            }
            if(path==='/api/ai/draft'&&JSON.parse(request.body).replace_body_only){
              const body=JSON.parse(request.body);
              sent.push(body);
              const target=existingDrafts.find(d=>d.id===body.target_id);
              return {topic_id:'11218',content:'New <body>',prompt:'Prompt',
                replacement:{...target,decision_stamp:'stamp',...window.previewOverrides}};
            }
            if(path==='/api/drafts/edit'){
              const edit=JSON.parse(request.body);
              edits.push(edit);
              if(window.stale)throw Object.assign(new Error('草稿已变化'),{status:409});
              if(window.manual&&!edit.manual_full_text)
                throw Object.assign(new Error('请核对'),{status:400,manualSave:'请核对资金'});
              return {id:edit.id};
            }
            if(path.endsWith('/completions')){
              const {topic_id}=JSON.parse(request.body);
              return {topic_id,sources:topic_id==='11218'?[source]:[]};
            }
            return base(path,request);
          };
          window.confirm=msg=>{
            window.confirmation=msg;
            // Replacing the local preview does not authorize saving over a draft.
            if(msg==='重新生成会替换本页的回复预览。确认继续？'){
              window.previewConfirmed=true;
              return true;
            }
            return window.accepted;
          };
        }""")
        p.locator("#draftTemplate").select_option(value=AUTO)
        self.panel = p.locator("#draftCompletion")
        self.panel.get_by_text("重新生成结项短回复").wait_for()

    def test_show_rewrite_or_create_report_with_exact_decision(self):
        p = self.p
        self.assertEqual(p.locator("#draftMeeting").input_value(), "")
        self.assertIn("本次批准 192 USD", self.panel.inner_text())
        self.assertIn("163962.35294117 CKB", self.panel.inner_text())
        self.assertTrue(p.locator("#generateDraft").is_visible())
        self.assertIn("手选", self.panel.inner_text())
        self.panel.get_by_text("重新生成结项短回复").click()
        self.assertIn("归档本轮批注", p.evaluate("window.confirmation"))
        self.assertEqual(p.evaluate("sent"), [])
        p.evaluate("window.accepted=true")
        self.panel.get_by_text("重新生成结项短回复").click()
        self.panel.get_by_text("新建正式结项报告").click()
        short, report = p.evaluate("sent")
        self.assertEqual(p.evaluate("choiceRequests"), [])
        self.assertEqual(p.locator("#draftMeeting").input_value(), "")
        for item in (short, report):
            self.assertNotIn("standalone", item)
            self.assertNotIn("manual_destination", item)
            self.assertEqual(item["meeting_id"], "async-2026-12-16")
            self.assertEqual(item["opinion_week"], "2026-12-16")
            self.assertEqual(item["opinion_fingerprint"], "votes-v1")
            self.assertEqual(item["resolution_index"], 2)
            self.assertEqual(item["resolution_fingerprint"], "case-v1")
        self.assertEqual((short["notice_format"], short["target_id"], short["target_round_token"]), ("short", 15, "round1"))
        self.assertEqual((report["notice_format"], report["template"]), ("report", "结项报告模板"))
        self.assertNotIn("target_id", report)
        self.project.select_option(value=browser.NEW)
        self.assertTrue(self.panel.is_hidden())
        self.assertTrue(p.locator("#generateDraft").is_visible())
        self.assertEqual(p.locator("#draftMeeting").input_value(), "")

    def generate(self):
        has_preview = bool(self.output.input_value())
        self.p.evaluate("window.previewConfirmed=false")
        self.p.locator("#generateDraft").click()
        self.assertEqual(self.p.evaluate("window.previewConfirmed"), has_preview)

    def test_single_post_works_for_all_templates_without_using_prior_minutes_or_votes(self):
        p = self.p
        p.evaluate("""()=>{
          draftOpinionSourceWeek=source.week;
          $('#draftMatter').add(new Option('日常跟进','progress'));
          $('#draftOutcome').add(new Option('回应问题','respond'));
        }""")
        self.extra.fill("请感谢申请人的更新。")
        p.locator(".draft-situation-choices summary").click()
        p.locator("#draftMatter").select_option("progress")
        p.locator("#draftOutcome").select_option("respond")
        for template in (AUTO, "进展 · 日常回应", "关闭 · 简短通知", "结项 · 确认完成", "结项报告模板"):
            with self.subTest(template=template):
                p.locator("#draftTemplate").select_option(value=template)
                self.assertNotIn("请先关联", p.locator("#draftTemplateHint").text_content())
                self.assertEqual(p.locator("#draftMeeting").input_value(), "")
                self.generate()
                choice, sent = p.evaluate("[choiceRequests.at(-1),sent.at(-1)]")
                self.assertEqual(sent, dict(choice, approval_preview=True))
                self.assertTrue(sent["standalone"])
                self.assertTrue(sent["manual_destination"])
                self.assertEqual(sent["meeting_id"], "")
                self.assertEqual(sent["template"], template)
                self.assertEqual(sent["supplement"], "请感谢申请人的更新。")
                self.assertEqual((sent["draft_matter"], sent["draft_outcome"]), ("progress", "respond"))
                for key in ("opinion_week", "opinion_fingerprint", "resolution_index", "resolution_fingerprint",
                            "notice_format", "target_id"):
                    self.assertNotIn(key, sent)
                self.assertEqual(self.output.input_value(), "Reply")
        self.assertEqual(p.evaluate("sent.length"), 5)

    def test_switch_between_explicit_meeting_and_standalone(self):
        p = self.p
        meeting, button = p.locator("#draftMeeting"), p.locator("#generateDraft")
        p.evaluate("draftOpinionSourceWeek=source.week")
        meeting.select_option("async-2026-12-16")
        self.assertTrue(button.is_visible())
        self.assertTrue(self.panel.is_visible())
        p.locator("#draftTemplate").select_option(value="进展 · 日常回应")
        self.generate()
        for payload in p.evaluate("[choiceRequests[0],sent[0]]"):
            self.assertEqual(payload["meeting_id"], "async-2026-12-16")
            self.assertEqual(payload["opinion_week"], "2026-12-16")
            self.assertNotIn("standalone", payload)
            self.assertTrue(payload["manual_destination"])
        p.locator("#draftTemplate").select_option(value=AUTO)
        self.assertTrue(button.is_visible())
        meeting.select_option("")
        self.assertTrue(self.panel.is_visible())
        self.generate()
        for payload in p.evaluate("[choiceRequests[1],sent[1]]"):
            self.assertTrue(payload["standalone"])
            self.assertEqual(payload["meeting_id"], "")
            self.assertNotIn("opinion_week", payload)

    def test_completion_lookup_cannot_block_standalone_while_pending_or_failed(self):
        p = self.p
        p.evaluate("""()=>{
          const base=api;
          api=(path,...args)=>path.endsWith('/completions')?
            new Promise((resolve,reject)=>window.failLookup=()=>reject(new Error('offline'))):base(path,...args);
        }""")
        p.locator("#draftTemplate").select_option(value="结项 · 确认完成")
        self.assertIn("正在核对", self.panel.inner_text())
        self.generate()
        self.assertEqual(p.evaluate("sent.length"), 1)
        p.evaluate("failLookup()")
        self.assertIn("仍可直接生成单帖草稿", self.panel.inner_text())
        self.generate()
        self.assertEqual(p.evaluate("sent.map(d=>d.standalone)"), [True, True])

    def preview(self, draft_id):
        p = self.p
        self.generate()
        box = p.locator("dialog[open]").filter(has_text="选择起草操作")
        self.assertEqual(box.locator("select").input_value(), "")
        self.assertTrue(box.locator("[type=submit]").is_disabled())
        box.locator("select").select_option(str(draft_id))
        box.get_by_text("生成覆盖预览").click()
        return p.locator("dialog[open]").filter(has_text="核对要覆盖的草稿")

    def test_standalone_can_explicitly_replace_a_previous_week_decision_only_after_preview(self):
        p = self.p
        p.evaluate("""()=>{
          window.existingDrafts=[{...source.drafts[0],week:source.week,meeting_id:source.meeting_id,
              decision:source.decision,template:'结项 · 确认完成'},
            {id:16,reply_number:3,revision:'rev2',round_token:'round2',week:'2026-12-23',meeting_id:'m1'},
            {id:17,reply_number:4,revision:'rev3',round_token:'round3',week:'2026-12-09',first_notice:true}];
        }""")
        p.locator("#draftTemplate").select_option(value="进展 · 日常回应")
        p.locator("#generateDraft").click()
        box = p.locator("dialog[open]").filter(has_text="选择起草操作")
        self.assertEqual(box.locator("select").input_value(), "")
        self.assertTrue(box.locator("[type=submit]").is_disabled())
        for draft_id, label in [(15,"2026-12-16 起 · 结项短回复 #2"),(16,"2026-12-23 起 · 决议回复 #3"),
                                (17,"2026-12-09 起 · 首款通知 #4")]:
            option = box.locator(f'option[value="{draft_id}"]')
            self.assertIn(label, option.text_content())
            self.assertFalse(option.evaluate("option=>option.disabled"))
        box.locator("select").select_option("15")
        box.get_by_text("生成覆盖预览").click()
        preview = p.locator("dialog[open]").filter(has_text="核对要覆盖的草稿")
        self.assertIn("部分通过并结项", preview.inner_text())
        self.assertIn("2026年12月16日", preview.inner_text())
        self.assertIn("不会自动发帖", preview.inner_text())
        self.assertEqual(preview.locator("textarea").input_value(), "New <body>")
        self.assertEqual(p.evaluate("edits"), [])
        sent, = p.evaluate("sent")
        self.assertTrue(sent["standalone"])
        self.assertTrue(sent["manual_destination"])
        self.assertTrue(sent["replace_body_only"])
        self.assertEqual(sent["meeting_id"], "")
        self.assertNotIn("opinion_week", sent)
        self.assertEqual((sent["target_id"], sent["target_revision"], sent["target_round_token"]),
                         (15, "rev1", "round1"))
        preview.get_by_text("仅保留预览").click()
        self.assertEqual(self.output.input_value(), "New <body>")
        self.assertIn("未覆盖原稿", p.locator("#draftStatus").text_content())
        self.assertEqual(p.evaluate("edits"), [])
        self.preview(15).get_by_text("确认覆盖正文").click()
        self.assertEqual(p.evaluate("edits"), [dict(id=15,revision="rev1",round_token="round1",
                         decision_stamp="stamp",topic_id="11218",content="New <body>",replace_body_only=True)])
        self.assertIn("已替换所选草稿正文", p.locator("#draftStatus").text_content())

    def test_linked_source_allows_new_or_independent_target_and_manual_save_confirmation(self):
        p = self.p
        p.evaluate("""()=>{
          window.existingDrafts=[{id:17,reply_number:4,revision:'rev3',round_token:'round3',
            week:'2026-12-23',standalone:true}];
          window.manual=true;
        }""")
        p.locator("#draftMeeting").select_option("async-2026-12-16")
        p.locator("#generateDraft").click()
        box = p.locator("dialog[open]").filter(has_text="选择起草操作")
        self.assertIn("独立回复 #4", box.locator('option[value="17"]').text_content())
        self.assertEqual(box.locator("select").input_value(), "")
        self.assertTrue(box.locator("[type=submit]").is_disabled())
        box.locator("[data-new]").click()
        sent, = p.evaluate("sent")
        self.assertNotIn("standalone", sent)
        self.assertNotIn("target_id", sent)
        self.assertTrue(sent["manual_destination"])
        self.preview(17).get_by_text("确认覆盖正文").click()
        self.assertIn("请核对资金", p.evaluate("window.confirmation"))
        self.assertEqual(p.evaluate("edits.length"), 1)
        self.assertNotIn("已进入待审", p.locator("#draftStatus").text_content())
        self.assertEqual(self.output.input_value(), "New <body>")
        p.evaluate("window.accepted=true")
        self.preview(17).get_by_text("确认覆盖正文").click()
        first, second, confirmed = p.evaluate("edits")
        self.assertEqual(first, second)
        self.assertEqual(confirmed, dict(second, manual_full_text=True))
        self.assertEqual(p.evaluate("sent.at(-1).meeting_id"), "async-2026-12-16")
        self.assertNotIn("standalone", p.evaluate("sent.at(-1)"))

    def test_changed_review_round_does_not_write_or_discard_the_preview(self):
        p = self.p
        p.evaluate("""()=>{
          window.existingDrafts=[{...source.drafts[0],week:source.week}];
          window.stale=true;
        }""")
        self.preview(15).get_by_text("确认覆盖正文").click()
        self.assertIn("草稿已变化", p.locator("#draftStatus").text_content())
        self.assertNotIn("已进入待审", p.locator("#draftStatus").text_content())
        self.assertEqual(self.output.input_value(), "New <body>")
        self.assertEqual(p.evaluate("edits.length"), 1)
        p.evaluate("window.previewOverrides={round_token:'wrong'}")
        self.preview(15)
        self.assertIn("无法核对目标稿件", p.locator("#draftStatus").text_content())
        self.assertEqual(p.evaluate("edits.length"), 1)

    def test_view_original_and_never_overwrite_archived_or_stale_docs(self):
        p = self.p
        p.evaluate("""async()=>{
          source.blocked='原结项决议已变化';
          source.drafts.push({id:20,reply_number:3,status:'published',notice_format:'report'});
          await loadDraftCompletions();
          refreshReviewQueues=async()=>{reviewQueues={pending:[],reviewed:[],published:[
            {id:12,reply_week:'2026-12-16'},{id:20,reply_week:'2026-12-16'}]}};
          showReviewItem=async()=>{window.selected=reviewList[reviewIndex].id};
        }""")
        self.assertIn("原结项决议已变化", self.panel.inner_text())
        self.assertNotIn("重新生成", self.panel.inner_text())
        self.assertEqual(self.panel.locator("button").filter(has_text="新建").count(), 0)
        self.panel.get_by_text("查看正式结项报告", exact=False).click()
        self.assertEqual(p.evaluate("window.selected"), 20)
        self.assertEqual(p.evaluate("sent"), [])

    def test_standalone_replies_remain_visible_without_counting_as_decisions(self):
        p = self.p
        tags, badges, history, combined = p.evaluate("""()=>{
          const r={topic_id:'11218',alerts:[],formal:[],history:[],votes:{},needs_reply:true,
            drafts:[{number:1,standalone:true,reasons:[],count:0},{number:2,standalone:true,floor:11}],
            publications:[{floor:11,standalone:true}]};
          const values=[recordStatus(r),recordBadges(r),historyText(r)];
          r.drafts.push({number:3,reasons:[],count:0});
          return [...values,recordBadges(r)];
        }""")
        self.assertEqual(tags, ["待回复"])
        self.assertIn("独立回复 · 11 楼", badges)
        self.assertIn("独立回复 #1 · 待审阅", history)
        self.assertIn("独立回复 #2 · 第 11 楼", history)
        self.assertIn("待审阅", combined)
        self.assertNotIn("待审阅 2", combined)
