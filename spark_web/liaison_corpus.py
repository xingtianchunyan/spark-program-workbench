"""Local, wording-only index of public Spark replies by the liaison.

The shipped floor index is not a collection of full texts. Only verified template
sources with an unambiguous outcome are usable before analysis. New observations
store closed-vocabulary signals; no text from a forum page is a prompt fragment.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from . import config, forum
from .liaison_patterns import PATTERNS

_AUTHOR = "xingtianchunyan"
_PERSONAS = Path(__file__).with_name("personas")
_WRITE = threading.Lock()
_SYNC = threading.Lock()
_PAGES = 5
_PAUSE = 0.45
_BUDGET = 12
# Confirmed among the curated source floors; the template combines both outcomes.
_CONDITIONAL = {"11308/9", "11041/4"}


@lru_cache(maxsize=1)
def _seed():
    def read(name):
        return json.loads((_PERSONAS / name).read_text(encoding="utf-8"))

    index = read("reply_corpus_index.json")["by_author"][_AUTHOR]
    exclude = {item.split("/")[0] for item in index.get("program_discussion", [])}
    cases = defaultdict(set)
    for case in read("reply_templates.json"):
        if case["author"] != _AUTHOR or case.get("kind", "reply") != "reply":
            continue
        for item in case["sources"]:
            key = f"{item['topic_id']}/{item['floor']}"
            matter = case["matter"]
            for outcome in case["outcomes"]:
                if matter == "completion" and outcome == "approved":
                    outcome = "completed"
                if matter == "payment" and outcome == "approved":
                    # Only executed payments are eligible for a receipt notice.
                    continue
                cases[key].add((matter, outcome))
    keys = {key for entries in index.values() for key in entries} | cases.keys()
    keys = {key for key in keys if key.split("/")[0] not in exclude}
    # A template defines the range of possible outcomes, not what actually
    # happened in each cited reply. Only curated floors can narrow that range.
    for key, pattern in PATTERNS.items():
        if key in keys:
            cases[key] = {(pattern.matter, pattern.outcome)}
    return keys, cases, exclude


def _path():
    return config.DATA_DIR / ".runtime" / "liaison_corpus.json"


def _load():
    try:
        state = json.loads(_path().read_text(encoding="utf-8"))
        rows = state["rows"]
        if not isinstance(state.get("offset", 0), int) or state.get("offset", 0) < 0:
            raise ValueError
        if not isinstance(rows, dict) or not all(
                re.fullmatch(r"[1-9]\d{0,14}/[1-9]\d{0,8}", key)
                and (row is None or (isinstance(row, list) and all(isinstance(f, str) for f in row)))
                for key, row in rows.items()):
            raise ValueError
        return state
    except FileNotFoundError:
        return {"rows": {}}
    except (KeyError, TypeError, OSError, ValueError):
        return {"rows": {}, "unreadable": True}


def _save(state):
    if state.get("unreadable"):
        raise ValueError("历史措辞索引读取失败")
    state["updated"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _counts(state):
    rows = state["rows"]
    keys = _seed()[0] | rows.keys()
    return {"indexed": sum(rows.get(key, []) is not None for key in keys),
            "analyzed": sum(bool(row) for row in rows.values()),
            "partial": sum("excerpt" in row for row in rows.values() if row),
            "more": state.get("more", True), "updated": state.get("updated", "")}


def status():
    return _counts(_load())


# Only literal labels from these rules are saved. A mixed decision is never
# treated as a precedent for a single outcome.
_SIGNALS = {
    "pleased": r"we are pleased to inform|很高兴通知",
    "glad": r"(?:i[’']m|we[’']re) glad to share",
    "thanks": r"thank(?: you|s) for|感谢",
    "condition": r"conditionally approved|conditional approval|approved.{0,160}subject to|approved under the following condition|"
                 r"subject to (?:the )?(?:following|these) conditions|有条件(?:批准|通过)",
    "items": r"(?:^|\n)\s*(?:[-*]|\d+[.)、])\s",
    "ask": r"please (?:provide|share|confirm|let us know)|请(?:提供|确认|告知)",
}
_MATTERS = {
    "completion": r"project completion|completion (?:request|review|report)|for completion|结项",
    "closure": r"(?:clos(?:e|ing)|terminat\w*) (?:this|the) project|关停|终止项目",
    "payment": r"transaction hash|has been (?:paid|sent|disbursed)|已(?:支付|打款|发放)",
    "change": r"(?:request for a |scope |budget )change|extension request|预算调整|延期申请",
    "funding": r"funding request|payment request|installment|拨款申请|请款",
    "milestone": r"milestone|里程碑|验收",
    "application": r"proposal|application|立项|提案",
    "progress": r"weekly (?:report|update)|your (?:progress|update)|周报|进度",
}
_DECISIONS = {
    "approved": r"\bapproved\b|conditional approval|decided to approve|批准|通过立项|有条件通过",
    "rejected": r"\b(?:reject(?:ed|ion)?|declin(?:e|ed))\b|(?:not to|cannot|unable to|not) approve|拒绝|不予通过|不(?:予)?批准",
    "deferred": r"\b(?:pending|deferred)\b|待定|暂缓",
}


def _features(key, post):
    value = post.get("cooked") or post.get("raw") or post.get("excerpt")
    if not isinstance(value, str):
        return []
    # Remove quoted material before looking at any wording or outcome.
    text = value[:64000]
    for pattern in (r"<(aside|blockquote|pre|code)\b[^>]*>.*?(?:</\1>|$)",
                    r"\[quote[^\]]*\].*?(?:\[/quote\]|$)", r"(?m)^[ \t]*>[^\n]*"):
        text = re.sub(pattern, " ", text, flags=re.I | re.S)
    if re.search(r"</(?:aside|blockquote)>|\[/quote\]", text, re.I):
        # Unbalanced/nested quotes can leave an unattributed tail. Skip the floor.
        return []
    body = forum.clean_html(text)
    body = re.sub(r"(?m)^[ \t]*>[^\n]*", " ", body).strip()
    if not body:
        return []
    features = {name for name, pattern in _SIGNALS.items() if re.search(pattern, body, re.I)}
    chinese = len(re.findall(r"[一-鿿]", body))
    english = len(re.findall("[A-Za-z]+", body))
    if chinese or english:
        features.add("zh" if chinese > english else "en")
    if re.search(r"<(?:ul|ol)\b", text, re.I):
        features.add("items")
    if not (post.get("raw") or post.get("cooked")):
        features.add("excerpt")
    elif len(body) < 500:
        features.add("short")
    intro = body[:550]
    routes = _seed()[1].get(key, set())
    matter = next((m for m, pattern in _MATTERS.items() if re.search(pattern, intro, re.I)), "")
    if len({m for m, _ in routes}) == 1:
        matter = next(iter(routes))[0]
    elif not re.search(r"for completion|payment request|funding request|milestone (?:request|payment)|结项", intro, re.I):
        if re.search(r"approv(?:ed|e)\b.{0,150}\bproposal|\bproposal\b.{0,60}has been approved|通过立项|批准.{0,30}立项",
                     intro, re.I | re.S):
            matter = "application"
    # A common Pending explanation explicitly negates rejection.
    verdict = re.sub(r"\bnot (?:a )?rejection\b|并?不是拒绝", "", intro, flags=re.I)
    outcomes = {name for name, pattern in _DECISIONS.items() if re.search(pattern, verdict, re.I)}
    if re.search(r"not approved|不(?:予)?批准", intro, re.I):
        outcomes.discard("approved")
    if not outcomes:
        if len(routes) == 1:
            outcomes.add(next(iter(routes))[1])
        elif matter in ("progress", "milestone") and "ask" in features:
            outcomes.add("follow_up")
        elif matter == "payment":
            outcomes.add("confirmed")
        elif matter == "closure":
            outcomes.add("closed")
    if len(outcomes) > 1:
        features.add("mixed")
    if len(outcomes) == 1 and matter:
        outcome = outcomes.pop()
        if matter == "completion" and outcome == "approved":
            outcome = "completed"
        features.add(f"{matter}:{outcome}")
    if key in _CONDITIONAL and "application:approved" in features:
        features.add("condition")
    return sorted(features or {"other"})


def _coordinate(topic, floor):
    if re.fullmatch(r"[1-9][0-9]{0,14}", topic) and re.fullmatch(r"[1-9][0-9]{0,8}", floor) and floor != "1":
        return topic + "/" + floor
    return ""


def _merge(rows, posts, known, topic="", category_id=None):
    seeds, _, excluded = _seed()
    allowed = {k.partition("/")[0] for k in seeds | rows.keys()} | known
    first = ""
    changed = False
    for post in posts:
        if not isinstance(post, dict):
            continue
        tid = str(post.get("topic_id", topic))
        key = _coordinate(tid, str(post.get("post_number", "")))
        if not key or (topic and topic != tid) or tid in excluded:
            continue
        if tid not in allowed and str(post.get("category_id") or category_id) != "77":
            continue
        author = post.get("username") or post.get("acting_username")
        if (str(author).casefold() != _AUTHOR or str(post.get("acting_username", author)).casefold() != _AUTHOR
                or str(post.get("action_type", 5)) != "5" or post.get("archetype") == "private_message"
                or post.get("is_private_message")
                or str(post.get("post_type") or 1) not in {"1", "regular"}):
            continue
        first = first or key
        if any(post.get(k) not in (None, False, "false", "", "0") for k in ("deleted", "deleted_at", "hidden")):
            if key not in seeds and key not in rows:
                continue
            row = None
        else:
            row = _features(key, post)
            if not row or ("excerpt" in row and key in rows and "excerpt" not in (rows[key] or [])):
                continue
        if rows.get(key) != row or key not in rows:
            rows[key] = row
            changed = True
    return first, changed


def ingest(topic_id, posts, *, category_id=None, known=False):
    """Use only a caller's existing Talk response. Never fetch or block a draft on IO failures."""
    topic = str(topic_id)
    if not re.fullmatch(r"[1-9][0-9]{0,14}", topic):
        return
    try:
        with _WRITE:
            state = _load()
            _, changed = _merge(state["rows"], posts, {topic} if known else set(), topic, category_id)
            if changed:
                _save(state)
    except (OSError, TypeError, ValueError):
        return


def sync(topic_ids=()):
    """Manually page through Discourse's public posts feed. Commit each page independently."""
    if not _SYNC.acquire(blocking=False):
        return dict(status(), message="正在同步，请稍后刷新。")
    try:
        deadline = time.monotonic() + _BUDGET
        known = set(map(str, topic_ids))
        for page in range(_PAGES):
            if page:
                time.sleep(_PAUSE)
            remaining = int(deadline - time.monotonic())
            if remaining < 1:
                break
            offset = int(_load().get("offset", 0))
            url = f"{forum.TALK_ORIGIN}/user_actions.json?username={_AUTHOR}&filter=5&offset={offset}"
            posts = forum._request_json(url, timeout=min(5, remaining))["user_actions"]
            if not isinstance(posts, list) or not all(isinstance(p, dict) for p in posts):
                raise ValueError
            with _WRITE:
                state = _load()
                head, _ = _merge(state["rows"], posts, known)
                anchor = state.get("anchor")
                complete = not posts or any(anchor == f"{p.get('topic_id')}/{p.get('post_number')}" for p in posts)
                if head and not state.get("next_anchor"):
                    state["next_anchor"] = head
                if complete:
                    state["anchor"] = state.pop("next_anchor", anchor)
                state.update(more=not complete, offset=0 if complete else offset + len(posts))
                _save(state)
            if complete:
                return dict(status(), message="已同步公开回帖。")
        return dict(status(), message="已保存本批结果，点击继续补录较早的公开回帖。")
    except (KeyError, OSError, ValueError, TypeError, RuntimeError):
        return dict(status(), message="同步未完成，已保留原索引和进度，请稍后重试。")
    finally:
        _SYNC.release()


def reference(matter, outcome, topic_id, conditional=False, language="en", decision=""):
    """Return bounded, editorial wording cues, never forum prose or same-topic facts."""
    if isinstance(matter, (tuple, list)):
        # Execution can also include an installment. Its terms are rendered
        # separately, so match only the main substantive part of the reply.
        subjects = set(matter)
        if len(subjects) > 1:
            subjects.discard("funding")
        matter = next(iter(subjects)) if len(subjects) == 1 else ""
    if matter == "completion" and outcome == "approved":
        outcome = "completed"
    if outcome == "closed" and matter in ("completion", "milestone", "progress"):
        # The recorded request retains its original review scene, even when
        # the committee's action was to close the project.
        matter = "closure"
    language = "zh" if language == "zh" else "en"
    state = _load()
    rows = state["rows"]
    _, cases, _ = _seed()
    prefix = f"{topic_id}/"
    route = f"{matter}:{outcome}"
    matches = []
    # The full and partial settlement outcomes share an ID. There is no
    # verified partial example yet, so don't borrow full acceptance wording.
    candidates = () if decision == "部分通过并结项" else cases.keys() | rows.keys()
    for key in candidates:
        row = rows.get(key, [])
        if key.startswith(prefix) or row is None or "mixed" in row:
            continue
        pattern = PATTERNS.get(key)
        if pattern and (pattern.matter, pattern.outcome) != (matter, outcome):
            pattern = None
        # An observed change takes priority over the shipped mapping. Older
        # signal-only rows carry no reliable decision, so never guess one.
        if row:
            if route not in row:
                continue
        elif cases.get(key) != {(matter, outcome)}:
            continue
        if matter == "application" and outcome == "approved":
            if bool(conditional) != ("condition" in row or key in _CONDITIONAL):
                continue
        if decision and matter == "progress" and (not pattern or pattern.decision != decision):
            # A generic follow_up signal alone cannot distinguish a reminder,
            # an answer and a note of encouragement.
            continue
        native = pattern.language in ("both", language) if pattern else language in row
        # Prefer same-language, fully observed or hand-reviewed examples.
        # Stable coordinates break ties. A local excerpt cannot outrank a
        # curated complete example simply by having a more recent topic ID.
        rank = (native, "excerpt" not in row, bool(row), bool(pattern), *map(int, key.split("/")))
        matches.append((rank, key, pattern))

    matches.sort(reverse=True)
    selected = matches[:3]
    if not any(pattern for _, _, pattern in selected):
        # An index of fresh signal-only rows should not crowd out every
        # reviewed wording example. The selected floors also drive attribution.
        reviewed = next((entry for entry in matches[3:] if entry[2]), None)
        if reviewed:
            selected[-1] = reviewed
    counts = Counter(f for _, key, _ in selected for f in rows.get(key, []))
    tips = []
    opening = ""
    if selected:
        tips.append("只借用 xingtian 公开回帖句式，事实和安排以本轮为准。")
        if matter == "application" and outcome == "approved":
            # The renderer owns the greeting and decision. Guide the scope only.
            opening = "glad" if counts["glad"] > counts["pleased"] else "pleased"
            if conditional:
                tips.append("以短句区分约定交付与范围调整，不展开背景。")
            else:
                tips.append("简述约定交付，避免复述提案。")
            if counts["ask"]:
                tips.append("用礼貌直接的第二人称。")
        elif counts["items"] > counts["short"]:
            tips.append("独立要点逐点列出，省去重复引言。")
        elif counts["short"] or counts["thanks"]:
            tips.append("简短礼貌，直入本轮事项，每段只说一件事。")
        if matter == "completion" and outcome == "deferred":
            tips.append("若记录了体验问题，先说具体哪一步有困难。建议有明确目的时再说明用意，未要求补材料时不要套用索要材料的问句。")
        examples = [getattr(pattern, language) for _, _, pattern in selected if pattern]
        if examples:
            tips.append("以下为脱敏句式，任选适用部分。方括号必须换成本次依据，缺对应依据时整句省略。"
                        "不要照抄示例、重述固定决定或借用其他项目的要求。")
            tips.extend(examples[:2])
    elif matter and outcome not in ("itemized", "unknown"):
        tips.append("本场景没有可用的同类措辞。只根据本轮材料自然回应，无依据的评价、问题和安排均省略。")
    sources = [dict(zip(("topic_id", "floor"), map(int, key.split("/")))) for _, key, _ in selected]
    return dict(_counts(state), guide="\n".join(tips), sources=sources, opening=opening,
                match="exact" if selected else "style_only" if tips else "none")
