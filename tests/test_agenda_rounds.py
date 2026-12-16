import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from spark_web import legacy
from zipfile import ZipFile

from spark_web import agenda_rounds, business_records, weekly_report
from spark_web.storage import Store, ReviewConflict, utcnow

FIRST, NEXT = "2026-12-02", "2026-12-09"


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/"review.db")

    def sync(self, week, stage="pre_review", **kwargs):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn,week,{"101":dict(title="Test",bucket=stage,**kwargs)},[],utcnow())

    def vote(self, week, who, choice):
        self.store.save_meeting_opinion("101",week,who,choice,"note",agenda_title="Test")

    def test_carry_replaces_only_one_and_does_not_vote_again(self):
        self.sync(FIRST)
        for who,choice in (("hanssen","待定"),("zz_tovarishch","通过"),("yixiu.ckbfans.bit","拒绝")):
            self.vote(FIRST,who,choice)
        self.sync(NEXT)
        self.sync(NEXT)
        op = self.store.weekly_meeting_opinions(NEXT)["101"]
        self.assertTrue(op["conflict"])
        self.assertEqual(len(op["items"]),3)
        self.assertTrue(all(i["origin_week"]==FIRST for i in op["items"]))
        self.assertFalse(self.store.query("SELECT * FROM meeting_opinions WHERE week=?",(NEXT,)))
        self.assertFalse(self.store.query("SELECT * FROM async_minutes"))
        self.vote(NEXT,"hanssen","拒绝")
        self.sync(NEXT)
        rows = business_records.project(self.store,[])
        self.assertEqual(rows[0]["votes"],{"通过":1,"拒绝":2})
        self.assertEqual(rows[0]["outcome"],"拒绝")
        self.assertEqual(len(rows[1]["opinions"]),3)
        self.assertFalse(rows[1]["outcome"])

    def test_new_stage_and_manual_restart(self):
        self.sync(FIRST,"pending",latest_op_floor=1)
        self.vote(FIRST,"hanssen","待定")
        self.sync(NEXT,"pending",latest_op_floor=1)
        info = self.store.agenda_context("101",NEXT)
        self.assertFalse(info["warning"])
        self.assertEqual(len(info["items"]),1)
        self.vote(NEXT,"zz_tovarishch","拒绝")
        with self.assertRaises(ReviewConflict):
            self.store.restart_agenda("101",NEXT,info["token"],"liaison")
        self.store.restart_agenda("101",NEXT,self.store.agenda_context("101",NEXT)["token"],"liaison")
        self.sync(NEXT,"pending")
        self.assertFalse(self.store.meeting_opinions("101",NEXT))
        self.vote(NEXT,"hanssen","通过")
        self.sync(NEXT,"in_progress")
        info = self.store.agenda_context("101",NEXT)
        self.assertEqual([len(a["items"]) for a in info["past"]],[2,1])
        self.assertFalse(info["items"])
        self.assertNotIn("101",self.store.weekly_meeting_opinions(NEXT))

    def test_applicant_refresh(self):
        for stage in ("pending","in_progress"):
            with self.subTest(stage=stage), patch.object(legacy,"_MEETING_ITEMS",{}):
                self.store = Store(self.store.path.with_name(stage+".db"))
                board = {"classified":{stage:[dict(id=101,url="https://talk.nervos.org/t/101")]}}
                posts = [dict(post_number=1,username="Builder",cooked="proposal")]
                def refresh(week):
                    with patch.object(legacy,"load_cache",return_value=board), patch.object(
                            legacy,"fetch_topic_posts",return_value=posts):
                        card = legacy.meeting_items_refresh()["applicant_updates"]["101"]
                    with self.store.transaction() as conn:
                        agenda_rounds.sync(conn,week,{"101":card},[],utcnow())
                    return self.store.agenda_context("101",week)
                refresh(FIRST)
                self.vote(FIRST,"hanssen","通过")
                self.vote(FIRST,"zz_tovarishch","通过")
                posts.extend([dict(post_number=2,username="Hanssen"),dict(post_number=3,username="guest"),
                              dict(post_number=4,username="Builder",deleted_at="yesterday")])
                rollover = refresh(NEXT)
                recurring = stage == "in_progress"
                self.assertEqual(len(rollover["items"]), 0 if recurring else 2)
                self.assertEqual(rollover["number"], 2 if recurring else 1)
                if recurring:
                    self.vote(NEXT,"hanssen","待定")
                posts.append(dict(post_number=5,username="builder",cooked="demo"))
                self.assertFalse(refresh(NEXT)["items"])
                self.assertEqual(refresh(NEXT)["number"], 3 if recurring else 2)
                with self.assertRaises(ReviewConflict):
                    self.store.save_meeting_opinion("101",NEXT,"hanssen","通过","",round_number=1)
                self.vote(NEXT,"hanssen","待定")
                posts[-1]["cooked"]="<p>demo </p>"
                self.assertEqual(len(refresh(NEXT)["items"]),1)
                posts[-1]["cooked"]="new demo"
                self.assertEqual(refresh(NEXT)["number"], 4 if recurring else 3)
                self.vote(NEXT,"hanssen","拒绝")
                posts[0]["cooked"]="updated proposal"
                result = refresh(NEXT)
                self.assertEqual([len(r["items"]) for r in result["past"]],[1 if recurring else 2,1,1])
                self.assertFalse(result["items"])
                self.assertEqual(self.store.query("SELECT week,outcome FROM async_minutes"),
                                 [{"week": FIRST, "outcome": "反馈" if recurring else "通过"}])
                self.assertEqual(len(business_records.project(self.store,[])[0]["past_rounds"]),3)

    def test_pre_review_warns_only(self):
        self.sync(FIRST,latest_op_floor=1)
        self.vote(FIRST,"hanssen","待定")
        self.sync(NEXT,latest_op_floor=2)
        info = self.store.agenda_context("101",NEXT)
        self.assertTrue(info["warning"])
        self.assertEqual(len(info["items"]),1)

    def test_published_stops_inheritance(self):
        self.sync(FIRST)
        self.vote(FIRST,"hanssen","待定")
        i = self.store.save_review_draft("101","Test","","reply","draft",reply_week=FIRST)
        d = self.store.mark_review_draft(i,"local-admin")
        self.store.set_draft_publication(i,d["revision"],"local-admin",
            dict(id=202,post_number=3,url="https://talk.nervos.org/t/101/3",created_at=FIRST))
        self.sync(NEXT)
        self.assertFalse(self.store.meeting_opinions("101",NEXT))
        self.assertEqual(len(self.store.meeting_opinions("101",FIRST)),1)

    def test_table_and_external_sections(self):
        def paragraph(text):
            return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"
        body = ""
        for priority in (1,2,3,4):
            cells = ["Alpha","申请 500 美元",f"https://talk.nervos.org/t/101/{priority}"]
            body += paragraph("优先级"+str(priority)+"：项目")
            body += "<w:tbl><w:tr>"+"".join("<w:tc>"+paragraph(c)+"</w:tc>" for c in cells)+"</w:tr></w:tbl>"
        stream = io.BytesIO()
        with ZipFile(stream,"w") as z:
            z.writestr("word/document.xml",f'<w:document xmlns:w="{weekly_report._WORD[1:-1]}"><w:body>{body}</w:body></w:document>')
        report = weekly_report.parse_docx(stream.getvalue())
        rows = weekly_report.agenda(report,{"classified":{"pending":[{"id":101}]}})
        outside = [r for r in rows if r["bucket"]=="other"]
        self.assertEqual([r["priority"] for r in outside],[1,3])
        self.assertFalse(any(r["new_main"] for r in outside))
        self.assertEqual([e["priority"] for r in rows if r["bucket"]=="pending" for e in r["entries"]],[2,4])
