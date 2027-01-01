"""Render a self-contained, read-only treasury checklist. No report data in scripts."""
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from html import escape

_PROJECT = (("候选项目", "name"), ("归属", "attribution_status"), ("公开批准依据", "approved"),
            ("多签入金", "amount"), ("核实到的实付", "verified_paid"), ("费用 CKB", "fees_ckb"), ("退回主钱包", "refund"),
            ("多签余额（CKB）", "balance_ckb"), ("状态（参考）", "status"), ("项目多签地址", "wallet"))
_TX = (("日期（北京时间）", "day"), ("方向", "direction"), ("金额", "amount"),
       ("用途", "purpose"), ("依据类型", "purpose_status"), ("交易哈希", "tx_hash"))
_DIRECTION = {"in": "存款 / Deposit", "out": "提款 / Withdrawal", "self": "内部整理"}
_ACTIONS = {"新增": "new", "保留": "same", "未对照": "unknown", "待核": "review"}


def _copy(text):
    return ('<button type="button" title="点击复制">' + escape(str(text)) + '</button>'
            if text not in ("", None) else '<span>—</span>')


def _details(row):
    if "block" not in row:
        return ""
    change = escape(row["delta_ckb"])
    fee = escape(row["fee_ckb"])
    lines = [f'区块 {int(row["block"]):,} · 主钱包净变动 {change} CKB · 本方手续费 {fee} CKB']
    for cell in row["outputs"]:
        value = escape(cell["amount"] + " " + cell["asset"])
        capacity = ""
        if cell["asset"] == "USDI":
            amount = Decimal(cell["capacity_shannons"]) / 10**8
            capacity = f' · 承载容量 {amount:,f} CKB'
        lines.append(f'输出 #{int(cell["index"])}　{value}{capacity}　' + _copy(cell["peer"]))
    return '<details><summary>查看交易依据</summary>' + '<br>'.join(lines) + '</details>'


def _table(title, fields, rows):
    header = ''.join(f'<th scope="col">{label}</th>' for label, _ in fields)
    counts = Counter(row["action"] for row in rows)
    stats = '　'.join(f'{escape(k)} {v}' for k, v in sorted(counts.items()))
    parts = [f'<section><h2>{title} <small>共 {len(rows)} 行　{stats}</small></h2><div class="scroll"><table>',
             f'<thead><tr><th scope="col">核对</th>{header}</tr></thead><tbody>']
    for row in rows:
        action = row["action"]
        kind = _ACTIONS.get(action, "edit")
        pending = "yes" if (row.get("purpose_pending") or action == "待核" or
                            row.get("public_commitment", {}).get("status", "已核实") != "已核实" or
                            not row.get("attribution", {}).get("paid_complete", True)) else "no"
        fee = "yes" if row.get("high_fee") else "no"
        parts.append(f'<tr data-kind="{kind}" data-review="{pending}" data-fee="{fee}"><td><label><input type="checkbox"> {escape(action)}</label>')
        if row.get("purpose_pending"):
            parts.append("<small>用途待核</small>")
        if row.get("high_fee"):
            parts.append('<small>手续费 ≥ 1 CKB</small>')
        if row.get("old"):
            parts.append('<small>' + escape(row["old"]) + '</small>')
        parts.append('</td>')
        for _, key in fields:
            value = row.get(key)
            if key == "direction":
                value = _DIRECTION.get(value, value)
            extra = ""
            if key == "tx_hash":
                extra = _details(row)
            elif key == "attribution_status" and row.get("attribution"):
                extra = "<small>" + escape(row["attribution"]["reason"]) + "</small>"
            elif key == "verified_paid" and row.get("attribution"):
                if not row["attribution"].get("paid_complete"):
                    extra = "<small>凭证未齐，仅列已核部分</small>"
            elif key == "approved" and row.get("public_commitment"):
                extra = "<small>" + escape(row["public_commitment"]["status"]) + "</small>"
            elif key == "purpose" and row.get("purpose_source"):
                extra = '<small>' + escape(row["purpose_source"]) + '</small>'
            elif key == "name" and row.get("topic_id"):
                extra = '<small>论坛 #' + escape(row["topic_id"]) + '</small>'
            parts.append('<td>' + _copy(value) + extra + '</td>')
        parts.append('</tr>')
    return ''.join(parts) + '</tbody></table></div></section>'


def _amount(value, unit):
    return _copy(f"{Decimal(value):,f} {unit}")


def render(report):
    """Amounts remain decimal text throughout. Unknown totals must stay unknown."""
    summary = report["summary"]
    cards = []
    for key, label in (("funding", "拨入项目多签"), ("refund", "退回主钱包"), ("net", "净调拨")):
        totals = summary[key]
        value = ('待核' if totals is None else
                 _amount(totals["ckb"], "CKB") + _amount(totals["usdi"], "USDI"))
        cards.append(f'<div>{label}<strong>{value}</strong></div>')
    stable = _amount(summary["balance_usdi"], "USDI") if "balance_usdi" in summary else ""
    cards.append('<div>主钱包余额<strong>' + _amount(summary["balance_ckb"], "CKB") + stable + '</strong></div>')
    exchange = ""
    if summary.get("annotated_exchange_ckb") is not None:
        count = int(summary["annotated_exchange_count"])
        amount = Decimal(summary["annotated_exchange_ckb"])
        exchange = f'<p>对照资料标注了 {count} 笔兑换，主钱包实收合计 <b>{amount:,f} CKB</b>。兑换用途为人工说明，未独立核实。已计入入账，不重复累加。</p>'
    fees = ""
    if summary.get("high_fee_count"):
        count = int(summary["high_fee_count"])
        total = Decimal(summary["fees_ckb"])
        fees = f'<p>主钱包手续费合计 <b>{total:,f} CKB</b>，其中 {count} 笔达到 1 CKB 的复核阈值。可筛选「较高手续费」查看，费用不计入项目分配。</p>'
    label = escape(report.get("reference_label") or "离线核对")
    source = escape(report.get("source") or "未提供表格来源")
    problems = [escape(issue) for issue in report["exceptions"]]
    if summary["unmapped_wallets"]:
        problems.insert(0, f'还有 {int(summary["unmapped_wallets"])} 个多签未确认归属。')
    alerts = '<aside><b>需人工核对</b><ul>' + ''.join(f'<li>{x}</li>' for x in problems) + '</ul></aside>' if problems else ''
    tables = _table("资金分配", _PROJECT, report["projects"]) + _table("主钱包交易", _TX, report["transactions"])
    # Isolate checkbox progress across snapshots, even when the block ceiling is unchanged.
    key = sha256((source + tables + alerts).encode()).hexdigest()
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Spark 资金池核对清单</title><style>{_CSS}</style></head><body data-batch="{key}">
<header><h1>Spark 资金池核对清单</h1>
<p>{label}　·　采集区块上限 {int(report['block_ceiling']):,}　·　对照来源 {source}</p>
<div class="cards">{''.join(cards)}</div>
<p>按项目多签实际入账列示，退回单列。入金可含预留。批准各币种不叠加，实付列只含定位到的凭证，空值待核。差异不构成任何改账指令。</p>
{exchange}{fees}{alerts}</header>
<nav><select aria-label="筛选记录"><option value="">全部记录</option><option value="new">新增</option>
<option value="edit">有差异</option><option value="review">待核</option><option value="fee">较高手续费</option><option value="same">保留</option>
<option value="unknown">未对照</option></select><input type="search" placeholder="项目、日期、地址或哈希" aria-label="查找记录">
<label><input type="checkbox" id="hide"> 隐藏已核对</label><output></output></nav>
<p>点击字段复制。勾选只记录本机进度。差异针对原表的金额、方向和北京时间，项目名称、状态与外部用途依赖对照资料。</p>
{tables}<div id="notice" role="status"></div><script>{_JS}</script></body></html>"""


_CSS = """
*{box-sizing:border-box}body{font:14px/1.55 system-ui,sans-serif;color:#193849;background:#f5f8fa;margin:2% auto;width:min(96%,1440px);overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
h1{font-size:26px;margin:12px 0 4px}header p{margin:8px 0;color:#405969}h2 small{font-size:14px;margin-left:12px}summary{cursor:pointer;color:#007667}details{font-family:system-ui,sans-serif;margin-top:6px}h2{font-size:19px}small{font-weight:400;color:#506476}td small{display:block;margin-top:6px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr));gap:10px}
.cards div{background:white;border-top:3px solid #087769;padding:14px}.cards strong{display:block;font-size:17px}
aside{background:#fff1d3;border-left:4px solid #d28a1c;padding:10px 16px}ul{margin:4px 0}
nav{position:sticky;top:0;z-index:2;display:flex;flex-wrap:wrap;gap:12px;align-items:center;background:white;padding:10px;border:1px solid #d6e3e8}
select,input{font:inherit;padding:5px;accent-color:#087769;max-width:100%}label{white-space:nowrap;cursor:pointer}
.scroll{max-height:68vh;overflow:auto}table{background:white;border-spacing:0;width:100%;table-layout:fixed;min-width:1090px}
th,td{padding:10px;text-align:left;vertical-align:top;border-bottom:1px solid #d6e3e8}
th{position:sticky;top:0;background:#183c49;color:white}section:first-child table{min-width:1700px}th:first-child{width:12%}th:last-child{width:25%}section:last-of-type th:nth-child(5){width:23%}
td:last-child{font:13px/1.5 monospace}tr:nth-child(even){background:#f6f9fb}
[data-kind=new] td:first-child{background:#d5f4e8;color:#006456}
[data-kind=edit] td:first-child,[data-kind=review] td:first-child{background:#ffefca;color:#894d02}
button{display:block;max-width:100%;font:inherit;color:inherit;text-align:left;overflow-wrap:anywhere;cursor:copy;padding:2px 0;background:none;border:0;user-select:text}
button:hover,button:focus-visible{background:#d4efe9}#notice:not(:empty){position:fixed;bottom:16px;left:50%;transform:translateX(-50%);padding:9px 16px;background:#183c49;color:white}
@media print{nav,#notice{display:none}.scroll{max-height:none;overflow:visible}table{min-width:0}th{position:static;color:black}tr{break-inside:avoid}}
"""

_JS = """
const pick=s=>document.querySelector(s), rows=[...document.querySelectorAll('tbody tr')];
const mode=pick('select'), query=pick('input[type=search]'), hide=pick('#hide'), notice=pick('#notice');
const norm=s=>s.toLowerCase().replaceAll(',','');
function filter(){
  let visible=0,done=0;
  for(const row of rows){
    const checked=row.querySelector('input').checked;
    const exclude=['review','fee'].includes(mode.value) ? row.dataset[mode.value]!=='yes' : mode.value&&row.dataset.kind!==mode.value;
    row.hidden=Boolean((hide.checked&&checked)||exclude||!norm(row.textContent).includes(norm(query.value.trim())));
    if(!row.hidden)visible++;
    if(checked)done++;
  }
  pick('output').textContent='显示 '+visible+' 行　已核对 '+done+' / '+rows.length+' 行';
}
rows.forEach((row,i)=>{
  const key='spark.treasury.'+document.body.dataset.batch+'.'+i, box=row.querySelector('input');
  try{box.checked=localStorage.getItem(key)==='1'}catch{}
  box.onchange=()=>{try{localStorage.setItem(key,box.checked?'1':'0')}catch{notice.textContent='本次关闭后进度将清除'}filter()};
});
for(const el of [mode,query,hide])el.oninput=filter;
filter();
let timer;
document.addEventListener('click',async event=>{
  const button=event.target.closest('button');
  if(!button)return;
  try{await navigator.clipboard.writeText(button.textContent);notice.textContent='已复制'}
  catch{window.getSelection().selectAllChildren(button);notice.textContent='文字已选中，请手动复制'}
  clearTimeout(timer);timer=setTimeout(()=>notice.textContent='',2000);
});
"""
