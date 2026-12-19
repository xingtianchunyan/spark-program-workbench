"""Curated Talk references for the December 2026 historical review.

All IDs refer to public Nervos Talk topics. A group describes one round of
funding, never a write or an alias for API requests, amounts or approvals.
"""
from .tracking_dates import date_string


# Representative topic, evidence floor, completion date printed in the report
# (or an explicitly labelled decision), and roles of other same-round topics.
COMPLETED = {
    "10045": (27, "2026-04-22", {"10045": "提案", "10337": "后续更新"}),
    "9700": (13, "2026-02-28", {"9700": "立项公示", "9699": "立项公示"}),
    "8873": (1, "2025-07-31", {"8873": "结项报告", "8874": "结项报告",
                                "8775": "立项公示", "8776": "立项公示"}),
    "9844": (1, "2026-01-14", {"9844": "结项报告", "9582": "立项公示", "9583": "立项公示"}),
    "9726": (1, "2025-12-04", {"9726": "结项报告", "8954": "立项公示", "8955": "立项公示"}),
    "9725": (1, "2025-12-04", {"9725": "结项报告", "8952": "立项公示", "8953": "立项公示"}),
    "9995": (50, "2026-07-14", {"9995": "提案"}),
    "10098": (34, "2026-06-25", {"10098": "提案"}),
    "10212": (43, "2026-09-17", {"10212": "提案"}),
    "10008": (61, "2026-05-13", {"10008": "提案"}),
    "10338": (33, "2026-10-20", {"10338": "提案"}),
    "10448": (30, "2026-11-18", {"10448": "提案"}),
    "10644": (48, "2026-12-17", {"10644": "提案"}),
    "10562": (34, "", {"10562": "提案"}),
    "10385": (31, "", {"10385": "提案"}),
}
COMPLETED_BY_TOPIC = {t: key for key, (_, _, group) in COMPLETED.items() for t in group}
AIRFI = ("9863", "9731", "9733")

# Old floor (1 for a posting-date fallback), reference, event, date, context.
# An undated event is still useful. Do not fabricate a day from a label.
OTHER = {
    "10789": ("Pending", 5, 5, "条件性提醒", "2026-11-05", "仅说明不回复可能关闭，未决定关停。"),
    "10514": ("Unknown", 2, 2, "拒绝通知", "2026-07-25", "提案被拒绝。跟踪分类尚未更新。"),
    "10426": ("Unknown", 4, 4, "拒绝通知", "2026-07-25", "评审结束后拒绝提案。跟踪分类尚未更新。"),
    "8752": ("Unknown", 7, 7, "提案模板", "", "计划规则及模板不对应单个项目。"),
    "9831": ("Unknown", 2, 2, "年度报告", "", "年度报告回顾多个项目。"),
    "10698": ("Closure", 1, 5, "撤回申请", "2026-09-24", "申请人撤回申请。原值为主题发帖日。"),
    "10390": ("Closure", 1, 7, "未确认正式申请", "", "仍在邀请提交申请，未见明确关闭日期。"),
    "10148": ("Closure", 1, 6, "关闭申请", "2026-07-08", "长期无互动，委员会关闭申请。"),
    "10214": ("Closure", 4, 6, "关闭申请", "2026-07-08", "关闭的是本轮申请。重新申请的 #10562 单独统计。"),
    "10131": ("Closure", 2, 19, "终止资助", "2026-05-20", "中期交付未通过，委员会正式终止资助。"),
    "9824": ("Closure", 7, 30, "终止资助", "2026-03-19", "以双语终止公告落款为准。"),
    "10326": ("Closure", 12, 24, "终止项目", "2026-08-12", "第 26 楼补充解释，沿用第 24 楼决定。"),
    "10487": ("Closure", 30, 30, "终止资助", "2026-09-23", "第 32 楼更正范围与预算，未改变第 30 楼决定。"),
    **{t: ("Closure", 5 if t == "9863" else 1, 1, "终止资助", "2026-01-22",
           "AirFi 中英文公示与终止公告属同一轮。日期取公告落款。") for t in AIRFI},
}

# Start dates examined alongside the inversions and two erroneous approvals.
# (old date, new date, reference floor, explanation)
STARTS = {
    "10212": ("2026-07-17", "", 43, "原值为技术方向调整获批日，此前已在开发。未确认实际开工日。"),
    "10098": ("2026-04-11", "2026-04-21", 34, "报告明载 4 月 21 日正式启动开发。4 月 11 日为批准日。"),
    "9995": ("2026-03-03", "", 10, "当时仍待定。未确认开工日，原计划结项日另待核。"),
    "10131": ("2026-04-11", "2026-04-13", 9, "申请人确认当天开工，第 11 楼提交首周进展。原值为批准日。"),
    "10088": ("2026-03-18", "", 8, "第 8 楼仍待定，第 10 楼讨论条件，第 12 楼拒绝。"),
    "10566": ("2026-08-12", "", 7, "该楼明确拒绝申请，旧规则把否定句当成立项。"),
    "10558": ("2026-08-12", "", 6, "该楼明确拒绝提案，旧规则把否定句当成立项。"),
}
INVERTED = ("10212", "10098", "9995", "10131", "10088")
REPORT_FLOORS = {"10212": 4, "10098": 5, "9995": 3}

# (old floor, formal rejection floor, UTC posting day when independently identifiable)
REJECTIONS = {
    "11437": (2, 2, "2026-12-15"),
    "11430": (2, 2, "2026-12-15"),
    "11426": (2, 2, "2026-12-15"),
    "11410": (2, 2, "2026-12-13"),
    "11381": (4, 4, "2026-12-04"),
    "11369": (5, 5, "2026-12-17"),
    "11346": (2, 2, "2026-11-28"),
    "11300": (2, 4, "2026-12-04"),
    "11297": (2, 2, "2026-11-28"),
    "11271": (2, 2, "2026-11-28"),
    "11269": (2, 2, "2026-11-28"),
    "11264": (3, 3, "2026-12-15"),
    "11259": (2, 2, "2026-11-28"),
    "11255": (2, 2, "2026-11-28"),
    "11253": (2, 2, "2026-11-28"),
    "11252": (2, 2, "2026-11-28"),
    "11215": (4, 4, "2026-11-28"),
    "11213": (2, 2, "2026-11-17"),
    "11211": (2, 2, "2026-11-17"),
    "11161": (4, 4, "2026-11-17"),
    "11158": (2, 2, "2026-11-17"),
    "11154": (2, 2, "2026-11-17"),
    "11152": (2, 2, "2026-11-17"),
    "11151": (2, 2, "2026-11-17"),
    "11150": (6, 6, "2026-11-28"),
    "11142": (4, 4, "2026-11-28"),
    "11079": (2, 2, "2026-11-05"),
    "11067": (6, 6, "2026-11-05"),
    "11062": (3, 3, "2026-11-05"),
    "11029": (2, 2, "2026-10-31"),
    "11015": (10, 10, "2026-11-05"),
    "11005": (2, 2, "2026-10-20"),
    "10998": (2, 2, "2026-10-20"),
    "10994": (2, 2, "2026-10-20"),
    "10796": (2, 2, "2026-10-10"),
    "10751": (2, 2, "2026-09-30"),
    "10723": (2, 4, "2026-09-30"),
    "10686": (2, 4, "2026-09-17"),
    "10684": (2, 2, "2026-09-10"),
    "10683": (2, 2, "2026-09-10"),
    "10679": (4, 4, "2026-09-10"),
    "10655": (2, 2, "2026-08-27"),
    "10598": (20, 20, "2026-11-05"),
    "10544": (2, 2, "2026-08-24"),
    "10516": (4, 4, "2026-08-01"),
    "10500": (2, 2, "2026-07-25"),
    "10492": (6, 13, "2026-08-19"),
    "10488": (2, 2, "2026-07-25"),
    "10485": (5, 5, "2026-07-25"),
    "10483": (7, 9, "2026-08-01"),
    "10464": (5, 5, "2026-07-25"),
    "10446": (2, 10, "2026-07-25"),
    "10435": (6, 6, "2026-07-08"),
    "10432": (8, 8, "2026-07-17"),
    "10431": (7, 7, "2026-07-08"),
    "10428": (5, 5, "2026-07-08"),
    "10375": (2, 7, "2026-07-04"),
    "10088": (6, 12, "2026-03-24"),
    "10076": (2, 6, "2026-03-24"),
    "9958": (7, 7, "2026-03-03"),
    "10566": (7, 7, "2026-08-12"),
    "10558": (6, 6, "2026-08-12"),
}

# These two records contain a spurious start only.
START_ONLY = ("10566", "10558")
TARGETS = tuple(dict.fromkeys((*INVERTED, *REJECTIONS, *OTHER)))


def source(topic, floor):
    return f"https://talk.nervos.org/t/{topic}/{floor}"


def facts(topic, status):
    """Only public annotations for the corresponding phase, never arbitrary stored text."""
    if status == "Completion" and topic in COMPLETED_BY_TOPIC:
        key = COMPLETED_BY_TOPIC[topic]
        floor, day, group = COMPLETED[key]
        label = "委员会结项决定" if key in {"10448", "10644"} else "报告列明完成日"
        note = "按同一资助轮次统计，保留各主题的原始记录。"
        if not day:
            label = "结项日期待核"
            note = ("报告日期与委员会最终确认日期不同。" if key == "10562"
                    else "报告中的完成年份早于提案，需复核年份。")
        if topic == "9995":
            note += "原计划结项日依据待核，不能由旧开工日直接推算。"
        return dict(group_id=key, kind=group[topic], related_ids=[k for k in group if k != topic],
                    event_label=label, event_date=day, evidence_url=source(key, floor), note=note)
    if status == "Rejection" and topic in REJECTIONS:
        old, floor, day = REJECTIONS[topic]
        note = (f"第 {floor} 楼为拒绝通知。" if old == floor else
                f"旧日期来自第 {old} 楼，早于第 {floor} 楼拒绝通知。")
        return dict(event_label="拒绝通知（论坛页显）" if topic == "10492" else "拒绝通知（UTC）",
                    event_date=day, evidence_url=source(topic, floor), note=note)
    if topic in OTHER and status == OTHER[topic][0]:
        _, _, floor, label, day, note = OTHER[topic]
        result = {}
        if topic in AIRFI:
            result.update(group_id="9863", related_ids=[t for t in AIRFI if t != topic],
                          kind="终止公告" if topic == "9863" else "立项公示")
        if day:
            label += ("（落款）" if topic in (*AIRFI, "10131", "9824") else
                      "（论坛页显）" if topic in ("10698", "10148", "10214") else "（UTC）")
        return dict(result, event_label=label, event_date=day,
                    evidence_url=source("9863" if topic in AIRFI else topic, floor), note=note)
    return {}


def expected(topic):
    if topic in REPORT_FLOORS:
        return "Completion", REPORT_FLOORS[topic]
    if topic in REJECTIONS:
        return "Rejection", REJECTIONS[topic][0]
    return OTHER[topic][:2]


def plan(topic):
    """No input date or arbitrary target can be specified by a client."""
    status, floor = expected(topic)
    info = facts(topic, status)
    if topic not in START_ONLY:
        if status == "Completion":
            value = info["event_date"]
            reason = f"旧值取自第 {floor} 楼且早于开工。采用委员会结项报告明确列出的完成日期。"
        else:
            value = ""
            reason = info["note"] + "该记录不能作为项目验收结项的依据，清空旧结项日。"
        yield "actual_completion", value, reason + " " + info["evidence_url"]
    if topic in STARTS:
        _, value, number, why = STARTS[topic]
        yield "start_date", value, why + " " + source(topic, number)


def check(row, board):
    """Snapshot-independent, read-only check also used to preview the bounded migration."""
    topic = str(row.get("topic_id"))
    if topic not in TARGETS:
        return ""
    status, floor = expected(topic)
    if row.get("current_status") != status or board != ("" if status == "Unknown" else status):
        return "status_changed"
    if any(k in row for k in ("date_evidence", "evidence_revision", "evidence_complete")):
        return "evidence_changed"
    if any(row.get(k, {}) != {} for k in ("date_sources", "date_reviews", "import_candidates")) or             row.get("date_review_log", []) != []:
        return "protected"
    if topic in STARTS and row.get("start_date") != STARTS[topic][0]:
        return "start_changed"
    old = row.get("actual_completion")
    if topic in START_ONLY:
        if old:
            return "value_changed"
        old = row["start_date"]
    if not old or date_string(old) != old:
        return "value_changed"
    if topic in INVERTED and old >= row["start_date"]:
        return "order_changed"
    events = row.get("stages")
    if not isinstance(events, list) or any(not isinstance(e, dict) or e.get("disputed") for e in events):
        return "stage_conflict"
    if floor == 1:
        match = old == row.get("proposal_date")
    else:
        labels = ("In-Progress",) if topic in START_ONLY else ("Closure", "Completion")
        first = next((e for e in events if e.get("status") in labels and e.get("post_number")), {})
        match = first.get("post_number") == floor and first.get("date") == old
    return "eligible" if match else "stage_mismatch"
