"""Run the unmodified MV3 side panel and UTXO Global in a disposable Chrome for Testing profile."""
import concurrent.futures
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "browser-extension" / "spark-review-panel"
sys.path.insert(0, str(ROOT))
CHROME = "https://storage.googleapis.com/chrome-for-testing-public/151.0.7922.34/linux64/chrome-linux64.zip"
CHROME_HASH = "ae8736ac28bc69278551500f219fc749575648263c43ec5990749eff43b9fcf8"
WALLET = ("https://clients2.google.com/service/update2/crx?response=redirect&prodversion=151.0.7922.34"
          "&acceptformat=crx3&x=id%3Dlnamkkidoonpeknminiadpgjiofpdmle%26uc")
# Digest of all published paths and contents except the store's variable install metadata.
WALLET_HASH = "d213cd1a3c16e9ceab6583863f774191bb29ec81bbb6248fd8345d6172898f21"


def download(url, dest):
    subprocess.run(["curl", "-fsSL", "--proto", "=https", "--max-time", "100",
                    "--retry", "2", "--output", str(dest), url], check=True)


def prepare(tmp):
    chrome_zip, crx = tmp / "chrome.zip", tmp / "wallet.crx"
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(download, (CHROME, WALLET), (chrome_zip, crx)))
    if hashlib.sha256(chrome_zip.read_bytes()).hexdigest() != CHROME_HASH:
        raise RuntimeError("Recheck official Chrome build")
    subprocess.run(["unzip", "-q", str(chrome_zip), "-d", str(tmp)], check=True)
    with ZipFile(crx) as z:
        files = sorted(f for f in z.namelist() if not f.startswith("_metadata/"))
        digests = [hashlib.sha256(f.encode() + b"\0" + z.read(f)).digest() for f in files]
        if hashlib.sha256(b"".join(digests)).hexdigest() != WALLET_HASH:
            raise RuntimeError("Recheck official UTXO Global release")
        z.extractall(tmp / "wallet", files)
    # Only load files that also ship in the release ZIP.
    for path in PANEL.iterdir():
        if path.suffix in {".js", ".json", ".html", ".css", ".png"}:
            (tmp / "panel").mkdir(exist_ok=True)
            (tmp / "panel" / path.name).write_bytes(path.read_bytes())


def test(tmp):
    prepare(tmp)
    paths = ",".join(str(tmp / n) for n in ("panel", "wallet"))
    with sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            str(tmp / "profile"), executable_path=str(tmp / "chrome-linux64" / "chrome"),
            headless=False, locale="en-US", ignore_default_args=["--disable-extensions"],
            args=["--disable-extensions-except=" + paths, "--load-extension=" + paths,
                  "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"])
        try:
            browser.set_default_timeout(12000)
            print("Chrome for Testing", browser.browser.version)
            page = browser.new_page()
            deadline = time.monotonic() + 15
            while len(browser.service_workers) < 2 and time.monotonic() < deadline:
                page.wait_for_timeout(150)
            extensions = {}
            for sw in browser.service_workers:
                manifest = sw.evaluate("chrome.runtime.getManifest()")
                name = manifest["name"]
                extensions[name] = sw.url.rsplit("/", 1)[0]
                print("Loaded", name, manifest["version"])
                if name == "Spark Committee · 评审侧栏":
                    assert sw.evaluate("chrome.sidePanel.getOptions({}).then(v=>v.enabled && v.path==='panel.html')")
                    assert sw.evaluate("chrome.sidePanel.getPanelBehavior().then(v=>v.openPanelOnActionClick)")
                    print("PASS Chrome sidebar registration and toolbar action")
            assert len(extensions) == 2
            from utxo_wallet import onboard
            wallet = browser.new_page()
            wallet.goto(extensions["UTXO Global Wallet"] + "/index.html")
            try:
                onboard(wallet, "mainnet")
            except Exception:
                if not wallet.is_closed():
                    body = wallet.locator("body").inner_text()
                    allowed = ("Continue", "Receive", "Meepo", "Nervos", "Create Password",
                               "Words are invalid", "Please insert all the words", "Welcome",
                               "Select Network", "Bitcoin", "Switch Network", "Restore mnemonic")
                    print("CHECK step labels", [word for word in allowed if word in body])
                    for tag in ["button", "input", "a", "input[role=combobox]", "img[alt=icon]"]:
                        print("CHECK", tag, wallet.locator(tag).count())
                raise
            print("PASS fresh UTXO Global wallet")
            if (ROOT / "tests/utxo_interactions.py").is_file():
                from utxo_interactions import exercise
                exercise(tmp, browser, wallet, extensions["Spark Committee · 评审侧栏"])
        finally:
            browser.close()


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as base:
        try:
            test(Path(base))
        except Exception as exc:
            # Never log browser text, exception values, credentials or screenshots.
            trace = exc.__traceback__
            print("FAIL", type(exc).__name__)
            while trace:
                path = Path(trace.tb_frame.f_code.co_filename)
                if path.name.startswith("utxo_"):
                    print(path.name, trace.tb_frame.f_code.co_name, trace.tb_lineno)
                trace = trace.tb_next
            sys.exit(1)
