import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import spark_web.server as server


ROOT = Path(__file__).resolve().parents[1]


class _FakeHTTPServer:
    calls = []

    def __init__(self, address, handler):
        self.calls.append(address)
        self.server_address = address

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


class PreviewLaunchTests(unittest.TestCase):
    def test_npm_dev_uses_existing_python_server_without_dependencies(self):
        package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertTrue(package["private"])
        self.assertEqual(package["scripts"]["dev"], "python -m spark_web.server --no-browser")
        self.assertNotIn("dependencies", package)
        self.assertNotIn("devDependencies", package)

    def test_host_and_port_are_forwarded_but_bind_only_to_loopback(self):
        _FakeHTTPServer.calls = []
        argv = ["spark_web.server", "--no-browser", "--host", "127.0.0.1", "--port", "7100"]
        with patch.object(sys, "argv", argv), \
                patch.object(server, "ThreadingHTTPServer", _FakeHTTPServer), \
                patch.object(server, "scheduled_refresh_loop"), \
                patch.object(server.webbrowser, "open"):
            server.main()
        self.assertEqual(_FakeHTTPServer.calls, [("127.0.0.1", 7100)])

        argv[argv.index("127.0.0.1")] = "0.0.0.0"
        with patch.object(sys, "argv", argv), \
                patch.object(server, "ThreadingHTTPServer", _FakeHTTPServer), \
                patch.object(server, "scheduled_refresh_loop"), \
                patch.object(server.webbrowser, "open"), \
                patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                server.main()


if __name__ == "__main__":
    unittest.main()
