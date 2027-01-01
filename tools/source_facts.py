"""Read-only T20 evidence index over complete public Discourse snapshots.

An observation identifies a statement or a link, not its truth.  Interpretation is
a *candidate*, never an identity binding, grant, approval, receipt or task. Keep
this index private with the source archive. No credentials, HTTP or store access.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit

from spark_web import chain, execution_signals, forum_intake, ledger_proof, lifecycle
from spark_web import project_tracking, report_periods
from spark_web.mcp_tools import clean
from spark_web.storage import checksum

VERSION = 1
_SITE = "https://talk.nervos.org"
_NUMBER = r"(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?"
_UNIT = r"(?:USD[TI]?|CKB|ETH|美元|美金)"
_AMOUNT = re.compile(
    rf"(?<![A-Za-z0-9.,，])({_NUMBER})\s*({_UNIT})(?![A-Za-z])"
    rf"|(?<![A-Za-z])({_UNIT}|US\$|[$＄])\s*({_NUMBER})(?![A-Za-z0-9]|[.,，]\d)", re.I)
_HASH = re.compile(r"(?<![a-z0-9])0x[a-f0-9]{64}(?![a-z0-9])", re.I)
_ADDRESS = re.compile(r"(?<![a-z0-9])(?:ck[bt]1[a-z0-9]{20,}|0x[a-f0-9]{40})(?![a-z0-9])", re.I)
_SECRET = re.compile(r"(?:token|secret|api[_-]?key|password|signature|x-amz-\w+|auth|code)=", re.I)
_URL = re.compile(r"""https?://[^<>"'\s，。；）]+""", re.I)
_PROPOSAL = re.compile(r"申请资助|项目名称|申请金额|提案名称|\b(?:grant (?:proposal|application)|"
                       r"project (?:title|name|overview)|funding (?:request(?:ed)?|application)|applicant|requested budget)\b", re.I)
_CHANNEL = re.compile(r"\b(telegram|discord|e-?mail|wechat)\b|联系方式|电子邮件|微信|邮箱|[\w.+-]+@[\w.-]+\.[a-z]+", re.I)
_MARKERS = {
    "team": r"团队|负责人|成员介绍|\b(team profile|team members?|about (?:us|me)|team introduction|project lead)\b",
    "milestone": r"里程碑|阶段目标|\b(milestones?|M\d+)\b",
    "deliverable": r"交付物?|验收材料|演示|录屏|代码仓库|\b(deliverables?|demo|release notes|repository|walkthrough)\b",
    "schedule": r"每周[一二三四五六日天]|更新约定|截止时间|\b(every (?:week|[a-z]+day)|reporting schedule|deadline)\b",
    "supplement": r"补件|补充(?:材料|说明|证据)|\b(additional (?:material|evidence)|as requested|clarification)\b",
    "correction": r"更正|勘误|修正|\b(correction|erratum|corrected|supersedes)\b",
    "rate": r"汇率|换算价|\b(exchange rate|conversion rate|CKB/USD|USD/CKB|CKB price)\b",
    "rule": r"申请规则|申请流程|评审规则|申请模板|\b(application (?:process|template|guidelines)|program rules|mini grant initiative)\b",
    "meeting": r"会议纪要|例会记录|公开会议|\b(meeting (?:minutes|notes|recap)|public meeting)\b",
    "statistic": r"季度(?:总结|报告)|申请总数|通过率|\b(quarterly report|approval rate|statistics)\b",
    "announcement": r"公示|公告|结项报告|\b(announcement|completion report|termination of funding)\b",
}
_MARKERS = {k: re.compile(v, re.I) for k, v in _MARKERS.items()}


class _Body(HTMLParser):
    """Separate author prose, literal evidence and citations before applying any rule."""

    def __init__(self):
        super().__init__()
        self.prose, self.literal, self.links, self.quotes = [], [], [], []
        self.skip, self.code = [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag in {"aside", "blockquote", "script", "style"}:
            if not self.skip:
                if "quote" in classes or tag == "blockquote":
                    self.quotes.append((attrs.get("data-topic"), attrs.get("data-post")))
                elif "onebox" in classes:
                    self.links.append(attrs.get("data-onebox-src"))
                self.prose.append("\n")
                self.literal.append("\n")
            self.skip.append(tag)
        elif not self.skip:
            if tag in {"pre", "code"}:
                self.code.append(tag)
                self.prose.append(" […] ")
            elif tag == "a":
                self.links.append(attrs.get("href"))
            elif tag in {"img", "audio", "video", "source"} and "emoji" not in classes:
                self.links.append(attrs.get("src"))
            elif tag in {"br", "p", "tr", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6"}:
                self.handle_data("\n")
            elif tag in {"td", "th"}:
                self.handle_data(" ")

    def handle_endtag(self, tag):
        stack = self.skip or self.code
        if stack and stack[-1] == tag:
            stack.pop()

    def handle_data(self, data):
        if not self.skip:
            self.literal.append(data)
            if not self.code:
                self.prose.append(data)


def _links(body, literal, issue):
    result = {}
    for raw in [*body.links, *(m[0].rstrip(".,);:!?]") for m in _URL.finditer(literal))]:
        if not raw or raw.startswith(("#", "mailto:")):
            continue
        try:
            url = urljoin(_SITE, raw)
            parts = urlsplit(url)
            if (not raw.startswith(("/", "https://", "http://")) or not parts.hostname
                    or parts.username is not None or parts.password is not None or _SECRET.search(url)
                    or "\\" in raw or any(ord(ch) < 33 for ch in raw)):
                raise ValueError
        except ValueError:
            issue("unsupported_or_sensitive_link")
            continue
        result[url] = parts
    return result


def _references(body, literal, add, issue):
    networks = defaultdict(set)
    addresses = set(_ADDRESS.findall(literal))
    for url, parts in _links(body, literal, issue).items():
        add("link", url, "observed")
        addresses.update(_ADDRESS.findall(parts.path))
        match = re.fullmatch(r"/(?:[a-z]{2}/)?(transaction|tx)/(0x[0-9a-fA-F]{64})/?", parts.path)
        if match:
            if parts.hostname in {"explorer.nervos.org", "explorer.app5.org"} and match[1] == "transaction":
                networks[match[2].lower()].add("ckb")
            if parts.hostname == "etherscan.io" and match[1] == "tx":
                networks[match[2].lower()].add("eth")
        for tx in _HASH.findall(parts.path):
            networks.setdefault(tx.lower(), set())
    for tx in _HASH.findall(literal):
        networks.setdefault(tx.lower(), set())
    for tx, chains in sorted(networks.items()):
        if len(chains) > 1:
            issue("ambiguous_tx_network")
        add("tx", tx, network=next(iter(chains)) if len(chains) == 1 else "unknown")
    for address in sorted(addresses):
        if address.lower().startswith("0x"):
            add("address", address.lower(), network="eth")
            continue
        network = address[:3].lower()
        try:
            canonical = ledger_proof.canonical_address("mainnet" if network == "ckb" else "testnet", address)
        except (ValueError, chain.ChainError):
            issue("invalid_address")
        else:
            add("address", address.lower(), network=network, canonical=canonical)
    disclosed = defaultdict(set)
    for occurrence, match in enumerate(_AMOUNT.finditer(literal), 1):
        amount = (match[1] or match[4]).replace(",", "").replace("，", "")
        unit = (match[2] or match[3]).upper()
        if unit in {"US$", "$", "＄", "美元", "美金"}:
            unit = "USD"
        # Preserve amounts verbatim. Flag conflicting bilingual disclosures only
        # when each explicitly labelled amount is followed by its own hash.
        before = literal[max(0, match.start() - 40):match.start()]
        nearby = None
        if re.search(r"(?:金额|amount)\s*[:：]\s*$", before, re.I):
            after = literal[match.end():match.end() + 180]
            lines = [v.strip() for v in after.splitlines() if v.strip()]
            if lines and re.match(r"^(?:发放(?:日期|时间)|disbursement date)\s*[:：]", lines[0], re.I):
                lines.pop(0)
            if lines and _HASH.fullmatch(lines[0]):
                nearby = lines[0].lower()
                disclosed[nearby, unit].add(amount)
        add("amount", amount, unit=unit, occurrence=occurrence, nearby_tx=nearby)
    for (tx, unit), amounts in disclosed.items():
        if len(amounts) > 1:
            issue("disclosed_amount_conflict", tx=tx, unit=unit, amounts=sorted(amounts))


def _classify(topic, post, meta, add, issue):
    body = _Body()
    cooked = post.get("cooked") or post.get("raw")
    body.feed(re.sub(r"^\s*>[^\n]*", "", cooked, flags=re.M))
    body.close()
    if body.skip or body.code:
        issue("unclosed_markup")
    for target, floor in body.quotes:
        add("quote", "reference", "observed", target_topic=target, target_floor=floor)
    literal = "".join(body.literal)
    _references(body, literal, add, issue)
    text = "".join(body.prose)
    first = meta["floor"] == 1
    title = (topic.get("title") or "") if first else ""
    if first:
        current = dict(category_id=topic.get("category_id"), tags=topic.get("tags", []))
        add("topic", clean(title), "observed", metadata_digest=checksum(dict(title=title, **current)), **current)
        if topic.get("user_id") is not None and topic["user_id"] != meta["user_id"]:
            issue("topic_author_mismatch")
    role = meta["role"]
    if role == "starter" and first and (_PROPOSAL.search(text) or re.search(r"提案|申请|\bproposal\b", title, re.I)):
        add("proposal", "application")
    for kind, marker in _MARKERS.items():
        if hit := marker.search(title + "\n" + text):
            add(kind, hit[0])
    # Store the channel and its source, not a second address book.
    channels = {m[1].lower() if m[1] else ("email" if "@" in m[0] else "contact")
                for m in _CHANNEL.finditer(literal)}
    for channel in sorted(channels):
        add("contact", channel)
    if role == "committee":
        if state := lifecycle.event_status(text):
            add("decision", state)
        if lifecycle.completion_disputed(text):
            issue("completion_disputed")
    elif not first and role in {"starter", "participant"}:
        flags, _ = execution_signals._intent(text)
        for flag in flags:
            add("request", flag)
        report = report_periods.report_evidence(text, flags)
        if report["progress"]:
            add("update", "report", period_end=report.get("period_end"))
        if report.get("period_conflict"):
            issue("report_period_conflict")


def analyze(topics: dict[str, dict]) -> dict:
    """Reproducible source locators. Validate the complete public index before interpretation."""
    facts, issues = [], []
    users = defaultdict(set)
    valid = {}
    for key, topic in sorted(topics.items()):
        try:
            if not isinstance(topic, dict) or not isinstance(topic.get("post_stream"), dict):
                raise ValueError
            if not isinstance(topic["post_stream"].get("stream"), list):
                raise ValueError
            # This stage has no wall clock. The archive validates collection time.
            rows = forum_intake._collect({}, topic, key, datetime.max.replace(tzinfo=timezone.utc))
            posts = {str(int(p["post_number"])): p for p in topic["post_stream"]["posts"]}
            if topic.get("title") is not None and not isinstance(topic["title"], str):
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            issues.append(dict(code="invalid_topic_or_index", topic_id=key))
            continue
        valid[key] = (topic, rows, posts)
        for floor, item in rows.items():
            if not item["restricted"]:
                uid = posts[floor].get("user_id")
                users[item["username"].casefold()].add(uid if type(uid) is int else None)

    for key, (topic, rows, posts) in valid.items():
        starter = posts["1"].get("user_id") if not rows["1"]["restricted"] else None
        terminal = set()
        for floor, item in rows.items():
            post = posts[floor]
            locator = dict(topic_id=key, post_id=item["post_id"], floor=int(floor),
                           url=f"{_SITE}/t/{key}/{floor}")
            if item["restricted"]:
                issues.append(dict(code="restricted_post", **locator))
                continue
            uid = post.get("user_id")
            user = item["username"].casefold()
            if type(uid) is not int or uid <= 0 or len(users[user]) != 1:
                role = "unknown"
                issues.append(dict(code="unresolved_author", **locator))
            elif user in project_tracking.COMMITTEE_USERS:
                role = "committee"
            else:
                role = "starter" if uid == starter else "participant"
            meta = dict(**locator, user_id=uid, author=item["username"], role=role,
                        created_at=item["created_at"], updated_at=item["updated_at"], digest=item["digest"],
                        version=post.get("version"), reply_to=post.get("reply_to_post_number"),
                        language=post.get("babel_detected_locale"))

            def issue(code, **details):
                issues.append(dict(code=code, **locator, **details))

            def add(kind, value, status="candidate", **attrs):
                facts.append(dict(**meta, kind=kind, value=value, status=status, **attrs))

            add("post", "public", "observed")
            if item["updated_at"] != item["created_at"] or (type(meta["version"]) is int and meta["version"] > 1):
                add("revision", "current_only", "observed")
            start = len(facts)
            _classify(topic, post, meta, add, issue)
            meaningful = [f for f in facts[start:] if f["kind"] not in {"topic", "quote"}]
            if not meaningful:
                add("unclassified", "manual_review")
            terminal.update(f["value"] for f in meaningful if f["kind"] == "decision"
                            and f["value"] in {"Completion", "Closure", "Rejection"})
        if len(terminal) > 1:
            issues.append(dict(code="divergent_terminal_decisions", topic_id=key, states=sorted(terminal)))
    return dict(version=VERSION, facts=facts, issues=issues,
                counts=dict(sorted(Counter(f["kind"] for f in facts).items())))
