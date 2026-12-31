"""Real CellCat #23 evidence; the four identities and their votes are simulations."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

import test_ballot_provenance as ballot

cell = ballot.cell


class ReviewHandoff(unittest.TestCase):
    def exercise(self, snapshot=None):
        case = ballot.BallotProvenance()
        self.addCleanup(case.doCleanups)
        case.setUp()
        prior = case.carried(23)
        case.pending(ballot.VOTERS)
        case.submit(cell.ZZ, "请核对交付演示")
        case.submit(cell.HANS, "只补充留言")
        case.pending(ballot.VOTERS)
        case.submit(cell.YIXIU, "我已核对新楼层", decision="待定", confirm_carried=True)
        case.pending((cell.ZZ, cell.HANS))
        before = case.view()
        # The previous UI resends the preselected vote even when editing only a note.
        # Deliberately bypass any helper that adds explicit intent in the new tests.
        opened = case.view(cell.ZZ)
        self.assertTrue(opened["carried_confirmation_required"])
        case.f.call(cell.ZZ, cell.OPINIONS, dict(
            topic_id=cell.TOPIC, week=ballot.NEXT, note="旧页面仅补留言", decision="拒绝",
            number=opened["number"], material=opened["material"]), 409)
        case.pending((cell.ZZ, cell.HANS))
        for actor in (cell.HOST, *ballot.VOTERS):
            view = case.view(actor)
            self.assertEqual(view["items"], before["items"])
            self.assertEqual(case.view(actor, week=ballot.FIRST)["items"], prior)
            self.assertEqual(view["can_vote"], actor != cell.HOST)
        self.assertCountEqual([(row["note"], row["decision"], row.get("origin_week"))
                               for row in before["items"]], [
            ("请核对交付演示", "拒绝", ballot.FIRST),
            ("只补充留言", "拒绝", ballot.FIRST),
            ("我已核对新楼层", "待定", None)])
        self.assertEqual(case.resolutions(), [])
        self.assertFalse(case.f.store.query("SELECT * FROM sync_jobs"))
        if snapshot is not None:
            with case.f.store.read_snapshot() as db, closing(sqlite3.connect(snapshot)) as out:
                db.backup(out)

    def test_post_upgrade_writes_survive_legacy_submission(self):
        self.exercise()


class FallbackSources(unittest.TestCase):
    def test_only_tracked_build_inputs_and_baseline_ui_survive(self):
        from tools import check_review_cutover as cut
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()

            def git(*args):
                return cut.git(repo, *args).decode().strip()

            git("init", "-q")
            for name in cut.BUILD | {"spark_web/server.py", "spark_web/static/app.js",
                                     "spark_web/static/index.html", "knowledge/index.json",
                                     "spark_web/notion.py", "spark_web/workflows.py",
                                     "spark_web/static/.config.js", "spark_web/.env", "spark_web/private.db"}:
                file = repo / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"old")
            git("add", "-f", ".")
            old = git("write-tree")
            (repo / "spark_web/server.py").write_bytes(b"new")
            (repo / "spark_web/static/app.js").write_bytes(b"new")
            git("add", "-u")
            candidate = git("write-tree")
            (repo / "spark_web/runtime.py").write_bytes(b"local")
            (repo / "spark_web/server.py").write_bytes(b"dirty")
            cut.export(repo, old, root / "old")
            cut.export(repo, candidate, root / "new")
            out = root / "out"
            cut.compose(root / "old", root / "new", out)
            self.assertEqual((out / "spark_web/static/app.js").read_bytes(), b"old")
            self.assertEqual((out / "spark_web/server.py").read_bytes(), b"new")
            self.assertEqual({p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()},
                             cut.BUILD | {"spark_web/server.py", "spark_web/static/app.js",
                                          "spark_web/static/index.html", "knowledge/index.json"})
            with self.assertRaises(FileExistsError):
                cut.build(old, candidate, out, Path("unused"))
            self.assertEqual((out / "spark_web/server.py").read_bytes(), b"new")
