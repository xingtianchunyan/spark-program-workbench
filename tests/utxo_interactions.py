"""Isolated sign-in tests: Chrome sends real wallet signatures only to the local Python server."""
import base64
import hashlib
import ssl
import subprocess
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

    class Loopback(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            import sys
            if not isinstance(sys.exc_info()[1], (ssl.SSLEOFError, BrokenPipeError, ConnectionResetError)):
                super().handle_error(request, client_address)

    class TestServer(server.Handler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.headers["X-Forwarded-Proto"] = "https"
            return super().do_POST()

        def send_response(self, code, message=None):
            if self.path in ("/api/login/wallet", "/api/login/wallet/challenge", "/api/logout", "/api/review-panel"):
                print("CHECK HTTP", self.path, code)
            super().send_response(code, message)

    assert server.wallet_auth.available() and not server.WALLET_BINDINGS
    week = server._meeting_week(None)
    with server.STORE.transaction() as db:
        server.agenda_rounds.sync(db, week, {"101": dict(title="Test card", bucket="pre_review")}, [], server.utcnow())
    server.STORE.save_review_draft("101", "Test reply", "", "reply", "Thank you for the update.", reply_week=week)
    httpd = Loopback(("127.0.0.1", 0), TestServer)
    name = urlsplit(ORIGIN).hostname
    cert, key = tmp / "cert.pem", tmp / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-keyout", key, "-out", cert, "-subj", "/CN=" + name,
                    "-addext", "subjectAltName=DNS:" + name], check=True, stderr=subprocess.DEVNULL)
    public = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"])
    spki = base64.b64encode(hashlib.sha256(public).digest()).decode("ascii")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return server, httpd, ["--host-resolver-rules=MAP " + name + " 127.0.0.1:" + str(httpd.server_port)
                           + ", MAP * ~NOTFOUND", "--ignore-certificate-errors-spki-list=" + spki]


def wallet_popup(browser, wallet_origin, wait_on, challenge=None):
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
                text = tab.locator("body").text_content(timeout=800) or ""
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
            if challenge:
                if "sign request" not in text.lower() or challenge.message not in text:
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
                try:
                    if not tab.is_closed():
                        tab.wait_for_event("close", timeout=4000)
                except Exception:
                    assert tab.is_closed()
        browser.pages[0].wait_for_timeout(200)
    print("CHECK visible wallet windows", sum(tab.url.startswith(wallet_origin) for tab in browser.pages))
    raise RuntimeError("No authorized prompt")


def exercise(server, httpd, browser, wallet, panel_url):
    wallet_origin = wallet.url.split("/index.html")[0]

    mappings = {}
    try:
        panel = browser.new_page()
        panel.goto(panel_url + "/panel.html")
        for index, member in enumerate(MEMBERS):
            print("STEP member", index+1)
            if index:
                wallet.bring_to_front()
                try:
                    add_account(wallet, "Member" + str(index+1))
                except Exception:
                    print("CHECK account forms",wallet.locator("input[name=name]").count(),
                          wallet.locator("button.btn.primary").count())
                    raise
                print("PASS new account")
            panel.bring_to_front()
            with browser.expect_page() as popup:
                panel.get_by_text("打开钱包登录", exact=True).click()
            site = popup.value
            print("CHECK login popup", site.url.startswith(ORIGIN), site.url.startswith("chrome-error:"))
            site.wait_for_url(ORIGIN + "/")
            site.locator("#walletNetwork").select_option("mainnet")
            site.wait_for_function("!!window.utxoGlobal?.ckbSigner")
            print("PASS wallet injection")
            site.locator("#walletLogin").click()
            # CCC remembers the wallet and can skip its picker on later logins.
            ready = site.get_by_text("签名并登录", exact=True)
            if index:
                from playwright.sync_api import TimeoutError as BrowserTimeout
                try:
                    ready.wait_for(timeout=4500)
                except BrowserTimeout:
                    pass
            if not ready.is_visible():
                site.locator("ccc-button").filter(has_text="UTXO Global Wallet").first.click()
                site.locator("ccc-button").filter(has_text=re.compile(r"^\s*CKB\s*$")).first.click()
                wallet_popup(browser, wallet_origin, ready)
            else:
                print("PASS automatic wallet reconnect")
            pending = list(server.wallet_auth._PENDING.values())
            assert len(pending) == 1
            addr = pending[0].address
            assert addr.startswith("ckb1") and addr not in mappings.values()
            mappings[member] = addr
            os.environ["SPARK_CKB_WALLET_BINDINGS"] = json.dumps(mappings)
            server.WALLET_BINDINGS = server.wallet_auth.bindings(server.legacy.COMMITTEE_MEMBERS)
            assert server.WALLET_BINDINGS[addr] == member
            print("PASS distinct CKB address", len(mappings))
            # In the current site a restored CCC selection may leave the picker open.
            picker = site.locator("dialog.wallet-picker[open]")
            if picker.is_visible():
                print("CHECK restored picker still open")
                site.keyboard.press("Escape")
                if picker.is_visible():
                    picker.locator("button.wallet-picker-dismiss").click()
                picker.wait_for(state="hidden")
                print("PASS closed picker via site UI")
            ready.click()
            wallet_popup(browser, wallet_origin, site.locator("#logout"), challenge=pending[0])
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
