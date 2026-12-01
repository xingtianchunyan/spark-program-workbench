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

    def test_default_wildcard_bind_opens_loopback_url(self):
        import tempfile
        from types import SimpleNamespace

        _FakeHTTPServer.calls = []
        with tempfile.TemporaryDirectory() as tmp:
            runtime_file = Path(tmp) / "runtime.txt"
            argv = ["spark_web.server", "--port", "8765",
                    "--runtime-file", str(runtime_file)]
            immediate_timer = lambda _delay, fn: SimpleNamespace(start=fn)
            written = []
            real_replace = server.os.replace

            def capture_replace(src, dst):
                written.append(Path(src).read_text(encoding="utf-8"))
                real_replace(src, dst)

            with patch.object(sys, "argv", argv), \
                    patch.object(server, "HOST", "0.0.0.0"), \
                    patch.object(server, "ThreadingHTTPServer", _FakeHTTPServer), \
                    patch.object(server, "scheduled_refresh_loop"), \
                    patch.object(server.threading, "Timer", immediate_timer), \
                    patch.object(server.os, "replace", capture_replace), \
                    patch.object(server.webbrowser, "open") as opened:
                server.main()
            self.assertEqual(_FakeHTTPServer.calls, [("0.0.0.0", 8765)])
            opened.assert_called_once_with("http://127.0.0.1:8765/")
            self.assertTrue(written)
            self.assertIn("url=http://127.0.0.1:8765/", written[0])
            self.assertNotIn("0.0.0.0", written[0])


if __name__ == "__main__":
    unittest.main()
