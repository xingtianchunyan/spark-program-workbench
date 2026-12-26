"""Known-project refresh shares the scan gate and never treats an incomplete fetch as new material."""
import copy
import unittest
from unittest.mock import Mock,patch

from spark_web import forum,forum_refresh,legacy


class KnownReplies(unittest.TestCase):
    def setUp(self):
        self.board={"classified":{"pending":[dict(id=i,title=f"Demo {i}",url=f"https://talk.nervos.org/t/{i}")
                                             for i in [101,202]]}}
        self.posts={str(t):[dict(username="author",post_number=n,cooked=f"item {n}",
                                  created_at="2026-12-23T00:00:00Z") for n in (1,3)] for t in [101,202]}
        self.enterContext(patch.multiple(legacy,_MEETING_ITEMS={},_APPLICANT_SNAPSHOT={},_EXECUTION_SNAPSHOT=(None,{})))
        self.enterContext(patch.object(legacy,"load_cache",return_value=self.board))
        self.enterContext(patch.object(legacy.project_tracking,"load",return_value={}))
        self.fetch=self.enterContext(patch.object(legacy,"fetch_topic_posts",side_effect=lambda key:self.posts[key]))

    def test_no_duplicate_processing_while_busy_or_persisting(self):
        self.assertTrue(forum_refresh.claim("manual"))
        persist=Mock()
        try:
            self.assertEqual(legacy.meeting_items_refresh(on_ready=persist)["status"],"busy")
            self.fetch.assert_not_called()
            persist.assert_not_called()
        finally:
            forum_refresh.release()
        def during_commit(result):
            self.assertEqual(legacy.meeting_items_refresh(on_ready=persist)["status"],"busy")
            self.assertFalse(forum_refresh.claim("timeline"))
            raise RuntimeError("write interrupted")
        with self.assertRaisesRegex(RuntimeError,"interrupted"):
            legacy.meeting_items_refresh(on_ready=during_commit)
        persist.assert_not_called()
        self.assertEqual(self.fetch.call_count,2)
        self.assertFalse(forum_refresh.running())

    def test_timeout_missing_main_and_incomplete_post_list_never_change_old_evidence(self):
        old=legacy.meeting_items_refresh()
        self.assertEqual(old["status"],"ok")
        self.posts["202"].append(dict(username="author",post_number=5,cooked="later update"))
        original=copy.deepcopy(self.posts["101"])
        for missed in ([],[original[1]],forum.TopicPosts({"_fetch_incomplete":True,"post_stream":{"posts":[original[0]]}})):
            self.posts["101"]=missed
            partial=legacy.meeting_items_refresh()
            self.assertEqual((partial["status"],partial["failed_topics"]),("partial",["101"]))
            self.assertEqual(partial["applicant_updates"]["101"],old["applicant_updates"]["101"])
            self.assertNotIn("101",partial["author_floors"])
            self.assertEqual(partial["author_floors"]["202"],[1,3,5])
            self.assertEqual(partial["last_success_at"],old["last_success_at"])
            self.assertIn("#101",partial["message"])
        with patch.object(legacy,"fetch_topic_posts",side_effect=TimeoutError("network")):
            failed=legacy.meeting_items_refresh()
        self.assertEqual(failed["status"],"failed")
        self.assertEqual(failed["last_success_at"],old["last_success_at"])
        self.assertEqual(len(failed["items"]["pending"]),2)
        self.posts["101"]=original
        recovered=legacy.meeting_items_refresh()
        self.assertFalse(recovered["failed_topics"])
        self.assertEqual(recovered["status"],"ok")
        self.assertEqual(len(recovered["items"]["pending"]),2)
