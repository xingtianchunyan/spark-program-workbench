from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import access_codes
from spark_web.storage import Store
import spark_web.server as server


class AccessCodeLoginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = Store(path=root / "test.db")
        self._patchers = [
            patch.object(server, "STORE", self.store),
            patch.object(access_codes, "_protect_file", lambda path: None),
        ]
        for p in self._patchers:
            p.start()
        self.codes = access_codes.issue_batch(
            "https://review.trycloudflare.com", store=self.store,
            secret=server.SESSION_SECRET, root=root,
        )["codes"]
        server._LOGIN_ATTEMPTS.clear()

    def tearDown(self):
        for p in reversed(self._patchers):
            p.stop()
        self.tmp.cleanup()

    def _add_user(self, username: str, password: str, role: str = "viewer",
                  forum_username: str | None = None, enabled: int = 1):
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                         (username, self.store.hash_password(password), role, forum_username, enabled,
                          "2026-11-18T00:00:00"))

    def test_exact_committee_codes_are_admitted_without_talk_verification(self):
        names = ("xingtianchunyan", "zz_tovarishch", "Hanssen", "yixiu.ckbfans.bit")
        self.assertEqual(server.legacy.COMMITTEE_MEMBERS, {name.casefold() for name in names})
        with patch("spark_web.forum.verify_talk_credentials") as verify:
            for name in names:
                with self.subTest(name=name):
                    user = server._resolve_login_user(self.codes[name.casefold()])
                    self.assertEqual(user["role"], "viewer")
                    self.assertEqual(user["forum_username"], name.casefold())
            verify.assert_not_called()
        self.assertEqual(len(self.store.query("SELECT * FROM users")), 4)

    def test_wrong_code_and_old_invite_list_grant_no_access(self):
        self._add_user("outsider", "local-pass", role="administrator", forum_username="outsider")
        with patch.dict("os.environ", {"SPARK_TEAM_ALLOWED_TALK_USERS": "outsider"}), \
             patch("spark_web.forum.verify_talk_credentials") as verify:
            self.assertIsNone(server._resolve_login_user("not-a-valid-code"))
            self.assertIsNone(server._resolve_login_user(self.codes["hanssen"] + "X"))
            verify.assert_not_called()

    def test_talk_password_does_not_bypass_access_code_verification(self):
        self._add_user("xingtianchunyan", "local-pass", role="administrator", forum_username="xingtianchunyan")
        with patch("spark_web.forum.verify_talk_credentials") as verify:
            self.assertIsNone(server._resolve_login_user("local-pass"))
            verify.assert_not_called()

    def test_only_explicitly_bound_account_keeps_privileged_role(self):
        self._add_user("local-admin", "local-pass", role="administrator", forum_username="Xingtianchunyan")
        self._add_user("Hanssen", "local-pass", role="approver")
        user = server._resolve_login_user(self.codes["xingtianchunyan"])
        self.assertEqual((user["username"], user["role"]), ("local-admin", "administrator"))
        self.assertIsNone(server._resolve_login_user(self.codes["hanssen"]))

    def test_disabled_account_empty_code_and_reused_code_are_rejected(self):
        self._add_user("reviewer", "local-pass", forum_username="Hanssen", enabled=0)
        self.assertIsNone(server._resolve_login_user(self.codes["hanssen"]))
        self.assertIsNone(server._resolve_login_user(""))
        code = self.codes["xingtianchunyan"]
        self.assertIsNotNone(server._resolve_login_user(code))
        self.assertIsNone(server._resolve_login_user(code))

    def test_login_throttle_blocks_after_eight_attempts(self):
        for _ in range(8):
            self.assertFalse(server._login_throttled("10.0.0.1"))
        self.assertTrue(server._login_throttled("10.0.0.1"))
        self.assertFalse(server._login_throttled("10.0.0.2"))


class VerifyTalkCredentialsTests(unittest.TestCase):
    """Talk verification remains available for explicit forum publishing only."""

    def test_empty_input_rejected_without_network(self):
        from spark_web import forum
        self.assertFalse(forum.verify_talk_credentials("", "x"))
        self.assertFalse(forum.verify_talk_credentials("alice", ""))

    def test_wrong_password_returns_false(self):
        from spark_web import forum
        with patch.object(forum.TalkSession, "login", side_effect=PermissionError):
            self.assertFalse(forum.verify_talk_credentials("member", "wrong-test-password"))


if __name__ == "__main__":
    unittest.main()
