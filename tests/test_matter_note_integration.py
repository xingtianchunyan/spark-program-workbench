"""Exercise the actual editor against a disposable HTTP server and SQLite.

The source is Tranfr #10644/30. Identities, ballots and the later edit are
simulated. The only permitted network destination is the loopback server.
"""
import re
import unittest
from urllib.parse import urlsplit

import test_live_meeting_frontend as live
import test_matters_replay as replay
import test_review_thread as thread


class MatterNoteIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        fixture = thread.ReadThread()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.m, self.f = fixture.m, fixture.f
        self.posts = replay.tranfr_posts()
        self.m.load_tranfr(self.posts)
        self.base = self.f.app.base
        self.assertEqual(urlsplit(self.base).hostname, "127.0.0.1")

    def serve(self, route):
        url = route.request.url
        if not url.startswith(self.base + "/"):
            return route.abort()
        path = urlsplit(url).path
        if path == "/":
            html = (live.STATIC / "index.html").read_text("utf-8")
            return route.fulfill(body=re.sub(r"<script.*?</script>", "", html), content_type="text/html")
        if path.startswith("/static/") or path in (replay.cell.OPINIONS, replay.PATH, "/api/business-records"):
            return route.continue_()
        return route.abort()

    def open_editor(self, who):
        page = live.MeetingUI.browser.new_page()
        self.addCleanup(page.close)
        page.set_default_timeout(6500)
        session = self.f.sessions[who]
        page.context.add_cookies([dict(url=self.base, name="spark_session", value=session["token"])])
        page.route("**/*", self.serve)
        page.goto(self.base + "/")
        # Only bypass startup and the unrelated dashboard. Leave fetch, identity,
        # CSRF, version checks and the entire matter submission path intact.
        page.add_script_tag(path=live.STATIC / "talk_brief.js")
        js = (live.STATIC / "app.js").read_text("utf-8")
        page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        page.add_script_tag(path=live.STATIC / "partial_settlement.js")
        page.evaluate("""([member, token, week, topic])=>{
          csrf=token;
          state={session:{username:member,forum_username:member,role:'operator'},records:[],
                 agenda:{week,items:{in_progress:[{post_id:topic,title:'Tranfr'}]}}};
          $('#view-overview').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          renderMeetingItems();
        }""", [who, session["csrf"], replay.cell.WEEK, self.m.topic])
        page.locator("#mi-in_progress .mi-item").click()
        row = page.locator('.mi-matter[data-matter="30/payment"]')
        row.get_by_role("button", name="对此项留言" if who == replay.HOST else "评审此项").click()
        return page

    def comment(self, who, note, *, vote=False):
        page = self.open_editor(who)
        dialog = page.locator(".mi-matter-dialog")
        if vote:
            dialog.get_by_label("本项表态").select_option("同意拨款")
            dialog.get_by_label("建议金额（选填）").fill("120")
            dialog.get_by_label("币种").select_option("CKB")
        dialog.get_by_label("本项留言").fill(note)
        with page.expect_response(self.base + replay.PATH) as submitted:
            dialog.get_by_role("button", name="提交本项意见").click()
        response = submitted.value
        body = response.request.post_data_json
        self.assertEqual(body["id"], "30/payment")
        if not vote:
            self.assertEqual(set(body), {"topic_id", "week", "id", "version", "action", "note"})
        self.assertEqual(response.status, 200, response.json().get("error"))
        dialog.wait_for(state="detached")
        # Read through a separate authenticated session, not the response or DOM.
        item = replay.subject(self.m.view(replay.B if who != replay.B else replay.HOST), "payment", 30)
        own, = [r for r in item["items"] if r["username"] == who]
        self.assertEqual(own["note"], note)
        return item, own

    def test_four_sessions_keep_payment_and_review_separate(self):
        _, first = self.comment(replay.A, "模拟同意部分拨款", vote=True)
        self.f.when = "2026-12-29T07:30:00+00:00"
        item, edited = self.comment(replay.A, "补充凭证说明")
        self.assertEqual(item["votes"], {"同意拨款": 1})
        self.assertEqual(edited["decision_at"], first["updated_at"])
        self.assertNotEqual(edited["updated_at"], first["updated_at"])
        self.assertEqual((edited["suggested_amount"], edited["suggested_currency"]), ("120", "CKB"))
        for who in (replay.B, replay.C, replay.HOST):
            item, row = self.comment(who, "模拟独立留言 " + who)
            self.assertEqual(item["votes"], {"同意拨款": 1})
            self.assertFalse(row["decision"])
            self.assertNotIn("suggested_amount", row)
        self.assertEqual(len(item["items"]), 4)
        self.f.when = "2026-12-29T08:00:00+00:00"
        self.posts[-1].update(updated_at=self.f.when, cooked=self.posts[-1]["cooked"] + " 新增申请 200 CKB")
        self.m.act(replay.C, "discover", self.m.view(replay.C)["matters"])
        changed, old = self.comment(replay.A, "仅补留言，仍待复核")
        self.assertFalse(changed["votes"])
        self.assertTrue(old["needs_review"])
        for key in ("decision", "suggested_amount", "suggested_currency", "digest"):
            self.assertEqual(old[key], first[key])
        self.assertEqual(old["decision_at"], first["updated_at"])
        self.assertFalse(self.m.view(replay.HOST)["votes"])
        self.m.no_formal_decision()


class NoteGuards(unittest.TestCase):
    def test_note_is_not_a_new_ballot_or_an_implicit_withdrawal(self):
        fixture = thread.ReadThread()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        m = fixture.m
        m.load_tranfr()
        member = replay.A
        def current():
            return replay.subject(m.view(member), "payment", 30)

        def write(view, message, expect=200, **fields):
            return m.act(member, "vote", view, expect, id=view["id"], note=message, **fields)

        f = fixture.f
        write(current(), "原始表态", decision="同意拨款", suggested_amount="120", suggested_currency="CKB")
        original = current()
        f.when = "2026-12-29T07:30:00+00:00"
        write(original, "不得同时改金额", 400, suggested_amount="150", suggested_currency="CKB")
        write(original, "  ", 400)
        write(original, "非法表态", 400, decision=None)
        self.assertEqual(current(), original)
        write(original, "第一条补充")
        write(original, "旧标签页", 409)
        f.when = "2026-12-29T08:00:00+00:00"
        write(current(), "第二条补充")
        second = current()
        self.assertEqual(second["items"][0]["decision_at"], original["items"][0]["updated_at"])
        self.assertEqual(second["items"][0]["suggested_amount"], "120")
        self.assertEqual(second["votes"], {"同意拨款": 1})
        write(second, "明确撤票", decision="", suggested_amount="", suggested_currency="")
        write(current(), "撤票后只留言")
        last = current()
        self.assertFalse(last["votes"])
        self.assertFalse(last["items"][0]["decision"])
        self.assertNotIn("suggested_amount", last["items"][0])
        self.assertEqual(len(last["history"]), 4)
        m.no_formal_decision()
