"""Offline handbook checks, discovered by the regular PR regression suite."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from tools import review_docs as docs


def batch(key="D-02", target="main", result="候选的版本检查通过"):
    # Do not rely on the actual state of any pending check or decision.
    return {"target": target, "commit": "a" * 40, "items": {key: {
        "status": "verified", "result": result, "positive": "有效目标返回候选",
        "negative": "过期目标返回冲突", "storage": "原稿修订不变", "ui": "只测接口"}}}


class Handbook(unittest.TestCase):
    def test_current_checkout(self):
        docs.check()

    def test_evidence_is_required_for_both_paths(self):
        for field in ("storage", "positive", "negative", "ui", "result"):
            run = batch()
            del run["items"]["D-02"][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                docs.validate_run(run, docs.SEED, {"main"}, "test")

    def test_technical_completion_needs_no_release_decision(self):
        run = batch("D-06")
        docs.validate_run(run, docs.SEED, {"main"}, "test")
        run["items"]["D-06"]["approved"] = True
        with self.assertRaises(ValueError):
            docs.validate_run(run, docs.SEED, {"main"}, "test")

    def test_partial_needs_next_step(self):
        run = batch()
        row = run["items"]["D-02"]
        row["status"] = "partial"
        with self.assertRaises(ValueError):
            docs.validate_run(run, docs.SEED, {"main"}, "test")
        row["next"] = "核对旧客户端"
        docs.validate_run(run, docs.SEED, {"main"}, "test")

    def test_signed_items_cannot_use_a_placeholder_or_proposal(self):
        for key in docs.SIGNOFF:
            run = batch(key)
            for ref in ("", "待正式签认", "proposed", docs.REPO + "/pull/2"):
                run["items"][key]["signoff"] = ref
                with self.subTest(key=key, ref=ref), self.assertRaises(ValueError):
                    docs.validate_run(run, docs.SEED, {"main"}, "test")
            run["items"][key]["signoff"] = docs.REPO + "/pull/2#issuecomment-1"
            docs.validate_run(run, docs.SEED, {"main"}, "test")

    def test_duplicate_keys_and_unlinked_status(self):
        with self.assertRaises(ValueError):
            docs.distinct([("T01", 1), ("T01", 2)])
        with self.assertRaises(ValueError):
            docs.check_prose(docs.ROOT, docs.ENTRY, "网页已支持这项功能。")


class Changes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        # Only copy the handbook. Current test/source paths are existence
        # checks, so create empty stand-ins without executing project code.
        for path in (docs.ENTRY, docs.MATRIX, docs.ARCHIVE, docs.CATALOG,
                     Path("AGENTS.md"), Path("docs/spec/review-api.md"),
                     Path("docs/spec/review-rules.md"), Path("docs/runbooks/draft-review.md"),
                     Path("docs/verification/review-verification-log.md")):
            dest = self.root / path
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(docs.ROOT / path, dest)
        self.runs = self.root / docs.ACCEPT / "runs"
        self.runs.mkdir()
        for src in (docs.ROOT / docs.ACCEPT / "runs").glob("*.json"):
            shutil.copyfile(src, self.runs / src.name)
        for name in ("tests", "tools", "spark_web", "docs"):
            for src in (docs.ROOT / name).rglob("*"):
                if src.is_file() and src.suffix in (".md", ".js", ".py", ".mjs"):
                    dest = self.root / src.relative_to(docs.ROOT)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.touch(exist_ok=True)
        self.path = self.runs / "9999-01-03-01.json"
        docs.check(self.root, write=True)

    def test_parallel_targets_and_reversion(self):
        self.path.write_text(json.dumps(batch(result="初次展示")))
        other = self.runs / "9999-01-04-01.json"
        other.write_text(json.dumps(batch(target="railway-pilot", result="只迁移接口")))
        docs.check(self.root, write=True)
        (self.runs / "9999-01-05-01.json").write_text(json.dumps(batch(result="已撤回入口")))
        with self.assertRaises(ValueError):
            docs.check(self.root)
        docs.check(self.root, write=True)
        rendered = (self.root / docs.MATRIX).read_text(encoding="utf-8")
        self.assertIn("已撤回入口", rendered)
        self.assertIn("只迁移接口", rendered)
        self.assertNotIn("初次展示", rendered)
        self.assertIn(self.path.name, rendered)
        receipt = self.path.read_bytes()
        self.path.write_text(json.dumps(batch(result="旧证据遭改写")))
        with self.assertRaisesRegex(ValueError, "被改写"):
            docs.check(self.root, write=True)
        self.path.write_bytes(receipt)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "批次丢失"):
            docs.check(self.root, write=True)

    def test_new_check_and_its_first_receipt(self):
        catalog = self.root / docs.CATALOG
        data = docs.read(catalog)
        key = "T" + str(max(int(k[1:]) for k in data["checks"] if k.startswith("T")) + 1)
        data["checks"][key] = dict(title="另一个范围", paths=["tests/test_review_docs.py"], initial={})
        catalog.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "首批"):
            docs.check(self.root, write=True)
        self.path.write_text(json.dumps(batch(key)))
        docs.check(self.root, write=True)
        docs.check(self.root)

    def test_invalid_date(self):
        (self.runs / "9999-02-30-01.json").write_text(json.dumps(batch()))
        with self.assertRaises(ValueError):
            docs.check(self.root, write=True)

    def test_snapshot_is_read_only(self):
        (self.root / docs.ARCHIVE).write_text("changed")
        with self.assertRaisesRegex(ValueError, "归档"):
            docs.check(self.root, write=True)

    def test_seed_cannot_be_silently_promoted(self):
        catalog = self.root / docs.CATALOG
        data = docs.read(catalog)
        data["checks"]["D-03"]["initial"]["main"]["status"] = "verified"
        catalog.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "初始证据"):
            docs.check(self.root, write=True)

    def test_invalid_anchor(self):
        with (self.root / docs.ENTRY).open("a", encoding="utf-8") as out:
            out.write("\n[bad](spec/review-api.md#missing-123)\n")
        with self.assertRaisesRegex(ValueError, "锚点"):
            docs.check(self.root, write=True)
