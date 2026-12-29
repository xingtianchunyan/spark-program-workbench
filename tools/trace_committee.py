"""Read only a disposable snapshot. Emit private evidence metadata to stdout."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def reasons(meta, item, groups, observed_week, week):
    flags = []
    if not meta["complete"] or meta["stale"]:
        flags.append("incomplete_source")
    if observed_week != week:
        flags.append("different_week")
    if "open" in (item.get("matters") or {}).values():
        if not set(groups) & {"followup", "waiting", "vote"}:
            flags.append("open_without_current_action")
        elif "waiting" in groups and not set(groups) & {"vote", "followup"}:
            flags.append("open_but_waiting")
    return flags


def trace(at):
    from spark_web import (server, meeting_agenda, mcp_history, execution_signals as signals,
                           weekly_coverage, committee_contract, legacy)
    server.utcnow = lambda: at
    week = server._meeting_week(None)
    members = [committee_contract.LIAISON, *sorted(meeting_agenda.VOTING_MEMBERS)]
    if len(set(members)) != 4:
        raise ValueError("Expected four committee seats")
    links = defaultdict(list)
    counts = {}
    for i, user in enumerate(members):
        view = server._review_panel(dict(forum_username=user, username=user,
                                        role="operator" if not i else "viewer"), structured=True)
        if view["member"] != user or view["week"] != week:
            raise ValueError("Panel identity or week mismatch")
        seat = "liaison" if not i else "voter" + str(i)
        counts[seat] = {k: len(v) for k, v in view["tasks"].items()}
        for group, rows in view["tasks"].items():
            for row in rows:
                links[str(row["topic_id"])].append(dict(seat=seat, group=group, week=row["week"],
                    round=row.get("round_number"), matters=[{k: m[k] for k in ("floor", "kind", "status")}
                        for m in row.get("focus", {}).get("matters", [])]))
    meetings = legacy.load_data().get("meetings", [])
    tracked = {str(p["topic_id"]) for p in json.loads(Path("project_tracking.json").read_bytes())["projects"]}
    report = dict(as_of=at, week=week, seats=counts, tracked=len(tracked), topics={})
    with server.STORE.read_snapshot() as conn:
        db_topics = {str(r[0]) for table in ("projects", "review_drafts", "agenda_rounds", "sync_jobs")
                     for r in conn.execute("SELECT DISTINCT topic_id FROM " + table)}
        sources = {k.split(":", 1)[1]: json.loads(v) for k, v in
                   conn.execute("SELECT key,value FROM meta WHERE key GLOB 'execution_history:*'")}
        jobs = [dict(r) for r in conn.execute("SELECT * FROM sync_jobs WHERE workflow='weekly'")]
        weekly_coverage.mark_overlaps(jobs)
        for topic in sorted(tracked | db_topics | links.keys() | sources.keys()):
            if not topic.isdigit() or topic.startswith('0'):
                raise ValueError("Non-numeric topic; check backup")
            meta, posts = mcp_history.load(conn, topic)
            source = sources.get(topic, {})
            observed = source.get("week")
            result = signals.describe(conn, topic, observed, meetings=meetings) if observed else {}
            items = {int(r["floor"]): r for r in result.get("review_items", [])}
            events = {e["floor"]: e for e in source.get("events", []) if e.get("applicant")}
            groups = {r["group"] for r in links[topic]}
            floors = []
            for f in sorted(set(items) | set(events) | {n for n, p in posts.items()
                                                        if n > 1 and p["role"] == "applicant"}):
                post, event, item = posts.get(f, {}), events.get(f, {}), items.get(f, {})
                text = post.get("text", "")
                flags = reasons(meta, item, groups, observed, week)
                raw = None
                if not text or post.get("partial") or post.get("role") != "applicant":
                    flags.append("missing_full_floor")
                else:
                    raw = signals._intent(text)[0]
                    if event.get("digest") and signals.request_digest(text) != event["digest"]:
                        flags.append("different_rendering_or_revision")
                    if f > 1 and raw and not item.get("matters"):
                        flags.append("text_signal_without_matter")
                    if "question" in raw and "@" in text:
                        flags.append("check_addressee")
                if observed == week:
                    for kind, status in item.get("matters", {}).items():
                        if status == "open" and not any(
                                m["floor"] == f and m["kind"] == kind and m["status"] == "open"
                                for task in links[topic] if task["seat"] == "liaison"
                                for m in task["matters"]):
                            flags.append("check_liaison_focus_" + kind)
                floors.append(dict(floor=f, link=meta["link"]+"/"+str(f), raw=raw,
                    recorded=event.get("flags"), status=item.get("status"), matters=item.get("matters", {}),
                    replies={k: item[k] for k in ("reply_floor", "review_reply_floor", "funding_reply_floor",
                                                  "payment_floor", "origin_floor") if item.get(k)},
                    checks=flags))
            publication = [r[0] for r in conn.execute(
                "SELECT published_floor FROM review_drafts WHERE topic_id=? AND published_floor>0 ORDER BY 1", (topic,))]
            report["topics"][topic] = dict(tracked=topic in tracked, cache=meta, observed_week=observed,
                incomplete_history=source.get("incomplete"), tasks=links[topic], floors=floors,
                published=publication, weekly_overlap=sum(bool(j.get("weekly_overlap")) for j in jobs
                                                         if str(j["topic_id"]) == topic))
    return report


def main():
    from check_upgrade import replay, snapshot, compare, ROOT, copy_backup, start
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--at", required=True, type=datetime.fromisoformat)
    args = parser.parse_args()
    if not args.at.tzinfo:
        parser.error("Include the UTC offset")
    at = args.at.astimezone(timezone.utc).isoformat()
    replay(args.backup, decision_baseline=True)
    with tempfile.TemporaryDirectory() as temp:
        state = Path(temp)
        copy_backup(args.backup.resolve(), state)
        start(ROOT, state, decision_baseline=True)
        before = snapshot(state)
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
        env.update(SPARK_DATA_DIR=temp, HOME=temp)
        code = """
import sys, json
def offline(event,args):
    if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
        raise RuntimeError(event)
sys.addaudithook(offline)
sys.path.insert(0,sys.argv[1])
from tools.trace_committee import trace
print(json.dumps(trace(sys.argv[2]), ensure_ascii=True, sort_keys=True))
"""
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT), at],
                              cwd=temp, env=env, capture_output=True, timeout=150)
        if proc.returncode:
            sys.stderr.buffer.write(proc.stderr)
            raise SystemExit(proc.returncode)
        compare(before, snapshot(state), "panel read")
        json.loads(proc.stdout)
        sys.stdout.buffer.write(proc.stdout)


if __name__ == "__main__":
    main()
