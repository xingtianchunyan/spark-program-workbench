import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from spark_web import netlify_gateway as gateway


class NetlifyGatewayTests(unittest.TestCase):
    def test_pairing_persists_the_token_and_publisher_only_sends_the_current_url(self):
        token = "a" * 64
        origin = "https://spark-workbench.netlify.app"
        tunnel = "https://active-tunnel.trycloudflare.com"
        response = MagicMock()
        response.__enter__.return_value.status = 204
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(gateway, "build_opener") as build, \
             patch.object(gateway.secrets, "token_hex", side_effect=[token]):
            root = Path(directory)
            opener = build.return_value.open
            opener.return_value = response
            self.assertFalse(gateway.publish_tunnel(tunnel, root=root))
            configured = gateway.configure(origin + "/", root=root)
            self.assertEqual(configured.origin, origin)
            self.assertEqual(configured.fingerprint, hashlib.sha256(token.encode()).hexdigest())
            self.assertEqual(gateway.configure(origin, root=root).fingerprint, configured.fingerprint)
            opener.assert_not_called()
            self.assertTrue(gateway.publish_tunnel(tunnel, root=root))
            renewal = opener.call_args.args[0]
            self.assertEqual(renewal.get_method(), "PUT")
            self.assertEqual(renewal.full_url, origin + "/_workbench/tunnel")
            self.assertEqual(renewal.get_header("Authorization"), "Bearer " + token)
            self.assertEqual(renewal.data, (tunnel + "/").encode())
            self.assertNotIn(token, repr(gateway.settings(root)))
            with self.assertRaises(ValueError):
                gateway.publish_tunnel(tunnel + "/wrong", root=root)
            self.assertEqual(opener.call_count, 1)

    def test_rejected_publish_does_not_report_the_token(self):
        token = "b" * 64
        origin = "https://spark-workbench.netlify.app"
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(gateway, "build_opener") as build, \
             patch.object(gateway.secrets, "token_hex", return_value=token):
            root = Path(directory)
            gateway.configure(origin, root=root)
            build.return_value.open.side_effect = HTTPError(origin, 401, token, {}, io.BytesIO())
            with self.assertRaises(RuntimeError) as exc:
                gateway.publish_tunnel("https://alive.trycloudflare.com", root=root)
            self.assertNotIn(token, str(exc.exception))
            with self.assertRaises(ValueError):
                gateway.configure("https://spark.netlify.app.evil.example", root=root)
