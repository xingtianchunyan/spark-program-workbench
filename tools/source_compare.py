"""T22. Compare independent evidence with isolated snapshots, without rebinding projects.

Never use historical membership to choose what to fetch. Do not emit previous raw
values, contact details, identities, URLs, page contents, votes or comments.
Refs are zero-based paths into the caller's already fingerprinted immutable input.
"""
from collections import Counter, defaultdict
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

from spark_web import forum, history_query, history_store, ledger_import, project_tracking
from spark_web.storage import checksum
from tools.source_facts import _Body


def _text(value):
    return " ".join(str(value or "").split())


class _LegacyBody(HTMLParser):
    """Reproduce the old text projection including image/emoji titles. No network."""

    def __init__(self):
        super().__init__()
        self.out = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.out.append(dict(attrs).get("title") or "")
        if tag == "br":
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.out.append("\n")

    def handle_data(self, data):
        self.out.append(data)


def _difference(row, cooked):
    # Only classify differences after stable ID, author and version agree.
    # Never remove code delimiters to manufacture an exact match.
    parser = _LegacyBody()
    parser.feed(cooked)
    parser.close()
    current, old = _text("".join(parser.out)), _text(row.get("body"))
    if current == old:
        return "same_with_image_titles"
    if current.replace(" ", "") == old.replace(" ", ""):
        return "spacing_review"
    if row.get("html_literal_normalized"):
        if old.replace("＜", "<").replace("＞", ">") == current:
            return "angle_width_review"
        return "legacy_literal_review"
    return "text_or_normalization_differs"


def _near_url(old, observed):
    try:
        a, b = urlsplit(old), urlsplit(observed)
        if a.netloc != b.netloc or a.netloc != a.hostname or {a.scheme, b.scheme} - {"http", "https"}:
            return None
        if a._replace(scheme=b.scheme) == b and a.scheme != b.scheme:
            return "scheme_differs"
        if (a.hostname in {"github.com", "gitlab.com", "codeberg.org", "bitbucket.org"}
                and re.fullmatch(r"/[A-Za-z0-9._-]+/?", a.path) and a.scheme == b.scheme
                and b.path.startswith(a.path.rstrip("/") + "/") and b.path.strip("/").count("/") >= 1):
            return "account_subpath_only"
    except ValueError:
        return None


class _Comparison:
    def __init__(self, topics, analysis):
        self.records = defaultdict(list)
        self.issues = []
        self.posts, self.literal, self.public, self.cooked = {}, {}, set(), {}
        self.directory_keys = set()
        self.evidence = defaultdict(list)
        for fact in analysis["facts"]:
            t, n = fact["topic_id"], fact["floor"]
            self.evidence[t, fact["kind"]].append(fact)
            if fact["kind"] == "post":
                self.posts[t, n] = fact
        for t in sorted(topics):
            if (t, 1) not in self.posts:
                self.record("snapshots", t, "unusable_or_restricted_first")
                continue
            self.public.add(t)
            for p in topics[t]["post_stream"]["posts"]:
                n = p["post_number"]
                if (t, n) not in self.posts:
                    continue
                fact = self.posts[t, n]
                body = p.get("cooked") or p.get("raw")
                if fact["post_id"] != p["id"] or fact["digest"] != checksum(body):
                    raise ValueError("post evidence and snapshot disagree")
                self.cooked[t, n] = body
                parser = _Body()
                parser.feed(body)
                parser.close()
                self.literal[t, n] = (_text("".join(parser.literal)), _text(forum.clean_html(body)))

    def record(self, category, tid, state, ref="", **details):
        item = dict(topic_id=tid or None, status=state, ref=ref, **details)
        self.records[category].append(item)
        if state in {"post_id_conflict", "author_differs", "decision_differs", "explicit_link_conflict",
                     "legacy_literal_review", "identity_conflict", "unusable_or_restricted_first", "duplicate_locator",
                     "text_or_normalization_differs"}:
            self.issues.append(dict(code=state, category=category, **item))

    def refs(self, category, tid, ref, link):
        floors = sorted({e["floor"] for e in self.evidence[tid, "link"] if e["value"] == link})
        status = ("no_binding" if not tid else "not_observed" if tid not in self.public else
                  "same_url_only" if floors else "no_exact_url")
        if status == "no_exact_url":
            alternatives = defaultdict(set)
            for fact in self.evidence[tid, "link"]:
                if relation := _near_url(link, fact["value"]):
                    alternatives[relation].add(fact["floor"])
            if alternatives:
                status = "scheme_differs" if "scheme_differs" in alternatives else "account_subpath_only"
                floors = sorted(alternatives[status])
        self.record(category, tid, status, ref, floors=floors)

    def directory(self, package):
        seen = self.directory_keys
        for i, row in enumerate(package["directory"]["posts"]):
            tid, n = row["topic_id"], row["post_number"]
            ref = f"package.directory.posts[{i}]"
            post = self.posts.get((tid, n))
            literal, plain = self.literal.get((tid, n), ("", ""))
            comparable = False
            if (tid, n) in seen:
                status = "duplicate_locator"
            elif not post or tid not in self.public:
                status = "floor_unavailable" if tid in self.public else "not_observed"
            elif not row.get("post_id"):
                status = "missing_stable_id"
            elif row["post_id"] != post["post_id"]:
                status = "post_id_conflict"
            elif row["username"].casefold() != post["author"].casefold():
                status = "author_differs"
            elif not row.get("complete") or row.get("truncated") or row.get("stale"):
                status = "incomplete_copy"
            elif row.get("source_version") is None or not post.get("version"):
                status = "version_unknown"
            elif row["source_version"] != post["version"]:
                status = "different_revision"
            else:
                comparable = True
                status = ("same_id_version_plaintext" if _text(row.get("body")) in {literal, plain}
                          else _difference(row, self.cooked[tid, n]))
            seen.add((tid, n))
            self.record("directory", tid, status, ref, floor=n)
            for j, line in enumerate((row.get("contact_body") or "").splitlines()):
                if len(line) <= 200 and history_store._CHANNEL.fullmatch(line):
                    result = status
                    if comparable:
                        result = "text_present_only" if _text(line) in literal else "not_in_author_text"
                    self.record("contact_lines", tid, result, f"{ref}.contact_body[{j}]", floor=n)
        # The old directory recorded posts by the opening account, not all participants.
        for (tid, n), fact in sorted(self.posts.items()):
            if tid not in self.public or fact["user_id"] != self.posts[tid, 1]["user_id"] or not fact["user_id"]:
                continue
            self.record("public_author_posts", tid, "same_locator_only" if (tid, n) in seen else "public_only",
                        floor=n, post_id=fact["post_id"])

    def projects(self, tracking, topics):
        covered = set()
        for i, row in enumerate(tracking["projects"]):
            t = str(row["topic_id"])
            ref = f"tracking.projects[{i}]"
            opening = self.posts.get((t, 1))
            if not opening:
                author = title = "not_observed"
            else:
                author = ("author_differs" if row["applicant"].strip().casefold() != opening["author"].casefold()
                          else "same_username_only")
                title = "same_title" if row["name"] == topics[t].get("title") else "title_differs"
            if opening and opening["role"] == "unknown":
                author = "identity_conflict"
            self.record("authors", t, author, ref)
            self.record("titles", t, title, ref)
            for field in ("repository_url", "demo_url"):
                if row.get(field):
                    self.refs("delivery_links", t, f"{ref}.{field}", row[field])
            for j, item in enumerate(row.get("stages", [])):
                n = item.get("post_number")
                candidates = [e["value"] for e in self.evidence[t, "decision"] if e["floor"] == n]
                if n:
                    covered.add((t, n))
                status = ("no_floor" if not n else "not_observed" if (t, n) not in self.posts
                          else "no_public_decision_at_floor" if not candidates
                          else "submission_and_notice" if item["status"] == "Submitted" and n == 1
                          else "same_public_state_only" if item["status"] in candidates
                          else "decision_differs")
                detail = {}
                if status == "decision_differs":
                    detail.update(public_candidates=candidates,
                                  legacy_completion=item["status"] == "Completion",
                                  current_matches_candidate=row.get("current_status") in candidates)
                self.record("stages", t, status, f"{ref}.stages[{j}]", floor=n, **detail)
            for j, plan in enumerate(project_tracking._schedule_for_row(row)):
                weekday = plan.get("weekday")
                # A mention is not an agreed schedule. Do not derive due dates.
                mentions = [(e["floor"], project_tracking._weekday(e["value"]))
                            for e in self.evidence[t, "schedule"]]
                hits = [n for n, day in mentions if day and day == weekday]
                others = [n for n, day in mentions if day and day != weekday]
                status = ("not_observed" if not opening else "weekday_unknown" if not weekday
                          else "same_weekday_mention_only" if hits
                          else "other_weekday_mention" if others else "no_weekday_in_schedule_clues")
                self.record("schedules", t, status, ref, schedule_slot=j, floors=hits, other_floors=others,
                            confirmed=plan.get("confirmed") is True,
                            manual=str(j) in (row.get("manual_update_weekdays") or {}))
        for t in sorted(self.public):
            for e in self.evidence[t, "decision"]:
                n = e["floor"]
                self.record("public_decisions", t, "stage_locator_only" if (t, n) in covered else "public_only",
                            floor=n, post_id=e["post_id"])

    def materials(self, tracked):
        # A same-floor copy still needs separate checks for edits and meaning.
        for (tid, kind), group in sorted(self.evidence.items()):
            if kind in {"topic", "post", "quote", "address", "tx", "amount", "link", "decision"}:
                continue
            for fact in group:
                n = fact["floor"]
                state = ("same_locator_only" if (tid, n) in self.directory_keys else
                         "no_directory_copy" if tid in tracked else "outside_tracking")
                self.record("material_" + kind, tid, state, floor=n, post_id=fact["post_id"])

    def notion(self, package, tracked):
        pages = {p["id"]: p for p in package["pages"]}
        if len(pages) != len(package["pages"]):
            raise ValueError("duplicate page identifier")
        bound = {}
        for i, row in enumerate(package["rows"]):
            if row["kind"] not in ledger_import.PAGES:
                continue
            key, fields = row["row_id"], row["fields"]
            if key not in pages or key in bound or pages[key]["kind"] != "project":
                raise ValueError("unmatched or duplicate historical project")
            ref = f"package.rows[{i}]"
            explicit, reason = ledger_import._resolve(fields, tracked)
            suggestion = history_query._proposal(pages[key]["body"].get("text"))
            if "topic_conflict" in reason or (explicit and suggestion and explicit != suggestion):
                bound[key], status = "", "explicit_link_conflict"
            elif explicit:
                bound[key] = explicit
                status = "explicit_link_only" if explicit in self.public else "not_observed"
            else:
                bound[key] = ""
                status = "candidate_only" if suggestion else "no_binding"
            self.record("notion_projects", bound[key], status, ref, candidate=suggestion)
            for name in ("deliverables", "deliverables_2"):
                value = _text(fields.get(name))
                if value.startswith(("https://", "http://")):
                    self.refs("notion_delivery", bound[key], f"{ref}.{name}", value)
                elif value:
                    self.record("notion_delivery", bound[key], "not_an_exact_url", f"{ref}.{name}")

        def root(key):
            visited = set()
            while key in pages and pages[key]["kind"] == "child":
                if key in visited:
                    raise ValueError("page ancestry cycle")
                visited.add(key)
                key = pages[key]["parent_id"]
            if key not in pages:
                raise ValueError("missing parent page")
            return key

        for i, page in enumerate(package["pages"]):
            t = bound.get(root(page["id"]))
            status = "no_binding" if not t else "parent_locator_only" if t in self.public else "not_observed"
            self.record("notion_pages", t, status, f"package.pages[{i}]", kind=page["kind"])
        for i, media in enumerate(package["media"]):
            t = bound.get(root(media["parent_id"]))
            self.record("media", t, "content_not_compared", f"package.media[{i}]")
        for i, item in enumerate(package["contacts"]):
            t = item.get("topic_id")
            status = "no_binding" if not t else "topic_only" if t in self.public else "not_observed"
            self.record("notion_contacts", t, status, f"package.contacts[{i}]")


def compare(topics, analysis, tracking, package, baseline):
    """No publication, no changes, and no attempt to infer internal decisions from a post."""
    result = _Comparison(topics, analysis)
    tracked = {str(p["topic_id"]) for p in tracking["projects"]}
    members = [str(m["topic"]) for group in baseline["rounds"] for m in group["members"]]
    if len(members) != len(set(members)) or len(tracked) != len(tracking["projects"]):
        raise ValueError("duplicate historical topic")
    old = set(members) | tracked | set(package["directory"].get("board_only", {}))
    for tid in sorted(old | result.public):
        state = "public_only" if tid not in old else "historical_only" if tid not in result.public else "both"
        result.record("topics", tid, state)
    result.directory(package)
    result.projects(tracking, topics)
    result.materials(tracked)
    result.notion(package, tracked)
    for i, decision in enumerate(baseline["decisions"]):
        t = decision["topic"]
        state = ("no_topic" if not t else "not_observed" if t not in result.public else
                 "same_topic_only" if result.evidence[t, "decision"] else "no_decision_candidate")
        result.record("internal_versions", t, state, f"baseline.decisions[{i}]")
    summary = {k: dict(sorted(Counter(i["status"] for i in v).items())) for k, v in result.records.items()}
    return dict(summary=summary, issues=result.issues, records=dict(result.records),
                limits=["username_not_identity", "week_not_decision", "link_not_acceptance",
                        "no_attachment_content_match", "no_schedule_inference", "no_automatic_binding"])
