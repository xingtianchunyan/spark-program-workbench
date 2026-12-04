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
             patch.object(gateway, "build_opener") as build:
            root = Path(directory)
            opener = build.return_value.open
            opener.return_value = response
            self.assertFalse(gateway.publish_tunnel(tunnel, root=root))
            self.assertEqual(gateway.configure(origin + "/", token, root=root).origin, origin)
            self.assertTrue(gateway.publish_tunnel(tunnel, root=root))
            pairing, renewal = [call.args[0] for call in opener.call_args_list]
            self.assertEqual(pairing.get_method(), "HEAD")
            self.assertIsNone(pairing.data)
            self.assertEqual(renewal.get_method(), "PUT")
            self.assertEqual(renewal.full_url, origin + "/_workbench/tunnel")
            self.assertEqual(renewal.get_header("Authorization"), "Bearer " + token)
            self.assertEqual(renewal.data, (tunnel + "/").encode())
            self.assertNotIn(token, repr(gateway.settings(root)))
            with self.assertRaises(ValueError):
                gateway.publish_tunnel(tunnel + "/wrong", root=root)
            self.assertEqual(opener.call_count, 2)

    def test_rejected_pairing_does_not_save_configuration_or_report_the_token(self):
        token = "b" * 64
        origin = "https://spark-workbench.netlify.app"
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(gateway, "build_opener") as build:
            root = Path(directory)
            build.return_value.open.side_effect = HTTPError(origin, 401, token, {}, io.BytesIO())
            with self.assertRaises(RuntimeError) as exc:
                gateway.configure(origin, token, root=root)
            self.assertNotIn(token, str(exc.exception))
            self.assertIsNone(gateway.settings(root))
            with self.assertRaises(ValueError):
                gateway.configure("https://spark.netlify.app.evil.example", token, root=root)
