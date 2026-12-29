"""Offline release checks for package-only Chrome archives. No real extension is needed."""
import stat
import tempfile
from pathlib import Path
import unittest
import warnings
from zipfile import ZipFile, ZipInfo

from tools.check_release import check


class PanelSource(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.root / "panel"
        self.src.mkdir()
        self.archive = self.root / "panel.zip"
        self.runtime = {"manifest.json": b'{"version":"2.11.0"}', "scripts/bg.js": b"v1()"}
        self.docs = {"README.md": b"Panel 2.11.0", "PRIVACY.md": b"test"}
        for name, data in {**self.runtime, **self.docs}.items():
            target = self.src / name
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)
        web = self.root / "spark_web"
        static = web / "static"
        static.mkdir(parents=True)
        (web / "config.py").write_text('BUILD_VERSION = "2.45.0"')
        (static / "app.js").write_text('CLIENT_BUILD = "2.45.0"')
        buttons = {"refresh": "扫描新提案和更新", "inspectNotion": "只读检查",
                   "confirmNotionJob": "仅确认此项并回读验证", "translateDraft": "中英互译",
                   "parseAi": "AI 智能解析", "parseRegex": "正则解析"}
        (static / "index.html").write_text("".join(f'<button id="{k}">{v}</button>' for k, v in buttons.items()),
                                            encoding="utf-8")
        for name in ("PACKAGE_CONTENTS.md", "README_BROWSER.md", "UPGRADE_BROWSER_V2.md"):
            (self.root / name).write_text("v2.45.0 v2.11.0")
        (self.root / ".env.example").write_text("")
        self.pack(self.runtime)

    def pack(self, files):
        with ZipFile(self.archive, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)

    def test_store_zip_needs_the_matching_source(self):
        with self.assertRaisesRegex(ValueError, "--panel-source"):
            check(self.root, self.archive)
        expected = ("2.45.0", "2.11.0", [])
        self.assertEqual(check(self.root, self.archive, self.src), expected)
        self.assertEqual(check(self.root, self.src), expected)
        self.pack({**self.runtime, **self.docs})
        self.assertEqual(check(self.root, self.archive), expected)
        self.assertEqual(check(self.root, self.archive, self.src), expected)
        with self.assertRaises(ValueError):
            check(self.root, self.src, self.src)

    def test_no_missing_extra_swapped_or_modified_files(self):
        for files in ({"manifest.json": self.runtime["manifest.json"]},
                      {**self.runtime, "extra.js": b"extra"},
                      {**self.runtime, "scripts/bg.js": b"v2()"},
                      {**self.runtime, "scripts/bg.js": b"new file"},
                      {**self.runtime, "manifest.json": b'{"version":"2.12.0"}'},
                      {**self.runtime, "README.md": b"Other 2.11.0"},
                      {**self.runtime, "../outside": b""}):
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.pack(files)
                check(self.root, self.archive, self.src)

    def test_source_guide_version_still_required(self):
        path = self.src / "README.md"
        for text in ("Panel 2.10.0", ""):
            path.write_text(text)
            self.assertTrue(check(self.root, self.archive, self.src)[2])
        path.unlink()
        with self.assertRaises(ValueError):
            check(self.root, self.archive, self.src)

    def test_duplicate_and_symlink_cannot_pass_by_content(self):
        with warnings.catch_warnings(), ZipFile(self.archive, "a") as z:
            warnings.simplefilter("ignore", UserWarning)
            z.writestr("scripts/bg.js", self.runtime["scripts/bg.js"])
        with self.assertRaisesRegex(ValueError, "重复"):
            check(self.root, self.archive, self.src)
        entry = ZipInfo("scripts/bg.js")
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.pack({"manifest.json": self.runtime["manifest.json"], entry: self.runtime["scripts/bg.js"]})
        with self.assertRaisesRegex(ValueError, "符号链接"):
            check(self.root, self.archive, self.src)
