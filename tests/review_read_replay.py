"""Four disposable local sessions and public Talk windows for read-only review tests."""
import json
import os
from pathlib import Path
import unittest

import test_cellcat_replay as cell
import test_matters_replay as matters


HOST, A, B, C = matters.HOST, matters.A, matters.B, matters.C
SAIL = "10562"


def sail_capture():
    path = os.getenv("SPARK_SAIL_TOPIC")
    if path:
        topic = json.loads(Path(path).read_text(encoding="utf-8"))
        posts = topic["post_stream"]["posts"]
        if (topic["id"] != int(SAIL) or [p["post_number"] for p in posts] != list(range(1, 35))
                or [p["id"] for p in posts] != topic["post_stream"]["stream"]
                or any(p["topic_id"] != int(SAIL) for p in posts)
                or posts[-1]["id"] != 27545 or "结项报告" not in posts[-1]["cooked"]):
            raise ValueError("Expected CKB-VM Sail through #34")
        return topic

    # Keep the Talk post index and two brief excerpts when the full fixture is unavailable.
    ids = [25472, 25660, 25691, 25692, 25711, 25747, 25748, 25749, 25753, 25760, 25768,
           25769, 25782, 25807, 25891, 25893, 25894, 25895, 25943, 26024, 26033, 26065,
           26066, 26175, 26457, 26604, 26723, 26773, 26774, 27108, 27128, 27196, 27210, 27545]
    posts = [dict(topic_id=int(SAIL), post_number=i, id=k, hidden=True) for i, k in enumerate(ids, 1)]
    for floor, author, at, excerpt in (
            (1, "TinyuengKwan", "2026-07-31T16:37:29.584Z", "重新申请说明"),
            (2, C, "2026-08-12T09:41:49.733Z", "委员会经过讨论，决定批准 CKB-VM Sail Validation Sprint")):
        posts[floor-1].update(hidden=False, username=author, created_at=at, cooked=excerpt)
    return dict(id=int(SAIL), highest_post_number=34, posts_count=34, post_stream=dict(posts=posts, stream=ids))


class ReadReplay(unittest.TestCase):
    def setUp(self):
        self.m = matters.MatterReplay()
        self.addCleanup(self.m.doCleanups)
        self.m.setUp()
        self.f = self.m.f
        self.f.when = "2026-12-29T07:00:00+00:00"
        # Preserve four independent one-time-code logins, and give the three
        # bound voters the same team role as a production wallet-only login.
        with self.f.store.transaction() as db:
            self.assertEqual(db.execute(
                "UPDATE users SET role='operator' WHERE forum_username IN (?,?,?)", (A, B, C)).rowcount, 3)
