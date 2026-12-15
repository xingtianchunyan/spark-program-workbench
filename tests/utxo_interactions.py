"""Isolated sign-in tests: Chrome sends real wallet signatures only to the local Python server."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
import re
import threading
import time
from urllib.parse import urlsplit

from utxo_wallet import add_account

# This is the exact origin allowed by the release build. DNS is disabled in this test
# profile. All browser requests to it are served by a temporary loopback workbench.
ORIGIN = "https://spark-workbench-pilot-production.up.railway.app"
MEMBERS = ["hanssen", "yixiu.ckbfans.bit", "zz_tovarishch", "xingtianchunyan"]


def setup(tmp):
    os.environ.update(SPARK_DATA_DIR=str(tmp / "data"), SPARK_TEAM_MODE="1",
                      SPARK_WALLET_ONLY_LOGIN="1", SPARK_NOTION_AUTO_EXECUTE="0",
                      SPARK_TEAM_HTTPS_ORIGIN=ORIGIN, SPARK_CKB_WALLET_BINDINGS="{}")
    (tmp / "data").mkdir()
    from spark_web import server

    class TestServer(server.Handler):
        def log_message(self, *args):
            pass

    assert server.wallet_auth.available() and not server.WALLET_BINDINGS
    week = server._meeting_week(None)
    with server.STORE.transaction() as db:
        server.agenda_rounds.sync(db, week, {"101": dict(title="Test card", bucket="pre_review")}, [], server.utcnow())
    server.STORE.save_review_draft("101", "Test reply", "", "reply", "Thank you for the update.", reply_week=week)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), TestServer)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return server, httpd


def proxy(route, port):
    request = route.request
    if not request.url.startswith(ORIGIN + "/"):
        return route.abort()
    path = request.url[len(ORIGIN):]
    headers = {k: v for k, v in request.all_headers().items()
               if k in ("cookie", "content-type", "origin", "x-csrf-token")}
    headers.update({"Host": urlsplit(ORIGIN).netloc, "X-Forwarded-Proto": "https"})
    conn = HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request(request.method, path, request.post_data_buffer, headers)
        reply = conn.getresponse()
        result = reply.read()
        if path in ("/api/login/wallet", "/api/login/wallet/challenge", "/api/logout", "/api/review-panel"):
            print("CHECK HTTP", path, reply.status)
        route.fulfill(status=reply.status, body=result, headers=dict(reply.getheaders()))
    finally:
        conn.close()


def wallet_popup(browser, wallet_origin, wait_on, signing=False):
    # Only approve a connection or this isolated workbench's text sign-in request.
    deadline = time.monotonic() + 25
    seen = set()
    while time.monotonic() < deadline:
        if wait_on.is_visible():
            return
        for tab in browser.pages:
            if not tab.url.startswith(wallet_origin + "/notification.html") or tab.is_closed():
                continue
            try:
                text = tab.locator("body").inner_text(timeout=800)
            except Exception:
                continue
            for label in ("Sign request","Connect","Sign","Confirm","Allow","Reject","Switch network",
                          "Message","UTXO Account","Cancel","Approve","Network","Sign-in","Website"):
                if label in text and label not in seen:
                    print("CHECK prompt", label)
                    seen.add(label)
            if urlsplit(ORIGIN).hostname in text and "origin" not in seen:
                print("CHECK prompt origin verified")
                seen.add("origin")
            if signing:
                if "Sign request" not in text or "Spark Program Workbench" not in text:
                    continue
                if "No transaction" not in text or urlsplit(ORIGIN).hostname not in text:
                    continue
                action = "Sign"
            else:
                if "Connect" not in text or urlsplit(ORIGIN).hostname not in text:
                    continue
                action = "Connect"
            button = tab.get_by_text(action, exact=True).last
            if button.is_visible() and button.is_enabled():
                button.click(timeout=2500)
                print("PASS approved isolated", action)
                tab.wait_for_event("close", timeout=4000) if not tab.is_closed() else None
        browser.pages[0].wait_for_timeout(200)
    print("CHECK visible wallet windows", sum(tab.url.startswith(wallet_origin) for tab in browser.pages))
    raise RuntimeError("No authorized prompt")


def exercise(tmp, browser, wallet, panel_url):
    server, httpd = setup(tmp)
    wallet_origin = wallet.url.split("/index.html")[0]
    browser.route("https://**/*", lambda r: proxy(r, httpd.server_port))
    mappings = {}
    try:
        panel = browser.new_page()
        panel.goto(panel_url + "/panel.html")
        for index, member in enumerate(MEMBERS):
            print("STEP member", index+1)
            if index:
                wallet.bring_to_front()
                add_account(wallet, "Member" + str(index+1))
                print("PASS new account")
            panel.bring_to_front()
            with browser.expect_page() as popup:
                panel.get_by_text("打开钱包登录", exact=True).click()
            site = popup.value
            site.wait_for_url(ORIGIN + "/")
            site.locator("#walletNetwork").select_option("mainnet")
            site.wait_for_function("!!window.utxoGlobal?.ckbSigner")
            print("PASS wallet injection")
            site.locator("#walletLogin").click()
            site.locator("ccc-button").filter(has_text="UTXO Global Wallet").first.click()
            site.locator("ccc-button").filter(has_text=re.compile(r"^\s*CKB\s*$")).first.click()
            wallet_popup(browser, wallet_origin, site.get_by_text("签名并登录", exact=True))
            pending = list(server.wallet_auth._PENDING.values())
            assert len(pending) == 1
            addr = pending[0].address
            assert addr.startswith("ckb1") and addr not in mappings.values()
            mappings[member] = addr
            os.environ["SPARK_CKB_WALLET_BINDINGS"] = json.dumps(mappings)
            server.WALLET_BINDINGS = server.wallet_auth.bindings(server.legacy.COMMITTEE_MEMBERS)
            assert server.WALLET_BINDINGS[addr] == member
            print("PASS distinct CKB address", len(mappings))
            site.get_by_text("签名并登录", exact=True).click()
            wallet_popup(browser, wallet_origin, site.locator("#logout"), signing=True)
            site.locator("#userBadge").filter(has_text=member).wait_for()
            assert "operator" in site.locator("#userBadge").inner_text()
            print("PASS real CCC signature and operator session", index+1)
            site.close()
            panel.bring_to_front()
            panel.reload()
            panel.locator("#who").filter(has_text=member).wait_for()
            panel.locator("button.card").filter(has_text="Test reply").wait_for()
            panel.get_by_text("全部项目", exact=True).click()
            panel.locator("button.card").filter(has_text="Test card").click()
            if index < 3:
                panel.get_by_text("待定", exact=True).click()
                panel.locator("#preview input").check()
                panel.get_by_text("本票计为拒绝", exact=True).wait_for()
                panel.locator("textarea").fill("Testing only")
                panel.get_by_text("提交第 1 轮评审", exact=True).click()
            else:
                panel.get_by_text("联络员留言", exact=True).wait_for()
                assert not panel.locator("#preview").count()
                panel.locator("textarea").fill("Testing only")
                panel.get_by_text("提交留言", exact=True).click()
            panel.locator("#notice").filter(has_text="已提交").wait_for()
            print("PASS permission and panel write", index+1)
            panel.locator("#logout").click()
            panel.get_by_text("确认", exact=True).click()
            panel.get_by_text("打开钱包登录", exact=True).wait_for()
            assert not server.STORE.query("SELECT 1 FROM sessions")
            print("PASS wallet sign-out", index+1)
        week = server._meeting_week(None)
        rows = server.STORE.meeting_opinions("101", week)
        assert len(mappings) == len(rows) == 4
        assert server.meeting_agenda.opinion_snapshot(week, rows)["votes"] == {"拒绝":3}
        print("PASS four accounts, three votes, one liaison, four logouts")
    except Exception:
        for tab in browser.pages:
            if tab.is_closed():
                continue
            if not tab.url.startswith((ORIGIN, panel_url, wallet_origin)):
                continue
            try:
                body = tab.locator("body").inner_text(timeout=600)
                allowed = ("Create an account","CKB","签名并登录","钱包签名无效","加载失败","工作台",
                           "钱包","UTXO","Network","connect","连接","签名","请从本机","退出","已登录",
                           "待办","测试网","切换","登录失败","Confirm","Sign request","已提交")
                print("CHECK view", [x for x in allowed if x in body])
            except Exception:
                pass
        raise
    finally:
        httpd.shutdown()
        httpd.server_close()
