"""Full board scan without external workflow queues or legacy Notion cursors."""
import re

from . import agenda_scan, committee_agenda, forum_intake, review_materials, review_opening
from .storage import utcnow


def contact(conn, key, title, stamp):
    conn.execute("""INSERT INTO tasks(topic_id,title,type,project,link,done,automation_step,
                    verification_gated,created_at) VALUES(?, '更新Spark联系人列表','项目联络',?,'',0,
                    'contacts',0,?) ON CONFLICT(topic_id,automation_step) DO NOTHING""",
                 (key, title, stamp))


def record_project(store, key, post, stage, result):
    stamp = utcnow()
    title, url = post.get("title", ""), post.get("url", "")
    with store.transaction() as conn:
        prior = conn.execute("SELECT lifecycle FROM projects WHERE topic_id=?", (key,)).fetchone()
        if prior and prior[0] in {"completion", "closure"} and prior[0] != stage:
            result["errors"].append(f"项目 {key} 已结束，阶段变化需复核")
            return False
        if prior and prior[0] == stage:
            return True
        conn.execute("""INSERT INTO projects(topic_id,title,source_url,lifecycle,created_at,updated_at)
                     VALUES(?,?,?,?,?,?) ON CONFLICT(topic_id) DO UPDATE SET
                     lifecycle=excluded.lifecycle,updated_at=excluded.updated_at""",
                     (key, title, url, stage, stamp, stamp))
        if stage == "in_progress":
            contact(conn, key, title, stamp)
            result["new_projects"].append(key)
        elif prior:
            result["transitions"].append(key)
    return True


def scan(store, board, result, proposal, fetch, clock):
    classified = board["classified"]
    phases = committee_agenda.stages(classified)
    seen, acquired = set(), {}
    result["intake"] = []
    for stage in ("completion", "closure", "in_progress", "pending"):
        for post in classified.get(stage, []):
            key = str(post.get("id"))
            if (key in seen or phases.get(key) != stage or not committee_agenda.TOPIC.fullmatch(key)
                    or not proposal(post)):
                continue
            seen.add(key)
            try:
                if stage in ("completion", "closure"):
                    if not re.search(r"completion report|结项报告|announcement|公示|spotlight|专访|termination",
                                     post.get("title", ""), re.I):
                        record_project(store, key, post, stage, result)
                    continue
                try:
                    topic = fetch(key)
                    info = forum_intake.capture(store, post, topic, clock())
                except forum_intake.IntakeError as exc:
                    review_materials.record_failure(store, key, clock(), f"核对论坛材料失败，{exc}")
                    raise
                except Exception as exc:
                    review_materials.record_failure(store, key, clock(), f"论坛采集失败 ({type(exc).__name__})，请重试")
                    raise
                result["intake"].append(info)
                if stage == "in_progress" and not record_project(store, key, post, stage, result):
                    continue
                if info["edited"] or info["restricted"]:
                    agenda_scan.flag_review(result, key, None, None, "原楼已编辑或转为不可见，请核对原帖")
                if stage == "in_progress":
                    acquired[key] = topic
            except forum_intake.IntakeError as exc:
                result["errors"].append(f"论坛 {key}: {exc}")
            except Exception as exc:
                result["errors"].append(f"论坛 {key} 采集或保存失败 ({type(exc).__name__})")
    # Never fetch a second, potentially different thread after a failed validation.
    agenda_scan.catch_up(store, board, acquired, result, fetch=None, clock=clock)
    review_opening.scan(store, classified, phases, result, proposal, fetch, clock)
