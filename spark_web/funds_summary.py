"""Committee-only, read-time evidence. Never used by the settlement or payment writers."""
from decimal import Decimal
import re

from . import (execution_funds, forum_intake, fund_review, funding_evidence, payment_guard, tracking_funding as tf,
               tracking_review, storage)
from .grant_history import GRANTS, RECEIPTS, REVIEWED_THROUGH

UNITS = ("USD", "CKB", "USDI", "USDT")
FIELDS = ("approved", "paid", "requested", "deposit", "approved_unpaid", "unused", "returned",
          "settlement", "announced")


def amounts(values, source, *, conflict=False):
    parts = [(str(values[u.lower()]), u) for u in UNITS if values.get(u.lower()) not in (None, "")]
    if not parts:
        return tf._field(conflict=conflict)
    first, *others = parts
    item = tf._field(*first, source, conflict=conflict)
    item["assets"] = [dict(value=n, unit=u) for n, u in parts]
    item["extra"] = " + ".join(tf._display(n, u) for n, u in others)
    return item


def _flow(observed, name):
    flow = observed.get(name) or {}
    if not flow.get("count"):
        return tf._field()
    return amounts({k: flow[k] for k in ("ckb", "usdi") if flow.get(k) and Decimal(flow[k])},
                   "已导入的链上交易输出")


def _unpaid(conn, topic, meetings, row, result):
    # Only compute the reserved balance for actual confirmed installment decisions.
    records = execution_funds.confirmed_records(conn, topic, meetings)
    if not any(r.get("review_scene") and r.get("funding_action") in execution_funds._APPROVING
               for r in records.values()):
        return True
    evidence = funding_evidence.collect(topic, row)
    ledger, errors, *_ = execution_funds._ledger(conn, topic, "", "", meetings, evidence)
    # A confirmed transfer can predate a matching settlement entry. Never show
    # the old reservation as still due in that gap, even for a rounding difference.
    paid = result["paid"]
    if Decimal(ledger["reserved_ckb"]) and (paid.get("manual") or
            (paid["unit"] == "CKB" and Decimal(paid["value"]) != Decimal(ledger["paid_ckb"]))):
        result["review_payment"] = True
        result["reasons"].append("链上实收与分期执行记录尚未对齐，暂停显示已批未付，避免重复付款。")
        return False
    if errors or evidence.errors or paid["conflict"] or result["approved"]["conflict"]:
        result["reasons"].append("分期执行决定与付款依据待核，暂不列已批未付。")
        return False
    result["approved_unpaid"] = tf._field(ledger["reserved_ckb"], "CKB", "正式分期决定及执行记录")
    return not Decimal(ledger["reserved_ckb"])


def _supplement(topic, row, view, out):
    """Join additional reviewed outpoints once. Never add a matching workbench claim twice."""
    receipt = RECEIPTS.get(topic)
    if not receipt or view["paid"]["manual"] or (row.get("funding_overrides") or {}).get("paid"):
        return None
    items = {receipt["tx_hash"]: receipt["amount"]}
    for notice in tf.HISTORY.get(topic, {}).values():
        if notice.get("chain"):
            items[notice["payment"]["tx_hash"]] = notice["chain"]["amount"]
    if any(r.get("tx_hash") not in items or r["status"] not in ("已核", "未核验", "金额不符")
           for r in view["receipts"]):
        return None
    if "funding_notices" in row:
        notices = row["funding_notices"]
        if not notices or any(n.get("recheck") for n in notices.values()):
            return None
        seen = set()
        for n in notices.values():
            if n.get("payment"):
                tx = n["payment"].get("tx_hash")
                proof = n.get("chain") or {}
                if tx not in items or proof.get("amount") != items[tx] or tx in seen:
                    return None
                seen.add(tx)
        if seen != set(items):
            return None
    report = row.get("payout_report")
    if report is not None:
        matched = {r["tx_hash"] for r in report.get("payments", ()) if r.get("match")
                   and r.get("value") and items.get(r["tx_hash"]) == r["value"]}
        if any(r.get("tx_hash") not in matched for r in report.get("payments", ())):
            return None
        if matched != set(items) - {receipt["tx_hash"]}:
            return None
    total = sum(Decimal(n) for n in items.values())
    out["receipt"] = {k: receipt[k] for k in ("tx_hash", "output_index")}
    label = "链上收款输出" if len(items) == 1 else f"已核 {len(items)} 笔链上收款，含尾款"
    return tf._field(format(total, "f"), "CKB",
                     f'{label} · 区块 {receipt["block"]} · 输出 {receipt["output_index"]}')


def _unused(out, stage):
    # An in-progress budget, sender-only transfer or USD face value is never a residual.
    grant, paid = out["approved"], out["paid"]
    if stage not in ("Completion", "Closure") or out["state"] != "known" or paid["conflict"]:
        return
    if not paid.get("assets") or paid.get("manual") or grant.get("manual"):
        return
    caps = {a["unit"]: Decimal(a["value"]) for a in grant.get("assets", []) if a["unit"] != "USD"}
    actuals = {a["unit"]: Decimal(a["value"]) for a in paid["assets"]}
    if not caps or caps.keys() != actuals.keys():
        return
    if any(actuals[u] > cap for u, cap in caps.items()):
        out["reasons"].append("历史实付超过固定批准量，请保留原始凭证。")
        out["paid"]["conflict"] = True
        return
    out["unused"] = amounts({u.lower(): format(cap - actuals[u], "f") for u, cap in caps.items()},
                            "原固定批准量减本轮已核实收，仅供对照")


class Index:
    """Validate one imported batch per request. Do not expose raw sources, names or addresses."""
    def __init__(self, conn, meetings, projects):
        self.conn, self.meetings, self.projects = conn, meetings, projects
        self.tables = set() if conn is None else {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.observed, self.cache = {}, {}
        self.import_state = "not_imported"
        if "fund_events_v1" in self.tables and conn.execute("SELECT 1 FROM fund_events_v1 LIMIT 1").fetchone():
            try:
                batch = fund_review.view(conn)
                for topic, record in batch["projects"].items():
                    group = payment_guard.round_id(topic)
                    if group in self.observed or record.get("round_id", group) != group:
                        raise ValueError("duplicate group")
                    self.observed[group] = record
                self.import_state = batch["state"]
            except (ValueError, KeyError, TypeError):
                self.observed.clear()
                self.import_state = "invalid"

    def _valid(self, ref):
        if "meta" not in self.tables:
            return True
        topic = ref["topic_id"]
        if topic not in self.cache:
            self.cache[topic] = forum_intake.read(self.conn, topic)
        current = self.cache[topic]
        if not current:
            return True
        post = current["posts"].get(str(ref["floor"]))
        return bool(post and not post["restricted"] and str(post["post_id"]) == str(ref["post_id"])
                    and post["digest"] == ref["digest"]
                    and storage.checksum(post["username"]) == ref["author_digest"])

    def project(self, row, check, view):
        topic = str(row.get("topic_id", ""))
        stage = check["effective"]
        if check["related"] or stage not in tf.STATES or not re.fullmatch("[1-9][0-9]{0,17}", topic):
            return None
        group = payment_guard.round_id(topic)
        entry = GRANTS.get(group, {})
        reasons, refs = [], []
        observed = self.observed.get(group, {})
        out = dict(round_id=group, state="unknown", reasons=reasons, references=refs, ledger=self.import_state,
                   **{k: tf._field() for k in FIELDS})
        if self.import_state == "invalid":
            reasons.append("导入台账不完整，已隔离，未采用其中的资金数据。")
        events = tracking_review._events(row)
        # Old classifiers marked installments and report summaries as fresh approvals.
        # Only the reviewed span is covered. A later possible restart needs review.
        later = any(int(e["post_number"]) > REVIEWED_THROUGH.get(topic, 0)
                    and e.get("status") in ("In-Progress", "Pending") for e in events)
        if (entry and later) or (not entry and tracking_review._round(events) > 1):
            reasons.append("主题有多轮立项或重启，需核对资助轮次。")
            out["state"] = "conflict"
            return out
        if not view:
            # The board already advanced but the editor still belongs to Pending.
            view = tf.presentation(dict(row, current_status=stage), stage, conn=self.conn,
                                   meetings=self.meetings, projects=self.projects)
        if entry:
            valid = [self._valid(r) for r in entry["refs"]]
            refs.extend({k: r[k] for k in ("topic_id", "floor", "label")}
                        for r, ok in zip(entry["refs"], valid) if ok)
            if not all(valid) or not valid or topic not in entry["topics"]:
                reasons.append("本轮历史依据已变化、不可见或归属不明，暂停引用。")
                out["state"] = "conflict"
                return out
            if entry.get("note"):
                reasons.append(entry["note"])
            for k, source in (("settlement", "结项核定上限"), ("requested", "原申请"),
                              ("announced", "委员会付款公示")):
                out[k] = amounts(entry.get(k, {}), source)
        for ref in view["references"]:
            item = dict(topic_id=str(ref.get("topic_id", topic)), floor=ref["floor"], label=ref["label"])
            if item not in refs:
                refs.append(item)
        if entry.get("kind") == "not_applicable" or view.get("applicable") is False:
            conflict = bool(entry.get("kind") == "grant" or view["paid"]["value"] or
                            view["approved"]["value"] or row.get("funding_overrides"))
            out["state"] = "conflict" if conflict else "not_applicable"
            if conflict:
                reasons.append("未立项记录与资助证据冲突，请核对。")
            return out

        approved = self._approval(row, view, entry, reasons)
        out["approved"] = approved
        out["state"] = "conflict" if approved["conflict"] else "known" if approved["display"] else "unknown"
        if not approved["display"]:
            reasons.append("未取得同轮正式立项金额，不用申请额、入金或实付代替。")
        out.update(deposit=_flow(observed, "funding"), returned=_flow(observed, "refund"))
        paid = dict(view["paid"])
        if any(r["status"] == "仅核付款端" for r in view["receipts"]):
            reasons.append("仅核付款端，不能确认为申请人实收。请查看逐笔凭证。")
            paid = tf._field(conflict=True)
        extra = _supplement(topic, row, view, out) if entry else None
        if extra:
            paid = extra
        elif stage in ("Completion", "Closure") and row.get("current_status") not in ("Completion", "Closure"):
            paid = tf._field(conflict=True)
            reasons.append("在研记录不代表本轮最终实收，请核对结项凭证。")
        if "未核验" in paid["source"]:
            paid = tf._field(conflict=True)
            reasons.append("付款记录缺少收款凭证，暂不认定实收。")
        if paid.get("manual"):
            reasons.append("手填发放金额只供对照，不能替代链上凭证。")
        if paid["unit"] == "CKB" and out["announced"]["unit"] == "CKB" and (
                Decimal(paid["value"]) != Decimal(out["announced"]["value"])):
            reasons.append("公示与收款输出存在差额，实际到账以链上数量为准。")
        out["paid"] = paid
        settled = False
        if "async_minutes" in self.tables:
            try:
                settled = _unpaid(self.conn, topic, self.meetings, row, out)
            except (ValueError, KeyError, TypeError, ArithmeticError):
                reasons.append("无法确认分期拨款依据，已批未付待核。")
        if row.get("evidence_complete") is False or check["needs_review"]:
            reasons.append("阶段或材料仍待核对，暂不推算未使用额度。")
        elif settled:
            _unused(out, stage)
        return out

    def _approval(self, row, view, entry, reasons):
        original = amounts(entry, "委员会公开立项或结项报告", conflict=bool(entry.get("conflict")))
        candidates = [] if view["approved"]["manual"] else [view["approved"]]
        if "async_minutes" in self.tables:
            candidates.append(tf._resolution(self.conn, str(row["topic_id"]), self.meetings, row))
        manual = (row.get("funding_overrides") or {}).get("approved")
        if manual:
            candidates.append(tf._field(**tf._entry("approved", manual["value"], manual["unit"]),
                                        source="时间线手填", manual=True))
        if manual and view["approved"]["manual"] and view["approved"]["conflict"]:
            original["conflict"] = True
        result = original
        known = {v["unit"]: Decimal(v["value"]) for v in original.get("assets", [])}
        conflict = original["conflict"]
        for notice in (row.get("funding_notices") or {}).values():
            grant = notice.get("grant")
            if (isinstance(grant, (tuple, list)) and len(grant) == 2 and known
                    and all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", str(n)) for n in grant) and any(
                    unit in known and known[unit] != Decimal(number)
                    for unit, number in zip(("USD", "CKB"), grant))):
                conflict = True
                reasons.append("新公告固定币额或美元批准额与历史依据不同。")
        for candidate in candidates:
            conflict |= bool(candidate["conflict"])
            if not candidate["value"]:
                continue
            unit, number = candidate["unit"], Decimal(candidate["value"])
            if known and (unit not in known or number != known[unit]):
                conflict = True
                reasons.append(f'{candidate["source"]} {candidate["display"]} 与已有立项依据需逐项核对。')
            known[unit] = number
            if not result["display"] or candidate["manual"]:
                if result["display"] and candidate["manual"]:
                    reasons.append("原立项依据 " + result["display"] + " " + result["extra"])
                result = dict(candidate)
        if conflict:
            reasons.append("批准依据存在差异，请核对原始决定。")
        return dict(result, conflict=conflict)
