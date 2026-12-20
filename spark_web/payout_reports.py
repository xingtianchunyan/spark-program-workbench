"""Locate payment evidence in committee reports. Candidates still require chain verification."""
from html.parser import HTMLParser
import re

from . import execution_signals, funding_notices, project_tracking

_HASH = re.compile(r"(?<![A-Za-z0-9])0x[0-9a-f]{64}(?![A-Za-z0-9])", re.I)
_EXPLORER = re.compile(r"https://(?:(?:explorer\.nervos\.org|explorer\.app5\.org)/(?:[a-z]{2}/)?transaction/"
                       r"|etherscan\.io/tx/)(0x[0-9a-f]{64})(?:[/?#].*)?$", re.I)
_ETHEREUM = re.compile(r"\bhttps://etherscan\.io/tx/(0x[0-9a-f]{64})(?![a-z0-9])", re.I)
_REPORT = re.compile(r"结项报告(?:详情)?|^1[.、 ]+结项评价\s*/\s*/?\s*final evaluation|"
                     r"\b(?:project completion|completion|(?:detailed )?final) report\b", re.I)
_TERMINATION = re.compile(r"终止(?:资助|公告|对.{1,90}的资助)|关停公告|(?:项目|资助)已正式终止|"
                          r"\b(?:termination of funding|funding termination|termination notice)\b|"
                          r"\bcommittee has decided to "
                          r"(?:terminate|discontinue) the project\b", re.I)
_OTHER = re.compile(r"申请(?!人)|提交|模板|示例|草稿|尚未|未通过|不是|并非|如果|立项通过|批准|(?<!申)请|"
                    r"待发布|计划发布|待发|引用|提到|参考|见上|下周|批复|待审|尚待|暂不|不要|"
                    r"\b(?:not|please|if|template|draft|request|example|submit|pending|review of|approved|"
                    r"quote|reviewed|will|see|reviewing|plan to)\b", re.I)
_PART = re.compile(r"(启动|中期|结项)(?=款|资金)|首款|尾款|首笔资助|"
                   r"\b(?:first|initial|second|third|fourth|fifth|sixth|seventh|eighth|ninth|midterm|final|"
                   r"[1-9](?:st|nd|rd|th))(?=\s+(?:payment|install?ment|funding|disbursement|tranche)\b)", re.I)
_ALIAS = {"首款": "启动", "首笔资助": "启动", "first": "启动", "initial": "启动",
          "尾款": "结项", "final": "结项", "midterm": "中期"}
_NUMBERED = re.compile(r"^第[一二三四五六七八九0-9]+[次笔期]")
_ISSUED = re.compile(r"已(?:经)?(?:发放|支付|拨付|付款|打款)|\b(?:paid|disbursed)\b", re.I)
_PAID = re.compile(r"资金发放|发放明细|发放\s*/\s*installment|"
                   r"\b(?:funding details|funds (?:already )?disbursed|launch funds|project completion funds|"
                   r"disbursements?|payments? made)\b", re.I)
_EXCLUDE = re.compile(r"演示|测试|示例|退回|退款|返还|退还|找零|手续费|多签|主钱包|充值|注资|入金|"
                      r"申请(?!人)|教程|样本|样例|仓库|销毁|数据集|合约|部署|模拟|捐赠|预算|取消|链接失效|"
                      r"未(?:曾|实际)?(?:支付|付款|发放|拨付)|待(?:支付|付款|发放|拨付)|不再|拟发|计划发放|将.{0,6}(?:支付|发放|拨付)|"
                      r"委员会复盘|致社区|待核对|特别说明|\b(?:demo|test(?:net)?|pudge|example|refund\w*|return\w*|"
                      r"deposit\w*|multi[ -]?sig(?:nature)?|treasury|not|pending|will|unpaid|committee reflection|"
                      r"main wallet|change output|fee|reimbursement|token type|lock script|type script|proof|"
                      r"contract|sample|deployment|donation|repo|template|tutorial|contribution|request\w*)\b", re.I)
_UNPAID = re.compile(r"不再|尚未|待(?:支付|付款|发放|拨付)|\b(?:not|pending|unpaid|will)\b", re.I)


class _Body(HTMLParser):
    """Keep transaction links in position, including card URLs, without quoting previews."""
    def __init__(self):
        super().__init__()
        self.out = []
        self.skip = []
        self.ethereum = set()
        self.row = False

    def handle_starttag(self, tag, attrs):
        if tag in ("aside", "blockquote", "pre", "script", "style"):
            attrs = dict(attrs)
            classes = (attrs.get("class") or "").split()
            if not self.skip and tag == "aside" and "onebox" in classes and "quote" not in classes:
                self.link(attrs.get("data-onebox-src"))
                self.out.append("\n")
            self.skip.append(tag)
        elif not self.skip:
            if tag == "a":
                self.link(dict(attrs).get("href"))
            elif tag == "br":
                self.out.append("\n")
            elif tag == "tr":
                self.row = True
                self.out.append("\n")
            elif tag in ("td", "th"):
                self.out.append(" ")

    def link(self, url):
        if match := _EXPLORER.fullmatch(url or ""):
            self.out.append(" " + match[1] + " ")
            if _ETHEREUM.match(url):
                self.ethereum.add(match[1].lower())

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[-1] == tag:
                self.skip.pop()
        elif tag == "tr":
            self.row = False
            self.out.append("\n")
        elif not self.row and tag in ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.ethereum.update(h.lower() for h in _ETHEREUM.findall(data))
            self.out.append(data.replace("\n", " ") if self.row else data)


def _candidates(lines):
    # A payment label can be followed by amount, date and links on separate lines.
    hashes, remaining, incomplete, part, expected = {}, 0, False, "", ""
    parts, covered = set(), set()
    for position, line in enumerate(lines):
        # A translated label may repeat an earlier row. Do not turn a
        # narrative mention in the review history into a new installment.
        heading = re.sub(r"^(?:[-•| ]+|the\s+|\d+[.)、]\s*)", "", line, flags=re.I)
        stage = _PART.match(heading)
        issued = _ISSUED.search(line)
        if _EXCLUDE.search(line):
            # A payout recorded alongside an ambiguous qualifier cannot be
            # ignored while the other installments are shown as the total.
            if (issued or stage) and not _UNPAID.search(line):
                incomplete = True
            remaining = 0
            continue
        if stage or issued or _PAID.search(line):
            remaining = 6
            part = expected = ""
        if remaining:
            if label := _NUMBERED.match(heading) or stage:
                key = label[0].lower()
                part = expected = _ALIAS.get(key, key)
                parts.add(part)
                remaining = 6
            elif _ISSUED.match(heading) and re.search(r"\d[\d,.]*\s*(?:CKB|USDI|USDT)\b", line, re.I):
                # Separate unlabelled entries also need individual evidence.
                expected = position
                parts.add(expected)
            last = 0
            for tx in _HASH.finditer(line):
                last = tx.end()
                key = tx[0].lower()
                if not int(key, 16):
                    incomplete = True
                    continue
                if part and hashes.get(key) and hashes[key] != part:
                    incomplete = True
                hashes.setdefault(key, part)
                covered.add(expected)
            if last and _PART.search(line, last) and re.search(r"\d", line[last:]):
                incomplete = True
            remaining -= 1
        elif any(h.lower() not in hashes for h in _HASH.findall(line)):
            incomplete = True
    return list(hashes), incomplete or not hashes or bool(parts - covered)


def scan(posts, status, title=""):
    """Find the newest visible report. A title applies to its own first post only."""
    if status not in ("Completion", "Closure"):
        return None
    completion = status == "Completion"
    marker = _REPORT if completion else _TERMINATION
    for post in sorted(posts, key=lambda p: int(p.get("post_number") or 0), reverse=True):
        user = str(post.get("username") or "").lower()
        floor = int(post.get("post_number") or 0)
        if (floor < 1 or user not in project_tracking.COMMITTEE_USERS or
                any(post.get(k) for k in ("deleted_at", "hidden", "user_deleted"))):
            continue
        parser = _Body()
        parser.feed(funding_notices._plain(post.get("cooked") or post.get("raw") or ""))
        parser.close()
        lines = [s.strip() for s in "".join(parser.out).splitlines() if s.strip()]
        headings = ([title] if floor == 1 and title else []) + lines[:2]
        if not lines or not any(marker.search(s[:190]) and not _OTHER.search(s[:190]) for s in headings):
            continue
        hashes, incomplete = _candidates(lines)
        digest = execution_signals.request_digest(user + " " + execution_signals.applicant_text(post))
        result = dict(kind="结项报告" if completion else "终止公告", floor=floor, digest=digest,
                      hashes=hashes, incomplete=incomplete)
        ethereum = [h for h in hashes if h in parser.ethereum]
        if ethereum:
            result["ethereum_hashes"] = ethereum
        return result
    return None
