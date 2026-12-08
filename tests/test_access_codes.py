from __future__ import annotations

import concurrent.futures
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import access_codes, legacy
from spark_web.storage import Store


class AccessCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(path=self.root / "fixture.db")
        self.secret = "fixture-secret"
        self.url = "https://review.trycloudflare.com"
        self.real_protect_file = access_codes._protect_file
        self.protect = patch.object(access_codes, "_protect_file", lambda path: None)
        self.protect.start()

    def tearDown(self):
        self.protect.stop()
        self.tmp.cleanup()

    def issue(self, ttl_minutes=30):
        return access_codes.issue_batch(
            self.url, store=self.store, secret=self.secret,
            root=self.root, ttl_minutes=ttl_minutes,
        )

    def test_access_codes_import_with_an_older_pre_review_module(self):
        script = """
from spark_web import pre_review
vars(pre_review).pop("META_PREFIX", None)
from spark_web.access_codes import refresh_member
"""
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_issue_batch_creates_four_unique_member_codes_and_hash_only(self):
        issued = self.issue()
        self.assertEqual(set(issued["codes"]), legacy.COMMITTEE_MEMBERS)
        self.assertEqual(len(issued["codes"]), 4)
        self.assertEqual(len(set(issued["codes"].values())), 4)
        for code in issued["codes"].values():
            self.assertRegex(code, r"^[A-Z2-9]{4}(?:-[A-Z2-9]{4}){3}$")
        rows = self.store.query("SELECT * FROM access_codes")
        self.assertEqual(len(rows), 4)
        for code in issued["codes"].values():
            self.assertNotIn(code, repr(rows))
        distribution = (self.root / "current_access.txt").read_text(encoding="utf-8")
        self.assertIn(self.url, distribution)
        for name, code in issued["codes"].items():
            self.assertIn(name, distribution)
            self.assertIn(code, distribution)
        self.assertEqual(issued["path"], self.root / "current_access.txt")

    def test_default_codes_expire_exactly_five_days_after_issue(self):
        import datetime as dt

        issued = access_codes.issue_batch(
            self.url, store=self.store, secret=self.secret, root=self.root,
        )
        created = dt.datetime.fromisoformat(issued["created_at"])
        expires = dt.datetime.fromisoformat(issued["expires_at"])
        self.assertEqual(expires - created, dt.timedelta(days=5))
        with patch.object(access_codes, "utcnow", return_value=issued["expires_at"]):
            self.assertIsNone(access_codes.consume(
                issued["codes"]["hanssen"], store=self.store, secret=self.secret,
            ))
        distribution = (self.root / "current_access.txt").read_text(encoding="utf-8")
        self.assertIn("当前隧道周期", distribution)
        self.assertIn("最长 5 天", distribution)

    def test_default_codes_work_just_before_expiry_and_remain_single_use(self):
        import datetime as dt

        issued = access_codes.issue_batch(
            self.url, store=self.store, secret=self.secret, root=self.root,
        )
        created = dt.datetime.fromisoformat(issued["created_at"])
        just_before_expiry = (created + dt.timedelta(days=4, hours=23)).isoformat()
        with patch.object(access_codes, "utcnow", return_value=just_before_expiry):
            self.assertEqual(
                access_codes.consume(issued["codes"]["hanssen"], store=self.store, secret=self.secret),
                "hanssen",
            )
        self.assertIsNone(access_codes.consume(
            issued["codes"]["hanssen"], store=self.store, secret=self.secret,
        ))

    def test_custom_ttl_cannot_exceed_five_days(self):
        with self.assertRaisesRegex(ValueError, "0–7200"):
            self.issue(ttl_minutes=7201)

    def test_consume_normalizes_code_and_allows_only_one_use(self):
        issued = self.issue()
        code = issued["codes"]["hanssen"]
        normalized = " " + code.lower().replace("-", "") + " "
        self.assertEqual(
            access_codes.consume(normalized, store=self.store, secret=self.secret),
            "hanssen",
        )
        self.assertIsNone(access_codes.consume(code, store=self.store, secret=self.secret))

    def test_new_batch_revokes_all_previous_codes(self):
        old = self.issue()
        used = old["codes"]["hanssen"]
        self.assertEqual(access_codes.consume(used, store=self.store, secret=self.secret), "hanssen")
        new = self.issue()
        for code in old["codes"].values():
            self.assertIsNone(access_codes.consume(code, store=self.store, secret=self.secret))
        self.assertEqual(
            access_codes.consume(new["codes"]["hanssen"], store=self.store, secret=self.secret),
            "hanssen",
        )

    def test_wrong_secret_empty_and_expired_codes_are_rejected(self):
        issued = self.issue()
        code = issued["codes"]["hanssen"]
        self.assertIsNone(access_codes.consume(code, store=self.store, secret="wrong-secret"))
        self.assertIsNone(access_codes.consume("", store=self.store, secret=self.secret))
        expired = self.issue(ttl_minutes=0)
        self.assertIsNone(access_codes.consume(
            expired["codes"]["hanssen"], store=self.store, secret=self.secret,
        ))

    def test_concurrent_consumption_has_exactly_one_winner(self):
        issued = self.issue()
        code = issued["codes"]["hanssen"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _: access_codes.consume(code, store=self.store, secret=self.secret),
                range(2),
            ))
        self.assertEqual(results.count("hanssen"), 1)
        self.assertEqual(results.count(None), 1)

    def test_non_https_origin_is_rejected(self):
        with self.assertRaises(ValueError):
            access_codes.issue_batch(
                "http://unsafe.example", store=self.store,
                secret=self.secret, root=self.root,
            )

    def test_windows_permission_output_tolerates_local_code_page(self):
        import subprocess
        import sys
        import threading
        from types import SimpleNamespace

        real_run = subprocess.run
        thread_errors = []

        def non_utf8_output(_args, **kwargs):
            return real_run(
                [sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes([0xd2]))"],
                **kwargs,
            )

        with patch.object(access_codes, "os", SimpleNamespace(name="nt")), \
             patch.object(access_codes.subprocess, "run", side_effect=non_utf8_output), \
             patch.object(threading, "excepthook", lambda args: thread_errors.append(args)):
            self.real_protect_file(self.root / "distribution.txt")
        self.assertEqual(thread_errors, [])

    def test_permission_failure_removes_plaintext_distribution(self):
        with patch.object(access_codes, "_protect_file", side_effect=OSError("denied")):
            with self.assertRaises(OSError):
                self.issue()
        self.assertFalse((self.root / "current_access.txt").exists())

    def test_refresh_member_revokes_only_that_member_and_updates_file(self):
        issued = self.issue()
        hanssen_old = issued["codes"]["hanssen"]
        zz_old = issued["codes"]["zz_tovarishch"]
        result = access_codes.refresh_member(
            "hanssen", self.url, store=self.store, secret=self.secret, root=self.root,
        )
        new_code = result["code"]
        self.assertRegex(new_code, r"^[A-Z2-9]{4}(?:-[A-Z2-9]{4}){3}$")
        self.assertNotEqual(new_code, hanssen_old)
        self.assertIsNone(access_codes.consume(hanssen_old, store=self.store, secret=self.secret))
        self.assertEqual(
            access_codes.consume(new_code, store=self.store, secret=self.secret), "hanssen",
        )
        self.assertEqual(
            access_codes.consume(zz_old, store=self.store, secret=self.secret), "zz_tovarishch",
        )
        text = (self.root / "current_access.txt").read_text(encoding="utf-8")
        self.assertIn(f"hanssen：{new_code}", text)
        self.assertIn(f"zz_tovarishch：{zz_old}", text)
        self.assertNotIn(hanssen_old, text)
        self.assertIn(self.url, text)

    def test_refresh_member_does_not_reactivate_used_codes(self):
        issued = self.issue()
        used = issued["codes"]["zz_tovarishch"]
        self.assertEqual(access_codes.consume(used, store=self.store, secret=self.secret),
                         "zz_tovarishch")
        access_codes.refresh_member(
            "hanssen", self.url, store=self.store, secret=self.secret, root=self.root,
        )
        self.assertIsNone(access_codes.consume(used, store=self.store, secret=self.secret))
        self.assertIsNone(access_codes.consume(
            issued["codes"]["zz_tovarishch"], store=self.store, secret=self.secret,
        ))

    def test_refresh_member_rejects_unknown_member_bad_url_and_stale_file(self):
        self.issue()
        with self.assertRaises(ValueError):
            access_codes.refresh_member(
                "nobody", self.url, store=self.store, secret=self.secret, root=self.root,
            )
        with self.assertRaises(ValueError):
            access_codes.refresh_member(
                "hanssen", "http://unsafe.example", store=self.store,
                secret=self.secret, root=self.root,
            )
        with self.assertRaises(ValueError):
            access_codes.refresh_member(
                "hanssen", "https://other.trycloudflare.com", store=self.store,
                secret=self.secret, root=self.root,
            )
        rows = self.store.query("SELECT revoked_at FROM access_codes")
        self.assertTrue(all(row["revoked_at"] is None for row in rows))

    def test_cli_refuses_to_issue_without_persistent_shared_secret(self):
        output = io.StringIO()
        with patch("spark_web.config.setting", return_value=""), \
             contextlib.redirect_stdout(output):
            result = access_codes.main(
                ["--url", self.url], store=self.store, root=self.root,
            )
        self.assertEqual(result, 1)
        self.assertEqual(self.store.query("SELECT code_hash FROM access_codes"), [])
        self.assertFalse((self.root / "current_access.txt").exists())
        self.assertIn("SPARK_SESSION_SECRET", output.getvalue())

    def test_cli_reports_path_without_printing_codes(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = access_codes.main(
                ["--url", self.url], store=self.store,
                secret=self.secret, root=self.root,
            )
        self.assertEqual(result, 0)
        issued_codes = self.store.query("SELECT code_hash FROM access_codes")
        self.assertEqual(len(issued_codes), 4)
        self.assertIn(str(self.root / "current_access.txt"), output.getvalue())
        distribution = (self.root / "current_access.txt").read_text(encoding="utf-8")
        for line in distribution.splitlines():
            if "：" in line and not line.startswith(("访问地址", "签发时间", "过期时间")):
                self.assertNotIn(line.rsplit("：", 1)[-1], output.getvalue())


if __name__ == "__main__":
    unittest.main()
