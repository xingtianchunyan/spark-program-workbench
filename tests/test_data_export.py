from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
import json
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from spark_web import server
from spark_web.storage import Store, utcnow


class DataExportTests(unittest.TestCase):
    def test_operator_downloads_a_snapshot_without_authentication_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "spark_workbench.db")
            now = utcnow()
            with store.transaction() as conn:
                conn.execute("INSERT INTO users VALUES (?,?,?,?,?,?)", ("member", "private-hash", "operator", None, 1, now))
                conn.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", ("private-session", "member", "csrf", now, now))
                conn.execute("INSERT INTO tasks (title, created_at) VALUES (?,?)", ("Original task", now))
            (root / ".env").write_text("SPARK_AI_API_KEY=private-key", encoding="utf-8")
            (root / "spark_task_data.json").write_text(json.dumps({
                "ai_api_key": "private-legacy-key", "meetings": [{"title": "Original meeting"}],
            }), encoding="utf-8")
            # Obsolete settings never block, leak into or get erased by a business export.
            for old in ("notion_workspace.json", "notion_preview.json"):
                (root / old).write_bytes(b"malformed obsolete file")
            (root / "meetings").mkdir()
            (root / "meetings" / "agenda.md").write_text("# Meeting", encoding="utf-8")
            (root / "knowledge").mkdir()
            (root / "knowledge" / "rules.md").write_text("# Rules", encoding="utf-8")
            (root / "project_tracking.json").write_text('{"projects":[]}', encoding="utf-8")

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                with patch.object(server, "STORE", store), patch.object(server, "DATA_DIR", root), \
                        patch.object(server.legacy, "knowledge_root", return_value=root / "knowledge"), \
                        patch.object(server, "TEAM_MODE", True), patch.object(server.Handler, "_session") as session:
                    session.return_value = None
                    self.assertEqual(self._request(httpd)[0], 403)
                    session.return_value = {"username": "member", "role": "viewer", "csrf_token": "csrf"}
                    self.assertEqual(self._request(httpd, "csrf")[0], 403)
                    session.return_value["role"] = "operator"
                    self.assertEqual(self._request(httpd)[0], 403)
                    status, headers, body = self._request(httpd, "csrf")
            finally:
                httpd.shutdown()
                worker.join()
                httpd.server_close()

            self.assertEqual(status, 200)
            for old in ("notion_workspace.json", "notion_preview.json"):
                self.assertEqual((root / old).read_bytes(), b"malformed obsolete file")
            self.assertIn("attachment;", headers["Content-Disposition"])
            self.assertEqual(headers["Cache-Control"], "no-store")
            with ZipFile(BytesIO(body)) as archive:
                self.assertSetEqual(set(archive.namelist()), {
                    "state/spark_workbench.db", "state/spark_task_data.json", "state/project_tracking.json",
                    "meetings/agenda.md", "knowledge/rules.md", "manifest.json",
                })
                data = json.loads(archive.read("state/spark_task_data.json"))
                self.assertEqual(data, {"meetings": [{"title": "Original meeting"}]})
                snapshot = root / "export.db"
                snapshot.write_bytes(archive.read("state/spark_workbench.db"))
            self.assertNotIn(b"private-hash", snapshot.read_bytes())
            self.assertNotIn(b"private-session", snapshot.read_bytes())
            with closing(sqlite3.connect(snapshot)) as conn:
                self.assertEqual(conn.execute("SELECT title FROM tasks").fetchall(), [("Original task",)])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone(), (0,))
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(len(store.query("SELECT username FROM users")), 1)

    @staticmethod
    def _request(httpd, csrf=""):
        connection = HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
        try:
            connection.request("POST", "/api/data/export", headers={"X-CSRF-Token": csrf})
            response = connection.getresponse()
            return response.status, dict(response.headers), response.read()
        finally:
            connection.close()
