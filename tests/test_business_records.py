import tempfile
from pathlib import Path
import unittest

from spark_web import business_records as records
from spark_web.storage import Store

WEEK = "2026-12-09"


class Records(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Store(Path(work.name)/"test.db")

    def vote(self, name, decision, topic="101", title="Alpha"):
        self.store.save_meeting_opinion(topic, WEEK, name, decision, "理由"+name, agenda_title=title)

    def test_majority_and_withdrawal(self):
        self.vote("hanssen","拒绝")
        self.vote("zz_tovarishch","待定")
        self.vote("xingtianchunyan","拒绝")
        meetings = []
        records.project(self.store,meetings)
        self.assertFalse(meetings)
        self.vote("yixiu.ckbfans.bit","拒绝")
        for name in ("zz_tovarishch","hanssen"):
            self.vote(name,"待定","102","Beta")
            self.vote(name,"拒绝","103","")
        for _ in range(2):
            records.project(self.store,meetings)
        self.assertEqual(len(meetings),1)
        self.assertEqual([r["outcome"] for r in meetings[0]["async_entries"]],["拒绝","待定"])
        self.vote("hanssen","通过")
        manual = [{"date":WEEK,"title":"人工纪要","id":"m","transcript":"保留","resolutions":[]}]
        rows = records.project(self.store,manual)
        row = next(r for r in rows if r["topic_id"]=="101")
        self.assertFalse(row["outcome"])
        self.assertIn("待复核",row["alerts"][0])
        self.assertEqual(manual[0]["transcript"],"保留")
        self.assertEqual(len(manual),1)

    def test_publication_and_review(self):
        for name in ("zz_tovarishch","hanssen"):
            self.vote(name,"拒绝")
        op = self.store.weekly_meeting_opinions(WEEK)["101"]
        basis = {"committee_opinions":op,"draft_context":{"committee_opinions":{"formal_review":True,
                 "decision":"拒绝"},"minutes_summary":"中文摘要"}}
        ids = [self.store.save_review_draft("101","Alpha","","reply","public",basis=basis,
                                            replace_untouched=False,reply_week=WEEK) for _ in range(2)]
        self.assertEqual(records.project(self.store,[])[0]["drafts"][0]["count"],0)
        d = self.store.mark_review_draft(ids[0],"a")
        post = dict(id=58,post_number=10,url="https://talk.nervos.org/t/101/10",created_at="2026-12-15T16:01:00Z")
        self.store.set_draft_publication(ids[0],d["revision"],"a",post)
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO applicant_floors VALUES('101','[1,7,11,15]')")
        rows = records.project(self.store,[])
        self.assertEqual([r["week"] for r in rows],["2026-12-16",WEEK])
        self.assertTrue(all(r["publications"][0]["floor"]==10 for r in rows))
        self.assertEqual(len(rows[1]["drafts"]),2)
        self.assertEqual(rows[1]["summary"],"中文摘要")
        self.assertEqual([r['new_floors'] for r in rows if r.get("new_floors")],[[11,15]])
        self.vote("hanssen","待定")
        row=records.project(self.store,[])[1]
        self.assertTrue(all(d["reasons"] for d in row["drafts"]))
        self.assertFalse(row["summary"])

    def test_internal_text_is_split_or_rejected(self):
        plan={"writing":{"archive":True},"draft_basis":{"draft_context":{}}}
        self.assertEqual(records.take_minutes(plan,"Public\n[[minutes]]内部[[/minutes]]"),"Public")
        self.assertEqual(plan["draft_basis"]["draft_context"]["minutes_summary"],"内部")
        for broken in ("Public [[minutes]]内部", "Public [[/minutes]]", "[[minutes]]内部[[/minutes]]"):
            with self.assertRaises(ValueError):
                records.take_minutes(plan,broken)


    def test_round_history_and_concurrent_comment(self):
        from spark_web.storage import ReviewConflict
        i = self.store.save_review_draft("101","Alpha","","reply","Original",reply_week=WEEK)
        doc = self.store.review_document(i)
        comment = self.store.comment_on_review_draft(i,doc["revision"],0,3,"Check","hanssen")
        with self.assertRaises(ReviewConflict):
            self.store.change_round(i,doc["round_token"],"local-admin")
        cid = comment["comments"][0]["id"]
        self.store.change_round(i,comment["round_token"],"local-admin",comment_id=cid,disposition="已采纳")
        self.store.mark_review_draft(i,"hanssen")
        self.store.mark_review_draft(i,"xingtianchunyan")
        self.store.mark_review_draft(i,"zz_tovarishch",decision="endorsed",target_username="hanssen")
        edited = self.store.edit_review_draft(i,doc["revision"],"Revision")
        self.assertEqual(edited["reviewers"],["hanssen","zz_tovarishch"])
        self.assertTrue(edited["modified"])
        self.assertTrue(any("修改待提交" in t for t in records.project(self.store,[])[0]["tasks"]))
        new = self.store.change_round(i,edited["round_token"],"local-admin")
        self.assertEqual(new["round_number"],2)
        self.assertFalse(new["comments"] or new["reviewers"] or new["modified"])
        self.assertEqual(new["history"][0]["comments"][0]["quote"],"Ori")
        self.assertIn("+Revision",new["history"][0]["diff"])
        self.assertEqual(self.store.review_document(i,"hanssen")["viewer_status"],"pending")
        self.assertNotEqual(doc["review_due_at"],new["review_due_at"])
        self.assertEqual(Store(self.store.path).review_document(i)["history"],new["history"])

    def test_same_outcome_is_informational(self):
        for name in ("hanssen","zz_tovarishch"):
            self.vote(name,"拒绝")
        op = self.store.weekly_meeting_opinions(WEEK)["101"]
        i = self.store.save_review_draft("101","Alpha","","reply","Original",reply_week=WEEK,
                                         basis={"committee_opinions":op})
        self.vote("yixiu.ckbfans.bit","拒绝")
        def current():
            return records.project(self.store,[])[0]["drafts"][0]
        self.assertTrue(current()["notices"])
        self.assertFalse(current()["reasons"])
        for name in ("hanssen","zz_tovarishch"):
            self.vote(name,"待定")
        self.assertTrue(current()["reasons"])
        self.store.change_round(i,self.store.review_document(i)["round_token"],"local-admin",
                                decision_ack=current()["decision_stamp"])
        self.assertFalse(current()["reasons"])
        self.vote("hanssen","拒绝")
        self.assertTrue(current()["reasons"])


class Retrieval(unittest.TestCase):
    def test_material_boundaries_and_ranking(self):
        from types import SimpleNamespace
        from spark_web import draft_templates as d
        chunks = [dict(file=path, heading=heading, content=heading + " " + "x"*1300)
                  for path, heading in [
                      ("spark/precedents.md","Fiber Checkout"),
                      ("spark/precedents.md","Fiber Other"),
                      ("ckb/review-playbook.md","Fiber 预审"),
                      ("ckb/asset-protocols.md","Fiber Network"),
                      ("ckb/dev-stack.md","Spore"),
                      ("style/internal.md","Fiber Checkout"),
                      ("custom.md","Fiber example")]]
        tracker = SimpleNamespace(load_knowledge_chunks=lambda: chunks)
        def lookup(kind, notes, **kwargs):
            result = d.select_knowledge(tracker,"auto",kind,{"title":"Fiber Checkout"},notes,**kwargs)
            self.assertLessEqual(sum(len(x["content"]) for x in result),3200)
            return [x["file"] for x in result]
        self.assertFalse(lookup("reply","不同意"))
        self.assertEqual(lookup("reply","已有类似项目"),["ckb/asset-protocols.md"])
        self.assertEqual(lookup("reply","核对 Spore"),["ckb/dev-stack.md"])
        self.assertEqual(lookup("reply","核对 Fiber", scopes={"spark/precedents.md":"both",
                         "ckb/asset-protocols.md":"manual","custom.md":"reply"}),["custom.md"])
        internal = lookup("pre_review","类似项目")
        self.assertEqual(internal.count("spark/precedents.md"),1)
        self.assertIn("ckb/asset-protocols.md",internal)

    def test_index_matches_runtime(self):
        import json
        from unittest.mock import patch
        from spark_web import legacy
        with tempfile.TemporaryDirectory() as tmp, patch.object(legacy,"knowledge_root",return_value=Path(tmp)), \
                patch.object(legacy,"tracker_module"):
            (Path(tmp)/"custom.md").write_text("## Test\n"+"Example "*10,encoding="utf8")
            legacy.set_knowledge_scope("custom.md","pre_review")
            self.assertEqual(legacy.knowledge_scopes(),{"custom.md":"pre_review"})
            self.assertEqual(legacy.rebuild_knowledge(),1)
            index = json.loads((Path(tmp)/"index.json").read_text(encoding="utf8"))
            self.assertNotIn("content",index["chunks"][0])
