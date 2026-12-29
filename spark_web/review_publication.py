"""Link reviewed drafts to public Nervos Talk replies without using an AI model."""

import html
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from . import payment_edits
from .forum import TALK_ORIGIN, _request_json, clean_html
from .meeting_agenda import week_start
from .storage import ReviewConflict, _review_revision

MATCH_THRESHOLD = 0.60
_REPLY_PATH = re.compile(r"/t/(?:[^/]+/)?([1-9][0-9]{0,14})/([1-9][0-9]{0,8})")
_TOPIC_PATH = re.compile(r"/t/(?:[^/]+/)?([1-9][0-9]{0,14})")


def reply_url(topic_id, floor):
    return f"{TALK_ORIGIN}/t/{topic_id}/{floor}"


def reply_coordinates(value):
    url = urlsplit(value.strip())
    if url.scheme != "https" or url.netloc.lower() != "talk.nervos.org":
        raise ValueError("请粘贴 Nervos Talk 回帖的 HTTPS 链接")
    path = url.path.rstrip("/")
    if url.fragment.isascii() and url.fragment.isdecimal():
        match = _TOPIC_PATH.fullmatch(path)
        if match and 1 < int(url.fragment) <= 999_999_999:
            return match[1], int(url.fragment)
    match = _REPLY_PATH.fullmatch(path)
    if not match or int(match[2]) < 2:
        raise ValueError("链接需要指向具体回帖楼层")
    return match[1], int(match[2])


def _public_reply(post, topic_id):
    return (isinstance(post, dict) and str(post.get("topic_id", topic_id)) == str(topic_id)
            and type(post.get("post_number")) is int and post["post_number"] >= 2
            and re.fullmatch(r"[1-9][0-9]{0,17}", str(post.get("id", "")))
            and post.get("post_type", 1) == 1
            and not (post.get("hidden") or post.get("deleted_at") or post.get("user_deleted")))


def _post_metadata(post, topic_id):
    # Resolve evidence on the server, including a cooked link's actual target
    # even when its visible label contains a different transaction hash.
    text = post.get("raw")
    if not text:
        cooked = re.sub(r"(?is)<blockquote\b[^>]*>.*?</blockquote>", "", post.get("cooked") or "")
        linked = re.sub(r"""(?is)<a\b[^>]*?\bhref\s*=\s*["']([^"']*)["'][^>]*>(.*?)</a>""",
                        r"[\2](\1)", cooked)
        text = clean_html(linked)
    return {"id": int(post["id"]), "post_number": int(post["post_number"]),
            "_payment_fields": payment_edits.fields(text),
            "url": reply_url(topic_id, post["post_number"]), "created_at": post.get("created_at")}


def resolve_reply(url, expected_topic):
    topic_id, floor = reply_coordinates(url)
    if topic_id != expected_topic:
        raise ValueError("该回帖与当前草稿不属于同一个论坛主题")
    window = _request_json(f"{TALK_ORIGIN}/t/{topic_id}/{floor}.json", timeout=12)
    if str(window.get("id")) != topic_id:
        raise ValueError("论坛返回的主题与预期不一致")
    for post in window.get("post_stream", {}).get("posts", []):
        if _public_reply(post, topic_id) and post["post_number"] == floor:
            from . import liaison_corpus
            liaison_corpus.ingest(topic_id, [post], known=True)
            return _post_metadata(post, topic_id)
    raise ValueError("论坛中找不到这个回帖楼层")


def _tokens(text):
    text = re.sub(r"(?ms)^\[quote(?:=[^\]]*)?\].*?\[/quote\]", "", text)
    text = re.sub(r"(?m)^\s*>.*$", "", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"[\u3400-\u9fff]|[^\W_\u3400-\u9fff]+", text)


def _post_tokens(post):
    if post.get("raw"):
        return _tokens(post["raw"])
    cooked = re.sub(r"(?is)<blockquote\b[^>]*>.*?</blockquote>", "", post.get("cooked") or "")
    return _tokens(clean_html(cooked))


def _evidence_text(post):
    """Keep amounts, signs, punctuation, quotes, case and actual link targets.

    Only undo unambiguous presentation markup. A quote, strikethrough, image
    or other markup we cannot faithfully round-trip needs a human check.
    The fuzzy token stream is for discovery only.
    """
    raw, cooked = post.get("raw"), post.get("cooked")
    if not cooked:
        return raw or ""
    linked = re.sub(r"""(?is)<a\s+href=(["'])([^"'<>]+)\1\s*>([^<>]*)</a>""", r"[\3](\2)", cooked)
    text = re.sub(r"(?i)</?p>|<br\s*/?>", "\n", linked)
    if "<" in text:
        return ""
    text = html.unescape(text)
    if raw and raw.split() != text.split():
        return ""
    return raw or text


def _similarity(draft, reply):
    length = max(len(draft), len(reply))
    if not length:
        return 0.0
    if draft == reply:
        return 1.0
    if min(len(draft), len(reply)) < 8:
        return 0.0
    if sum((Counter(draft) & Counter(reply)).values()) / length < MATCH_THRESHOLD:
        return 0.0
    return sum(block.size for block in SequenceMatcher(None, draft, reply, autojunk=False)
               .get_matching_blocks()) / length


def scan_publications(store, topic_loader, authors):
    drafts_by_topic = defaultdict(list)
    for draft in store.publication_drafts():
        if re.fullmatch(r"[1-9][0-9]{0,14}", draft["topic_id"]):
            drafts_by_topic[draft["topic_id"]].append(draft)
    used_ids = {row["published_post_id"] for row in store.review_drafts("published")}
    authors = {author.casefold() for author in authors if author}
    stats = {"topics": len(drafts_by_topic), "matched": 0, "failed_topics": 0}
    for topic_id, drafts in drafts_by_topic.items():
        try:
            topic = topic_loader(topic_id)
            if str(topic.get("id")) != topic_id or topic.get("_fetch_incomplete") or topic.get("_fetch_error"):
                raise ValueError("论坛主题读取不完整")
            posts = []
            history = Counter()
            for post in topic.get("post_stream", {}).get("posts", []):
                if (not _public_reply(post, topic_id)
                        or (post.get("username") or "").casefold() not in authors):
                    continue
                # Count repeated wording before removing earlier weeks and
                # already-linked replies. A repeated template alone is ambiguous.
                tokens = _post_tokens(post)
                history[tuple(tokens)] += 1
                if post["id"] in used_ids or not post.get("created_at"):
                    continue
                posts.append((_post_metadata(post, topic_id), tokens, week_start(post["created_at"]),
                              _evidence_text(post)))
        except (OSError, ValueError, RuntimeError, KeyError):
            stats["failed_topics"] += 1
            continue
        candidates = defaultdict(list)
        post_matches = Counter()
        exact = set()
        versions = {draft["id"]: _review_revision(draft) for draft in drafts}
        for draft in drafts:
            tokens = _tokens(draft["draft_content"])
            for post, reply, post_week, evidence in posts:
                if post_week < draft["reply_week"] or post["id"] == draft["ignored_publication_id"]:
                    continue
                score = _similarity(tokens, reply)
                if score >= MATCH_THRESHOLD:
                    candidates[draft["id"]].append({**post, "similarity": round(score, 3)})
                    post_matches[post["id"]] += 1
                    if (len(tokens) >= 8 and history[tuple(reply)] == 1
                            and draft["draft_content"].split() == evidence.split()):
                        exact.add((draft["id"], post["id"]))
        for draft in drafts:
            matches = sorted(candidates[draft["id"]], key=lambda post: -post["similarity"])
            revision = versions[draft["id"]]
            if (draft["explicitly_reviewed"] and len(matches) == 1 and post_matches[matches[0]["id"]] == 1
                    and (draft["id"], matches[0]["id"]) in exact):
                try:
                    store.set_draft_publication(draft["id"], revision, "scheduler", matches[0],
                                                automatic=True, scan_versions=versions)
                    stats["matched"] += 1
                    continue
                except (KeyError, ReviewConflict):  # Archived or changed while Talk was being fetched.
                    pass
            # Only ordinary public metadata belongs in the candidate snapshot.
            for match in matches:
                match.pop("_payment_fields", None)
            store.save_publication_candidates(draft["id"], revision, matches[:5])
    return stats
