from __future__ import annotations

import unittest
from pathlib import Path


class PublicAutoLoginFrontendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.javascript = (Path(__file__).resolve().parents[1] /
                          "spark_web" / "static" / "app.js").read_text(encoding="utf-8")

    def test_fragment_is_read_and_cleared_before_login(self):
        self.assertIn("function takeAccessCodeFromUrl()", self.javascript)
        self.assertIn("new URLSearchParams(window.location.hash", self.javascript)
        self.assertIn("params.get('access_code')", self.javascript)
        self.assertIn("history.replaceState", self.javascript)
        self.assertIn("let autoCode=takeAccessCodeFromUrl()", self.javascript)

    def test_production_home_never_offers_code_login(self):
        self.assertIn("if(autoCode)", self.javascript)
        self.assertIn("if(error.walletOnly)autoCode=''", self.javascript)
        self.assertIn("body:JSON.stringify({access_code:autoCode})", self.javascript)
        self.assertIn("askTeamLogin(message,walletNetworks,!walletOnly)", self.javascript)
        self.assertNotIn("/admin/recovery", self.javascript)


if __name__ == "__main__":
    unittest.main()
