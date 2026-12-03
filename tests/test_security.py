import unittest
from email.message import Message
from unittest.mock import patch

import spark_web.server as server


def handler_with_headers(**values):
    handler = object.__new__(server.Handler)
    headers = Message()
    for name, value in values.items():
        headers[name.replace("_", "-")] = value
    handler.headers = headers
    return handler


class SecurityTests(unittest.TestCase):
    def test_local_admin_session_is_only_available_on_a_direct_loopback_request(self):
        local = handler_with_headers(Host="127.0.0.1:8765")
        proxy = handler_with_headers(Host="127.0.0.1:8765", X_Forwarded_Proto="https")
        lan = handler_with_headers(Host="127.0.0.1:8765")
        local.client_address = proxy.client_address = ("127.0.0.1", 1000)
        lan.client_address = ("192.168.1.2", 1000)
        with patch.object(server, "TEAM_MODE", False):
            self.assertEqual(local._session()["username"], "local-admin")
            self.assertIsNone(proxy._session())
            self.assertIsNone(lan._session())

    def test_password_transport_allows_local_and_configured_tls_only(self):
        with patch.dict("os.environ", {"SPARK_TEAM_HTTPS_ORIGIN": "https://review.example"}):
            local = handler_with_headers(Host="127.0.0.1:8765", Origin="http://127.0.0.1:8765")
            local.client_address = ("127.0.0.1", 1000)
            self.assertFalse(local._password_transport())

            proxy = handler_with_headers(Host="review.example", Origin="https://review.example",
                                         X_Forwarded_Proto="https")
            proxy.client_address = ("127.0.0.1", 1000)
            self.assertTrue(proxy._password_transport())
            proxy.client_address = ("192.168.1.2", 1000)
            with self.assertRaises(PermissionError):
                proxy._password_transport()

            lan = handler_with_headers(Host="192.168.1.4:8765", Origin="http://192.168.1.4:8765")
            lan.client_address = ("192.168.1.2", 1000)
            with self.assertRaises(PermissionError):
                lan._password_transport()

    def test_local_mode_accepts_loopback_without_stale_csrf_token(self):
        handler = handler_with_headers(Host="127.0.0.1:8765", Origin="http://127.0.0.1:8765")
        with patch.object(server, "TEAM_MODE", False):
            handler.require_csrf({"csrf_token": "new-server-token"})

    def test_local_mode_rejects_cross_site_origin(self):
        handler = handler_with_headers(Host="127.0.0.1:8765", Origin="https://attacker.example")
        with patch.object(server, "TEAM_MODE", False):
            with self.assertRaises(PermissionError):
                handler.require_csrf({"csrf_token": "token"})

    def test_team_mode_still_requires_exact_csrf_token(self):
        handler = handler_with_headers(Host="127.0.0.1:8765", X_CSRF_Token="wrong")
        with patch.object(server, "TEAM_MODE", True):
            with self.assertRaises(PermissionError):
                handler.require_csrf({"csrf_token": "right"})


if __name__ == "__main__":
    unittest.main()
