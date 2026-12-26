"""Execute the unpacked panel against the paired server with local SQLite and mocked Chrome."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import test_meeting_draft_api as fixture

server = fixture.server
PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"
BASE = "https://spark-workbench-pilot-production.up.railway.app"


@unittest.skipUnless(hasattr(server, "panel_details"), "Use the v2.31 workbench checkout on PYTHONPATH")
class ExecutionPanelTest(unittest.TestCase):
    def test_host_switch_then_two_matching_votes_and_final_approval(self):
        self.run_panel()

    @unittest.skipUnless(hasattr(server.live_meeting, "queued_topics") and
                         hasattr(server.weekly_minutes, "preserve_skipped_ballot"), "Requires v2.35 workbench")
    def test_manual_skip_without_votes_or_resolution(self):
        self.run_panel(skip=True)

    @unittest.skipUnless(hasattr(server.live_meeting, "queued_topics") and
                         hasattr(server.weekly_minutes, "preserve_skipped_ballot"), "Requires v2.35 workbench")
    def test_held_skip_is_cancelled_if_another_tab_advances(self):
        self.run_panel(skip=True, hold_skip=True)

    @unittest.skipUnless(hasattr(server, "review_calendar"), "Requires the review calendar workbench")
    def test_wednesday_continuation_displays_reads_and_votes_in_original_week(self):
        self.run_panel(carry=True)

    def run_panel(self, skip=False, carry=False, hold_skip=False):
        from playwright.sync_api import sync_playwright
        app = fixture.MeetingDraftApiTests()
        app.setUp()
        self.addCleanup(app.tearDown)
        if carry:
            now = "2026-12-22T06:43:00+00:00"
            self.enterContext(patch.object(server, "utcnow", side_effect=lambda: now))
        week = server._meeting_week(None)
        token = "ckb-wallet.fixture.test"
        with app.store.transaction() as db:
            db.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
            db.execute("UPDATE sessions SET token_hash=? WHERE username='operator'",
                       (server._team_token_hash(token),))
            cards = {"590": dict(title="Atlas", bucket="in_progress")}
            if skip:
                cards["591"] = dict(title="Pending quiet", bucket="pending")
            if not carry:
                server.agenda_rounds.sync(db, week, cards, [], server.utcnow())
        cached = {"updated_at": server.utcnow(), "items": {"in_progress": [
            dict(post_id=590, title="Atlas", latest_op_content="Update")]}}
        self.enterContext(patch.object(server, "WALLET_BINDINGS", {"fixture": "hanssen"}))
        self.enterContext(patch.object(server.legacy, "meeting_items_get", return_value=cached))
        # Model a pre-upgrade cache where neither quiet project was shown.
        if skip:
            cached["items"] = {}
        board = {"classified": {card["bucket"]: [dict(id=topic, title=card["title"])]
                                for topic, card in cards.items()}} if skip or carry else {}
        self.enterContext(patch.object(server.legacy, "load_cache", return_value=board))
        has_agreements = hasattr(server, "update_agreements")
        if has_agreements:
            signals = [dict(kind="schedule", weekday="周六", time="22:00", timezone="WAT",
                            timing="by", post_number=12, summary="Saturdays by 22:00 WAT"),
                       dict(kind="first_due", value="2026-12-19", post_number=14)]
            row = dict(topic_id="590", current_status="In-Progress", date_evidence=dict(signals=signals))
            self.enterContext(patch.object(server.project_tracking, "load", return_value=dict(projects=[row])))
        self.enterContext(patch.object(server.execution_signals, "describe", return_value=dict(
            scene="progress", request_floor="15", request_summary="Delivery", quiet=skip,
            evidence="Demo & <em>expected</em>")))
        if carry:
            # A Tuesday vote before cancellation and a Wednesday vote on the
            # same material must remain in the same review round.
            cached["items"]["in_progress"][0].update(latest_op_floor=15, latest_hash="same", body_hash="a")
            self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
            self.enterContext(patch.object(server, "_pre_review_decisions", return_value=[]))
            self.enterContext(patch.object(server.mcp_access, "enabled", return_value=False))
            server._sync_agenda(cached)
            app.store.save_meeting_opinion("590", week, "zz_tovarishch", "肯定与鼓励", "周二意见",
                                            review_scene="progress", round_number=1)
            with app.store.transaction() as db:
                plan = server.review_calendar.view(db, week, now)["periods"][0]
                server.review_calendar.change(db, week,
                    dict(action="cancel", week=week, revision=plan["revision"]), now)
            now = cached["updated_at"] = "2026-12-23T03:02:00+00:00"
            server._sync_agenda(cached)
        calls, errors, reads = [], [], []
        pw = self.enterContext(sync_playwright())
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            self.skipTest("Chromium required")
        browser = pw.chromium.launch(executable_path=path, headless=True)
        self.addCleanup(browser.close)
        context = browser.new_context(offline=True, service_workers="block", viewport={"width":320,"height":700})

        def serve(route):
            req = route.request
            url = urlsplit(req.url)
            if url.hostname == "panel.invalid" and url.path[1:] in {p.name for p in PANEL.iterdir()}:
                return route.fulfill(path=PANEL / url.path[1:])
            if not req.url.startswith(BASE + "/api/"):
                return route.abort()
            headers = {"access-control-allow-credentials": "true",
                       "access-control-allow-origin": "https://panel.invalid",
                       "access-control-allow-headers": "content-type,x-csrf-token",
                       "access-control-allow-methods": "GET,POST,OPTIONS"}
            if req.method == "OPTIONS":
                return route.fulfill(status=204, headers=headers)
            body = req.post_data_json if req.post_data else None
            if req.method == "GET" and url.path == "/api/meeting-items/opinions":
                reads.append(parse_qs(url.query))
            if body:
                self.assertEqual(req.headers.get("x-csrf-token"), app.csrf)
                calls.append(body)
            code, reply = app.call(req.url[len(BASE):], body, token=token)
            if code >= 400:
                errors.append((code,reply))
            return route.fulfill(status=code, json=reply, headers=headers)

        context.route("**/*", serve)
        context.add_init_script("""
            window.chrome = window.chrome || {};
            chrome.tabs = {query:async()=>[], onUpdated:{addListener(){}},onActivated:{addListener(){}},
              create:async()=>({id:100}), get:async()=>({url:'https://talk.nervos.org/t/590',windowId:1}),
              update:async()=>({id:100})};
            chrome.windows={getCurrent:async()=>({id:1})};
        """)
        p = context.new_page()
        p.set_default_timeout(15000 if carry else 4500)
        p.on("pageerror", lambda error: errors.append(str(error)))
        def click(label):
            p.get_by_role("button", name=label, exact=True).click()
        try:
            p.goto("https://panel.invalid/panel.html")
            if carry:
                p.get_by_text("2026-12-16 期会议取消 · 继续异步评审", exact=True).wait_for()
                click("全部项目")
                card = p.locator("main .card").filter(has_text="Atlas")
                self.assertIn("续评 · 2026-12-16", card.inner_text())
                self.assertEqual(p.locator("#place").inner_text(), "2026-12-23 起")
                card.click()
                p.locator("main>textarea").wait_for()
                self.assertEqual(p.locator("#place").inner_text(), "2026-12-16 起")
                self.assertEqual(reads[-1]["week"], [week])
                click("肯定与鼓励")
                p.locator("main>textarea").fill("周三异步意见")
                click("提交第 1 轮评审")
                p.locator("#notice").filter(has_text="已提交").wait_for()
                votes = [b for b in calls if b.get("topic_id") == "590"]
                self.assertEqual([(b["week"], b["number"]) for b in votes], [(week, 1)])
                self.assertEqual({v["note"] for v in app.store.meeting_opinions("590", week)},
                                 {"周二意见", "周三异步意见"})
                self.assertFalse(app.store.meeting_opinions("590", "2026-12-23"))
                self.assertFalse(errors)
                return
            if skip:
                p.get_by_text("待办 0",exact=True).wait_for()
                click("全部项目")
                self.assertEqual(p.locator("main .card").count(),2)
            click("举手主持")
            click("确认")
            p.locator("main h1").filter(has_text="Atlas").wait_for()
            if has_agreements:
                self.assertIn("每周日 05:00", p.locator("main .update-agreement").inner_text())
            if skip:
                self.assertEqual(next(b["topics"] for b in calls if b.get("action")=="start"),["590","591"])
                if hold_skip:
                    # Release over the same live control after the other host tab skips A.
                    target=p.evaluate("""() => {
                        const {session_id,revision,token}=PanelMeeting.current();
                        return {action:'skip',session_id,revision,token,force:false};
                    }""")
                    rect=p.locator('#skip').bounding_box()
                    xy=(rect["x"]+rect["width"]/2,rect["y"]+rect["height"]*.84)
                    p.mouse.move(*xy)
                    p.mouse.down()
                    code,other=app.call('/api/live-meeting',target,token=token)
                    self.assertEqual(code,200)
                    self.assertEqual(other["current"]["topic_id"],"591")
                    p.evaluate("PanelMeeting.refresh()")
                    p.locator("main h1").filter(has_text="Pending quiet").wait_for()
                    self.assertTrue(p.evaluate("([x,y])=>!!document.elementFromPoint(x,y)?.closest('#skip')",xy))
                    p.mouse.up()
                    p.locator("#notice").filter(has_text="会议进度已变化").wait_for()
                    self.assertFalse([b for b in calls if b.get("action")=="skip"])
                    code,room=app.call('/api/live-meeting',token=token)
                    self.assertEqual(code,200)
                    self.assertEqual(room["current"]["topic_id"],"591")
                    self.assertEqual([c["topic_id"] for c in room["completed"] if c.get("skipped")],["590"])
                    self.assertFalse(app.store.query("SELECT * FROM meeting_opinions"))
                    with app.store.read_snapshot() as conn:
                        self.assertFalse(server.weekly_minutes.resolutions(conn,week))
                    # Heartbeats under A's stale revision may return 409 before the next read.
                    self.assertTrue(all(isinstance(e,tuple) and e[0]==409 for e in errors),errors)
                    return
                click("跳过")
                p.locator("main h1").filter(has_text="Pending quiet").wait_for()
                self.assertFalse(p.locator("main .update-agreement").count())
                self.assertIn("手动跳过 1 项",p.locator("#tally").inner_text())
                click("跳过")
                p.get_by_text("决议阶段已完成",exact=True).wait_for()
                self.assertIn("手动跳过 2 项",p.locator("main").inner_text())
                skips = [b for b in calls if b.get("action")=="skip"]
                self.assertEqual([b["revision"] for b in skips],[1,2])
                self.assertTrue(all(b["token"] and not b["force"] for b in skips))
                self.assertFalse(any(b.get("decision") or b.get("defer") for b in calls))
                self.assertFalse(app.store.query("SELECT * FROM meeting_opinions"))
                with app.store.read_snapshot() as conn:
                    self.assertFalse(server.weekly_minutes.resolutions(conn, week))
                self.assertFalse(errors)
                return
            p.locator("#proposalTab").click()
            p.locator("#proposalBody h1").filter(has_text="Atlas").wait_for()
            if has_agreements:
                card = p.locator("#proposalBody .update-agreement")
                self.assertIn("每周六 22:00 WAT", card.inner_text())
                self.assertIn("2026-12-19", card.inner_text())
                card.locator("summary").click()
                self.assertIn("不自动发送", card.inner_text())
                self.assertEqual(card.locator("a").first.get_attribute("href"), "https://talk.nervos.org/t/590/12")
            p.locator("#reviewTab").click()
            p.locator("main .execution summary").filter(has_text="查看依据与资金").click()
            self.assertIn("Demo & <em>expected</em>", p.locator(".execution").inner_text())
            self.assertFalse(p.locator("em").count())
            p.get_by_label("调整评审事项").select_option("final")
            click("切换")
            click("确认")
            click("部分通过并结项")
            self.assertTrue(p.locator("main").evaluate("el=>el.scrollWidth<=el.clientWidth"))
            p.locator("[name=suggested_budget]").fill("20%")
            p.locator("main>textarea").fill("已核验两项交付")
            click("提交第 2 轮评审")
            p.get_by_text("已提交 · 可继续修改", exact=True).wait_for()
            vote = next(b for b in calls if b.get("topic_id"))
            self.assertEqual((vote["review_scene"], vote["budget"]), ("final", "20%"))
            # Changing only the amount must still allow a guarded write.
            p.locator("[name=suggested_budget]").fill("25%")
            click("提交第 2 轮评审")
            p.get_by_text("已提交 · 可继续修改", exact=True).wait_for()
            self.assertEqual([b for b in calls if b.get("topic_id")][-1]["meeting"]["expected_own"]["budget"], "20%")
            app.store.save_meeting_opinion("590", week, "zz_tovarishch", "部分通过并结项", "接受已完成部分",
                                            review_scene="final", budget="25%", round_number=2)
            click("确认评审完毕")
            p.locator('[name=decision]').select_option("部分通过并结项")
            for key,val in dict(grant_usd="1000",grant_ckb="500000",paid_ckb="200000",
                                reserved_ckb="50000",grant_source="立项 #3",budget="25%",
                                note="仅接受已核验部分").items():
                field = p.locator(f'.host-dialog [name={key}]')
                if field.is_editable():
                    field.fill(val)
            self.assertIn("125000 CKB", p.locator(".host-fields .accent").inner_text())
            p.locator("[name=force]").check()
            click("写入纪要并继续")
            p.get_by_text("决议阶段已完成",exact=True).wait_for()
            with app.store.read_snapshot() as conn:
                entry = server.weekly_minutes.resolutions(conn, week)[0]
            self.assertEqual((entry["review_scene"],entry["decision"],entry["payout_ckb"]),
                             ("final","部分通过并结项","125000"))
            self.assertFalse(errors)
        except Exception as exc:
            raise AssertionError((p.locator("body").inner_text(),errors,calls[-3:])) from exc
