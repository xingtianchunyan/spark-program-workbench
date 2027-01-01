"""Explain a public allocation without converting observations into approvals."""
from collections import Counter
import re

from spark_web import grant_history, storage
from tools import source_talk


def commitment(proof, fetch, topics):
    """Only compare pinned public commitments. Fail closed on edits or hidden material."""
    entry = grant_history.GRANTS.get(proof.get("round_id"))
    if proof["status"] != "已核实" or not entry or entry["kind"] != "grant" or not fetch:
        return dict(status="待核实", amounts=None, refs=[])
    amounts = {a: entry[a] for a in ("ckb", "usdi", "usd", "usdt") if entry.get(a)}
    refs = []
    for ref in entry["refs"]:
        key = ref["topic_id"]
        if key not in topics:
            topic = source_talk.collect(fetch, key)
            topics[key] = {} if topic["issues"] else {
                post["post_number"]: post for post in topic["post_stream"]["posts"]
                if not source_talk.restricted(post)}
        post = topics[key].get(ref["floor"])
        state = "资料缺失" if not post else "存在冲突"
        if (post and str(post["id"]) == ref["post_id"]
                and storage.checksum(post["cooked"]) == ref["digest"]
                and storage.checksum(post["username"]) == ref["author_digest"]):
            state = "已核实"
        refs.append(dict(ref, status=state))
    states = Counter(r["status"] for r in refs)
    if states["存在冲突"] or entry["conflict"]:
        state = "存在冲突"
    elif states["资料缺失"] or not refs or not amounts:
        state = "资料缺失"
    else:
        state = "已核实"
    return dict(status=state, amounts=amounts if state == "已核实" else None, refs=refs)


def purpose(external, annotation, note, unresolved):
    """Manual exchange labels describe intent. Only the received amount is observable."""
    if unresolved:
        return "归属待核", True
    if not external:
        return "按链上方向分类", False
    if annotation:
        return "人工说明，未独立核实", False
    if not note.strip() or re.search(
            r"待核|待确认|未知|不明|未确认|pending|unconfirmed|to be confirmed|unknown|tbc", note, re.I):
        return "用途不明", True
    return "仅有原表备注", True


def format_amounts(values):
    return " + ".join(f"{value} {unit.upper()}" for unit, value in values.items()) if values else None
