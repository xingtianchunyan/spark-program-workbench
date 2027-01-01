"""Committee read models over one verified, offline review batch.

No RPC, imports or recalculation of v1 project balances on a page read.
"""
from collections import Counter, defaultdict
import json
import re
from urllib.parse import parse_qsl

from . import fund_ledger, fund_review, history_reconciliation, payment_guard

# Codes drive filters, labels give a safe default when the UI has no translation.
LABELS = {
    "unregistered_wallet": "核对项目钱包归属",
    "unassigned_outflow": "核对转出用途",
    "external_deposit": "核对外部入金来源",
    "legacy_asset_balance": "核对历史资产余额",
    "closed_with_balance": "核对结项或关停后的余额",
    "missing_history_reference": "核对缺失的历史索引",
    "high_fee": "核对交易手续费",
    "possible_duplicate": "核对疑似重复的输出",
    "exceeds_grant": "核对超出立项额的记录",
    "same_request": "核对同轮重复批准",
    "shared_transaction": "核对多项决议引用的同一交易",
    "missing_transaction": "核对样本中缺失的交易",
    "ambiguous_output": "核对无法唯一定位的输出",
    "change_output": "核对被引用的找零输出",
    "block_difference": "核对区块差异",
    "direction_difference": "核对收支方向",
    "missing_or_invalid_amount": "核对缺失或无效的金额",
    "asset_difference": "核对币种差异",
    "amount_difference": "核对金额差异",
}
_STATES = ("open", "disputed", "confirmed")
_ORDER = {"disputed": 0, "open": 1, "confirmed": 2}
_SHARED = {"topic_id", "limit", "offset", "revision", "q"}
_MAX_LIMIT = 100


def _check(ok):
    if not ok:
        raise fund_review.Invalid("请核对资金查询条件、分页和版本")


def parse(raw, *, alerts):
    allowed = _SHARED | ({"code", "status", "scope", "tx_hash"} if alerts else {"attention"})
    _check(len(raw) <= 2048 and not re.search(r"%(?![0-9a-fA-F]{2})", raw))
    try:
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, errors="strict",
                          max_num_fields=len(allowed))
    except ValueError:
        raise fund_review.Invalid("资金查询参数无效") from None
    args = dict(pairs)
    _check(len(pairs) == len(args) and set(args) <= allowed)
    for key, value in pairs:
        _check(value and value == value.strip() and value.isprintable())
    if "q" in args:
        _check(len(args["q"]) <= 80)
    if "topic_id" in args:
        _check(re.fullmatch("[1-9][0-9]{0,17}", args["topic_id"]))
    if "revision" in args:
        _check(re.fullmatch("[a-f0-9]{64}", args["revision"]))
    if "tx_hash" in args:
        _check(re.fullmatch("0x[0-9a-fA-F]{64}", args["tx_hash"]))
        args["tx_hash"] = args["tx_hash"].lower()
    _check("code" not in args or args["code"] in LABELS)
    _check(args.get("status", "attention") in (*_STATES, "attention", "all"))
    _check(args.get("scope", "all") in ("all", "assigned", "unassigned"))
    _check(args.get("scope") != "unassigned" or not ({"topic_id", "q"} & args.keys()))
    _check(args.get("attention", "all") in ("all", "yes", "no"))
    for key, default in (("offset", "0"), ("limit", "25")):
        value = args.get(key, default)
        _check(re.fullmatch(r"0|[1-9][0-9]{0,8}", value))
        args[key] = int(value)
    _check(1 <= args["limit"] <= _MAX_LIMIT and (not args["offset"] or "revision" in args))
    return args


def _counts(items):
    counts = Counter(item["status"] for item in items)
    return {**{s: counts[s] for s in _STATES}, "attention": counts["open"] + counts["disputed"]}


def _projects(conn, view):
    # Same transaction as view(): all source bodies were verified there.
    groups = {}

    def add(topic):
        group = payment_guard.round_id(topic)
        row = groups.setdefault(group, dict(round_id=group, names={}, source=None, observed=None))
        row["names"].setdefault(topic, None)
        return row

    for topic, raw in conn.execute("SELECT topic,body FROM fund_sources_v1 WHERE kind='project'"):
        name = json.loads(raw).get("name")
        add(topic)["names"][topic] = name if isinstance(name, str) else None
    for topic, data in view["projects"].items():
        row = add(topic)
        fund_ledger.require(row["source"] is None and data.get("round_id", row["round_id"]) == row["round_id"])
        row["source"] = topic
        # Never embed wallet addresses, historical facts or unfiltered evidence here.
        values = {key: data.get(key) for key in ("grant_ckb", "balance_ckb", "reserve_ckb", "fees_ckb")}
        for key in ("funding", "paid", "advances", "refund", "external_deposits", "unassigned"):
            flow = data.get(key)
            values[key] = None if not isinstance(flow, dict) else {k: flow.get(k) for k in
                                                     ("count", "ckb", "usdi", "token_capacity_ckb")}
        row["observed"] = values
    for item in view["issues"]:
        if item["topic_id"]:
            add(item["topic_id"])
    for row in groups.values():
        names = row.pop("names")
        row["topic_ids"] = sorted(names, key=int)
        topic = row.pop("source") or (row["round_id"] if row["round_id"] in names else row["topic_ids"][0])
        row.update(topic_id=topic, name=names[topic] or next((names[t] for t in row["topic_ids"] if names[t]), None))
        row["search"] = [s.casefold() for s in (*names, *names.values()) if s]
    return groups


# The audited USDI type script defines six decimals. No conversion or capacity here.
_ASSETS = {"ckb": 8, "usdi": 6}


def _allocation_flow(flow):
    if not isinstance(flow, dict) or type(flow.get("count")) is not int or flow["count"] < 0:
        return None
    units = {"count": flow["count"]}
    for key, places in _ASSETS.items():
        value = flow.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,38})(?:\.[0-9]{1,8})?", value):
            return None
        whole, _, fraction = value.partition(".")
        if len(fraction) > places:
            return None
        units[key] = int(whole + fraction.ljust(places, "0"))
    if not units["count"] and (units["ckb"] or units["usdi"]):
        return None
    return units


def _allocation_totals(rows, batch):
    """Sum only complete pairs from the same filtered, grouped sample, before slicing."""
    funding, refund = Counter(), Counter()
    included = 0
    for row in rows:
        observed = row["observed"] or {}
        incoming = _allocation_flow(observed.get("funding"))
        returned = _allocation_flow(observed.get("refund"))
        if incoming is None or returned is None:
            continue
        funding.update(incoming)
        refund.update(returned)
        included += 1
    if not included:
        return None

    def amounts(values):
        return {key: ("-" if values[key] < 0 else "") + history_reconciliation._decimal(abs(values[key]), places)
                for key, places in _ASSETS.items()}

    unknown = batch.get("unregistered_wallets")
    coverage = dict(filtered_rounds=len(rows), included_rounds=included,
                    batch_unregistered_wallets=unknown if type(unknown) is int and unknown >= 0 else None)
    # Counter subtraction drops negative values, which are meaningful in a net position.
    net = {key: funding[key] - refund[key] for key in _ASSETS}
    return dict(funding=dict(count=funding["count"], **amounts(funding)),
                refund=dict(count=refund["count"], **amounts(refund)), net=amounts(net), coverage=coverage)


def _alert(item, project):
    code = item["code"]
    return dict(issue_id=item["issue_id"], code=code, label=LABELS.get(code, "核对资金记录"),
                status=item["status"], topic_id=item["topic_id"], round_id=project["round_id"] if project else None,
                name=project["name"] if project else None, tx_hash=item.get("tx_hash") or None,
                index=item.get("index"))


def query(conn, raw, *, alerts):
    args = parse(raw, alerts=alerts)
    view = fund_review.view(conn)
    revision = view["revision"]
    if args.get("revision", revision) != revision:
        raise fund_review.Conflict("资金复核版本已更新，请从第一页重新读取")
    batch = view["batch"]
    available = batch is not None
    result = dict(schema="spark.funds." + ("alerts" if alerts else "overview") + ".v1",
                  state=view["state"], revision=revision, policy=view["policy"],
                  max_block=batch.get("max_block") if available else None,
                  limit=args["limit"], offset=args["offset"])
    groups = _projects(conn, view) if available else {}
    topic = args.get("topic_id")
    search = args.get("q", "").casefold()
    selected = {g: row for g, row in groups.items()
                if (not topic or g == payment_guard.round_id(topic)) and
                (not search or any(search in value for value in row["search"]))}
    by_group = defaultdict(list)
    scope = args.get("scope", "all")
    for item in view["issues"] if available else ():
        group = payment_guard.round_id(item["topic_id"]) if item["topic_id"] else None
        if group:
            if group not in selected or scope == "unassigned":
                continue
        elif scope == "assigned" or search or topic:
            continue
        if "code" in args and args["code"] != item["code"]:
            continue
        if "tx_hash" in args and args["tx_hash"] != (item.get("tx_hash") or "").lower():
            continue
        by_group[group].append(item)
    if alerts:
        status = args.get("status", "attention")
        # Counters cover all statuses for the selected filter, independent of page.
        result["counts"] = _counts(item for items in by_group.values() for item in items) if available else None
        rows = [_alert(item, selected.get(group)) for group, items in by_group.items() for item in items
                if status in ("all", item["status"]) or (status == "attention" and item["status"] != "confirmed")]
        rows.sort(key=lambda row: (_ORDER[row["status"]], row["code"], row["issue_id"]))
        result["by_code"] = dict(sorted(Counter(row["code"] for row in rows).items()))
    else:
        rows = []
        for group, row in selected.items():
            row.pop("search")
            counts = _counts(by_group[group])
            if args.get("attention", "all") not in ("all", "yes" if counts["attention"] else "no"):
                continue
            rows.append(dict(row, counts=counts))
        rows.sort(key=lambda row: (-row["counts"]["disputed"], -row["counts"]["attention"], int(row["round_id"])))
        # With no project filters the headline must agree with /alerts, even
        # when a finding cannot be tied to any one project.
        include_unassigned = not (search or topic) and args.get("attention", "all") == "all"
        matched = [item for row in rows for item in by_group[row["round_id"]]]
        result["unassigned"] = _counts(by_group[None]) if available and include_unassigned else None
        if include_unassigned:
            matched.extend(by_group[None])
        result["counts"] = _counts(matched) if available else None
        result["observed_rounds"] = sum(row["observed"] is not None for row in rows) if available else None
        result["allocation_totals"] = _allocation_totals(rows, batch) if available else None
    start = args["offset"]
    result.update(total=len(rows), items=rows[start:start+args["limit"]])
    end = start + len(result["items"])
    result["next_offset"] = end if end < len(rows) else None
    return result
