"""The agenda, weekly minutes and review queue share missing titles without changing history."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import test_review_import_api as fixture
from spark_web import agenda_rounds, meeting_drafts, server


WEEK = "2026-12-09"


class TopicTitles(unittest.TestCase):
    def setUp(self):
        self.app = fixture.ReviewImportApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.store = self.app.store
        self.agenda, self.board, self.meetings, self.projects = {}, {}, [], []
        self.items = self.enterContext(patch.object(server.legacy, "meeting_items_get", return_value=self.agenda))
        self.enterContext(patch.object(server.legacy, "load_cache", return_value=self.board))
        self.enterContext(patch.object(server.legacy, "load_data",
                                       side_effect=lambda: dict(meetings=deepcopy(self.meetings))))
        self.enterContext(patch.object(server.project_tracking, "load", return_value=dict(projects=self.projects)))

    def save(self, topic, title="", week=WEEK):
        return self.store.save_review_draft(topic, title, f"https://talk.nervos.org/t/{topic}", "", "Body",
                                            replace_untouched=False, reply_week=week)

    def read(self, path):
        status, result = self.app.call(path)
        self.assertEqual(status, 200, result)
        return result

    def rows(self):
        week = next(w for w in self.read("/api/business-records")["weeks"] if w["week"] == WEEK)
        return {r["topic_id"]: r for r in week["rows"]}

    def test_published_reply_without_title_uses_exact_agenda_topic_only(self):
        title = "Spark Program | TalkDID — Bind did:ckb to Nervos Talk"
        self.agenda["items"] = {"pre_review": [dict(post_id=9970, title="Different topic"),
                                               dict(post_id=997, title=title)]}
        self.board["classified"] = {"rejection": [dict(id=997, title="Old title")]}
        draft_id = self.save("997")
        with self.store.transaction() as conn:
            conn.execute("""UPDATE review_drafts SET published_post_id=113,published_floor=9,
                         published_at='2026-12-14T10:00:00+00:00' WHERE id=?""", (draft_id,))
        before = self.store.review_document(draft_id)
        listing, = self.read("/api/drafts?status=published")["drafts"]
        detail = self.read(f"/api/drafts/item?id={draft_id}&proposal=0")
        row = self.rows()["997"]
        self.assertEqual([listing["title"], detail["title"], row["project"]], [title] * 3)
        self.assertEqual(row["status"], "已发布")
        self.assertEqual(detail["revision"], before["revision"])
        self.assertEqual(detail["round_token"], before["round_token"])
        self.assertEqual(self.store.review_document(draft_id), before)
        self.assertTrue(all(call.kwargs == {"refresh_if_empty": False} for call in self.items.call_args_list))

    def test_fallbacks_across_weeks_are_batched_and_do_not_replace_real_names(self):
        self.board["classified"] = {"spark_program": {"pre_review": [dict(id=11, title="Cached topic")]}}
        self.board["classified"]["pending"] = [dict(id=19, title="Topic #19")]
        self.board["all_posts"] = {"direct": [dict(id=19, title="Original title")]}
        self.store.set_meta(server.weekly_report.META_KEY,
                            json.dumps(dict(entries=[dict(topic_id="18", title="Weekly agenda")])))
        self.board["topic_text_cache"] = {"12": dict(value=dict(id=12, title="Original post")),
                                          "22": dict(value=dict(id=222, title="Not this topic"))}
        self.projects.append(dict(topic_id=13, name="Tracking"))
        self.agenda["items"] = {"pending": [dict(post_id=15, title="Other display name")]}
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, "2026-12-02", {"14": dict(title="Earlier agenda", bucket="pending")},
                               [], server.utcnow())
        self.save("16", "Earlier draft", "2026-12-02")
        self.meetings.append(dict(id="earlier", date="2026-12-08", resolutions=[
            dict(project="Earlier minutes", main_post_url="https://talk.nervos.org/t/slug/17/9")]))
        for topic, value in {"11": "#11", "12": "(无标题)", "13": "（无标题）", "14": "14",
                             "15": "Keep custom title", "16": "   ", "17": "", "18": "", "19": "", "22": ""}.items():
            self.save(topic, value)
        expected = {"11": "Cached topic", "12": "Original post", "13": "Tracking",
                    "14": "Earlier agenda", "15": "Keep custom title", "16": "Earlier draft",
                    "17": "Earlier minutes", "18": "Weekly agenda", "19": "Original title", "22": "#22"}
        listing = self.read("/api/drafts")["drafts"]
        self.items.assert_called_once_with(refresh_if_empty=False)
        self.assertEqual({d["topic_id"]: d["title"] for d in listing if d["reply_week"] == WEEK}, expected)
        self.assertEqual({key: row["project"] for key, row in self.rows().items()}, expected)

    def test_placeholder_project_uses_topic_title_without_changing_source_fingerprint(self):
        res = dict(project="#123", main_post_url="https://talk.nervos.org/t/example/123", decision="拒绝")
        self.meetings.append(dict(id="imported", date=WEEK, resolutions=[res]))
        self.board["all_posts"] = {"direct": [dict(id=123, title="Actual title")]}
        row = self.rows()["123"]
        self.assertEqual(row["project"], "Actual title")
        self.assertEqual(row["resolution_fingerprint"], meeting_drafts.resolution_fingerprint("imported", 0, res))
        self.meetings[0]["resolutions"][0]["project"] = "Edited name"
        self.assertEqual(self.rows()["123"]["project"], "Edited name")
