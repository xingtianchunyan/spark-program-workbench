"""Advisory checks for a public draft translated or lightly edited in place."""
import re
import unicodedata


SEGMENT = re.compile(r"C\d+P\d+")
_LIST = re.compile(r"^(?:[-*•]\s+|\d+(?:[)、]|\.(?!\d))\s*)")
_BOILERPLATE = re.compile(
    r"(?:通过|拒绝|待定|approved?|rejected?|pending|你好|您好|谢谢|此致|敬礼|"
    r"(?:hi|hello|dear)(?: @?[\w.-]+)?|best(?: regards)?|regards|thanks|thank you)[,，。.!！:： ]*", re.I)
_NEGATION = re.compile(
    r"未(?!来)|不(?!过|仅|但|错)|没有|尚无|无法|缺少|缺乏|"
    r"\b(?:not|no|never|cannot|without|unverified|unconfirmed|missing|lacks?|unable)\b|n['’]t\b", re.I)
_QUALIFIER = re.compile(
    r"仅|只能|只有|可能|目前|暂时|暂未|现阶段|"
    r"\b(?:only|solely|may|might|could|currently|yet|so far|at present|for now|at this stage)\b", re.I)
_EXAMPLE = re.compile(r"(?:示例|案例|例子|样例|\bexample|\bcase)\s*[:：#]?\s*([A-Za-z])\b", re.I | re.ASCII)
_ILLUSTRATION = re.compile(r"例如|比如|举例|以.{1,80}?为例|\b(?:example|instance|such as)\b|e\.g\.", re.I)
_ANCHOR = re.compile(
    r"(?<![a-zA-Z0-9])(?:[a-zA-Z][a-zA-Z0-9_-]*\d[a-zA-Z0-9_-]*|[A-Z]{2,})(?![a-zA-Z0-9])"
    r"|\d+(?:\.\d+)?%?")


def segments(text):
    """Number identifiable public points once, ignoring pure layout and list numbering."""
    seen = set()
    for line in text.splitlines():
        part = _LIST.sub("", line.strip()).strip()
        if not part or _BOILERPLATE.fullmatch(part):
            continue
        normalized = " ".join(part.split()).rstrip("。.!！")
        if normalized and normalized not in seen:
            seen.add(normalized)
            yield part


def _normalize(text):
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", unicodedata.normalize("NFKC", text))


def _compare(original, output):
    original, output = _normalize(original), _normalize(output)
    anchors = set(_ANCHOR.findall(original))
    present = {word.casefold() for word in re.findall(r"[a-zA-Z][a-zA-Z0-9_-]*|\d+(?:\.\d+)?%?", output)}
    lost = {word for word in anchors if word.casefold() not in present}
    examples = {letter.upper() for letter in _EXAMPLE.findall(output)}
    lost.update(label for label in _EXAMPLE.findall(original) if label.upper() not in examples)
    if lost:
        yield "例子、数字或技术标识可能遗漏（" + "、".join(sorted(lost)[:6]) + "）"
    elif _ILLUSTRATION.search(original) and not _ILLUSTRATION.search(output):
        yield "具体例子可能遗漏"
    if bool(_NEGATION.search(original)) != bool(_NEGATION.search(output)):
        yield "否定含义可能改变"
    if _QUALIFIER.search(original) and not _QUALIFIER.search(output):
        yield "范围、时间或可能性限定可能遗漏"


def inspect(writing, sources, paragraphs):
    """Compare only evidence still present in the rendered reply. Never rewrite the prose."""
    points = {key: item["text"] for key, item in sources.items() if SEGMENT.fullmatch(key)}
    if not points or (writing or {}).get("mode") != "edit":
        return
    parent = next(iter(points)).split("P")[0]
    warnings = writing["warnings"]

    def warn(message):
        if message not in warnings:
            warnings.append(message)

    mapped = {key: [] for key in points}
    related = []
    for part in paragraphs:
        keys = points.keys() & set(part["source_ids"])
        if keys or parent in part["source_ids"]:
            related.append(part["text"])
        for key in keys:
            mapped[key].append(part["text"])
    if len(points) == 1 and related and not any(mapped.values()):
        mapped[next(iter(points))] = related
    missing = [key for key, text in mapped.items() if not text]
    if missing:
        warn("底稿未能逐段对应 " + "、".join(missing) + "，请人工核对是否遗漏独立理由或建议。")
        # For older replies with only an author-level citation, details can still
        # be checked collectively. Do not invent paragraph-to-paragraph evidence.
        if related and len(missing) == len(points):
            issues = list(_compare("\n".join(points.values()), "\n".join(related)))
            if issues:
                warn(f"底稿 {parent} " + "，".join(issues) + "，请人工核对。")
    # A combined paragraph can faithfully express several points in separate sentences.
    combined = "\n".join(related)
    sentences = [s for s in re.split(r"[。！？!?；;\n]|\.(?:\s|$)", combined) if s.strip()]
    if len(points) >= 3 and len(sentences) * 2 < len(points):
        warn("底稿可能被过度压缩，请逐段核对论证、例子及建议是否完整。")
    # A negative clause in one point should not flag a positive point merged into it.
    groups = {}
    for key, matches in mapped.items():
        if matches:
            groups.setdefault(tuple(matches), []).append(key)
    for matches, keys in groups.items():
        original = "\n".join(points[key] for key in keys)
        issues = list(_compare(original, "\n".join(matches)))
        if issues:
            warn("底稿 " + "、".join(keys) + " " + "，".join(issues) + "，请人工核对。")
