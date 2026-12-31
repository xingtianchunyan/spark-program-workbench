"""Read-only Discourse discovery. fetch(url) owns archiving and offline replay.

No board/ledger seeds, browser credentials, database writes, or dynamic hosts.
Search hits and hyperlinks are candidates, never grants or ownership evidence.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from spark_web import chain, ledger_proof
from spark_web.forum import TALK_ORIGIN, TALK_TOPIC_PATH

TAGS = ("Spark-Program", "Submitted", "Pending", "In-Progress", "Rejection", "Completion", "Closure")
QUERIES = ("Spark", "星火计划")
_CATEGORY = "/c/daos-funding/spark-program/77.json"


def _id(value):
    return type(value) is int and 0 < value < 10**15


def _reason(error):
    # Do not copy arbitrary transport exceptions, URLs or response bodies.
    text = str(error)
    if re.fullmatch(r"HTTP [1-5][0-9]{2}", text) or text in (
            "missing offline response", "transport failure", "transport or size limit",
            "invalid JSON", "evidence digest mismatch"):
        return {"reason": text}
    return {}


def _listing(data, page):
    listing = data["topic_list"]
    topics = listing["topics"]
    if not isinstance(topics, list):
        raise ValueError
    ids = [row["id"] for row in topics]
    if not all(map(_id, ids)) or len(set(ids)) != len(ids):
        raise ValueError
    # Use only the next page number. Never forward arbitrary URLs or parameters.
    next_url = listing.get("more_topics_url")
    if next_url and parse_qs(urlsplit(next_url).query).get("page") != [str(page)]:
        raise ValueError
    return ids, bool(next_url)


def _search(data, term):
    group = data["grouped_search_result"]
    if group.get("error") or group.get("term") != term:
        raise ValueError
    hits = group["post_ids"]
    posts = data["posts"]
    topics = [item["id"] for item in data["topics"]]
    if (not isinstance(hits, list) or not isinstance(posts, list)
            or not all(map(_id, hits + topics))
            or len(hits) != len(set(hits)) or len(hits) != len(posts)
            or {p["id"] for p in posts} != set(hits)
            or not all(_id(p["topic_id"]) and _id(p["id"]) for p in posts)
            or {p["topic_id"] for p in posts} != set(topics)):
        raise ValueError
    return hits, bool(group.get("more_full_page_results") or group.get("more_posts"))


def discover(fetch, *, max_pages=100, tags=TAGS, queries=QUERIES):
    """Union all listing channels, retaining the origin and any incomplete page."""
    if not _id(max_pages):
        raise ValueError("max_pages must be positive")
    sources = [("category:77", _CATEGORY, None)]
    sources += [(f"tag:{tag}", f"/tag/{quote(tag, safe='')}.json", None) for tag in tags]
    sources += [(f"search:{term}", "/search.json?q=" + quote(term, safe=""), term) for term in queries]
    topics, pages, bounds, issues = {}, {}, {}, []
    for source, path, term in sources:
        seen = set()
        pages[source] = 0
        for page in range(1, max_pages + 1):
            suffix = "" if page == 1 else (f"&page={page}" if term else f"?page={page-1}")
            try:
                data = fetch(TALK_ORIGIN + path + suffix)
                keys, more = _search(data, term) if term else _listing(data, page)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                issues.append(dict(code="invalid_page", source=source, page=page, **_reason(exc)))
                break
            if (not keys and more) or (keys and seen.issuperset(keys)):
                issues.append(dict(code="repeated_or_empty_page", source=source, page=page))
                break
            if seen.intersection(keys):
                issues.append(dict(code="overlapping_page", source=source, page=page))
            seen.update(keys)
            pages[source] = page
            for row in (data["topics"] if term else data["topic_list"]["topics"]):
                tid = str(row["id"])
                origins = topics.setdefault(tid, [])
                if source not in origins:
                    origins.append(source)
                current = bounds.setdefault(tid, dict(posts_count=0, highest_post_number=0, hits=[]))
                for name in ("posts_count", "highest_post_number"):
                    if _id(row.get(name)):
                        current[name] = max(current[name], row[name])
            if term:
                for hit in data["posts"]:
                    target = bounds[str(hit["topic_id"])]["hits"]
                    if hit["id"] not in target:
                        target.append(hit["id"])
            if not more:
                break
        else:
            issues.append(dict(code="page_limit", source=source, page=page+1))
    return dict(topics=topics, pages=pages, bounds=bounds, issues=issues)


def listing_issues(discovery, topics):
    """A complete topic window may still be older than a listing or search hit."""
    issues = []
    for key in sorted(discovery["topics"], key=int):
        topic = topics.get(key)
        bound = discovery.get("bounds", {}).get(key)
        if not topic or not bound or str(topic.get("id")) != key:
            issues.append(dict(code="no_listing_comparison", topic=key))
            continue
        if topic.get("issues"):
            continue  # Already marked incomplete by collect().
        posts = topic["post_stream"]["posts"]
        observed = dict(posts_count=topic["posts_count"], highest_post_number=topic["highest_post_number"])
        # The public floor number can exceed the count. A lower listing is
        # expected when a new post arrives after enumeration or floors are sparse.
        for field, value in observed.items():
            if value < bound[field]:
                issues.append(dict(code="stale_topic", topic=key, field=field,
                                   expected=bound[field], observed=value))
        absent = set(bound["hits"]).difference(p["id"] for p in posts)
        if absent:
            issues.append(dict(code="missing_search_hit", topic=key, ids=sorted(absent)))
    return issues


def restricted(post):
    return bool(post.get("hidden") or post.get("deleted_at") or post.get("user_deleted")
                or post.get("post_type", 1) != 1)


def collect(fetch, topic_id):
    """Complete the initial page against the public stream IDs, never floor count."""
    key = str(topic_id)
    if not re.fullmatch(r"[1-9][0-9]{0,14}", key):
        raise ValueError("invalid Talk ID")
    base = TALK_ORIGIN + "/t/" + key
    issues, by_id, floors = [], {}, {}

    def issue(code, **details):
        issues.append(dict(code=code, topic=key, **details))

    try:
        data = fetch(base + ".json")
        if (not _id(data["id"]) or data["id"] != int(key) or data.get("visible") is False
                or data.get("deleted_at") or data.get("archetype") == "private_message"):
            raise ValueError
        stream = data["post_stream"]
        index = stream["stream"]
        if (not isinstance(index, list) or not index or not all(map(_id, index))
                or len(set(index)) != len(index)):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        issue("invalid_topic_or_index", **_reason(exc))
        return dict(id=int(key), issues=issues, post_stream=dict(posts=[], stream=[]))
    expected = set(index)
    version = ("user_id", "username", "post_number", "version", "updated_at", "cooked",
               "hidden", "deleted_at", "user_deleted", "post_type")

    def merge(rows):
        if not isinstance(rows, list):
            issue("invalid_posts")
            return
        batch = set()
        for row in rows:
            if not isinstance(row, dict):
                issue("invalid_post")
                continue
            pid, floor = row.get("id"), row.get("post_number")
            if (not _id(pid) or not _id(floor) or row.get("topic_id") != int(key)
                    or pid not in expected or pid in batch):
                issue("unexpected_post")
                continue
            batch.add(pid)
            if pid in by_id:
                if any(row.get(k) != by_id[pid].get(k) for k in version):
                    issue("version_conflict", ids=[pid])
                continue
            if floor in floors:
                issue("duplicate_floor", ids=[floors[floor], pid])
                continue
            floors[floor] = pid
            by_id[pid] = row
            if not restricted(row) and not all(
                    isinstance(row.get(k), str) and row[k].strip() for k in ("username", "cooked")):
                issue("empty_public_post", ids=[pid])

    merge(stream.get("posts"))
    missing = [pid for pid in index if pid not in by_id]
    for offset in range(0, len(missing), 20):
        chunk = missing[offset:offset+20]
        query = urlencode({"post_ids[]": chunk}, doseq=True)
        try:
            batch = fetch(base + "/posts.json?" + query)
            merge(batch["post_stream"]["posts"])
        except (ValueError, KeyError, TypeError):
            # Some public responses expose only /t/<id>/<floor> windows.
            continue
    highest = data.get("highest_post_number")
    if _id(highest) and len(by_id) < len(index):
        # Bound fallback requests by stream size, not an untrusted floor number.
        for i in range(1 + len(index)//15):
            floor = max(1, highest - 15*i)
            try:
                window = fetch(f"{base}/{floor}.json")
                if window["id"] != int(key) or window["post_stream"]["stream"] != index:
                    issue("changed_index")
                    break
                merge(window["post_stream"]["posts"])
            except (ValueError, KeyError, TypeError):
                continue
            if len(by_id) == len(index) or floor == 1:
                break
    if expected.difference(by_id):
        issue("missing_posts", ids=sorted(expected.difference(by_id)))
    posts = [by_id[pid] for pid in index if pid in by_id]
    counts = {len(index), sum(row.get("post_type") != 3 for row in posts)}
    if (not _id(highest) or not _id(data.get("posts_count")) or data["posts_count"] not in counts
            or 1 not in floors or max(floors) != highest
            or [p["post_number"] for p in posts] != sorted(floors)):
        issue("count_or_order_mismatch")
    return {**data, "post_stream": {**stream, "posts": posts}, "issues": issues}


class _References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = set()

    def add(self, url):
        if not isinstance(url, str):
            return
        try:
            parts = urlsplit(url)
        except ValueError:
            return
        if (parts.scheme not in ("", "http", "https")
                or parts.netloc.lower() not in ("", "talk.nervos.org")):
            return
        match = re.fullmatch(TALK_TOPIC_PATH + r"(?:/[0-9]+)?/?", parts.path)
        if match and re.fullmatch(r"[1-9][0-9]{0,14}", match["topic"]):
            self.found.add(match["topic"])

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.add(dict(attrs).get("href"))
        if tag == "aside":
            quoted = dict(attrs).get("data-topic")
            if quoted and re.fullmatch(r"[1-9][0-9]{0,14}", quoted):
                self.found.add(quoted)


def links(topic):
    """Links from public text and Discourse backlinks, excluding recommendations."""
    parser = _References()
    for row in topic["post_stream"]["posts"]:
        if restricted(row):
            continue
        entries = row.get("link_counts")
        for item in entries if isinstance(entries, list) else ():
            if isinstance(item, dict):
                parser.add(item.get("url"))
        body = row.get("cooked")
        if isinstance(body, str):
            parser.feed(body)
            parser.close()
            parser.reset()
    parser.found.discard(str(topic["id"]))
    return parser.found


class _MarkdownSides(HTMLParser):
    """Discourse splits edited words over <del>/<ins> inside paired table cells."""

    def __init__(self):
        super().__init__()
        self.sides = {"before": [], "after": []}
        self.side = None

    def handle_starttag(self, tag, attrs):
        if tag == "td":
            flags = (dict(attrs).get("class") or "").split()
            if ("--previous" in flags) == ("--current" in flags):
                raise ValueError("invalid diff cell")
            self.side = "before" if "--previous" in flags else "after"
            self.sides[self.side].append("\n")
        elif tag not in ("del", "ins", "tr", "table"):
            raise ValueError("unsupported markup in plain text diff")

    def handle_endtag(self, tag):
        if tag == "td":
            self.side = None

    def handle_data(self, data):
        if self.side:
            self.sides[self.side].append(data)


def _address_hashes(diff):
    """A historical *mention*, including quotations, never proof of ownership."""
    table = (diff.get("body_changes") or {}).get("side_by_side_markdown")
    if not table or not isinstance(table, str):
        return None
    parser = _MarkdownSides()
    try:
        parser.feed(table)
        parser.close()
    except ValueError:
        return None
    if not all(parser.sides.values()) or parser.side is not None:
        return None
    result = {}
    for label, chunks in parser.sides.items():
        text = "".join(chunks)
        addresses = {a.lower() for a in re.findall(r"\b0x[0-9a-fA-F]{40}\b", text)}
        for address in set(chain.ADDRESS_RE.findall(text)):
            if address.startswith("ckb1") and len(address) <= 512:
                try:
                    addresses.add(ledger_proof.canonical_address("mainnet", address))
                except (chain.ChainError, ValueError):
                    continue
        result[label] = sorted(sha256(addr.encode("ascii")).hexdigest() for addr in addresses)
    return result


def _revision_chain(fetch, post):
    """Walk backwards, without inferring or requesting skipped (hidden) versions."""
    pid, latest = post["id"], post["version"]
    ref = dict(topic=str(post["topic_id"]), post_id=pid, floor=post["post_number"])
    items, issues = [], []

    def stop(code, version, **details):
        issues.append(dict(**ref, code=code, version=version, remaining=version-1, **details))

    if post.get("can_view_edit_history") is not True:
        stop("restricted_history", latest)
    elif latest > 501:
        stop("revision_limit", latest)
    else:
        recent = None
        for n in range(latest, 1, -1):
            url = f"{TALK_ORIGIN}/posts/{pid}/revisions/{n}.json"
            try:
                diff = fetch(url)
            except ValueError as exc:
                stop("restricted_history" if str(exc) in ("HTTP 401", "HTTP 403")
                     else "revision_unavailable", n, **_reason(exc))
                break
            try:
                if diff["current_hidden"] is not False or diff["previous_hidden"] is not False:
                    stop("hidden_revision", n)
                    break
                if (diff["post_id"] != pid or diff["first_revision"] != 2
                        or diff["last_revision"] != latest or diff["version_count"] != latest
                        or diff["current_revision"] != n or diff["current_version"] != n
                        or diff["previous_revision"] != (n-1 if n > 2 else None)
                        or diff["next_revision"] != (n+1 if n < latest else None)):
                    stop("revision_chain_mismatch", n)
                    break
                at = datetime.fromisoformat(diff["created_at"].replace("Z", "+00:00"))
                changes = {k: diff[k] for k in ("body_changes", "title_changes", "tags_changes")
                           if diff.get(k)}
                if (not at.tzinfo or (recent is not None and at > recent)
                        or not isinstance(diff["username"], str) or not diff["username"]):
                    raise ValueError
                recent = at
                # A valid version link and HTTP 200 can still have no usable diff.
                if diff.get("diff_error"):
                    issues.append(dict(**ref, code="revision_diff_unavailable", version=n,
                                       url=url, edited_at=diff["created_at"], remaining=1,
                                       available_fields=sorted(changes)))
                    continue
                if not changes or not all(isinstance(v, dict) for v in changes.values()):
                    raise ValueError
                raw = json.dumps(changes, sort_keys=True, separators=(",", ":")).encode()
                items.append(dict(**ref, url=url, version=n, edited_at=diff["created_at"],
                                  editor=diff["username"], fields=sorted(changes),
                                  changes_sha256=sha256(raw).hexdigest(),
                                  address_hashes=_address_hashes(diff)))
            except (KeyError, ValueError, AttributeError, TypeError):
                stop("invalid_revision", n)
                break
    return items, issues


def revisions(fetch, topics, *, workers=4):
    """Index public version diffs independently from current visible post counts."""
    edited, items, issues = [], [], []
    for key in sorted(topics, key=lambda x: int(x)):
        topic = topics[key]
        if topic.get("issues") or str(topic.get("id")) != str(key):
            issues.append(dict(topic=str(key), code="incomplete_topic"))
            continue
        for p in topic["post_stream"]["posts"]:
            if restricted(p):
                continue
            if (not all(_id(p.get(k)) for k in ("id", "version", "topic_id", "post_number"))
                    or str(p["topic_id"]) != str(key)):
                issues.append(dict(topic=str(key), code="invalid_revision_metadata"))
            elif p["version"] > 1:
                edited.append(p)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for entries, gaps in pool.map(lambda post: _revision_chain(fetch, post), edited):
            items.extend(entries)
            issues.extend(gaps)
    expected = sum(p["version"] - 1 for p in edited)
    unavailable = sum(issue["code"] == "revision_diff_unavailable" for issue in issues)
    return dict(topics=len(topics), edited_posts=len(edited), expected=expected,
                located=len(items)+unavailable, checked=len(items), missing=expected-len(items),
                items=items, issues=issues)
