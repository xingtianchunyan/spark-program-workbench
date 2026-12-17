from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import approval_notice, grant_quote, liaison_corpus, mcp_access
from .config import AUTO_NOTION, BUILD_VERSION, DATA_DIR, DISPLAY_HOST, HOST, NOTION_TOKEN, PORT, ROOT, SESSION_SECRET, TEAM_MODE, load_workspace_config, load_env, setting_bool
from . import access_codes, ai_usage, chain, data_export, draft_situations, draft_templates, drafting_characters, role_reply_templates
from .forum import (ai_json, extract_completion, extract_new_project, extract_weekly_update,
                    fetch_topic, normalized_posts)
from . import legacy, meeting_agenda, meeting_drafts, pre_review, project_tracking, review_basis, review_import, review_publication, wallet_auth, weekly_report
from .notion import NotionClient, NotionConflict, NotionError
from . import notion_preview, business_records, panel_details
from . import execution_context, execution_signals, execution_funds, execution_scenes
from . import agenda_rounds, review_suggestions, live_meeting, weekly_minutes, voice_provider, voice_vocabulary
from . import execution_decisions, minute_suggestion, minutes_brief, minutes_edit, minutes_view, topic_titles, weekly_roster
from .storage import PRE_REVIEW_META_PREFIX, PhraseConflict, ReviewConflict, Store, checksum, utcnow
from .workflows import NotionAutomation, WorkflowInputError, payload_from_json, REQUIRED_NEW_PROJECT


REQUIRED_WEEKLY = ("topic_id", "project_name", "update_key", "date", "progress")
REQUIRED_COMPLETION = ("topic_id", "project_name", "team", "start_date", "completion_date",
                       "funding_amount", "wallet", "total_funding", "expected_completion", "status")


def _call_ai(operation: str, *args, **kwargs):
    with ai_usage.operation(operation):
        return tracker_module().call_ai_api(*args, **kwargs)


def enrich_notion_payload(workflow: str, payload: dict) -> dict:
    """必填字段缺失时，自动从 Talk 主题提取补齐（对齐桌面版的自动提取行为）。

    用户已填写的字段始终优先；仅填充空缺字段。提取失败（如无 AI Key）时原样返回。
    """
    required = {"new-project": REQUIRED_NEW_PROJECT, "weekly": REQUIRED_WEEKLY,
                "completion": REQUIRED_COMPLETION}.get(workflow, ())
    if not required or all(payload.get(name) for name in required):
        return payload
    topic_id = str(payload.get("topic_id") or "")
    if not topic_id:
        return payload
    merged = dict(payload)
    try:
        topic = fetch_topic(topic_id)
        if workflow == "new-project":
            base = extract_new_project(topic)
        elif workflow == "weekly":
            base = extract_weekly_update(topic, 0) or {}
        else:
            base = extract_completion(topic, _base_payload(topic_id),
                                      WORKSPACE["select_values"]["completed"])
            # 本地没有 in_progress 载荷时（如直接结项/关停的帖子），先从 Notion
            # 进行中库回读基础字段，再用 AI 从帖子正文补充提取剩余必填项。
            missing_after = [name for name in required if not merged.get(name) and not base.get(name)]
            if missing_after:
                try:
                    for key_, value in automation().read_ongoing_base(topic_id).items():
                        if not base.get(key_) and value not in (None, ""):
                            base[key_] = value
                except Exception:
                    pass
                missing_after = [name for name in required if not merged.get(name) and not base.get(name)]
            if missing_after:
                supplement = _extract_from_posts(topic, missing_after)
                for key_, value in supplement.items():
                    if not base.get(key_) and value not in (None, "", []):
                        base[key_] = value
        for key, value in base.items():
            if not merged.get(key) and value not in (None, "", []):
                merged[key] = value
        if workflow == "completion" and not merged.get("expected_completion"):
            # 从未入库的项目没有预计完成日期记录，以结项日期兜底
            merged["expected_completion"] = merged.get("completion_date") or ""
        if workflow == "new-project":
            # 兜底：批准时分配金额 = 总资助金额；无交易记录时已发放记 0%
            if not merged.get("allocated_amount") and merged.get("total_funding"):
                merged["allocated_amount"] = merged["total_funding"]
            if not merged.get("distributed"):
                merged["distributed"] = "0%"
    except Exception:
        pass
    return merged


def _extract_from_posts(topic: dict, fields: list[str]) -> dict:
    """从帖子正文用 AI 补充提取指定字段，只返回确实出现的值，不得猜测。"""
    posts = normalized_posts(topic)
    prompt = f"""从以下 Spark Program 项目帖子中提取字段：{', '.join(fields)}。
只提取帖子中明确出现的信息，不得猜测或编造；找不到的字段返回空字符串。
funding_amount/total_funding 用帖子原文的数字与币种；wallet 是 CKB 地址（ckb1... 或 ckt1...）。
日期一律 YYYY-MM-DD。team 取项目团队/申请人名称。
返回一个 JSON 对象，键正好是：{', '.join(fields)}。
帖子：{json.dumps(posts, ensure_ascii=False)[:50000]}"""
    value = ai_json(prompt)
    return {k: v for k, v in value.items() if isinstance(v, (str, int, float))}


STATIC = Path(__file__).resolve().parent / "static"
WORKSPACE = load_workspace_config()
STORE = Store()
WALLET_BINDINGS = wallet_auth.bindings(legacy.COMMITTEE_MEMBERS) if TEAM_MODE else {}
WALLET_ONLY_LOGIN = TEAM_MODE and setting_bool("SPARK_WALLET_ONLY_LOGIN")
PUBLIC_BOARD_BUCKETS = ("submitted", "pending", "in_progress", "rejection", "completion", "closure")
PUBLIC_SPARK_BUCKETS = ("pre_review", "non_proposal", "official")
LOCAL_CSRF = secrets.token_urlsafe(32)
TRACKER_MODULE = None
REFRESH_LOCK = threading.Lock()
LAUNCH_NONCE = os.environ.get("SPARK_LAUNCH_NONCE", "")
CLIENT_LOCK = threading.Lock()
CLIENTS: dict[str, float] = {}
CLIENT_EVER_CONNECTED = False
CLIENT_EMPTY_SINCE: float | None = None
ACTIVE_REQUESTS = 0
CLIENT_STALE_AFTER = 90.0
AUTO_SHUTDOWN_EMPTY_GRACE = 8.0


def _forum_settings_payload() -> dict:
    return {"talk_username": legacy.forum_binding(), "talk_password_saved": bool(legacy.forum_password())}


def _committee_talk_name(value: str | None) -> str:
    return (value or "").strip().removeprefix("@").casefold()


def _ensure_talk_user(forum_username: str, *, initial_role: str = "viewer") -> dict | None:
    """Provision a verified committee member without granting publishing privileges."""
    with STORE.transaction() as conn:
        bound = conn.execute("SELECT * FROM users WHERE lower(forum_username)=?", (forum_username,)).fetchall()
        if bound:
            return dict(bound[0]) if len(bound) == 1 and bound[0]["enabled"] else None
        existing = conn.execute("SELECT * FROM users WHERE lower(username)=?", (forum_username,)).fetchall()
        if existing:
            # Never attach a Talk identity to an unbound privileged local account by name alone.
            if len(existing) != 1 or not existing[0]["enabled"] or existing[0]["forum_username"] or existing[0]["role"] != "viewer":
                return None
            row = dict(existing[0])
            conn.execute("UPDATE users SET forum_username=? WHERE username=?", (forum_username, row["username"]))
            row["forum_username"] = forum_username
            return row
        conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                     (forum_username, STORE.hash_password(secrets.token_urlsafe(24)),
                      initial_role, forum_username, 1, utcnow()))
    STORE.audit(forum_username, "talk_auto_provision", forum_username, {"role": initial_role})
    return {"username": forum_username, "forum_username": forum_username, "role": initial_role}


_LOGIN_ATTEMPTS: dict[str, list[float]] = {}


def _login_throttled(ip: str) -> bool:
    """登录限流：每 IP 每分钟最多 8 次访问密钥尝试。"""
    now = time.monotonic()
    window = [t for t in _LOGIN_ATTEMPTS.get(ip, []) if now - t < 60]
    throttled = len(window) >= 8
    if not throttled:
        window.append(now)
    _LOGIN_ATTEMPTS[ip] = window
    if len(_LOGIN_ATTEMPTS) > 5000:
        _LOGIN_ATTEMPTS.clear()
    return throttled


def _resolve_login_user(code: str) -> dict | None:
    """Consume a single-use code and retain only its explicitly bound workbench role."""
    if not code.strip():
        return None
    name = access_codes.consume(code, store=STORE, secret=SESSION_SECRET)
    if name not in legacy.COMMITTEE_MEMBERS:
        return None
    return _ensure_talk_user(name)


def _guest_workbench(session: dict) -> dict:
    """Project only public forum metadata from the board cache."""
    board = legacy.load_cache()
    fields = ("id", "title", "author", "original_poster_username", "created_at", "tags", "posts_count")

    def public_posts(posts: list[dict]) -> list[dict]:
        return [
            {**{field: post[field] for field in fields if field in post},
             "url": f"https://talk.nervos.org/t/{post['id']}"}
            for post in posts if re.fullmatch(r"[0-9]+", str(post.get("id")))
        ]

    classified = board.get("classified") or {}
    public_classified = {key: public_posts(classified.get(key) or []) for key in PUBLIC_BOARD_BUCKETS}
    spark = classified.get("spark_program") or {}
    public_classified["spark_program"] = {key: public_posts(spark.get(key) or []) for key in PUBLIC_SPARK_BUCKETS}
    return {
        "board": {"classified": public_classified, "last_update": board.get("last_update")},
        "timeline": public_posts(legacy.timeline(board)),
        "session": {"username": "访客", "role": "guest", "auth_method": "wallet",
                    "csrf_token": session["csrf_token"]},
        "config": {"team_mode": True},
    }


def _team_token_hash(token: str) -> str:
    # Previous sessions may have been issued for non-committee or local-password logins.
    return hashlib.sha256(("talk-committee-v1:" + token).encode()).hexdigest()


def _wallet_login_available() -> bool:
    return bool(WALLET_BINDINGS) or (WALLET_ONLY_LOGIN and wallet_auth.available())


def _topic_text_cached(topic_id: str) -> dict:
    from .config import CACHE_PATH
    try:
        cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    bucket = cache.setdefault("topic_text_cache", {})
    entry = bucket.get(str(topic_id))
    if entry and time.time() - entry.get("fetched_at", 0) < 3600:
        return entry["value"]
    value = legacy.topic_text(str(topic_id))
    bucket[str(topic_id)] = {"fetched_at": time.time(), "value": value}
    try:
        CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return value


def _render_draft(plan):
    env = load_env()
    provider = plan["provider"]
    api_key = env.get("SPARK_KIMI_API_KEY") if provider == "kimi" else env.get("SPARK_AI_API_KEY")
    long_running = "超时" in plan["template_name"] or "[zz]" in plan["template_name"]
    timeout = 300 if long_running else 120

    sources = review_basis.generation_sources(plan)
    approval = plan["draft_context"].get("approval")
    if plan.get("interim_text"):
        prompt = "按阶段性回复模板确认收到材料，未调用模型。"
        content = plan["interim_text"]
    elif approval and not plan["stages"]:
        prompt = "按已核对的范围和金额分段生成立项通知，未调用模型。"
        content = ""
    elif plan["draft_context"].get("fixed_decision") and not plan["stages"]:
        prompt = "按本轮已确认的执行决议生成通知，未调用模型。"
        content = ""
    elif plan.get("fixed_body"):
        prompt = f"按「{plan['template_name']}」固定模板填入本次付款记录。"
        content = plan["fixed_body"]
    else:
        prompt = plan["stages"][0]["prompt"]
        if not approval:
            prompt = review_basis.annotate_prompt(prompt, sources)
        content, error = _call_ai("reply_draft", provider, api_key, prompt, plan["model"], timeout=timeout)
        if error:
            raise RuntimeError(error)
        if (not content or not content.strip()) and not plan.get("proposal_rejection"):
            raise RuntimeError("AI 返回空草稿")
    if not approval:
        content = business_records.take_minutes(plan, content or "")
    if not plan.get("interim_text"):
        content = review_basis.finish_draft(plan, content, sources)
    return prompt, content


def _cache_review_draft(plan: dict, content: str, analysis: str = "", *, week: str = "", target: dict | None = None,
                        minutes_guard=None, companion=None) -> int | tuple[int, int] | None:
    """生成成功后保存草稿，保留已有的人工修改和审阅记录。"""
    topic_id = str(plan.get("topic_id") or "")
    content = (content or "").strip()
    if not topic_id or not content:
        return None
    title = str((plan.get("post") or {}).get("title") or "")
    url = str((plan.get("post") or {}).get("full_url") or f"https://talk.nervos.org/t/{topic_id}")
    return STORE.save_review_draft(topic_id, title, url, str(plan.get("template_name") or ""),
                                   content, analysis, basis=plan.get("draft_basis"), replace_untouched=False,
                                   reply_week=week, target_id=target["id"] if target else None,
                                   target_revision=target["revision"] if target else "",
                                   target_round_token=target["round_token"] if target else "",
                                   minutes_guard=minutes_guard, companion=companion)


def _cached_review_topic_tags(drafts: list[dict], board: dict) -> dict[str, list[str]]:
    topic_ids = {str(draft["topic_id"]) for draft in drafts}
    raw_groups = board.get("all_posts") or {}
    # The manually added board rows used an empty tag list even when the original was tagged.
    manual_ids = {str(post.get("id")) for post in raw_groups.get("manual") or []}
    classified_ids = topic_ids - manual_ids
    tags = {str(post["id"]): meeting_drafts.topic_tags(post)
            for post in legacy.timeline(board)
            if str(post.get("id")) in classified_ids and isinstance(post.get("tags"), list)}
    for source, posts in raw_groups.items():
        if source != "manual":
            tags.update({str(post["id"]): meeting_drafts.topic_tags(post) for post in posts or []
                         if str(post.get("id")) in topic_ids and isinstance(post.get("tags"), list)})
    return tags


def _current_forum_weekly() -> dict | None:
    value = STORE.get_meta(weekly_report.META_KEY)
    return json.loads(value) if value else None


def _forum_weekly_payload(report):
    return {"report": report, "agenda": weekly_report.agenda(report, legacy.load_cache())}


def _agenda_decision(row: dict) -> dict:
    record = json.loads(row["value"])
    record["storage_id"] = row["key"][len(PRE_REVIEW_META_PREFIX):]
    if "week" not in record:
        timestamp = record["report_version"] or record["created_at"]
        record["week"] = meeting_agenda.report_week({"period": record["report_period"],
                                                    "imported_at": timestamp})
    return record


def _pre_review_decisions(topic_id: str = "") -> list[dict]:
    prefix = PRE_REVIEW_META_PREFIX
    if topic_id:
        rows = STORE.query("SELECT key,value FROM meta WHERE key=? OR key GLOB ? ORDER BY key",
                           (prefix + topic_id, prefix + "????-??-??:" + topic_id))
    else:
        rows = STORE.query("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key", (prefix + "*",))
    records = {}
    for row in rows:
        record = _agenda_decision(row)
        key = (record["week"], record["topic_id"])
        if key not in records or ":" in record["storage_id"]:
            records[key] = record
    return list(records.values())


def _pre_review_decision(topic_id: str, *, week: str = "", decision_id: str = "") -> dict | None:
    return next((record for record in _pre_review_decisions(topic_id)
                 if (not week or record["week"] == week)
                 and (not decision_id or record["id"] == decision_id)), None)


def _meeting_week(meeting: dict | None) -> str:
    try:
        return meeting_agenda.week_start(str((meeting or {}).get("date") or utcnow()))
    except ValueError:
        return meeting_agenda.week_start(utcnow())


def _weekly_meeting(meeting_id):
    meeting = weekly_minutes.meeting(STORE, meeting_id)
    if meeting:
        week = _meeting_week(meeting)
        rounds = {business_records.meeting_topic(r): business_records.round_number(r.get("round"))
                  for r in meeting["resolutions"]}
        meeting["manual_topics"] = [topic
            for manual in legacy.load_data().get("meetings", [])
            if not manual.get("automatic") and business_records.date_week(manual.get("date")) == week
            for resolution in manual.get("resolutions") or []
            if (topic := business_records.meeting_topic(resolution)) in rounds
            and business_records.round_number(resolution.get("round")) in ("", rounds[topic])]
    return meeting


def _find_meeting(meeting_id):
    return _weekly_meeting(meeting_id) or next((m for m in legacy.load_data().get("meetings", [])
                                               if str(m.get("id")) == meeting_id), None)


def _weekly_source(meeting):
    return bool(meeting and (meeting.get("automatic") or meeting.get("supplement_week")))


def _draft_opinions(payload: dict) -> tuple[dict | None, str, dict | None]:
    topic_id = legacy.topic_id_from_url(str(payload.get("topic_url") or payload.get("topic_id") or ""))
    meeting_id = str(payload.get("meeting_id") or "")
    meeting = None
    if meeting_id:
        meeting = _find_meeting(meeting_id)
        week = _meeting_week(meeting)
    else:
        week = str(payload.get("opinion_week") or _meeting_week(None))
    meeting_agenda.opinion_key(topic_id, week)
    context = STORE.agenda_context(topic_id,week)
    prior = context.get("prior_publication")
    from_opinions = not meeting_id and (payload.get("opinion_batch") or payload.get("opinion_fingerprint")
                                        or (payload.get("opinion_week") and "target_id" not in payload))
    if prior and (_weekly_source(meeting) or from_opinions):
        raise ReviewConflict("此前评审已发布，请开启新一轮评审后再起草")
    # A separate imported resolution may stand on its own, without stale votes.
    snapshot = None if prior or context["closed"] else meeting_agenda.opinion_snapshot(week,context["items"])
    if snapshot and context.get("bucket"):
        previous = STORE.query("""SELECT published_floor FROM review_drafts WHERE topic_id=? AND reply_week<=?
                                 AND published_floor IS NOT NULL ORDER BY published_floor DESC LIMIT 1""",
                               (topic_id,week))
        if previous:
            snapshot["last_reply_floor"] = previous[0]["published_floor"]
    if snapshot and context.get("warning"):
        snapshot["review_warning"] = context["warning"]
    fingerprint = payload.get("opinion_fingerprint")
    if payload.get("opinion_batch") and (meeting_id or not fingerprint or not payload.get("opinion_week")):
        raise ValueError("请先读取会前意见批量清单，再选中项目起草")
    if fingerprint is not None and (snapshot or {}).get("fingerprint", "") != fingerprint:
        raise ReviewConflict("会前意见已更新，请重新读取清单")
    return snapshot, week, meeting


def _pre_topics(week):
    topics = {row["topic_id"] for row in _pre_review_decisions() if row["week"]==week}
    for row in STORE.query("SELECT topic_id,bucket FROM agenda_rounds WHERE week=?",(week,)):
        if row["bucket"]=="pre_review":
            topics.add(row["topic_id"])
        else:
            topics.discard(row["topic_id"])
    return topics


def _draft_choice_hint(topic_id: str, week: str, meeting=None) -> dict:
    existing = STORE.query("""SELECT id FROM review_drafts WHERE topic_id=? AND reply_week=?
        AND published_post_id IS NULL LIMIT 1""", (topic_id, week))
    context = STORE.agenda_context(topic_id,week)
    if _weekly_source(meeting) and context.get("prior_publication"):
        return {"selected": False, "blocked": "此前评审已发布，请开启新一轮评审后再起草"}
    warning = context.get("warning")
    warnings = ["生成前可选择新建回复或重新生成已有草稿"] if existing else []
    if warning:
        warnings.append(warning)
    return {"selected": not warning, "requires_confirmation": bool(warning), "warnings":warnings}


def _validate_draft_template(template: str, templates: dict) -> None:
    if template and template != role_reply_templates.AUTO_TEMPLATE and template not in templates:
        raise ValueError("请选择有效模板")


def _weekly_pre_review_plan(report) -> dict:
    if not report:
        raise ValueError("请先到上会项目导入周报")
    template = report.get("pre_review_template") or weekly_report.PRE_REVIEW_TEMPLATE
    week = meeting_agenda.report_week(report)
    already_decided = {record["topic_id"]: record for record in _pre_review_decisions()
                       if record["week"] == week}
    rows = []
    for item in _forum_weekly_payload(report)["agenda"]:
        if not item["new_main"]:
            continue
        topic_id = item["topic_id"]
        decision = already_decided.get(topic_id)
        ready = bool(topic_id and item["bucket"] == "pre_review" and not decision)
        if ready:
            reason = "本期新提案，生成前核对 Talk 最新状态和公开回复"
        elif decision:
            reason = "已有委员会可见的预审决议"
        else:
            reason = "上会分类未列为待预审"
        rows.append({
            "topic_id": topic_id, "project": item["title"], "template": template,
            "main_post_url": f"https://talk.nervos.org/t/{topic_id}" if topic_id else "",
            "action": "generate" if ready else "skip",
            "status": "pending" if ready else ("success" if decision else "skipped"),
            "decision": decision["outcome"] if decision else "",
            "selected": ready, "match_reason": reason,
            "note": next((entry["summary"] for entry in item["entries"] if entry["priority"] in (1, 2)), ""),
        })
    ready = sum(row["selected"] for row in rows)
    return {"kind": "weekly_pre_review", "report_version": report["imported_at"], "items": rows,
            "period": report["period"], "total": len(rows), "ready": ready, "skipped": len(rows) - ready}


def _generate_pre_review_decision(payload: dict, actor: str, *, week: str = "", source: str = "manual",
                                  forum_username: str | None = None) -> dict:
    if payload.get("meeting_id"):
        raise ValueError("个人预审决议请直接选择提案主帖")
    started_at = utcnow()
    weekly_version = str(payload.get("weekly_pre_review") or "")
    report = _current_forum_weekly() if weekly_version or payload.get("use_weekly_report") is True else None
    topic_id = legacy.topic_id_from_url(str(payload.get("topic_url") or payload.get("topic_id") or ""))
    if weekly_version:
        candidates = _weekly_pre_review_plan(report)
        if weekly_version != candidates["report_version"]:
            raise ValueError("周报已更新，请重新读取本周预审")
        if not any(row["topic_id"] == topic_id and row["action"] == "generate" for row in candidates["items"]):
            raise weekly_report.PreReviewSkip("该帖已有预审决议，或已不在本期预审清单")
    requested_week = str(payload.get("opinion_week") or "")
    week = meeting_agenda.validate_week(week or (meeting_agenda.report_week(report) if weekly_version else
                                                 requested_week or meeting_agenda.week_start(started_at)))
    if report and not weekly_version and (requested_week or source == "board") and meeting_agenda.report_week(report) != week:
        report = None
    opinions = meeting_agenda.opinion_snapshot(week, STORE.meeting_opinions(topic_id, week))
    plan = legacy.ai_draft_plan({**payload, "board_pre_review": source == "board"}, forum_weekly=report,
                                committee_opinions=opinions, forum_username=forum_username)
    if not plan["is_pre_review"]:
        raise ValueError("请使用预审模板生成预审决议")
    provider = plan["provider"]
    ai_key = load_env().get("SPARK_KIMI_API_KEY" if provider == "kimi" else "SPARK_AI_API_KEY")
    analysis, error = _call_ai("pre_review",
        provider, ai_key, plan["stages"][0]["prompt"], plan["model"], timeout=300)
    if error:
        raise RuntimeError(error)
    analysis = (analysis or "").strip()
    outcome, reason = pre_review.recommendation(analysis), pre_review.rationale(analysis)
    if not outcome or not reason:
        raise ValueError("模型没有返回有效的预审决议和依据，请重试")
    basis_context = plan["draft_context"]
    record = {
        "id": secrets.token_urlsafe(18), "topic_id": topic_id,
        "title": plan["post"]["title"], "url": plan["post"]["full_url"], "author": plan["post"]["author"],
        "template": plan["template_name"], "outcome": outcome, "reason": reason[:800], "analysis": analysis,
        "created_at": utcnow(), "week": week, "source": source, "report_version": weekly_version,
        "report_period": report["period"] if weekly_version else "",
        "sources": basis_context["sources"], "materials": basis_context["materials"],
        "knowledge_mode": basis_context["knowledge_mode"],
        "draft_situation": {**basis_context["draft_situation"],
                            "conclusion": {"id": draft_situations.PRE_REVIEW_OUTCOMES[outcome],
                                           "label": outcome, "source": "本次个人预审"}}
    }
    record["storage_id"] = f"{week}:{topic_id}"
    meta_key = PRE_REVIEW_META_PREFIX + record["storage_id"]
    with STORE.transaction() as conn:
        if weekly_version:
            current = conn.execute("SELECT value FROM meta WHERE key=?", (weekly_report.META_KEY,)).fetchone()
            if not current or json.loads(current["value"])["imported_at"] != weekly_version:
                raise ValueError("周报已更新，请重新读取本周预审")
        if (source != "manual" or weekly_version) and conn.execute(
                "SELECT 1 FROM meta WHERE key=?", (meta_key,)).fetchone():
            raise weekly_report.PreReviewSkip("该帖已有预审决议")
        old_key = PRE_REVIEW_META_PREFIX + topic_id
        old_row = conn.execute("SELECT key,value FROM meta WHERE key=?", (old_key,)).fetchone()
        if old_row and _agenda_decision(old_row)["week"] == week:
            if source != "manual" or weekly_version:
                raise weekly_report.PreReviewSkip("该帖已有预审决议")
            conn.execute("DELETE FROM meta WHERE key=?", (old_key,))
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (meta_key, json.dumps(record, ensure_ascii=False)))
    STORE.audit(actor, "pre_review_decision_generated", topic_id, {"outcome": outcome, "decision_id": record["id"]})
    return record


_PRE_REVIEW_IMPORT_PREFIX = "pre_review_import:"
_PRE_REVIEW_IMPORT_LOCK = threading.RLock()
_PRE_REVIEW_GENERATION_LOCK = threading.Lock()
_ACTIVE_PRE_REVIEW_IMPORTS = set()


def _pre_review_import(source: str) -> dict | None:
    with _PRE_REVIEW_IMPORT_LOCK:
        value = STORE.get_meta(_PRE_REVIEW_IMPORT_PREFIX + source)
        if not value:
            return None
        job = json.loads(value)
        job["running"] = source in _ACTIVE_PRE_REVIEW_IMPORTS
        if not job["running"]:
            for item in job["items"]:
                if item["status"] == "pending":
                    item.update(status="failed", error="导入中断，请重试未完成的提案")
        return job


def _save_pre_review_import(job: dict) -> None:
    STORE.set_meta(_PRE_REVIEW_IMPORT_PREFIX + job["source"], json.dumps(job, ensure_ascii=False))


def _run_pre_review_import(job: dict, actor: str) -> None:
    source = job["source"]
    try:
        for item in job["items"]:
            if item["status"] != "pending":
                continue
            topic_id = item["topic_id"]
            try:
                with _PRE_REVIEW_GENERATION_LOCK:
                    if _pre_review_decision(topic_id, week=job["week"]):
                        item["status"] = "reused"
                    else:
                        payload = {"template": weekly_report.PRE_REVIEW_TEMPLATE, **job.get("draft_options", {}),
                                   "topic_id": topic_id,
                                   "weekly_pre_review": job["report_version"]}
                        _generate_pre_review_decision(payload, actor, week=job["week"], source=source,
                                                      forum_username=job.get("forum_username"))
                        item["status"] = "saved"
            except weekly_report.PreReviewSkip as exc:
                item.update(status="skipped", error=str(exc))
            except Exception as exc:
                item.update(status="failed", error=str(exc)[:500] or "生成预审决议失败")
            _save_pre_review_import(job)
    finally:
        with _PRE_REVIEW_IMPORT_LOCK:
            _ACTIVE_PRE_REVIEW_IMPORTS.discard(source)


def _start_pre_review_import(job: dict, actor: str, *, report: dict | None = None) -> None:
    source = job["source"]
    if report is None:
        _save_pre_review_import(job)
    else:
        with STORE.transaction() as conn:
            conn.executemany("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", [
                (weekly_report.META_KEY, json.dumps(report, ensure_ascii=False)),
                (_PRE_REVIEW_IMPORT_PREFIX + source, json.dumps(job, ensure_ascii=False)),
            ])
    if any(item["status"] == "pending" for item in job["items"]):
        _ACTIVE_PRE_REVIEW_IMPORTS.add(source)
        try:
            threading.Thread(target=_run_pre_review_import, args=(job, actor), daemon=True).start()
        except RuntimeError:
            _ACTIVE_PRE_REVIEW_IMPORTS.discard(source)
            raise


def _new_pre_review_import(source: str, started_at: str, week: str, candidates: dict,
                           report_version: str = "", *, draft_options: dict | None = None,
                           forum_username: str | None = None) -> dict:
    return {"source": source, "started_at": started_at, "week": week, "report_version": report_version,
            "draft_options": draft_options or {}, "forum_username": forum_username,
            "items": [{"topic_id": topic_id, "title": title, "status": "pending"}
                      for topic_id, title in candidates.items()]}


def _pre_review_import_options(data: dict) -> dict:
    template = str(data.get("template") or weekly_report.PRE_REVIEW_TEMPLATE)
    if template != weekly_report.PRE_REVIEW_TEMPLATE:
        structure = legacy.merged_templates().get(template, {}).get("structure") or {}
        if structure.get("kind") != "pre_review":
            raise ValueError("批量预审请使用个人预审模板")
    settings = legacy.ai_settings()
    mode = str(data.get("knowledge_mode") or "")
    if mode and mode not in draft_templates.KNOWLEDGE_MODES:
        raise ValueError("知识检索方式无效")
    return {"template": template, "provider": str(data.get("provider") or settings["provider"]),
            "model": str(data.get("model") or settings["model"]), "knowledge_mode": mode,
            "character": str(data.get("character") or ""),
            "use_weekly_report": data.get("use_weekly_report") in (True, "true")}


def _live_member(session, *, speech=False):
    name = _committee_talk_name(session.get("forum_username"))
    if name in legacy.COMMITTEE_MEMBERS:
        return name
    if speech and not TEAM_MODE:
        return session["username"]
    raise PermissionError("请先绑定委员会账号")


def _meeting_opinion_identity(session: dict) -> str:
    name = _committee_talk_name(session["forum_username"])
    return name if name in legacy.COMMITTEE_MEMBERS else session["username"]


def _meeting_opinion_can_vote(session: dict) -> bool:
    return _committee_talk_name(session.get("forum_username")) in meeting_agenda.VOTING_MEMBERS


def _records(*, connection=None):
    meetings = [dict(m) for m in legacy.load_data().get("meetings", []) if isinstance(m, dict)]
    records = business_records.project(STORE, meetings, _pre_review_decisions(), project_tracking.load(),
                                       connection=connection, board=legacy.load_cache(), current_week=_meeting_week(None))
    return {"records": records, "meetings": meetings}


def _can_confirm_week(session):
    return session["role"] != "viewer" and (
        not TEAM_MODE or _committee_talk_name(session.get("forum_username")) == "xingtianchunyan")


def _include_weeks(value, session):
    with STORE.read_snapshot() as conn:
        value["weeks"] = minutes_view.build(value["meetings"], value["records"], memos=minutes_edit.memos(conn))
    value["can_confirm_week"] = _can_confirm_week(session)
    return value


def _weekly_rows(data, *, connection=None):
    week = meeting_agenda.validate_week(str(data.get("week") or ""))
    if connection is None:
        with STORE.read_snapshot() as conn:
            return _weekly_rows(data, connection=conn)
    value = _records(connection=connection)
    weeks = minutes_view.build(value["meetings"], value["records"], memos=minutes_edit.memos(connection))
    rows = next((w["rows"] for w in weeks if w["week"] == week), [])
    return week, {row["key"]: row for row in rows}, value["records"]


def _checked_week_row(rows, item):
    if not isinstance(item, dict) or not isinstance(item.get("key"), str):
        raise ValueError("请选择周纪要条目")
    row = rows.get(item["key"])
    if not row or not row["revision"] or row["revision"] != item.get("revision"):
        raise ReviewConflict("周纪要已更新，请刷新后重新核对该项")
    return row


def _edit_week_row(session, data):
    if session["role"] == "viewer":
        raise PermissionError("只读用户不能编辑纪要")
    # Serialize the source check and the single-item update with other edits.
    with STORE.transaction() as conn, legacy._LOCK:
        week, rows, _ = _weekly_rows(data, connection=conn)
        row = _checked_week_row(rows, data)
        if (row["source"] != "manual" or data.get("memo_only") is True
                or row.get("review_scene") or data.get("review_scene")) and not _can_confirm_week(session):
            raise PermissionError("请由联络员编辑自动汇总的周纪要")
        if "ai_suggestion" in data:
            if not (mcp_access.enabled() and session.get("auth_method") == "wallet" and _can_confirm_week(session)):
                raise PermissionError("请由联络员使用绑定钱包核对建议")
            from .mcp_tools import consume_minutes
            consume_minutes(conn, session["username"], str(data["ai_suggestion"]), WALLET_BINDINGS, week, row)
        result = minutes_edit.save(conn, week, row, data)
        if week == _meeting_week(None) and row["phase"] in weekly_roster.RECURRING:
            # A note can be the week's first edit, before the first agenda sync.
            weekly_roster.capture(conn, week, classified=(legacy.load_cache() or {}).get("classified") or {})
    STORE.audit(session["username"], "weekly_minutes_edited", row["topic_id"],
                {"week": week, "source": row["source"], "round": row["round"], **result})
    return result


def _check_meeting_changes(conn, session, before, after):
    def structured(meetings):
        return any(isinstance(row, dict) and row.get("review_scene") for m in meetings
                   if isinstance(m, dict) and isinstance(m.get("resolutions"), list)
                   for row in m["resolutions"])
    if structured(before) or structured(after):
        if not _can_confirm_week(session):
            # Older editors can still maintain unrelated non-execution meetings.
            if [m for m in before if structured([m])] != [m for m in after if structured([m])]:
                raise PermissionError("请由联络员编辑执行评审记录")
        execution_funds.validate_meetings(conn, before, after)


def _write_meeting(session, payload, meeting_id="", *, delete=False):
    """Validate the complete replacement before the legacy atomic file write."""
    with STORE.transaction() as conn, legacy._LOCK:
        before = legacy.load_data().get("meetings", [])
        current = next((m for m in before if meeting_id and str(m.get("id")) == meeting_id), {})
        after = [m for m in before if m is not current]
        if not delete:
            legacy._validate_execution_rows(payload.get("resolutions"))
            proposed = dict(current, **payload)
            if not meeting_id:
                proposed["date"] = proposed.get("date") or dt.date.today().isoformat()
            proposed["id"] = meeting_id or "new"
            if current:
                after = [proposed if m is current else m for m in before]
            else:
                after.append(proposed)
        _check_meeting_changes(conn, session, before, after)
        if delete:
            return legacy.delete_meeting(meeting_id)
        return legacy.update_meeting(meeting_id, payload) if meeting_id else legacy.new_meeting(payload)


def _replace_section(session, data):
    name, value = str(data.get("section") or ""), data.get("value")
    if name in {"templates", "core_templates"}:
        raise ValueError("请从回复模板编辑器逐项保存，不能整体覆盖模板或历史归档")
    if name != "meetings":
        return legacy.replace_section(name, value)
    with STORE.transaction() as conn, legacy._LOCK:
        if not isinstance(value, list) or not all(isinstance(m, dict) for m in value):
            raise ValueError("JSON 顶层必须是会议数组")
        for meeting in value:
            legacy._validate_execution_rows(meeting.get("resolutions"), options_only=True)
        _check_meeting_changes(conn, session, legacy.load_data().get("meetings", []), value)
        return legacy.replace_section(name, value)


def _week_action(session, data, *, preview):
    if not _can_confirm_week(session):
        raise PermissionError("请由联络员核对周纪要")

    def check(conn):
        week, rows, records = _weekly_rows(data, connection=conn)
        row = _checked_week_row(rows, data)
        if not row["confirmable"] or live_meeting.pending(conn, row["topic_id"], week):
            raise ReviewConflict("该项状态已变化、仍在会上讨论或已有正式记录，请刷新后核对")
        record = next(r for r in records if r["week"] == week and r["topic_id"] == row["topic_id"])
        return week, row, record

    if preview:
        with STORE.read_snapshot() as conn:
            week, row, record = check(conn)
        if row["phase"] == "in_progress" and row["majority"] in ("", "待定"):
            raise ValueError("尚无明确多数，请直接核对阶段性回复，或编辑本周决议")
        suggestion = minute_suggestion.summarize(row["project"], row["phase"], row["majority"],
                                                  record["opinions"], _call_ai)
        # The model runs outside the DB transaction. Recheck on return.
        with STORE.read_snapshot() as conn:
            check(conn)
        return suggestion

    with STORE.transaction() as conn:
        week, row, record = check(conn)
        if row.get("legacy_pre_review"):
            minutes_view.prepare_legacy_round(conn, row, week)
        result = weekly_minutes.confirm(conn, row["topic_id"], week, _meeting_opinion_identity(session),
                                        data, utcnow())
    STORE.audit(session["username"], "weekly_minutes_confirmed", row["topic_id"],
                {"week": week, "decision": result["decision"]})
    return {"resolution": result}


def _minutes_selection(session, data, *, topic_id=None, meeting=None, connection=None):
    """Bind checked rows to the exact stored source. Never trust client-supplied indices."""
    if session["role"] == "viewer":
        raise PermissionError("只读用户不能批量起草")
    items = data.get("minutes_selection")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ValueError("请勾选要起草的周纪要条目")
    if topic_id is not None and (len(items) != 1 or "target_id" in data or data.get("opinion_batch")):
        raise ValueError("周纪要仅支持逐项新建草稿，不可覆盖已有回复")
    week, rows, _ = _weekly_rows(data, connection=connection)
    selected = [_checked_week_row(rows, item) for item in items]
    if len({row["key"] for row in selected}) != len(selected):
        raise ValueError("请勿重复选择周纪要条目")
    for row in selected:
        if not row["selectable"] or not row["meeting_id"] or row["meeting_id"] != data.get("meeting_id"):
            raise ReviewConflict("该项暂不可起草，或决议来源已变化，请刷新周纪要")
        if meeting is not None:
            if _meeting_week(meeting) != week:
                raise ReviewConflict("会议周次已变化，请刷新周纪要")
            meeting_drafts.validated_resolution(meeting, row["meeting_id"], row["resolution_index"],
                                                 row["resolution_fingerprint"], row["topic_id"])
        if topic_id is not None and (
                row["topic_id"] != topic_id or type(data.get("resolution_index")) is not int
                or row["resolution_index"] != data["resolution_index"]
                or row["resolution_fingerprint"] != data.get("resolution_fingerprint")
                or (row.get("opinion_fingerprint") or "") != data.get("opinion_fingerprint", "")):
            raise ReviewConflict("起草依据与勾选项不一致，请重新核对")
    # Imported minutes can lack a phase. Bind the checked agenda stage beside
    # the stored source without changing its fingerprint or accepting client hints.
    return {row["resolution_index"]: row["phase"] for row in selected}


def _review_context(draft, session=None, *, connection=None):
    record = next((r for r in _records(connection=connection)["records"] if r["topic_id"] == draft["topic_id"]
                   and r["week"] == draft["reply_week"]), {})
    if not topic_titles.usable_title(draft.get("title"), draft["topic_id"]):
        draft["title"] = record.get("title") or "#" + draft["topic_id"]
    item = next((d for d in record.get("drafts", []) if d["id"] == draft["id"]), {})
    draft.update(record_alerts=item.get("reasons", []), record_notices=item.get("notices", []),
                 decision_stamp=item.get("decision_stamp"))
    if session and draft["comments"]:
        query = "SELECT username,forum_username FROM users"
        users = connection.execute(query) if connection is not None else STORE.query(query)
        review_suggestions.decorate(draft, session, {row["username"]: row["forum_username"] for row in users},
                                    local=not TEAM_MODE)
    return draft


def _agenda_title(topic_id, week):
    pre = _pre_review_decision(topic_id, week=week)
    if pre:
        return pre.get("title") or "#" + topic_id
    report = _current_forum_weekly()
    if report and meeting_agenda.report_week(report) == week:
        for item in _forum_weekly_payload(report)["agenda"]:
            if str(item.get("topic_id")) == topic_id and item.get("bucket") in agenda_rounds.BUCKETS:
                return item.get("title") or "#" + topic_id
    if week == _meeting_week(None):
        items = legacy.meeting_items_get(refresh_if_empty=False).get("items") or {}
        for bucket in agenda_rounds.BUCKETS:
            for item in items.get(bucket, []):
                if str(item.get("post_id")) == topic_id:
                    return item.get("title") or "#" + topic_id
    return ""


def _visible_order(cached):
    items = cached.get("items") or {}
    return {bucket: [str(row["post_id"]) for row in items.get(bucket, [])]
            for bucket in live_meeting.BUCKETS}


def _sync_agenda(refreshed):
    week = _meeting_week(None)
    refreshed = weekly_roster.current_agenda(week, refreshed)
    pre = _pre_review_decisions()
    cards = {}
    for p in pre:
        if p["week"] == week:
            cards[str(p["topic_id"])] = dict(bucket="pre_review",title=p.get("title"))
    report = _current_forum_weekly()
    weekly = (_forum_weekly_payload(report)["agenda"]
              if report and meeting_agenda.report_week(report) == week else [])
    for row in weekly:
        if row["bucket"] in agenda_rounds.BUCKETS:
            cards[str(row["topic_id"])] = dict(bucket=row["bucket"],title=row["title"])
    for topic, signal in refreshed.get("applicant_updates",{}).items():
        if signal["bucket"] in ("pending","in_progress","pre_review"):
            cards[topic] = dict(signal)
    for bucket in reversed(agenda_rounds.BUCKETS):
        for row in (refreshed.get("items") or {}).get(bucket,[]):
            cards[str(row["post_id"])] = dict(row,bucket=bucket)
    board = (legacy.load_cache() or {}).get("classified") or {}
    for bucket in ("submitted","pending","in_progress"):
        for row in board.get(bucket) or []:
            topic = str(row.get("id"))
            if topic in cards:
                cards[topic]["bucket"] = bucket
            elif bucket in ("pending", "in_progress"):
                cards[topic] = dict(bucket=bucket, title=row.get("title"))
    with STORE.transaction() as conn:
        for old in conn.execute("SELECT * FROM applicant_floors"):
            if old["topic_id"] in cards:
                cards[old["topic_id"]]["previous_floor"] = max(json.loads(old["floors"]),default=0)
        panel_details.remember_posts(conn, refreshed)
        execution_signals.capture(conn, week, refreshed, cards=cards)
        agenda_rounds.sync(conn,week,cards,pre,utcnow())
        opinions, rounds = agenda_rounds.weekly_context(conn, week)
        decisions = {(p["week"], str(p["topic_id"])): p for p in pre}
        panel = _panel_topics(conn, week, refreshed, weekly, decisions, rounds,
                              (report or {}).get("agenda_week"), opinions)
        weekly_roster.capture(conn, week, classified=board, panel=panel, refreshed=refreshed)
        if refreshed.get("updated_at"):
            # _MEETING_ITEMS is in memory. Keep just the visible, ordered IDs
            # across deploys, never treating the whole project tracker as due.
            conn.execute("INSERT OR REPLACE INTO meta VALUES('panel_agenda',?)",
                         (json.dumps(dict(week=week, order=_visible_order(refreshed))),))
        if mcp_access.enabled():
            from .mcp_tools import save_agenda
            save_agenda(conn, refreshed, legacy.applicant_snapshot())


def _meeting_opinion_payload(topic_id: str, week: str, session: dict) -> dict:
    info = STORE.agenda_context(topic_id,week)
    items = meeting_agenda.opinion_items(info["items"])
    extra = {}
    if info.get("bucket") == "in_progress":
        with STORE.read_snapshot() as conn:
            extra["execution"] = execution_context.describe(conn, topic_id, week)
    return {**extra, "items": items, "number": info.get("number", 1),
            "ballot_rules": meeting_agenda.ballot_rules(), **meeting_agenda.ballot_summary(items),
            "floor":info.get("floor"),"change":info.get("change",""),"bucket":info.get("bucket"),
            "token":info["token"],"warning":info.get("warning",""),"closed":info["closed"],
            "can_restart":bool(info.get("bucket") and week==_meeting_week(None)
                               and session["role"] in ("operator","administrator","approver")),
            "username": _meeting_opinion_identity(session), "can_vote": _meeting_opinion_can_vote(session)}


def _panel_topics(conn, week, cached, weekly, decisions, rounds, automatic, opinions):
    """Full meeting order before any personal filters, mirroring renderMeetingItems."""
    cached = weekly_roster.current_agenda(week, cached)
    order = _visible_order(cached)
    if not cached.get("updated_at") and not any(order.values()):
        saved = conn.execute("SELECT value FROM meta WHERE key='panel_agenda'").fetchone()
        snapshot = json.loads(saved[0]) if saved else {}
        if snapshot.get("week") == week:
            order = snapshot["order"]
    report = {str(row["topic_id"]): row for row in weekly if row["bucket"] in live_meeting.BUCKETS}
    importing = {topic for topic, row in report.items()
                 if automatic and row["bucket"] == "pre_review" and row.get("new_main")}
    grouped = {bucket: [] for bucket in live_meeting.BUCKETS}
    seen = set()

    def append(topic, bucket):
        if topic in seen or not re.fullmatch(r"[1-9][0-9]{0,14}", topic):
            return
        queued = bucket is None
        bucket = rounds.get(topic, {}).get("bucket", bucket)
        if (not queued and bucket == "in_progress" and not opinions.get(topic)
                and not rounds.get(topic, {}).get("execution_override")
                and execution_signals.describe(conn, topic, week).get("quiet")):
            return
        if bucket in grouped:
            grouped[bucket].append(topic)
            seen.add(topic)

    for bucket, topics in order.items():
        for topic in topics:
            if topic not in importing and (topic not in report or report[topic]["bucket"] == bucket):
                append(topic, bucket)
    for topic, row in report.items():
        if topic not in importing:
            append(topic, row["bucket"])
    for topic, info in rounds.items():
        if info["bucket"] == "pre_review" and not info.get("prior_publication") and (
                topic not in importing or opinions.get(topic) or info.get("since") or info.get("past")
                or info.get("pre_week") or info.get("warning")):
            append(topic, "pre_review")
    for when, topic in decisions:
        if when == week:
            append(topic, "pre_review")
    for topic in live_meeting.queued_topics(conn, week):
        append(topic, None)

    # Same outcome groups and newest-first ordering as the website. Unclassified
    # projects retain their source order. Never revive a pre-review after restart.
    groups = {key: [] for key in (*pre_review.OUTCOMES, "")}
    for topic in grouped["pre_review"]:
        info = rounds.get(topic, {})
        decision = decisions.get((week, topic))
        if not decision or decision.get("created_at", "") < info.get("since", ""):
            decision = decisions.get((info.get("pre_week"), topic)) or {}
        outcome = decision.get("outcome", "")
        groups.get(outcome, groups[""]).append((topic, decision.get("created_at", "")))
    for outcome, group in groups.items():
        if outcome:
            group.sort(key=lambda pair: pair[1], reverse=True)
    return grouped["in_progress"] + grouped["pending"] + [
        topic for group in groups.values() for topic, _ in group]


def _review_panel(session):
    """Current, visible committee work only. No dashboard, settings, or credentials for other services."""
    member = _meeting_opinion_identity(session)
    week = _meeting_week(None)
    cards = []
    cached = legacy.meeting_items_get(refresh_if_empty=False) or {}
    report = _current_forum_weekly()
    weekly = (_forum_weekly_payload(report)["agenda"]
              if report and meeting_agenda.report_week(report) == week else [])
    notes = {str(row["topic_id"]): "\n".join(e["summary"] for e in row["entries"] if e.get("summary"))
             for row in weekly if row["bucket"] in live_meeting.BUCKETS}
    decisions = {(row["week"], str(row["topic_id"])): row for row in _pre_review_decisions()}
    visible = {str(row["post_id"]): row for rows in (cached.get("items") or {}).values() for row in rows}
    meetings = legacy.load_data().get("meetings", [])
    with STORE.read_snapshot() as conn:
        opinions, rounds = agenda_rounds.weekly_context(conn, week)
        topics = _panel_topics(conn, week, cached, weekly, decisions, rounds,
                               (report or {}).get("agenda_week"), opinions)
        for topic in topics:
            info = rounds.get(topic)
            if not info:  # POST start syncs new cards. GET must not create a round.
                continue
            own = next((v for v in opinions.get(topic, []) if v["username"] == member), {})
            card = visible.get(topic, {})
            cards.append(dict(topic_id=topic, title=info.get("title") or topic, bucket=info["bucket"],
                              summary=notes.get(topic) or card.get("ai_summary") or "",
                              update=str(card.get("latest_op_content") or "")[:1600],
                              closed=agenda_rounds.closed(conn, topic, week, info),
                              number=info["number"], floor=info.get("floor"), warning=info.get("warning"),
                              inherited=bool(own.get("origin_week")), voted=bool(own.get("decision"))))
            if info["bucket"] == "in_progress":
                cards[-1]["execution"] = execution_context.describe(conn, topic, week, meetings=meetings)
    directory = panel_details.choices(topics, rounds, weekly_roster.current_agenda(week, cached), weekly)
    return dict(member=member, can_vote=_meeting_opinion_can_vote(session), week=week,
                csrf_token=session["csrf_token"], projects=cards, meeting_topics=topics, build_version=BUILD_VERSION,
                detail_projects=directory)


def _proposal_detail(session, topic):
    week = _meeting_week(None)
    board = legacy.load_cache() or {}
    report = _current_forum_weekly()
    weekly = (weekly_report.agenda(report, board)
              if report and meeting_agenda.report_week(report) == week else [])
    cached = weekly_roster.current_agenda(week, legacy.meeting_items_get(refresh_if_empty=False) or {})
    pre = _pre_review_decisions(topic)
    meetings = [dict(m) for m in legacy.load_data().get("meetings", []) if isinstance(m, dict)]
    with STORE.read_snapshot() as conn:
        records = business_records.project(STORE, list(meetings), pre, project_tracking.load(),
                                           connection=conn, board=board, current_week=week)
        return panel_details.detail(conn, topic=topic, member=_meeting_opinion_identity(session),
                                    week=week, cached=cached, board=board, weekly=weekly, pre_reviews=pre,
                                    records=records, meetings=meetings)


def _active_pre_review(topic,week):
    info = STORE.agenda_context(topic,week)
    if info.get("bucket","pre_review")!="pre_review" or info["closed"]:
        return None
    current = _pre_review_decision(topic,week=week)
    if current and current.get("created_at","")>=info.get("since",""):
        return current
    if info.get("pre_week"):
        return _pre_review_decision(topic,week=info["pre_week"])
    return None


LAST_REFRESH_AT: float | None = None
SCHEDULER_INTERVAL = 60.0
SCHEDULER_MIN_GAP = 2 * 3600.0
SCHEDULER_TZ = dt.timezone(dt.timedelta(hours=8))


def browser_exe() -> str | None:
    """找一个可用的 Chromium 内核浏览器可执行文件（用于无痕打开）。"""
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def open_link_privately(url: str) -> dict:
    """优先用浏览器无痕窗口打开链接（对齐桌面版【删除标签】任务的双击行为）。"""
    exe = browser_exe()
    if exe:
        flag = "--incognito" if "chrome.exe" in exe.lower() else "--inprivate"
        import subprocess
        subprocess.Popen([exe, flag, url], shell=False)
        return {"ok": True, "mode": "private"}
    webbrowser.open(url)
    return {"ok": True, "mode": "default"}


def scheduled_refresh_loop() -> None:
    """定时刷新守护：北京时间 8:00-20:00、距上次≥2小时、且有页面在线时静默刷新。"""
    global LAST_REFRESH_AT
    while True:
        time.sleep(SCHEDULER_INTERVAL)
        try:
            now = time.monotonic()
            with CLIENT_LOCK:
                has_clients = bool(CLIENTS)
            if not has_clients:
                continue
            beijing_hour = dt.datetime.now(SCHEDULER_TZ).hour
            if not (8 <= beijing_hour < 20):
                continue
            if LAST_REFRESH_AT is not None and now - LAST_REFRESH_AT < SCHEDULER_MIN_GAP:
                continue
            if not REFRESH_LOCK.acquire(blocking=False):
                continue
            REFRESH_LOCK.release()
            result = refresh_board(actor="scheduler")
            if result.get("status") in {"ok", "partial"}:
                LAST_REFRESH_AT = time.monotonic()
        except Exception:
            traceback.print_exc()


def _sync_liaison_corpus():
    known = [r["topic_id"] for r in STORE.query(
        "SELECT DISTINCT topic_id FROM review_drafts WHERE published_post_id IS NOT NULL")]
    return liaison_corpus.sync(known)


def publication_scan_loop() -> None:
    while True:
        try:
            now = dt.datetime.now(SCHEDULER_TZ)
            if now.hour >= 4:
                with STORE.transaction() as conn:
                    claimed = conn.execute("""INSERT INTO meta(key,value) VALUES ('publication_scan_day',?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value<excluded.value""",
                        (now.date().isoformat(),)).rowcount
                if claimed:
                    authors = set(legacy.COMMITTEE_MEMBERS)
                    authors.update(row["forum_username"] for row in STORE.query(
                        "SELECT forum_username FROM users WHERE enabled=1 AND forum_username IS NOT NULL"))
                    result = review_publication.scan_publications(STORE, fetch_topic, authors)
                    STORE.audit("scheduler", "review_publication_scan", now.date().isoformat(), result)
                    # Piggyback on the once-per-day claim, never on the interactive drafting path.
                    _sync_liaison_corpus()
        except Exception:
            traceback.print_exc()
        time.sleep(SCHEDULER_INTERVAL)


def client_event(action: str, client_id: str) -> int:
    global CLIENT_EVER_CONNECTED, CLIENT_EMPTY_SINCE
    if not client_id or len(client_id) > 128 or not all(ch.isalnum() or ch in "-_" for ch in client_id):
        raise ValueError("无效的页面客户端标识")
    now = time.monotonic()
    with CLIENT_LOCK:
        if action in {"open", "heartbeat"}:
            CLIENTS[client_id] = now
            CLIENT_EVER_CONNECTED = True
            CLIENT_EMPTY_SINCE = None
        elif action == "close":
            CLIENTS.pop(client_id, None)
            if CLIENT_EVER_CONNECTED and not CLIENTS and CLIENT_EMPTY_SINCE is None:
                CLIENT_EMPTY_SINCE = now
        else:
            raise ValueError("无效的页面客户端动作")
        return len(CLIENTS)


def auto_shutdown_monitor(server: ThreadingHTTPServer) -> None:
    """Stop only after the final page leaves and in-flight work is complete."""
    global CLIENT_EMPTY_SINCE
    started = time.monotonic()
    while True:
        time.sleep(1.0)
        now = time.monotonic()
        with CLIENT_LOCK:
            stale = [client_id for client_id, seen in CLIENTS.items() if now - seen > CLIENT_STALE_AFTER]
            for client_id in stale:
                CLIENTS.pop(client_id, None)
            if CLIENTS:
                CLIENT_EMPTY_SINCE = None
            elif CLIENT_EVER_CONNECTED and CLIENT_EMPTY_SINCE is None:
                CLIENT_EMPTY_SINCE = now
            empty_for = now - CLIENT_EMPTY_SINCE if CLIENT_EMPTY_SINCE is not None else 0.0
            should_stop = CLIENT_EVER_CONNECTED and not CLIENTS and empty_for >= AUTO_SHUTDOWN_EMPTY_GRACE
            no_page_timeout = not CLIENT_EVER_CONNECTED and now - started >= 120.0
            active = ACTIVE_REQUESTS
        with _PRE_REVIEW_IMPORT_LOCK:
            importing = bool(_ACTIVE_PRE_REVIEW_IMPORTS)
        if (should_stop or no_page_timeout) and active == 0 and not importing:
            print("No active browser pages; stopping local service.", flush=True)
            server.shutdown()
            return


def tracker_module():
    global TRACKER_MODULE
    if TRACKER_MODULE is None:
        TRACKER_MODULE = legacy.tracker_module()
    return TRACKER_MODULE


def automation() -> NotionAutomation:
    return NotionAutomation(NotionClient(NOTION_TOKEN, WORKSPACE["api_version"]), STORE, WORKSPACE)


def chain_rpc() -> chain.ChainRPC:
    return chain.ChainRPC()


def _chain_notion() -> Any:
    """链上检索的 Notion 依赖。未配置 Token 时返回 None：检索照常进行，
    只是不与 Notion 表对账（全部报 missing / 多签无项目清单）。"""
    if not NOTION_TOKEN:
        return None
    return automation().notion


def _chain_limit(query: dict, default: int = 500, maximum: int = 2000) -> int:
    raw = (query.get("limit") or [""])[0]
    try:
        return max(1, min(int(raw), maximum)) if raw else default
    except ValueError:
        return default


def quick_links() -> dict[str, str]:
    values = {
        "dashboard": "https://app.notion.com/p/CKB-Spark-Program-Dashboard-2a0639bc0d1b833ca3ca010fd134795b",
        "project_list": "https://app.notion.com/p/e95639bc0d1b83f5952d811d03c925b3",
        "fund_pool": "https://app.notion.com/p/146639bc0d1b83c18f1181a8fa1c9261",
        "contacts": "https://www.notion.so/Spark-Program-Mini-Grants-1da24205dae080978340d534c2f4a94d",
    }
    try:
        values.update(tracker_module().QUICK_LINKS)
    except Exception:
        pass
    return values


# ===== Notion 本地反向代理 =====
# evergreen-stream-df9.notion.site 对公开页面也下发 X-Frame-Options: SAMEORIGIN
# 与受限 CSP，平台级禁止外部嵌入。本地工作台 (127.0.0.1) 与 iframe 是同级源，
# 由本服务反向代理文档并剥除帧限制头、把相对资源引用改写成 notion.site 绝对地址，
# 使脚本/样式直连 notion.site 加载（子资源不受 X-Frame-Options 限制）。
NOTION_UPSTREAM_BASE = "https://evergreen-stream-df9.notion.site"
NOTION_PROXY_TIMEOUT = 30
NOTION_PROXY_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
_notion_urlopen = urllib.request.urlopen  # 测试可注入假上游

# 代理响应必须剥除的响应头（值均为小写键）
_PROXY_STRIP_HEADERS = {
    "x-frame-options",                      # 否则 iframe 被浏览器拒绝
    "content-security-policy",              # 限制 iframe 与脚本源，本地嵌入必须去
    "content-security-policy-report-only",
    "set-cookie",                           # 第三方 iframe 场景 cookie 会被拒，留着只报错
    # 逐跳头 / 由本服务重建的头
    "transfer-encoding", "connection", "keep-alive", "content-length",
    "proxy-authenticate", "proxy-authorization", "te", "trailer", "upgrade",
}
# HTML 属性引用形态（不含斜杠，斜杠属于资源前缀）→ 这些前缀开头的相对路径补绝对域名
_PROXY_ATTR_NEEDLES = ('href="', 'src="', 'action="', 'content="', 'url(', '"')
# Notion 现行静态资源前缀：/_assets 为新版前端资源目录，/_next 为旧版，不可删
_PROXY_ASSET_PREFIXES = ("/_assets", "/_next", "/_notion", "/images")
# 前缀级反向代理白名单（写死，不开放任意路径）：SPA 壳内相对引用与同源 XHR
# （loadCachedPageChunkV2 等 POST JSON）经本服务同路径透传到 notion.site。
# 实测工作台自身路由（/、/static/、/api/*）均不在这些前缀下，无前缀方案无冲突。
NOTION_PROXY_PREFIXES = ("/_assets/", "/_next/", "/_notion/", "/images/", "/api/v3/",
                         "/statsig/", "/print.", "/f/", "/katex/")
# Notion 前端会把地址栏规范化为 /<标题>-<32位十六进制页面ID> 并整页跳转（实测行为），
# 因此页面路径必须在根路径下提供代理，否则规范化请求落到工作台 404 直接整页死亡。
# 匹配规则：单段或多段路径，最后一段以 32 位小写十六进制 ID 结尾（标题部分可含字母数字、
# 连字符、下划线、括号、波浪号），且不含点号（排除 /static/ 下的文件）。
_NOTION_PAGE_PATH = re.compile(r"^/[A-Za-z0-9_\-~%/]*[A-Za-z0-9_\-]*-?[0-9a-f]{32}$")


def is_notion_page_path(path: str) -> bool:
    """是否为 Notion 公开页路径（末段以 32 位十六进制页面 ID 结尾、无文件扩展名）。"""
    if "." in path.rsplit("/", 1)[-1]:
        return False
    return bool(_NOTION_PAGE_PATH.match(path))


def rewrite_notion_html(body: bytes) -> bytes:
    """把 Notion HTML 中的相对资源引用改写成 notion.site 绝对地址。

    只替换紧跟 /_assets、/_next、/_notion、/images 的引用，已含域名的绝对地址不受影响。
    """
    text = body.decode("utf-8", errors="replace")
    for needle in _PROXY_ATTR_NEEDLES:
        for prefix in _PROXY_ASSET_PREFIXES:
            text = text.replace(needle + prefix, needle + NOTION_UPSTREAM_BASE + prefix)
    return text.encode("utf-8")


def fetch_notion(target: str, method: str = "GET", body: bytes | None = None,
                 content_type: str | None = None):
    """请求上游固定地址；target 含 path 与 query string。调用方处理 HTTPError。

    POST 时原样转发请求体（loadCachedPageChunkV2 需要）并透传 Content-Type。
    """
    upstream = f"{NOTION_UPSTREAM_BASE}/{target}"
    headers = {
        "User-Agent": NOTION_PROXY_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "identity",  # 不请求压缩，省去解压，浏览器拿到的都是明文
    }
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(upstream, method=method, data=body, headers=headers)
    return _notion_urlopen(request, timeout=NOTION_PROXY_TIMEOUT)


def _base_payload(topic_id: str) -> dict:
    rows = STORE.query("SELECT payload_json FROM sync_jobs WHERE topic_id=? AND workflow='in_progress' ORDER BY updated_at DESC LIMIT 1",
                       (topic_id,))
    if rows and rows[0].get("payload_json"):
        return json.loads(rows[0]["payload_json"])
    projects = STORE.query("SELECT * FROM projects WHERE topic_id=?", (topic_id,))
    row = projects[0] if projects else {}
    return {"topic_id": topic_id, "project_name": row.get("title", "")}


def _board_posts() -> dict[str, dict]:
    """从看板缓存取 topic_id → 帖子信息（标题、作者），用于作业卡片富化。"""
    posts: dict[str, dict] = {}
    try:
        board = legacy.load_cache() or {}
        for group in (board.get("all_posts") or {}).values():
            for post in group or []:
                posts[str(post.get("id"))] = post
        for group in (board.get("classified") or {}).get("spark_program", {}).values():
            for post in group or []:
                posts.setdefault(str(post.get("id")), post)
    except Exception:
        pass
    return posts


def enrich_jobs_state(state: dict) -> dict:
    """给同步作业补充 project_name / applicant，标记已被兄弟任务覆盖的僵尸作业。

    - 历史播种用过 workflow='in-progress'，refresh 用 'in_progress'，两者指向同一
      项目；只要同一 topic 下归一化 workflow 相同且存在 verified/core_verified 的
      兄弟任务，本作业即视为 stale（已被覆盖，无需再执行）。
    - status='ignored' 的作业不再返回（用户手动忽略）。
    """
    projects = {str(row["topic_id"]): row for row in state.get("projects") or []}
    posts = _board_posts()

    def normalize(workflow: str) -> str:
        return "in_progress" if workflow == "in-progress" else workflow

    jobs = [job for job in (state.get("jobs") or []) if job.get("status") != "ignored"]
    # 待执行类作业（queued/ready/needs_input/partial）若存在同 topic 同 workflow 的
    # 兄弟作业已 verified/core_verified/conflict，即视为僵尸。conflict 兄弟说明
    # Notion 中已有同名记录（仅属性不一致）；conflict 作业本身始终展示（需人工核对）。
    covering = ("verified", "core_verified", "conflict")
    for job in jobs:
        topic_id = str(job.get("topic_id") or "")
        payload = job.get("payload") or {}
        project = projects.get(topic_id) or {}
        post = posts.get(topic_id) or {}
        name = (payload.get("project_name") or project.get("title")
                or post.get("title") or "")
        if name:
            job["project_name"] = name
        applicant = (post.get("original_poster_username") or post.get("author") or "")
        if applicant:
            job["applicant"] = applicant
        if job.get("status") in ("queued", "ready", "needs_input", "partial"):
            pair = (topic_id, normalize(job.get("workflow") or ""))
            if any((str(other.get("topic_id") or ""), normalize(other.get("workflow") or "")) == pair
                   and other.get("status") in covering
                   and other.get("idempotency_key") != job.get("idempotency_key")
                   for other in jobs):
                job["stale"] = True
    state["jobs"] = jobs
    return state


def _cached_sync_extraction(operation: str, topic_id: str, topic: dict, arguments: tuple, extract):
    # Only reuse results obtained from the same complete public material and extraction arguments.
    key = f"sync_ai:{operation}:{topic_id}"
    fingerprint = checksum([normalized_posts(topic), topic.get("title"), topic.get("slug"), arguments])
    cached = json.loads(STORE.get_meta(key) or "{}")
    if cached.get("fingerprint") == fingerprint:
        return cached["value"]
    with ai_usage.operation(operation):
        value = extract(topic, *arguments)
    if value is not None and not (topic.get("_fetch_error") or topic.get("_fetch_incomplete")):
        STORE.set_meta(key, json.dumps({"fingerprint": fingerprint, "value": value}, ensure_ascii=False))
    return value


def refresh_board(actor: str = "local-admin") -> dict:
    global LAST_REFRESH_AT
    if not REFRESH_LOCK.acquire(blocking=False):
        return {"status": "busy", "message": "已有刷新任务正在运行"}
    result = {"new_projects": [], "weekly_updates": [], "transitions": [], "errors": [],
              "notion_configured": bool(NOTION_TOKEN), "auto_notion": bool(AUTO_NOTION)}
    try:
        board = tracker_module().fetch_nervos_talk_projects()
        board = legacy.apply_whitelist(board, legacy.load_data().get("board_whitelist", {}))
        legacy.save_cache(board)
        if board.get("errors"):
            result["errors"].extend(board["errors"])
        classified = board.get("classified") or {}
        scanned = sum(len(classified.get(k) or []) for k in
                      ("submitted", "pending", "in_progress", "rejection", "completion", "closure"))
        spark_group = classified.get("spark_program") or {}
        if isinstance(spark_group, dict):
            scanned += sum(len(v) for v in spark_group.values() if isinstance(v, list))
        result["scanned"] = scanned

        # AI 两级分类（对齐桌面版）：proposal / non_proposal，并自动建【预审】【删除标签】任务
        try:
            provider, api_key, model = legacy.ai_credentials()
            classify_ai = getattr(tracker_module(), "classify_spark_posts_with_ai", None)
            if api_key and classify_ai:
                classify_ai(classified, api_key, provider, model)
                board = legacy.apply_whitelist(board, legacy.load_data().get("board_whitelist", {}))
                legacy.save_cache(board)
                classified = board.get("classified") or {}
                result["ai_classified"] = True
                spark_groups = classified.get("spark_program") or {}
                result["ai_classify_counts"] = {
                    "pre_review": len(spark_groups.get("pre_review", [])),
                    "non_proposal": len(spark_groups.get("non_proposal", [])),
                }
                try:
                    added = legacy.auto_create_review_tasks(STORE)
                    if added:
                        result["auto_tasks"] = added
                except Exception as exc:
                    result["errors"].append(f"auto_tasks: {exc}")
        except Exception as exc:
            result["errors"].append(f"ai_classify: {exc}")
        with STORE.transaction() as conn:
            weekly_roster.capture(conn, _meeting_week(None), classified=classified)
        LAST_REFRESH_AT = time.monotonic()
        seeded = STORE.get_meta("board_seeded_v1")
        states = {"in_progress": "in_progress", "completion": "completion", "closure": "closure"}
        whitelist = board.get("board_whitelist") or {}
        def proposal_post(post: dict) -> bool:
            return not project_tracking._related_whitelist_status(
                post, str(whitelist.get(str(post.get("id"))) or ""))
        if not seeded:
            preexisting = {row["topic_id"] for row in STORE.query("SELECT topic_id FROM projects")}
            for bucket, lifecycle in states.items():
                for post in classified.get(bucket, []):
                    if not proposal_post(post):
                        continue
                    topic_id = str(post["id"])
                    if topic_id not in preexisting:
                        STORE.upsert_project(topic_id, post.get("title", ""), post.get("url", ""),
                                             lifecycle, int(post.get("posts_count") or 0))
            STORE.set_meta("board_seeded_v1", utcnow())
            STORE.audit(actor, "board_seeded", "nervos_talk", {"projects": len(STORE.query('SELECT * FROM projects'))})
            result["seeded"] = True

        # Rebuild local↔Notion identity before any automatic write.  This makes
        # fresh installs and restored databases adopt complete manual records
        # instead of creating title-based duplicates.
        if NOTION_TOKEN:
            try:
                runner = automation()
                if hasattr(runner, "reconcile_notion"):
                    overview = runner.reconcile_notion(actor)
                    result["notion_reconciled"] = {
                        "matched": len(overview.get("matched_projects") or []),
                        "verified": len(overview.get("verified_jobs") or []),
                        "conflicts": overview.get("conflicts") or [],
                    }
            except Exception as exc:
                result["errors"].append(f"Notion 对账失败，已停止本轮自动写入: {exc}")
                STORE.audit(actor, "notion_reconcile_failed", "", {"error": str(exc)})
                # A failed identity preflight makes all following creates unsafe.
                return {**result, "status": "partial"}

        in_progress_posts = {str(p["id"]): p for p in classified.get("in_progress", []) if proposal_post(p)}
        for topic_id, post in in_progress_posts.items():
            existing = STORE.query("SELECT * FROM projects WHERE topic_id=?", (topic_id,))
            is_new = STORE.upsert_project(topic_id, post.get("title", ""), post.get("url", ""),
                                          "in_progress", int(post.get("posts_count") or 0) if not existing else 0)
            if is_new:
                STORE.create_workflow_tasks(topic_id, post.get("title", ""), quick_links())
                key = STORE.queue_job(topic_id, "in_progress")
                try:
                    topic = fetch_topic(topic_id)
                    with ai_usage.operation("notion_new_project"):
                        payload = enrich_notion_payload("new-project", extract_new_project(topic))
                    STORE.set_job_payload(key, payload)
                    if AUTO_NOTION and NOTION_TOKEN:
                        automation().execute_new_project(payload, actor)
                    else:
                        STORE.set_job_status(key, "ready", "已提取数据；等待配置 NOTION_TOKEN 或手动执行")
                    STORE.advance_forum_cursor(topic_id, max((p.get("post_number", 0) for p in topic.get("post_stream", {}).get("posts", [])), default=0))
                    result["new_projects"].append(topic_id)
                except Exception as exc:
                    STORE.set_job_status(key, "needs_input", str(exc))
                    result["errors"].append(f"{topic_id}: {exc}")
            else:
                project = existing[0]
                # 刷新幂等：该 topic 的入库作业已核验/被忽略时，绝不再为其排队
                # in_progress 作业（否则会把用户主动忽略的问题作业重新跑一遍，重复建页）
                settled = STORE.query(
                    """SELECT 1 FROM sync_jobs WHERE topic_id=?
                       AND workflow IN ('in_progress','in-progress')
                       AND status IN ('verified','core_verified','ignored') LIMIT 1""", (topic_id,))
                pending = [] if settled else STORE.query("""SELECT j.*,s.status AS step_status FROM sync_jobs j
                    JOIN sync_steps s USING(idempotency_key)
                    WHERE j.topic_id=? AND j.workflow='in_progress'
                      AND s.step IN ('fund_pool','project_list') AND s.status IN ('pending','failed')""", (topic_id,))
                if pending:
                    try:
                        job = pending[0]
                        topic = fetch_topic(topic_id)
                        with ai_usage.operation("notion_new_project"):
                            payload = (json.loads(job["payload_json"]) if job.get("payload_json")
                                       else enrich_notion_payload("new-project", extract_new_project(topic)))
                        STORE.set_job_payload(job["idempotency_key"], payload)
                        if AUTO_NOTION and NOTION_TOKEN:
                            automation().execute_new_project(payload, actor)
                        else:
                            STORE.set_job_status(job["idempotency_key"], "ready", "已恢复未完成入库；等待配置 NOTION_TOKEN 或手动执行")
                        STORE.advance_forum_cursor(topic_id, max((p.get("post_number", 0) for p in topic.get("post_stream", {}).get("posts", [])), default=0))
                        result["new_projects"].append(topic_id)
                    except NotionConflict as exc:
                        result["errors"].append(f"resume {topic_id}: {exc}")
                    except Exception as exc:
                        result["errors"].append(f"resume {topic_id}: {exc}")
                    continue
                cursor = int(project.get("last_forum_post_number") or 0)
                if int(post.get("posts_count") or 0) > cursor:
                    try:
                        topic = fetch_topic(topic_id)
                        posts = normalized_posts(topic, cursor)
                        if not posts:
                            continue
                        last = max(row["post_number"] for row in posts)
                        key = f"nervos:{topic_id}:weekly:posts-{cursor + 1}-{last}:v1"
                        queued = STORE.query("SELECT status,payload_json FROM sync_jobs WHERE idempotency_key=?", (key,))
                        if queued and queued[0]["status"] in {"verified", "ignored"}:
                            continue
                        if queued and queued[0]["payload_json"]:
                            if AUTO_NOTION and NOTION_TOKEN:
                                automation().execute_weekly_update(json.loads(queued[0]["payload_json"]), actor)
                            continue
                        with ai_usage.operation("notion_weekly_update"):
                            update = extract_weekly_update(topic, cursor)
                        if update:
                            update.update({"topic_id": topic_id, "project_name": project["title"]})
                            key = STORE.queue_job(topic_id, "weekly", update)
                            if AUTO_NOTION and NOTION_TOKEN:
                                automation().execute_weekly_update(update, actor)
                            else:
                                STORE.set_job_status(key, "ready", "已提取周报；等待配置 NOTION_TOKEN 或手动执行")
                            result["weekly_updates"].append(topic_id)
                    except Exception as exc:
                        result["errors"].append(f"weekly {topic_id}: {exc}")

        for bucket in ("completion", "closure"):
            target_status = WORKSPACE["select_values"]["completed" if bucket == "completion" else "shutdown"]
            for post in classified.get(bucket, []):
                if not proposal_post(post):
                    continue
                topic_id = str(post["id"])
                title = post.get("title", "")
                # 结项公告/报告/公示类帖子不是项目主帖，不建结项页
                if re.search(r"completion report|结项报告|announcement|公示|spotlight|专访|termination", title, re.I):
                    continue
                existing = STORE.query("SELECT * FROM projects WHERE topic_id=?", (topic_id,))
                if not existing:
                    STORE.upsert_project(topic_id, title, post.get("url", ""), bucket,
                                         int(post.get("posts_count") or 0))
                    continue
                # 刷新幂等：该 topic 的此类作业已核验（迁移跑过）或被用户忽略时，
                # 不再排队 completion/closure 作业，防止重复建结项页
                settled = STORE.query(
                    """SELECT 1 FROM sync_jobs WHERE topic_id=? AND workflow=?
                       AND status IN ('verified','core_verified','ignored') LIMIT 1""",
                    (topic_id, bucket))
                if settled:
                    continue
                key = STORE.queue_job(topic_id, bucket)
                try:
                    topic = fetch_topic(topic_id)
                    base = _base_payload(topic_id)
                    if NOTION_TOKEN:
                        try:
                            recovered = automation().read_ongoing_base(topic_id)
                            base = {**recovered, **{k: v for k, v in base.items() if v}}
                        except Exception as exc:
                            result["errors"].append(f"{bucket} {topic_id} Notion 基础字段回读失败: {exc}")
                    payload = _cached_sync_extraction("notion_completion", topic_id, topic, (base, target_status), extract_completion)
                    missing = [name for name in REQUIRED_COMPLETION if not payload.get(name)]
                    if missing:
                        try:
                            extra = _cached_sync_extraction("notion_completion_supplement", topic_id, topic, (missing,), _extract_from_posts)
                            for name, value in extra.items():
                                if not payload.get(name) and value not in (None, "", []):
                                    payload[name] = value
                        except Exception as exc:
                            result["errors"].append(f"{bucket} {topic_id} 补充提取失败: {exc}")
                    STORE.set_job_payload(key, payload)
                    if AUTO_NOTION and NOTION_TOKEN:
                        automation().execute_completion(payload, actor)
                    else:
                        STORE.set_job_status(key, "ready", "已提取结项数据；等待配置 NOTION_TOKEN 或手动执行")
                    result["transitions"].append(topic_id)
                except Exception as exc:
                    STORE.set_job_status(key, "needs_input", str(exc))
                    result["errors"].append(f"{bucket} {topic_id}: {exc}")
        STORE.audit(actor, "board_refreshed", "nervos_talk", result)
        result["board_counts"] = {
            "pre_review": len((classified.get("spark_program") or {}).get("pre_review", [])),
            **{name: len(classified.get(name, [])) for name in ("submitted", "pending", "in_progress", "rejection", "completion", "closure")},
        }
        result["status"] = "ok" if not result["errors"] else "partial"
        return result
    finally:
        REFRESH_LOCK.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "SparkWorkbench/1.0"

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{self.log_date_time_string()}] {fmt % args}")

    def handle_one_request(self) -> None:
        global ACTIVE_REQUESTS
        with CLIENT_LOCK:
            ACTIVE_REQUESTS += 1
        try:
            super().handle_one_request()
        finally:
            with CLIENT_LOCK:
                ACTIVE_REQUESTS -= 1

    def _cookies(self) -> cookies.SimpleCookie:
        jar = cookies.SimpleCookie()
        jar.load(self.headers.get("Cookie", ""))
        return jar

    def _session(self) -> dict | None:
        if not TEAM_MODE:
            if not self._direct_local_request():
                return None
            return {"username": "local-admin", "role": "administrator", "csrf_token": LOCAL_CSRF,
                    "forum_username": legacy.forum_binding()}
        token = self._cookies().get("spark_session")
        if not token:
            return None
        token_hash = _team_token_hash(token.value)
        rows = STORE.query("""SELECT s.username,s.csrf_token,s.expires_at,u.role,u.forum_username,u.enabled
            FROM sessions s JOIN users u USING(username) WHERE s.token_hash=?""", (token_hash,))
        if rows and rows[0]["enabled"] and rows[0]["expires_at"] > utcnow() and (
                _committee_talk_name(rows[0]["forum_username"]) in legacy.COMMITTEE_MEMBERS):
            if token.value.startswith("ckb-wallet."):
                address = token.value.split(".", 2)[1]
                if WALLET_BINDINGS.get(address) != _committee_talk_name(rows[0]["forum_username"]):
                    return None
                return {**rows[0], "auth_method": "wallet"}
            if not WALLET_ONLY_LOGIN:
                return {**rows[0], "auth_method": "access_code"}
        return None

    def _guest_session(self) -> dict | None:
        if not WALLET_ONLY_LOGIN:
            return None
        token = self._cookies().get("spark_session")
        if token and token.value.startswith("ckb-guest."):
            rows = STORE.query(
                "SELECT csrf_token FROM wallet_guest_sessions WHERE token_hash=? AND expires_at>?",
                (_team_token_hash(token.value), utcnow()),
            )
            if rows:
                return rows[0]
        return None

    def _actor(self) -> str:
        session = self._session()
        return session["username"] if session else "anonymous"

    def _direct_local_request(self) -> bool:
        host = self.headers.get("Host", "")
        return (self.client_address[0] in ("127.0.0.1", "::1")
                and bool(re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?", host, re.I))
                and not any(self.headers.get(name) for name in
                            ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto"))
                and self.headers.get("Origin", "") in ("", f"http://{host}"))

    def _password_transport(self) -> bool:
        """Accept only direct local access or the explicitly configured private TLS proxy."""
        if self._direct_local_request():
            return False
        origin = self.headers.get("Origin", "")
        configured = (os.environ.get("SPARK_TEAM_HTTPS_ORIGIN") or
                      load_env().get("SPARK_TEAM_HTTPS_ORIGIN", "")).rstrip("/")
        if (self.client_address[0] in ("127.0.0.1", "::1") and
                configured.startswith("https://") and origin == configured
                and self.headers.get("X-Forwarded-Proto") == "https"):
            return True
        raise PermissionError("请从本机地址或已配置的私有 HTTPS 入口访问，勿通过局域网 HTTP 输入访问密钥或 Talk 密码")

    def _login_response(self, username: str | None, secure: bool = False, *, wallet_address: str = "") -> None:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        if username is None:
            token = f"ckb-guest.{token}"
        elif wallet_address:
            token = f"ckb-wallet.{wallet_address}.{token}"
        token_hash = _team_token_hash(token)
        expires = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=12)).isoformat()
        with STORE.transaction() as conn:
            if username is None:
                conn.execute("DELETE FROM wallet_guest_sessions WHERE expires_at<=?", (utcnow(),))
                conn.execute("INSERT INTO wallet_guest_sessions VALUES(?,?,?)", (token_hash, csrf, expires))
            else:
                conn.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                             (token_hash, username, csrf, expires, utcnow()))
        body = json.dumps({"ok": True, "csrf_token": csrf}).encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8",
                   {"Set-Cookie": f"spark_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200"
                                  + ("; Secure" if secure else "")})

    def _logout(self) -> None:
        secure = self._password_transport()
        session = self._guest_session() or self._session()
        if session:
            self.require_csrf(session)
        token = self._cookies().get("spark_session")
        if token:
            token_hash = _team_token_hash(token.value)
            with STORE.transaction() as conn:
                if token.value.startswith("ckb-guest."):
                    conn.execute("DELETE FROM wallet_guest_sessions WHERE token_hash=?", (token_hash,))
                else:
                    conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
        self._send(200, b'{"ok":true}', "application/json; charset=utf-8",
                   {"Set-Cookie": "spark_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                                  + ("; Secure" if secure else "")})

    def _send(self, status: int, body: bytes, content_type: str,
              extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        policy = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:"
        if content_type.startswith("text/html") and _wallet_login_available():
            rpc_origins = " ".join(f"https://{network}.{host}" for network in wallet_auth.NETWORKS
                                   for host in ("ckb.dev", "ckbapp.dev"))
            policy += f"; connect-src 'self' {rpc_origins} wss://relay.ckbccc.com"
        self.send_header("Content-Security-Policy", policy)
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _export_data(self) -> None:
        with data_export.build_archive(STORE.path, DATA_DIR, legacy.knowledge_root()) as archive:
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", f'attachment; filename="{archive.name}"')
            self.send_header("Content-Length", str(archive.stat().st_size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with archive.open("rb") as stream:
                try:
                    shutil.copyfileobj(stream, self.wfile)
                except (BrokenPipeError, ConnectionResetError):
                    pass

    def json(self, status: int, value: object) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    # ===== Notion 反向代理（见模块级说明） =====
    def _send_proxy(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        """直接写响应，绕开 _send 默认附加的 X-Frame-Options/CSP（否则 iframe 被拦）。"""
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def _proxy_notion(self, parsed, method: str = "GET", body: bytes | None = None,
                      content_type: str | None = None, target: str | None = None) -> None:
        if target is None:
            target = parsed.path.removeprefix("/notion-view/")
        if not target or target.startswith("/notion-view"):
            self.json(404, {"error": "not found"})
            return
        if parsed.query:
            target = f"{target}?{parsed.query}"
        try:
            try:
                resp = fetch_notion(target, method=method, body=body, content_type=content_type)
            except urllib.error.HTTPError as exc:
                resp = exc  # 4xx/5xx 原样转发状态码与正文，前端能看到错误而不是空白
            status = int(getattr(resp, "status", None) or getattr(resp, "code", 500) or 500)
            raw_headers = resp.headers.items() if resp.headers else []
            out_headers: list[tuple[str, str]] = []
            for key, value in raw_headers:
                lower = key.lower()
                if lower in _PROXY_STRIP_HEADERS:
                    continue
                if lower == "location":
                    value = self._rewrite_location(value)
                out_headers.append((key, value))
            content_type = (resp.headers.get("Content-Type") or "").lower() if resp.headers else ""
            body = resp.read() or b""
            if "text/html" in content_type:
                body = rewrite_notion_html(body)
            self._send_proxy(status, out_headers, body)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            # notion.site 网络不可达等：返回带标记的 502，前端据此显示回退说明
            message = f"无法连接 notion.site（{exc}）"
            body = (f'<!doctype html><html><body data-spark-proxy-error="1">'
                    f'<p style="font-family:sans-serif">{message}</p>'
                    f'<p>请点击面板中的「↗ 在 Notion 中打开」直接查看公开页面。</p>'
                    f'</body></html>').encode("utf-8")
            self._send_proxy(502, [("Content-Type", "text/html; charset=utf-8"),
                                   ("Cache-Control", "no-store")], body)
        except Exception:
            traceback.print_exc()
            self.json(502, {"error": "Notion 代理加载失败"})

    def _proxy_notion_prefix(self, parsed) -> None:
        """白名单前缀透传：SPA 壳内相对引用（对不同 UA 引号形态多变，HTML 重写兜不全）
        与同源 XHR 打到本服务后，按同路径代理到 notion.site，GET/POST 均支持。"""
        method = self.command if self.command in {"GET", "POST"} else "GET"
        body = None
        content_type = None
        if method == "POST":
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 20_000_000:
                self.json(413, {"error": "请求体过大"})
                return
            body = self.rfile.read(length) if length else None
            content_type = self.headers.get("Content-Type")
        target = parsed.path.lstrip("/")
        if parsed.query:
            target = f"{target}?{parsed.query}"
        try:
            try:
                resp = fetch_notion(target, method=method, body=body, content_type=content_type)
            except urllib.error.HTTPError as exc:
                resp = exc  # 4xx/5xx 原样转发状态码与正文，前端能看到错误而不是空白
            status = int(getattr(resp, "status", None) or getattr(resp, "code", 500) or 500)
            raw_headers = resp.headers.items() if resp.headers else []
            out_headers: list[tuple[str, str]] = []
            for key, value in raw_headers:
                lower = key.lower()
                if lower in _PROXY_STRIP_HEADERS:
                    continue
                out_headers.append((key, value))
            content_type_resp = (resp.headers.get("Content-Type") or "").lower() if resp.headers else ""
            resp_body = resp.read() or b""
            if "text/html" in content_type_resp:
                resp_body = rewrite_notion_html(resp_body)
            self._send_proxy(status, out_headers, resp_body)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            message = f"无法连接 notion.site（{exc}）"
            err_body = (f'<!doctype html><html><body data-spark-proxy-error="1">'
                        f'<p style="font-family:sans-serif">{message}</p>'
                        f'</body></html>').encode("utf-8")
            self._send_proxy(502, [("Content-Type", "text/html; charset=utf-8"),
                                   ("Cache-Control", "no-store")], err_body)
        except Exception:
            traceback.print_exc()
            self.json(502, {"error": "Notion 代理加载失败"})

    @staticmethod
    def _rewrite_location(value: str) -> str:
        """上游 3xx：同域 Location 重写回 /notion-view/ 继续代理；外域原样透传。"""
        try:
            parts = urllib.parse.urlsplit(value)
        except ValueError:
            return value
        if parts.scheme in {"http", "https"} or parts.netloc:
            if parts.netloc != urllib.parse.urlsplit(NOTION_UPSTREAM_BASE).netloc:
                return value
            rewritten = parts.path.lstrip("/")
            if parts.query:
                rewritten = f"{rewritten}?{parts.query}"
            return f"/notion-view/{rewritten}"
        if value.startswith("/") and not value.startswith("//"):
            return f"/notion-view{value}"
        return value

    def do_HEAD(self) -> None:
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def body_json(self, max_bytes: int = 2_000_000) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > max_bytes:
            raise ValueError("请求体过大")
        return payload_from_json(self.rfile.read(length) if length else b"{}")

    def body_bytes(self, max_bytes: int, file_label: str = "ZIP 文件") -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0 or length > max_bytes:
            raise ValueError(f"{file_label}为空或请求体过大")
        return self.rfile.read(length)

    def require_auth(self) -> dict:
        session = self._session()
        if not session:
            raise PermissionError("请先登录")
        return session

    def require_csrf(self, session: dict) -> None:
        # Local mode has no authenticated browser session. It is protected by
        # loopback binding, same-origin JSON requests, and strict Host/Origin
        # validation instead of a process-random token that becomes stale
        # whenever the server is restarted while a browser tab remains open.
        if not TEAM_MODE:
            host = self.headers.get("Host", "").split(":", 1)[0].strip("[]").lower()
            if host not in {"127.0.0.1", "localhost", "::1"}:
                raise PermissionError("本地服务拒绝非本机 Host")
            origin = self.headers.get("Origin", "")
            if origin:
                origin_host = (urllib.parse.urlparse(origin).hostname or "").lower()
                if origin_host not in {"127.0.0.1", "localhost", "::1"}:
                    raise PermissionError("本地服务拒绝跨站请求")
            return
        supplied = self.headers.get("X-CSRF-Token", "")
        if not supplied or not secrets.compare_digest(supplied, session["csrf_token"]):
            raise PermissionError("CSRF 校验失败")

    def _serve_proposal_detail(self, session):
        try:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query, keep_blank_values=True)
            topic = panel_details.topic_key(query)
        except ValueError as exc:
            self.json(400, {"error": str(exc)})
            return
        card = _proposal_detail(session, topic)
        if card is None:
            self.json(404, {"error": "工作台尚未收录这篇提案，请核对 Talk 主帖或在上会项目刷新。"})
            return
        self.json(200, card)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/health":
            self.json(200, {"ok": True, "version": BUILD_VERSION, "launch_nonce": LAUNCH_NONCE,
                            "team_mode": TEAM_MODE, "notion_configured": bool(NOTION_TOKEN),
                            "auto_notion": AUTO_NOTION})
            return
        if path in {"/api/talk-follow.zip", "/api/review-panel.zip"}:
            # An older, already-open tab may still have a download link.
            self.json(410, {"error": "扩展已迁移到 Chrome 应用商店，请刷新工作台后点击「安装/更新扩展」。",
                            "store_url": "https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca"})
            return
        if path == "/api/state":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            state = enrich_jobs_state(STORE.list_state())
            state["session"] = {"username": session["username"], "role": session["role"],
                                "csrf_token": session["csrf_token"]}
            state["config"] = {"version": BUILD_VERSION, "team_mode": TEAM_MODE, "notion_configured": bool(NOTION_TOKEN),
                               "auto_notion": AUTO_NOTION}
            self.json(200, state)
            return
        if path in {"/api/review-panel", "/api/review-panel/detail"}:
            session = self._session()
            if not session or session.get("auth_method") != "wallet":
                self.json(401, {"error": "请使用已绑定的委员会钱包登录工作台"})
                return
            if _committee_talk_name(session.get("forum_username")) not in legacy.COMMITTEE_MEMBERS:
                self.json(403, {"error": "仅限已绑定的委员会成员"})
                return
            if path == "/api/review-panel/detail":
                return self._serve_proposal_detail(session)
            self.json(200, _review_panel(session))
            return
        if path == "/api/workbench":
            guest = self._guest_session()
            if guest:
                self.json(200, _guest_workbench(guest))
                return
            session = self._session()
            if not session:
                response = {"error": "请先登录"}
                if _wallet_login_available():
                    response["wallet_login"] = wallet_auth.NETWORKS
                if WALLET_ONLY_LOGIN:
                    response["wallet_only"] = True
                self.json(401, response)
                return
            value = legacy.public_state(quick_links())
            value.update(enrich_jobs_state(STORE.list_state()))
            value["timeline"] = legacy.timeline(value.get("board") or {})
            value["project_tracking"] = project_tracking.load()
            value["records"] = business_records.project(STORE, value.setdefault("meetings", []),
                                                       _pre_review_decisions(), value["project_tracking"],
                                                       board=value.get("board"), current_week=_meeting_week(None))
            _include_weeks(value, session)
            value["draft_situation_options"] = {
                "matters": {key: label for key, label in draft_situations.MATTERS.items()
                            if key not in {"unknown", "pre_review"}},
                "outcomes": {key: label for key, label in draft_situations.OUTCOMES.items()
                             if key not in {"unknown", "itemized"}},
            }
            value["ballot_rules"] = meeting_agenda.ballot_rules()
            value["mcp_enabled"] = mcp_access.enabled() and session.get("auth_method") == "wallet"
            value["session"] = {"username": session["username"], "role": session["role"],
                                "csrf_token": session["csrf_token"],
                                "auth_method": session.get("auth_method"),
                                "forum_username": session.get("forum_username"),
                                "draft_identity": drafting_characters.identity(session.get("forum_username"))}
            value["config"] = {"version": BUILD_VERSION, "team_mode": TEAM_MODE, "notion_configured": bool(NOTION_TOKEN),
                               "auto_notion": AUTO_NOTION}
            self.json(200, value)
            return
        if path == "/api/notion/overview":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            cached = STORE.get_meta("notion_overview")
            self.json(200, json.loads(cached) if cached else {"updated_at": None, "sources": {}})
            return
        if path == "/api/notion/preview":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            preview_path = ROOT / "notion_preview.json"
            if preview_path.exists():
                try:
                    self.json(200, json.loads(preview_path.read_text(encoding="utf-8")))
                except (ValueError, OSError):
                    self.json(404, {"error": "预览配置文件无效"})
            else:
                self.json(404, {"error": "未配置预览页面"})
            return
        if path == "/api/notion/preview-table":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            key = (query.get("key") or [""])[0]
            refresh = (query.get("refresh") or [""])[0].lower() in {"1", "true", "yes"}
            preview_cfg = ROOT / "notion_preview.json"
            if not preview_cfg.exists():
                self.json(404, {"error": "未配置预览页面"})
                return
            try:
                config = json.loads(preview_cfg.read_text(encoding="utf-8"))
                result = notion_preview.table_json(key, config, refresh=refresh)
            except notion_preview.PreviewError as exc:
                self.json(502, {"error": str(exc)})
                return
            except (ValueError, OSError) as exc:
                self.json(500, {"error": f"预览配置读取失败: {exc}"})
                return
            self.json(200, result)
            return
        if path == "/notion-view" or path.startswith("/notion-view/"):
            # 本地反向代理公开 Notion 页面（GET-only、上游固定、不含业务数据），
            # iframe 内联加载不走会话校验，剥帧限制头后可直接嵌入。
            self._proxy_notion(parsed)
            return
        if any(path.startswith(prefix) for prefix in NOTION_PROXY_PREFIXES):
            # Notion SPA 壳内相对引用/同源 XHR 的前缀级透传（白名单见模块定义），
            # 同样不走会话校验：iframe 页面是公开内容，本服务只起中继作用。
            self._proxy_notion_prefix(parsed)
            return
        if is_notion_page_path(path):
            # Notion 前端地址栏规范化后的整页跳转（见 _NOTION_PAGE_PATH 说明），
            # 按同路径代理 SPA HTML 壳，浏览器地址栏与 Notion 路由完全一致。
            self._proxy_notion(parsed, target=path.lstrip("/"))
            return
        if path == "/api/chain/scan-main":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            try:
                query = urllib.parse.parse_qs(parsed.query)
                if (query.get("cached") or [""])[0].lower() in {"1", "true"}:
                    # 只读缓存：不触发任何链上请求，直接返回上次扫描结果
                    self.json(200, chain.cached_main())
                    return
                limit = _chain_limit(query)
                resume = (query.get("resume") or ["1"])[0].lower() not in {"0", "false", "no"}
                result = chain.scan_main(_chain_notion(), WORKSPACE, chain_rpc(),
                                         limit=limit, resume=resume)
                if not NOTION_TOKEN:
                    result["notice"] = "未配置 Notion Token：以下为链上全量结果，全部按未入库处理"
                result.pop("known_multisig", None)
                result["updated_at"] = chain.cached_main().get("updated_at")
                self.json(200, result)
            except chain.ChainError as exc:
                self.json(502, {"error": f"链上检索失败: {exc}"})
            return
        if path == "/api/chain/scan-multisig":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            try:
                query = urllib.parse.parse_qs(parsed.query)
                if (query.get("cached") or [""])[0].lower() in {"1", "true"}:
                    self.json(200, chain.cached_multisig())
                    return
                resume = (query.get("resume") or ["1"])[0].lower() not in {"0", "false", "no"}
                if not NOTION_TOKEN and not chain.local_project_wallets():
                    self.json(200, {"multisig": [], "updated_at": None,
                                    "notice": "未配置 Notion Token，且本地 project_wallets.json 没有已确认的多签清单：多签检索暂不可用；主钱包检索不受影响"})
                    return
                result = chain.scan_multisig(_chain_notion(), WORKSPACE, chain_rpc(),
                                             resume=resume)
                payload = {"multisig": result, "updated_at": chain.cached_multisig().get("updated_at")}
                if not NOTION_TOKEN:
                    payload["notice"] = "未配置 Notion Token：已按本地 project_wallets.json 清单检索；项目名与链上数据请以 Notion 项目列表为准"
                self.json(200, payload)
                return
            except chain.ChainError as exc:
                self.json(502, {"error": f"链上检索失败: {exc}"})
            return
        if path == "/api/knowledge":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            self.json(200, legacy.read_knowledge((query.get("path") or [""])[0]))
            return
        if path == "/api/topic":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            self.json(200, legacy.topic_text((query.get("url") or [""])[0]))
            return
        if path == "/api/audit":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"events": STORE.audit_events()})
            return
        if path == "/api/settings/forum":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, _forum_settings_payload())
            return
        if path == "/api/review-phrases":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"notes": STORE.review_phrases(session["username"]),
                            "share_all": STORE.review_phrase_share_all(session["username"])})
            return
        if path == "/api/drafts":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            status = (query.get("status") or [None])[0]
            drafts = STORE.review_drafts(status or None, session["username"])
            if drafts:
                board = legacy.load_cache()
                board_tags = _cached_review_topic_tags(drafts, board)
                if any(not topic_titles.usable_title(d.get("title"), d["topic_id"]) for d in drafts):
                    with STORE.read_snapshot() as conn:
                        topic_titles.fill(drafts, conn, board=board, pre_reviews=_pre_review_decisions())
                for item in drafts:
                    tags = board_tags.get(str(item["topic_id"]))
                    if tags is not None:
                        item["topic_bucket"] = draft_situations.review_topic_bucket(tags)
                        if item["reply_category"]["id"] == "other":
                            item["reply_category"] = draft_situations.review_category(
                                {"current_tags": tags}, item["template"])
            self.json(200, {"drafts": drafts})
            return
        if path == "/api/drafts/item":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            try:
                draft = STORE.review_document(int((query.get("id") or ["0"])[0]), session["username"])
            except ValueError:
                self.json(400, {"error": "无效的草稿编号"})
                return
            except KeyError:
                self.json(404, {"error": "草稿不存在"})
                return
            _review_context(draft, session)
            if query.get("proposal") == ["0"]:
                self.json(200, draft)
                return
            proposal, proposal_error = {}, ""
            try:
                proposal = _topic_text_cached(draft["topic_id"])
            except Exception as exc:
                proposal_error = str(exc)
            self.json(200, {**draft, "proposal": proposal, "proposal_error": proposal_error})
            return
        if path in {"/api/live-meeting", "/api/voice", "/api/voice/vocabulary"}:
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            try:
                member = _live_member(session, speech=path != "/api/live-meeting")
                if path == "/api/live-meeting":
                    result = live_meeting.state(STORE, member, _meeting_week(None))
                elif path == "/api/voice":
                    result = voice_provider.status()
                else:
                    topic = (urllib.parse.parse_qs(parsed.query).get("topic_id") or [""])[0]
                    result = voice_vocabulary.context(STORE, member, topic, _meeting_week(None))
                self.json(200, result)
            except PermissionError as exc:
                self.json(403, {"error": str(exc)})
            except ValueError as exc:
                self.json(400, {"error": str(exc)})
            return
        if path == "/api/execution-settings":
            session = self._session()
            if not session or not _can_confirm_week(session):
                self.json(403, {"error": "请由联络员核对执行跟进规则"})
                return
            topic = (urllib.parse.parse_qs(parsed.query).get("topic_id") or [""])[0]
            if topic and not re.fullmatch(r"[1-9][0-9]{0,14}", topic):
                self.json(400, {"error": "无效项目"})
                return
            with STORE.read_snapshot() as conn:
                result = execution_signals.settings(conn, topic)
            self.json(200, {"settings": result})
            return
        if path == "/api/meeting-items/pre-review":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"items": _pre_review_decisions(),
                            "current_week": meeting_agenda.week_start(utcnow()),
                            "imports": {source: _pre_review_import(source) for source in ("weekly", "board")}})
            return
        if path == "/api/meeting-items/opinions":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            try:
                topic_id, week = meeting_agenda.opinion_key((query.get("topic_id") or [""])[0],
                                                           (query.get("week") or [""])[0])
            except ValueError as exc:
                self.json(400, {"error": str(exc)})
                return
            self.json(200, _meeting_opinion_payload(topic_id, week, session))
            return
        if path == "/api/ai/opinion-drafts/weeks":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"current_week": _meeting_week(None), "weeks": STORE.meeting_opinion_weeks()})
            return
        if path == "/api/weekly-minutes/brief":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            try:
                week = meeting_agenda.validate_week(query.get("week", [""])[0])
            except ValueError as exc:
                self.json(400, {"error": str(exc)})
                return
            with STORE.read_snapshot() as conn:
                value = _records(connection=conn)
                groups = minutes_view.build(value["meetings"], value["records"], memos=minutes_edit.memos(conn))
            group = next((w for w in groups if w["week"] == week), None)
            if not group:
                self.json(404, {"error": "所选周已无纪要，请刷新后再试。"})
                return
            self.json(200, {"week": week, "markdown": minutes_brief.markdown(group, value["records"])})
            return
        if path == "/api/business-records":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, _include_weeks(_records(), session))
            return
        if path == "/api/meeting-items":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            cached_only = urllib.parse.parse_qs(parsed.query).get("cached") == ["1"]
            value = legacy.meeting_items_get(refresh_if_empty=False)
            if not cached_only and not value.get("updated_at"):
                value = legacy.meeting_items_get(refresh_if_empty=True)
                if value.get("updated_at"):
                    _sync_agenda(value)
            self.json(200, value)
            return
        if path == "/api/forum-weekly":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, _forum_weekly_payload(_current_forum_weekly()))
            return
        if path == "/api/knowledge/index":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"tags": legacy.knowledge_index()})
            return
        if path == "/api/knowledge/chunks":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            chunk_id = (query.get("id") or [""])[0]
            if chunk_id:
                self.json(200, legacy.knowledge_chunk_content(chunk_id))
                return
            tag = (query.get("tag") or [""])[0] or None
            self.json(200, {"chunks": legacy.knowledge_chunks(tag)})
            return
        if path == "/api/liaison-corpus":
            if not self._session():
                self.json(401, {"error":"请先登录"})
                return
            self.json(200, liaison_corpus.status())
            return
        if path == "/api/templates":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"templates": legacy.merged_templates()})
            return
        if path == "/" or path.startswith("/static/"):
            name = path.removeprefix("/static/") if path.startswith("/static/") else "index.html"
            target = (STATIC / name).resolve()
            if STATIC.resolve() not in target.parents and target != STATIC.resolve():
                self.json(404, {"error": "not found"})
                return
            if not target.is_file():
                self.json(404, {"error": "not found"})
                return
            headers = {}
            if not TEAM_MODE:
                headers["Set-Cookie"] = f"spark_csrf={LOCAL_CSRF}; SameSite=Strict; Path=/"
            self._send(200, target.read_bytes(), mimetypes.guess_type(target.name)[0] or "application/octet-stream", headers)
            return
        self.json(404, {"error": "not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if any(path.startswith(prefix) for prefix in NOTION_PROXY_PREFIXES):
            # loadCachedPageChunkV2 等 Notion 前端 XHR：请求体原样转发，不做会话校验
            self._proxy_notion_prefix(parsed)
            return
        try:
            if path in {"/api/client/open", "/api/client/heartbeat", "/api/client/close"}:
                data = self.body_json()
                count = client_event(path.rsplit("/", 1)[-1], str(data.get("client_id", "")))
                self.json(200, {"ok": True, "active_pages": count})
                return
            if path == "/api/logout" and TEAM_MODE:
                self._logout()
                return
            if path in {"/api/login/wallet/challenge", "/api/login/wallet"}:
                if not _wallet_login_available():
                    self.json(404, {"error": "钱包登录尚未启用"})
                    return
                if not self._password_transport():
                    raise PermissionError("钱包登录需要工作台的 HTTPS 入口")
                origin = self.headers.get("Origin", "")
                data = self.body_json(max_bytes=12000)
                pending_cookie = self._cookies().get(wallet_auth.COOKIE)
                prior = wallet_auth.consume(pending_cookie.value, origin) if pending_cookie else None
                if path.endswith("/challenge"):
                    token, challenge = wallet_auth.issue(origin, data.get("address"))
                    body = json.dumps({"message": challenge.message}, ensure_ascii=False).encode("utf-8")
                    pending = (f"{wallet_auth.COOKIE}={token}; HttpOnly; Secure; SameSite=Strict; "
                               f"Path=/; Max-Age={wallet_auth.CHALLENGE_SECONDS}")
                    self._send(200, body, "application/json; charset=utf-8", {"Set-Cookie": pending})
                    return
                if not prior:
                    raise PermissionError("钱包登录请求已过期或已使用，请重新发起")
                member = WALLET_BINDINGS.get(prior.address)
                if (not member and not WALLET_ONLY_LOGIN) or not wallet_auth.verify(prior, data.get("signature")):
                    raise PermissionError("钱包签名无效或钱包未获准登录")
                if not member:
                    self._login_response(None, secure=True)
                    return
                initial_role = "operator" if WALLET_ONLY_LOGIN else "viewer"
                user = _ensure_talk_user(member, initial_role=initial_role)
                if not user:
                    raise PermissionError("委员账号不可用")
                STORE.audit(user["username"], "committee_wallet_login", member, {})
                self._login_response(user["username"], secure=True, wallet_address=prior.address)
                return
            if path == "/api/login":
                if not TEAM_MODE:
                    self.json(400, {"error": "本地模式无需登录"})
                    return
                if WALLET_ONLY_LOGIN:
                    self.json(404, {"error": "此登录入口未启用"})
                    return
                secure = self._password_transport()
                if _login_throttled(self.client_address[0]):
                    self.json(429, {"error": "尝试过于频繁，请一分钟后再试"})
                    return
                data = self.body_json()
                code = str(data.get("access_code", "")).strip()
                user = _resolve_login_user(code)
                if not user:
                    raise PermissionError("登录未通过：访问密钥无效、已使用、已过期或已撤销。")
                self._login_response(user["username"], secure=secure)
                return
            session = self.require_auth()
            self.require_csrf(session)
            if path == "/api/execution-settings":
                if not _can_confirm_week(session):
                    raise PermissionError("请由联络员调整执行跟进规则")
                data = self.body_json(max_bytes=8000)
                topic = str(data.pop("topic_id", ""))
                with STORE.transaction() as conn:
                    result = execution_signals.save_settings(conn, data, topic)
                STORE.audit(session["username"], "execution_settings", topic, {"fields": sorted(data)})
                self.json(200, {"settings": result})
                return
            if path == "/api/weekly-minutes/edit":
                self.json(200, _edit_week_row(session, self.body_json(max_bytes=256000)))
                return
            if path in {"/api/weekly-minutes/confirm", "/api/weekly-minutes/suggest"}:
                self.json(200, _week_action(session, self.body_json(max_bytes=64000),
                                            preview=path.endswith("/suggest")))
                return
            if path == "/api/live-meeting/suggest":
                self.json(200, minute_suggestion.suggest(STORE, _live_member(session), _meeting_week(None),
                                                         self.body_json(max_bytes=4000), _call_ai))
                return
            if path == "/api/live-meeting":
                member = _live_member(session)
                data = self.body_json(max_bytes=64000)
                if data.get("action") == "start":
                    _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                self.json(200, live_meeting.action(STORE, member, _meeting_week(None), data))
                return
            if path in {"/api/voice", "/api/voice/vocabulary", "/api/voice/polish"}:
                member = _live_member(session, speech=True)
                data = self.body_json(max_bytes=voice_provider.MAX_REQUEST_BYTES if path == "/api/voice" else 64000)
                if path == "/api/voice/vocabulary":
                    topic = data.get("topic_id")
                    voice_vocabulary.save(STORE, member, topic, data.get("correction"))
                    result = voice_vocabulary.context(STORE, member, topic, _meeting_week(None))
                elif path == "/api/voice/polish":
                    result = voice_vocabulary.polish(STORE, member, data, _call_ai)
                else:
                    vocabulary = []
                    if data.get("action") == "start":
                        vocabulary = voice_vocabulary.context(STORE, member, data.get("topic_id"), _meeting_week(None))["terms"]
                    owner = member, hashlib.sha256(session["csrf_token"].encode()).hexdigest()
                    result = voice_provider.action(owner, data, vocabulary=vocabulary)
                self.json(200, result)
                return
            if path == "/api/ai/manage":
                if not mcp_access.enabled() or session.get("auth_method") != "wallet" or not self._password_transport():
                    raise PermissionError("请在 HTTPS 工作台用委员会钱包登录")
                address = self._cookies()["spark_session"].value.split(".", 2)[1]
                data = self.body_json()
                if data.get("action") in ("confirm", "create", "consent"):
                    _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                self.json(200, mcp_access.manage(STORE, session, address, WALLET_BINDINGS, data))
                return
            if path == "/api/data/export":
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前账号不能导出全部数据")
                self._export_data()
                return
            if path == "/api/forum-weekly":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入论坛巡查周报")
                with _PRE_REVIEW_IMPORT_LOCK:
                    if "weekly" in _ACTIVE_PRE_REVIEW_IMPORTS:
                        raise ReviewConflict("上一次周报仍在生成预审决议")
                started_at = utcnow()
                query = {key: values[-1] for key, values in urllib.parse.parse_qs(parsed.query).items()}
                draft_options = _pre_review_import_options(query)
                report = weekly_report.parse_docx(self.body_bytes(weekly_report.MAX_UPLOAD_BYTES, "Word 周报"))
                provider, key, model = legacy.ai_credentials()
                current_report = _current_forum_weekly() or {}
                same_report = current_report.get("entries") == report["entries"]
                if same_report and current_report.get("topic_kinds"):
                    report["topic_kinds"] = current_report["topic_kinds"]
                elif key:
                    def classify(prompt):
                        try:
                            answer, error = _call_ai("weekly_report_classification", provider, key, prompt, model, timeout=20)
                            return answer if not error else ""
                        except Exception:
                            return ""

                    report["topic_kinds"] = weekly_report.classify_new_topics(report, classify)
                report["imported_at"] = started_at
                report["agenda_week"] = meeting_agenda.report_week(report)
                report["pre_review_template"] = draft_options["template"]
                value = _forum_weekly_payload(report)
                candidates = {item["topic_id"]: item["title"] for item in value["agenda"]
                              if item["topic_id"] and item["new_main"] and item["bucket"] == "pre_review"}
                with _PRE_REVIEW_IMPORT_LOCK:
                    if "weekly" in _ACTIVE_PRE_REVIEW_IMPORTS:
                        raise ReviewConflict("上一次周报仍在生成预审决议")
                    job = _new_pre_review_import("weekly", started_at, report["agenda_week"], candidates, started_at,
                                                 draft_options=draft_options, forum_username=session.get("forum_username"))
                    _start_pre_review_import(job, session["username"], report=report)
                STORE.audit(session["username"], "forum_weekly_imported", report["period"] or report["title"],
                            {"entries": len(report["entries"]), "proposals": len(candidates)})
                self.json(200, value)
                return
            if path == "/api/meeting-items/pre-review/import":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入预审项目")
                started_at = utcnow()
                data = self.body_json()
                draft_options = _pre_review_import_options(data)
                ids = data.get("ids")
                if not isinstance(ids, list) or not ids:
                    raise ValueError("请从看板选择要导入的提案")
                board = (legacy.load_cache().get("classified") or {}).get("spark_program") or {}
                proposals = {str(item["id"]): str(item["title"]) for item in board.get("pre_review") or []}
                ids = list(dict.fromkeys(str(value) for value in ids))
                if any(topic_id not in proposals for topic_id in ids):
                    raise ValueError("部分提案已移出看板的 Pre-review，请刷新看板后重试")
                candidates = {topic_id: proposals[topic_id] for topic_id in ids}
                with _PRE_REVIEW_IMPORT_LOCK:
                    if "board" in _ACTIVE_PRE_REVIEW_IMPORTS:
                        raise ReviewConflict("上一次看板导入仍在生成预审决议")
                    job = _new_pre_review_import("board", started_at, meeting_agenda.week_start(started_at), candidates,
                                                 draft_options=draft_options, forum_username=session.get("forum_username"))
                    _start_pre_review_import(job, session["username"])
                self.json(202, {"week": job["week"]})
                return
            if path == "/api/meeting-items/pre-review/retry":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能重新生成预审决议")
                source = self.body_json().get("source")
                if source not in ("weekly", "board"):
                    raise ValueError("无效的导入来源")
                with _PRE_REVIEW_IMPORT_LOCK:
                    job = _pre_review_import(source)
                    if not job or job["running"] or not any(item["status"] == "failed" for item in job["items"]):
                        raise ReviewConflict("当前没有可重试的提案")
                    for item in job["items"]:
                        if item["status"] == "failed":
                            item.update(status="pending", error="")
                    _start_pre_review_import(job, session["username"])
                self.json(202, {"week": job["week"]})
                return
            if path == "/api/meeting-items/continuity":
                self.body_json()
                _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                self.json(200, {"ok": True})
                return
            if path == "/api/meeting-items/restart":
                data = self.body_json()
                topic_id,week = meeting_agenda.opinion_key(str(data.get("topic_id","")), str(data.get("week","")))
                if session["role"] not in ("operator","administrator","approver") or week!=_meeting_week(None):
                    raise PermissionError("仅可对本周项目开启新一轮评审")
                STORE.restart_agenda(topic_id,week,data.get("token"),session["username"])
                STORE.audit(session["username"],"agenda_round_started",topic_id,{"week":week})
                self.json(200,_meeting_opinion_payload(topic_id,week,session))
                return
            if path == "/api/meeting-items/opinions":
                data = self.body_json()
                topic_id, week = meeting_agenda.opinion_key(str(data.get("topic_id") or ""), str(data.get("week") or ""))
                decision, note = meeting_agenda.validate_opinion(data.get("decision", ""), data.get("note", ""))
                if decision and not _meeting_opinion_can_vote(session):
                    raise PermissionError("当前账号可留言，快速表态仅开放给有投票权的委员")
                username = _meeting_opinion_identity(session)
                def guard_opinion(conn):
                    if "meeting" in data:
                        if week != _meeting_week(None):
                            raise ReviewConflict("会议周次已变化，请刷新后重试")
                        live_meeting.guard_opinion(conn, _live_member(session), week, topic_id,
                                                   data.get("number"), data["meeting"])
                    if decision in meeting_agenda.LEGACY_BALLOTS and not any(
                            v["username"] == username and v["decision"] == decision
                            for v in agenda_rounds.effective(conn, topic_id, week)):
                        raise ValueError("该旧表态仅供历史记录使用，请刷新后重新选择")
                STORE.save_meeting_opinion(topic_id, week, username, decision, note,
                                           agenda_title=_agenda_title(topic_id, week), round_number=data.get("number"),
                                           guard=guard_opinion, review_scene=data.get("review_scene", ""),
                                           budget=data.get("budget", ""))
                STORE.audit(username, "meeting_opinion_saved", topic_id, {
                    "week": week, "number": data.get("number"), "decision": decision,
                    "counted_as": meeting_agenda.OPINION_GROUP.get(decision, "")})
                self.json(200, _meeting_opinion_payload(topic_id, week, session))
                return
            if path == "/api/refresh":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能触发同步")
                self.json(200, refresh_board(session["username"]))
                return
            if path == "/api/timeline/refresh":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能刷新帖子缓存")
                board = tracker_module().fetch_nervos_talk_projects()
                board = legacy.apply_whitelist(board, legacy.load_data().get("board_whitelist", {}))
                legacy.save_cache(board)
                timeline = legacy.timeline(board)
                STORE.audit(session["username"], "timeline_refreshed", "nervos_talk",
                            {"posts": len(timeline), "errors": len(board.get("errors") or [])})
                self.json(200, {"board": board, "timeline": timeline,
                                "errors": board.get("errors") or []})
                return
            if path == "/api/business-records/complete":
                if session["role"] not in {"operator", "administrator", "approver"}:
                    raise PermissionError("没有处理待办的权限")
                key = self.body_json().get("key")
                if not any(key in row["task_keys"].values() for row in _records()["records"]):
                    raise ReviewConflict("待办已更新，请刷新后重试")
                STORE.set_meta(key, utcnow())
                STORE.audit(session["username"], "record_task_completed", key, {})
                self.json(200, {"ok": True})
                return
            if path == "/api/tasks":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能添加任务")
                value = STORE.create_task(self.body_json())
                STORE.audit(session["username"], "task_created", str(value["id"]), value)
                self.json(200, value)
                return
            if path.startswith("/api/tasks/") and path.endswith("/update"):
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改任务")
                task_id = int(path.split("/")[3])
                value = STORE.update_task(task_id, self.body_json())
                STORE.audit(session["username"], "task_updated", str(task_id), value)
                self.json(200, value)
                return
            if path == "/api/legacy/section":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改工作台数据")
                data = self.body_json()
                self.json(200, _replace_section(session, data))
                return
            if path == "/api/liaison-corpus/sync":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能同步回复措辞")
                self.body_json()
                result = _sync_liaison_corpus()
                STORE.audit(session["username"], "liaison_corpus_sync", "", {"analyzed": result["analyzed"]})
                self.json(200, result)
                return
            if path == "/api/templates/save":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能编辑模板")
                data = self.body_json()
                result = legacy.save_template(str(data.get("name") or ""), str(data.get("original") or ""),
                                              str(data.get("desc") or ""), str(data.get("template") or ""),
                                              structure=data.get("structure"))
                STORE.audit(session["username"], "template_saved", result["name"],
                            {"original": str(data.get("original") or "")})
                self.json(200, result)
                return
            if path == "/api/project-tracking/refresh":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能重建项目跟踪数据")
                data = self.body_json()
                value = project_tracking.refresh_from_forum(
                    legacy.load_cache() or {}, scope=str(data.get("scope") or "active"))
                STORE.audit(session["username"], "project_tracking_refreshed", "",
                            {"projects": len(value.get("projects") or []),
                             "errors": len(value.get("refresh_errors") or [])})
                self.json(200, value)
                return
            if path == "/api/project-tracking/refresh-one":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能更新项目跟踪缓存")
                topic_id = str(self.body_json().get("topic_id") or "")
                if not topic_id.isdigit():
                    raise ValueError("Topic ID 必须是数字")
                value = project_tracking.refresh_from_forum(
                    legacy.load_cache() or {}, topic_ids={topic_id})
                STORE.audit(session["username"], "project_tracking_topic_refreshed", topic_id,
                            {"errors": len(value.get("refresh_errors") or [])})
                self.json(200, value)
                return
            if path == "/api/project-tracking/sync-funding":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能更新本地项目跟踪缓存")
                if not NOTION_TOKEN:
                    raise ValueError("未配置 NOTION_TOKEN，无法读取资金表")
                value = project_tracking.sync_funding(NotionClient(NOTION_TOKEN, WORKSPACE["api_version"]),
                                                      WORKSPACE, legacy.load_cache() or {})
                STORE.audit(session["username"], "project_tracking_funding_read", "notion",
                            {"updated": value.get("funding_updated", 0), "errors": len(value.get("funding_errors") or [])})
                self.json(200, value)
                return
            if path == "/api/project-tracking/update-weekday":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能编辑约定更新星期")
                data = self.body_json()
                value = project_tracking.set_update_weekday(
                    str(data.get("topic_id") or ""), int(data.get("index", -1)), str(data.get("weekday") or ""))
                STORE.audit(session["username"], "project_tracking_weekday_updated", str(data.get("topic_id") or ""),
                            {"index": data.get("index"), "weekday": data.get("weekday")})
                self.json(200, value)
                return
            if path == "/api/project-tracking/import-notion":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入旧表")
                value = project_tracking.import_notion_once(automation().notion, legacy.load_cache() or {})
                STORE.audit(session["username"], "project_tracking_imported", "notion",
                            {"imported": value.get("imported", 0),
                             "errors": value.get("import_errors") or []})
                self.json(200, value)
                return
            if path == "/api/project-tracking/import-text":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入旧表")
                value = project_tracking.import_text(str(self.body_json().get("text") or ""),
                                                     legacy.load_cache() or {})
                STORE.audit(session["username"], "project_tracking_imported", "text",
                            {"imported": value.get("imported", 0)})
                self.json(200, value)
                return
            if path == "/api/project-tracking/import-zip":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入旧表")
                value = project_tracking.import_notion_zip(
                    self.body_bytes(max_bytes=50_000_000),
                    legacy.load_cache() or {})
                STORE.audit(session["username"], "project_tracking_imported", "zip",
                            {"imported": value.get("imported", 0),
                             "csv_scanned": value.get("csv_scanned", 0)})
                self.json(200, value)
                return
            if path == "/api/tone":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改措辞知识")
                self.json(200, legacy.save_tone(str(self.body_json().get("value") or "")))
                return
            if path == "/api/knowledge":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改知识库")
                data = self.body_json()
                self.json(200, legacy.write_knowledge(str(data.get("path") or ""), str(data.get("content") or "")))
                return
            if path == "/api/meetings":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能新建会议")
                self.json(200, _write_meeting(session, self.body_json()))
                return
            if path == "/api/board/manual":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能添加项目")
                data = self.body_json()
                value = legacy.add_manual_project(str(data.get("url") or ""), str(data.get("bucket") or "in_progress"))
                STORE.audit(session["username"], "board_project_added", str(value["id"]), {"bucket": data.get("bucket")})
                self.json(200, value)
                return
            if path.startswith("/api/meetings/") and path.endswith("/update"):
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改会议")
                meeting_id = path.split("/")[3]
                self.json(200, _write_meeting(session, self.body_json(), meeting_id))
                return
            if path == "/api/ai/meeting-drafts/plan":
                data = self.body_json()
                meeting_id = str(data.get("meeting_id") or "")
                meeting = _find_meeting(meeting_id)
                if meeting and "minutes_selection" in data:
                    phases = _minutes_selection(session, data, meeting=meeting)
                    meeting = dict(meeting, only_indices=list(phases), minutes_phases=phases, minutes_batch=True)
                elif meeting and meeting.get("automatic") and "only_topics" in data:
                    topics = data["only_topics"]
                    if not isinstance(topics, list) or not 0 < len(topics) <= 1000:
                        raise ValueError("请选择本周要起草的项目")
                    meeting["only_topics"] = [voice_vocabulary.topic_id(t) for t in topics]
                if not meeting:
                    raise KeyError("会议不存在")
                signer = drafting_characters.identity(session.get("forum_username"))
                week = _meeting_week(meeting)
                opinions = STORE.weekly_meeting_opinions(week)
                templates = legacy.merged_templates()
                requested = str(data.get("template") or "")
                _validate_draft_template(requested, templates)
                result = meeting_drafts.plan_meeting_drafts(
                    meeting, templates=templates,
                    topic_loader=legacy.fetch_topic,
                    post_matcher=legacy.find_post_by_project_name,
                    draft_guard=lambda topic_id, template: _draft_choice_hint(topic_id, week, meeting),
                    committee_members=legacy.COMMITTEE_MEMBERS,
                    role_author=signer["account"] if signer and (requested or data.get("use_role_templates") is True) else "",
                    pre_review_topics=_pre_topics(week),
                    opinions_by_topic=opinions, requested_template=requested)
                STORE.audit(session["username"], "ai_meeting_draft_planned", meeting_id,
                            {"total": result["total"], "ready": result["ready"],
                             "skipped": result["skipped"], "blocked": result["blocked"]})
                self.json(200, result)
                return
            if path == "/api/ai/opinion-drafts/plan":
                data = self.body_json()
                week = meeting_agenda.validate_week(str(data.get("week") or _meeting_week(None)))
                signer = drafting_characters.identity(session.get("forum_username"))
                account = signer["account"] if signer else ""
                templates = legacy.merged_templates()
                requested = str(data.get("template") or role_reply_templates.AUTO_TEMPLATE)
                _validate_draft_template(requested, templates)
                result = meeting_drafts.plan_opinion_drafts(
                    week, STORE.weekly_meeting_opinions(week), templates=templates,
                    topic_loader=legacy.fetch_topic, role_author=account, committee_members=legacy.COMMITTEE_MEMBERS,
                    requested_template=requested,
                    pre_review_topics=_pre_topics(week),
                    draft_guard=lambda topic_id, template: _draft_choice_hint(topic_id, week))
                self.json(200, result)
                return
            if path == "/api/ai/drafts/choices":
                data = self.body_json()
                topic_id = legacy.topic_id_from_url(str(data.get("topic_url") or data.get("topic_id") or ""))
                _, week, _ = _draft_opinions(data)
                drafts = STORE.draft_generation_choices(topic_id, week, session["username"])
                self.json(200, {"week": week, "drafts": drafts})
                return
            if path == "/api/ai/drafts/template-guard":
                data = self.body_json()
                template = str(data.get("template") or "")
                if template not in legacy.merged_templates():
                    raise ValueError("请选择有效模板")
                topic_id = legacy.topic_id_from_url(str(data.get("topic_url") or data.get("topic_id") or ""))
                _, week, meeting = _draft_opinions(data)
                self.json(200, _draft_choice_hint(topic_id, week, meeting))
                return
            if path == "/api/ai/weekly-pre-review/plan":
                self.json(200, _weekly_pre_review_plan(_current_forum_weekly()))
                return
            if path == "/api/ai/pre-review/decision":
                try:
                    record = _generate_pre_review_decision(self.body_json(), session["username"],
                                                            forum_username=session.get("forum_username"))
                    self.json(200, {"decision": record})
                except weekly_report.PreReviewSkip as exc:
                    self.json(200, {"weekly_skipped": str(exc)})
                return
            if path == "/api/ai/approval-quote":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能起草立项通知")
                self.body_json()
                self.json(200, grant_quote.preview())
                return
            if path == "/api/ai/draft":
                data = self.body_json()
                data.pop("minutes_batch", None)
                data.pop("minutes_phase", None)
                forum_username = session.get("forum_username")
                try:
                    if data.get("weekly_pre_review") or data.get("pre_review_decision_id"):
                        raise ValueError("AI 预审为内部材料，请从上会项目按委员会立项评审起草。")
                    opinions, week, meeting = _draft_opinions(data)
                    if data.get("confirm_formal_review") is True and (
                            not opinions or not data.get("opinion_fingerprint")
                            or data.get("draft_outcome") not in {"approved", "deferred", "rejected"}):
                        raise ValueError("请根据最新的委员意见确认本次结论")
                    topic_id = legacy.topic_id_from_url(str(data.get("topic_url") or data.get("topic_id") or ""))
                    if "minutes_selection" in data:
                        phases = _minutes_selection(session, data, topic_id=topic_id)
                        if data.get("week") != week:
                            raise ReviewConflict("起草周次不一致，请刷新周纪要")
                        data["minutes_batch"] = True
                        data["minutes_phase"] = phases[data["resolution_index"]]
                    target = None
                    if "target_id" in data:
                        if type(data["target_id"]) is not int or not isinstance(data.get("target_revision"), str):
                            raise ValueError("请选择要重新生成的草稿及其版本")
                        target = STORE.draft_generation_target(
                            topic_id, week, data["target_id"], data["target_revision"])
                        previous = target.get("basis") or {}
                        if previous.get("notice_format") and (previous.get("resolution") or {}).get("review_scene") == "final":
                            if (not meeting or data.get("meeting_id") != previous.get("meeting_id")
                                    or data.get("notice_format", previous["notice_format"]) != previous["notice_format"]):
                                raise ReviewConflict("请从原结项决议按原文档类型重新起草")
                            data["notice_format"] = previous["notice_format"]
                            data["template"] = target["template"]
                    plan = legacy.ai_draft_plan(
                        data, forum_weekly=_current_forum_weekly() if data.get("use_weekly_report") is True else None,
                        forum_username=forum_username, committee_opinions=opinions, target=target,
                        internal_pre_review=_active_pre_review(topic_id,week),
                        weekly_meeting=meeting if meeting and meeting.get("automatic") else None)
                    if meeting and meeting.get("supplement_week"):
                        plan["draft_basis"]["supplement_week"] = meeting["supplement_week"]
                    if plan["is_pre_review"]:
                        raise ValueError("此模板用于生成内部预审决议，委员会评审请使用立项回帖模板。")
                    def audit_details(**extra):
                        return {"template": plan["template_name"], "provider": plan["provider"],
                                "model": plan["model"], "meeting_id": str(data.get("meeting_id") or ""),
                                "resolution_index": plan.get("resolution_index"), **extra}

                    prompt, content = _render_draft(plan)
                    companion = None
                    resolution = (plan.get("draft_basis") or {}).get("resolution") or {}
                    if (resolution.get("review_scene") == "final"
                            and resolution.get("decision") in execution_scenes.SETTLEMENT):
                        form = plan["draft_context"]["notice_format"]
                        plan["draft_basis"]["notice_format"] = form
                        if not target:
                            other = "report" if form == "short" else "short"
                            alternative = meeting_drafts.output_resolution(resolution, other)
                            other_template = meeting_drafts._template_choice(alternative)[1]
                            companion_plan = legacy.ai_draft_plan(
                                dict(data, template=other_template, notice_format=other),
                                forum_username=forum_username, committee_opinions=opinions,
                                weekly_meeting=meeting if meeting and meeting.get("automatic") else None)
                            second = companion_plan["draft_basis"]
                            if (second["resolution"] != resolution or companion_plan["topic_id"] != plan["topic_id"]
                                    or companion_plan["draft_context"]["notice_format"] != other):
                                raise ReviewConflict("结项依据已变化，请刷新后重新起草")
                            second["notice_format"] = other
                            if data.get("minutes_batch"):
                                second["minutes_batch"] = True
                            _, companion_body = _render_draft(companion_plan)
                            companion = dict(template=companion_plan["template_name"], basis=second,
                                             content=companion_body)
                    source = plan.get("draft_basis") or {}
                    if (not data.get("minutes_batch") and source.get("meeting_id")
                            and (plan["draft_context"].get("approval") or source["meeting_id"].startswith("async-")
                                 or plan["draft_context"].get("draft_situation", {}).get("recorded_decision"))):
                        current = _find_meeting(source["meeting_id"]) or {}
                        fingerprint = meeting_drafts.resolution_fingerprint(
                            source["meeting_id"], source["resolution_index"], source["resolution"])
                        meeting_drafts.validated_resolution(current, source["meeting_id"], source["resolution_index"],
                                                            fingerprint, topic_id)
                        if topic_id in current.get("manual_topics", ()):
                            raise ReviewConflict("已有正式会议记录，请按正式决议起草")
                    guard = None
                    if data.get("minutes_batch"):
                        plan["draft_basis"]["minutes_batch"] = True

                        def guard(conn):
                            _minutes_selection(session, data, topic_id=topic_id, connection=conn)
                    saved = _cache_review_draft(plan, content, week=week, target=target, minutes_guard=guard,
                                                companion=companion)
                    draft_id, other_id = saved if companion else (saved, None)
                    if not draft_id:
                        raise RuntimeError("草稿未进入审阅队列")
                    STORE.audit(session["username"], "ai_draft_generated", str(data.get("topic_url") or ""),
                                audit_details(draft_id=draft_id, companion_id=other_id))
                    self.json(200, {"content": content, "prompt": prompt,
                                    "draft_id": draft_id, "companion_id": other_id,
                                    "topic_id": topic_id, "draft_basis": plan.get("draft_basis"),
                                    "draft_context": plan["draft_context"]})
                    return
                except approval_notice.ConfirmTerms as exc:
                    exc.details.update(grant_quote.preview())
                    self.json(409, {"error": str(exc), "approval_confirmation": exc.details})
                    return
                except meeting_drafts.CommitteeReviewConfirmation as exc:
                    self.json(400, {"error": str(exc), "review_confirmation": exc.details})
                    return
                except weekly_report.PreReviewSkip as exc:
                    self.json(200, {"weekly_skipped": str(exc)})
                    return
                except Exception as exc:
                    if data.get("meeting_id"):
                        STORE.audit(session["username"], "ai_draft_failed", str(data.get("topic_url") or ""),
                                    {"meeting_id": str(data.get("meeting_id") or ""),
                                     "resolution_index": data.get("resolution_index"),
                                     "template": str(data.get("template") or ""),
                                     "error_type": type(exc).__name__})
                    raise
            if path == "/api/ai/translate":
                data = self.body_json()
                text = str(data.get("text") or "").strip()
                if not text:
                    raise ValueError("没有可翻译内容")
                settings = legacy.ai_settings()
                env = load_env()
                api_key = env.get("SPARK_KIMI_API_KEY") if settings["provider"] == "kimi" else env.get("SPARK_AI_API_KEY")
                prompt = "将下列内容在中文和英文之间互译，保持 Markdown、链接、数字和专有名词；只输出译文：\n\n" + text
                content, error = _call_ai("translate", settings["provider"], api_key, prompt,
                                                               settings["model"], timeout=120)
                if error:
                    raise RuntimeError(error)
                self.json(200, {"content": content})
                return
            if path == "/api/settings/ai":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改设置")
                data = self.body_json()
                provider = str(data.get("provider") or "siliconflow")
                model = str(data.get("model") or "")
                legacy.save_ai_preferences(provider, model)
                key = str(data.get("api_key") or "").strip()
                if key:
                    from .setup import write_env
                    env = load_env()
                    env["SPARK_KIMI_API_KEY" if provider == "kimi" else "SPARK_AI_API_KEY"] = key
                    write_env(env)
                self.json(200, legacy.ai_settings())
                return
            if path == "/api/settings/local":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改运行开关")
                global AUTO_NOTION
                data = self.body_json()
                from .setup import write_env
                env = load_env()
                changed = []
                restart_required = False
                if "auto_notion" in data:
                    env["SPARK_NOTION_AUTO_EXECUTE"] = "1" if data.get("auto_notion") else "0"
                    AUTO_NOTION = bool(data.get("auto_notion"))
                    changed.append("auto_notion")
                if "team_mode" in data:
                    new_mode = bool(data.get("team_mode"))
                    if new_mode != TEAM_MODE:
                        restart_required = True
                    env["SPARK_TEAM_MODE"] = "1" if new_mode else "0"
                    changed.append("team_mode")
                write_env(env)
                STORE.audit(session["username"], "local_settings_updated", "", {"changed": changed})
                self.json(200, {"ok": True, "changed": changed, "restart_required": restart_required,
                                "auto_notion": AUTO_NOTION})
                return
            if path == "/api/settings/forum":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改设置")
                data = self.body_json()
                username = str(data.get("talk_username") or "").strip()
                if str(data.get("talk_password") or "").strip():
                    raise ValueError("工作台不在设置中保存论坛密码")
                if data.get("talk_api_key"):
                    raise ValueError("Nervos Talk 发布不使用个人 API Key")
                current = legacy.forum_binding()
                if username and username != current:
                    if TEAM_MODE:
                        raise PermissionError("团队模式由管理员为工作台账号绑定论坛身份")
                    legacy.set_forum_binding(username)
                STORE.audit(session["username"], "forum_settings_updated", "",
                            {"talk_username": legacy.forum_binding()})
                self.json(200, {"ok": True, **_forum_settings_payload()})
                return
            if path in {"/api/review-phrases", "/api/review-phrases/update",
                        "/api/review-phrases/share", "/api/review-phrases/share-all",
                        "/api/review-phrases/delete"}:
                data = self.body_json()
                details = {}
                if path == "/api/review-phrases":
                    result = STORE.create_review_phrase(
                        session["username"], data.get("title"), data.get("content"))
                    action, target = "review_phrase_note_created", str(result["id"])
                elif path == "/api/review-phrases/share-all":
                    enabled = data.get("share_all")
                    if type(enabled) is not bool:
                        raise ValueError("缺少有效的便签库公开开关")
                    result = {"ok": True, "share_all": STORE.set_review_phrase_share_all(
                        session["username"], enabled)}
                    action, target = "review_phrase_share_all_changed", session["username"]
                    details = {"share_all": enabled}
                else:
                    note_id, revision = data.get("id"), data.get("revision")
                    if type(note_id) is not int:
                        raise ValueError("缺少有效的句式便签编号")
                    if path == "/api/review-phrases/delete":
                        STORE.delete_review_phrase(note_id, session["username"])
                        result = {"ok": True, "id": note_id}
                        action = "review_phrase_note_deleted"
                    else:
                        if type(revision) is not int:
                            raise ValueError("缺少有效的句式便签版本")
                        if path == "/api/review-phrases/update":
                            result = STORE.update_review_phrase(
                                note_id, revision, data.get("title"), data.get("content"), session["username"])
                            action = "review_phrase_note_updated"
                        else:
                            shared = data.get("shared")
                            if type(shared) is not bool:
                                raise ValueError("缺少有效的单张便签公开开关")
                            result = STORE.set_review_phrase_shared(
                                note_id, revision, shared, session["username"])
                            action = "review_phrase_note_shared"
                            details = {"shared": shared}
                    target = str(note_id)
                STORE.audit(session["username"], action, target, details)
                self.json(200, result)
                return
            if path == "/api/drafts/parse":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能解析草稿")
                data = self.body_json()
                text = data.get("text")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("请输入需要解析的草稿文本")
                if len(text) > 200_000:
                    raise ValueError("草稿文本不能超过 200000 个字符")
                meeting_id = str(data.get("meeting_id") or "").strip()
                resolutions = []
                if meeting_id:
                    meeting = _find_meeting(meeting_id)
                    if meeting is None:
                        raise ValueError("所选会议不存在，请刷新页面后重试")
                    resolutions = meeting.get("resolutions") or []
                items = review_import.parse_review_drafts(text, resolutions)
                valid = sum(1 for item in items if not item["error"])
                STORE.audit(session["username"], "review_drafts_parsed", "",
                            {"total": len(items), "valid": valid})
                self.json(200, {"items": items, "total": len(items), "valid": valid})
                return
            if path == "/api/drafts":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能保存草稿")
                data = self.body_json()
                topic_url = str(data.get("topic_url") or "").strip()
                canonical_url, error = review_import.normalize_topic(topic_url or str(data.get("topic_id") or ""))
                if error:
                    raise ValueError(error)
                topic_id = canonical_url.rsplit("/", 1)[-1]
                content = str(data.get("content") or "").strip()
                if not topic_id or not content:
                    raise ValueError("缺少帖子链接或草稿内容")
                draft_id = STORE.save_review_draft(
                    topic_id, str(data.get("title") or ""),
                    topic_url if topic_url.lower().startswith("https://") else canonical_url,
                    str(data.get("template") or ""), content, str(data.get("analysis") or ""),
                    replace_untouched=False)
                STORE.audit(session["username"], "review_draft_saved", topic_id, {"draft_id": draft_id})
                self.json(200, {"ok": True, "id": draft_id})
                return
            if path in {"/api/drafts/publication", "/api/drafts/publication/revoke"}:
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前角色无权更新发布关联")
                data = self.body_json()
                draft_id, revision = data.get("id"), data.get("revision")
                if type(draft_id) is not int or not isinstance(revision, str):
                    raise ValueError("缺少草稿编号或版本")
                draft = STORE.review_document(draft_id, session["username"])
                post = None
                if path == "/api/drafts/publication":
                    if draft["viewer_status"] not in {"reviewed", "published"}:
                        raise ReviewConflict("请先完成草稿审阅")
                    post = review_publication.resolve_reply(str(data.get("url") or ""), draft["topic_id"])
                result = STORE.set_draft_publication(draft_id, revision, session["username"], post)
                STORE.audit(session["username"], "review_publication_linked" if post else "review_publication_revoked",
                            str(draft_id), {"post_id": (post or {}).get("id") or draft["published_post_id"]})
                self.json(200, _review_context(result, session))
                return
            if path == "/api/drafts/comment/apply":
                result = review_suggestions.apply(STORE, session, self.body_json(), context=_review_context,
                                                  authenticate=self.require_auth)
                self.json(200, result)
                return
            if path in {"/api/drafts/round", "/api/drafts/comment/resolve"}:
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("没有处理批注或提交新一轮的权限")
                data = self.body_json()
                draft_id = data.get("id")
                if type(draft_id) is not int:
                    raise ValueError("缺少草稿编号")
                if path.endswith("/round"):
                    current = _review_context(STORE.review_document(draft_id,session["username"]))
                    if current["decision_stamp"] != data.get("decision_stamp"):
                        raise ReviewConflict("决议有更新，请刷新核对")
                    fields = {"decision_ack":current["decision_stamp"]}
                    action = "review_round_submitted"
                else:
                    if type(data.get("comment_id")) is not int:
                        raise ValueError("缺少批注编号")
                    if data.get("disposition") != "不采纳":
                        raise ReviewConflict("请刷新工作台，通过新版采纳按钮应用批注。")
                    fields = {"comment_id":data["comment_id"],"disposition":data.get("disposition")}
                    action = "review_comment_handled"
                result = STORE.change_round(draft_id,data.get("round_token"),session["username"],**fields)
                STORE.audit(session["username"],action,str(draft_id),fields)
                self.json(200,_review_context(result, session))
                return
            if path in {"/api/drafts/edit", "/api/drafts/comment", "/api/drafts/comment/update",
                        "/api/drafts/comment/delete"}:
                # A signed-in committee reviewer can edit and annotate drafts, not publish.
                data = self.body_json()
                draft_id, revision = data.get("id"), data.get("revision")
                if type(draft_id) is not int or not isinstance(revision, str):
                    raise ValueError("缺少有效的草稿编号或版本")
                details = {}
                if path == "/api/drafts/edit":
                    content = data.get("content")
                    if not isinstance(content, str):
                        raise ValueError("草稿正文必须为文本")
                    result = STORE.edit_review_draft(draft_id, revision, content, actor=session["username"])
                    action = "review_draft_edited"
                elif path == "/api/drafts/comment":
                    start, end, body = data.get("start"), data.get("end"), data.get("body")
                    if type(start) is not int or type(end) is not int or not isinstance(body, str):
                        raise ValueError("请选中正文并填写批注")
                    result = STORE.comment_on_review_draft(
                        draft_id, revision, start, end, body, session["username"], withdraw=data.get("withdraw") is True,
                        kind=data.get("kind", "note"))
                    action = "review_draft_commented"
                else:
                    comment_id = data.get("comment_id")
                    if type(comment_id) is not int:
                        raise ValueError("缺少有效的批注编号")
                    details = {"comment_id": comment_id}
                    if path == "/api/drafts/comment/update":
                        body = data.get("body")
                        if not isinstance(body, str):
                            raise ValueError("批注内容必须为文本")
                        result = STORE.update_review_comment(
                            draft_id, comment_id, revision, body, session["username"], withdraw=data.get("withdraw") is True,
                            kind=data.get("kind"))
                        action = "review_comment_updated"
                    else:
                        result = STORE.delete_review_comment(
                            draft_id, comment_id, revision, session["username"])
                        action = "review_comment_deleted"
                STORE.audit(session["username"], action, str(draft_id), details)
                self.json(200, _review_context(result, session))
                return
            if path in {"/api/drafts/reviewed", "/api/drafts/approve", "/api/drafts/endorse",
                        "/api/drafts/reopen"}:
                # 委员会成员（viewer）也可完成本人审阅，不影响其他成员。
                data = self.body_json()
                draft_id = data.get("id")
                if type(draft_id) is not int:
                    raise ValueError("缺少有效的草稿编号")
                if path == "/api/drafts/approve":
                    result = STORE.set_review_approval(
                        draft_id, session["username"], data.get("revision"), data.get("approved"),
                        round_token=data.get("round_token"))
                    action = "review_draft_approved" if data["approved"] else "review_draft_approval_withdrawn"
                    details = {"approved": data["approved"]}
                elif path == "/api/drafts/reopen":
                    result = STORE.reopen_review_draft(draft_id, session["username"])
                    action, details = "review_draft_reopened", {}
                else:
                    revision = data.get("revision")
                    if not isinstance(revision, str):
                        raise ValueError("缺少有效的草稿版本")
                    decision = {"reviewed": "reviewed", "endorse": "endorsed"}[
                        path.rsplit("/", 1)[1]]
                    target = str(data.get("target_username") or "").strip() or None
                    result = STORE.mark_review_draft(
                        draft_id, session["username"], revision=revision,
                        decision=decision, target_username=target)
                    action = {"reviewed": "review_draft_reviewed",
                              "endorsed": "review_draft_endorsed"}[decision]
                    details = {"decision": decision, "target_username": target}
                STORE.audit(session["username"], action, str(draft_id), details)
                self.json(200, _review_context(result, session))
                return
            if path == "/api/notion/test":
                self.json(200, {"user": automation().notion.me()})
                return
            if path == "/api/notion/reconcile":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能触发对账")
                self.json(200, automation().reconcile_notion(session["username"]))
                return
            if path == "/api/notion/new-project":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能执行 Notion 写入")
                payload = enrich_notion_payload("new-project", self.body_json())
                self.json(200, automation().execute_new_project(payload, session["username"]))
                return
            if path == "/api/notion/weekly":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能执行 Notion 写入")
                payload = enrich_notion_payload("weekly", self.body_json())
                self.json(200, automation().execute_weekly_update(payload, session["username"]))
                return
            if path == "/api/notion/completion":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能执行 Notion 写入")
                payload = enrich_notion_payload("completion", self.body_json())
                self.json(200, automation().execute_completion(payload, session["username"]))
                return
            if path == "/api/notion/preview-edit":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能执行 Notion 写入")
                if not NOTION_TOKEN:
                    self.json(400, {"error": "未配置 NOTION_TOKEN，无法写回 Notion"})
                    return
                data = self.body_json()
                key = str(data.get("key") or "")
                row_id = str(data.get("row_id") or "")
                column_name = str(data.get("column") or "")
                value = data.get("value")
                if not key or not row_id or not column_name or not isinstance(value, str):
                    self.json(400, {"error": "缺少必填字段: key, row_id, column, value"})
                    return
                preview_cfg = ROOT / "notion_preview.json"
                if not preview_cfg.exists():
                    self.json(404, {"error": "未配置预览页面"})
                    return
                try:
                    config = json.loads(preview_cfg.read_text(encoding="utf-8"))
                    # 列定义以 Notion 实际 schema 为准（防止前端篡改类型）
                    parents = []
                    for parent in config.get("parents") or []:
                        wanted = [{"key": t["key"], "hint": t.get("hint") or ""}
                                  for t in (config.get("tabs") or [])
                                  if t.get("key") in (parent.get("tables") or [])]
                        parents.append({"page_id": parent.get("page_id"), "tables": wanted})
                    tables = notion_preview.discover_tables(parents)
                    info = tables.get(key)
                    if not info:
                        self.json(404, {"error": f"未配置的表 key：{key}"})
                        return
                    schema = notion_preview._sync_schema(info["space_id"], info["collection_id"])
                    column = next(({"name": (v.get("name") or k), "type": v.get("type") or ""}
                                   for k, v in schema.items()
                                   if (v.get("name") or k) == column_name), None)
                    if not column:
                        self.json(404, {"error": f"列不存在：{column_name}"})
                        return
                    notion_preview.edit_cell(automation().notion, row_id, column, value)
                    notion_preview._table_cache.pop(key, None)  # 仅作废该表缓存
                except notion_preview.PreviewError as exc:
                    self.json(400, {"error": str(exc)})
                    return
                except NotionError as exc:
                    self.json(502, {"error": f"Notion 写入失败: {exc}"})
                    return
                STORE.audit(session["username"], "notion_preview_edit", row_id,
                            {"table": key, "column": column_name, "value": value[:200]})
                self.json(200, {"ok": True})
                return
            if path == "/api/chain/apply-main":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能执行 Notion 写入")
                data = self.body_json()
                only = data.get("only")
                records = chain.main_records_for_apply(chain_rpc())
                result = chain.apply_main(automation().notion, WORKSPACE, records,
                                          only=[str(x) for x in only] if only else None)
                STORE.audit(session["username"], "chain_apply_main", "",
                            {"created": result["created"], "updated": result["updated"],
                             "preserved": result["preserved"],
                             "errors": result["errors"]})
                self.json(200, result)
                return
            if path == "/api/chain/apply-multisig":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能执行 Notion 写入")
                rpc = chain_rpc()
                results = chain.scan_multisig(automation().notion, WORKSPACE, rpc)
                result = chain.apply_multisig(automation().notion, WORKSPACE, rpc,
                                              results=results)
                STORE.audit(session["username"], "chain_apply_multisig", "",
                            {"written": len(result["written"]), "errors": result["errors"]})
                self.json(200, result)
                return
            if path == "/api/jobs/dismiss":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改同步作业")
                data = self.body_json()
                key = str(data.get("key") or "")
                rows = STORE.query("SELECT idempotency_key,status FROM sync_jobs WHERE idempotency_key=?", (key,))
                if not rows:
                    self.json(404, {"error": "作业不存在"})
                    return
                STORE.set_job_status(key, "ignored", "用户手动忽略")
                STORE.audit(session["username"], "job_dismissed", key, {"previous_status": rows[0]["status"]})
                self.json(200, {"ok": True, "key": key})
                return
            if path.startswith("/api/tasks/") and path.endswith("/toggle"):
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改任务")
                task_id = int(path.split("/")[3])
                tasks = STORE.query("SELECT * FROM tasks WHERE id=?", (task_id,))
                if not tasks:
                    self.json(404, {"error": "task not found"})
                    return
                task = tasks[0]
                if task["verification_gated"]:
                    raise PermissionError("该任务只能在 Notion 回读验证成功后自动完成")
                with STORE.transaction() as conn:
                    conn.execute("UPDATE tasks SET done=?,completed_at=? WHERE id=?",
                                 (0 if task["done"] else 1, None if task["done"] else utcnow(), task_id))
                STORE.audit(session["username"], "task_toggled", str(task_id), {"done": not bool(task["done"])})
                self.json(200, {"ok": True})
                return
            if path == "/api/tasks/batch":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能批量操作任务")
                data = self.body_json()
                ids = [int(x) for x in (data.get("ids") or [])]
                action = str(data.get("action") or "")
                if action == "complete":
                    completed, skipped = [], []
                    for task_id in ids:
                        rows = STORE.query("SELECT * FROM tasks WHERE id=?", (task_id,))
                        if not rows or rows[0]["verification_gated"]:
                            skipped.append(task_id)
                            continue
                        with STORE.transaction() as conn:
                            conn.execute("UPDATE tasks SET done=1, completed_at=? WHERE id=?",
                                         (utcnow(), task_id))
                        completed.append(task_id)
                    STORE.audit(session["username"], "tasks_batch_completed", "", {"ids": completed})
                    self.json(200, {"completed": completed, "skipped": skipped})
                    return
                if action == "delete":
                    deleted, skipped = [], []
                    for task_id in ids:
                        try:
                            STORE.delete_task(task_id)
                            deleted.append(task_id)
                        except Exception:
                            skipped.append(task_id)
                    STORE.audit(session["username"], "tasks_batch_deleted", "", {"ids": deleted})
                    self.json(200, {"deleted": deleted, "skipped": skipped})
                    return
                raise ValueError("不支持的批量操作")
            if path == "/api/tasks/open-link":
                data = self.body_json()
                task_id = int(data.get("id"))
                rows = STORE.query("SELECT * FROM tasks WHERE id=?", (task_id,))
                if not rows:
                    self.json(404, {"error": "task not found"})
                    return
                task = rows[0]
                url = (task.get("link") or "").strip()
                if not url:
                    match = re.search(r"https?://\S+", task.get("note") or "")
                    url = match.group(0) if match else ""
                if not url:
                    raise ValueError("该任务没有可打开的链接")
                if task.get("type") == "删除标签":
                    self.json(200, open_link_privately(url))
                else:
                    webbrowser.open(url)
                    self.json(200, {"ok": True, "mode": "default"})
                return
            if path == "/api/board/whitelist":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改白名单")
                data = self.body_json()
                ids = [str(x) for x in (data.get("ids") or [])]
                target = str(data.get("target") or "")
                value = legacy.add_whitelist(ids, target)
                if target == "in_progress":
                    board = legacy.load_cache() or {}
                    all_posts: dict[str, dict] = {}
                    for posts in (board.get("all_posts") or {}).values():
                        for post in posts:
                            all_posts[str(post.get("id"))] = post
                    for posts in ((board.get("classified") or {}).get("spark_program") or {}).values():
                        if isinstance(posts, list):
                            for post in posts:
                                all_posts[str(post.get("id"))] = post
                    for topic_id in ids:
                        post = all_posts.get(topic_id)
                        if post:
                            STORE.create_workflow_tasks(topic_id, post.get("title", ""), quick_links())
                STORE.audit(session["username"], "board_whitelist_updated", target, {"ids": ids})
                self.json(200, value)
                return
            if path == "/api/meeting-items/refresh":
                refreshed = legacy.meeting_items_refresh()
                _sync_agenda(refreshed)
                with STORE.transaction() as conn:
                    conn.executemany("INSERT OR REPLACE INTO applicant_floors VALUES(?,?)",
                        [(key, json.dumps(value)) for key, value in refreshed.get("author_floors", {}).items()])
                self.json(200, refreshed)
                return
            if path == "/api/meeting-items/summarize":
                self.json(200, legacy.meeting_items_summarize())
                return
            if path == "/api/meetings/parse":
                data = self.body_json()
                text = str(data.get("text") or "")
                mode = str(data.get("mode") or "regex")
                if not text.strip():
                    raise ValueError("请输入内容")
                if mode == "ai":
                    provider, api_key, _model = legacy.ai_credentials()
                    if not api_key:
                        raise RuntimeError("未配置 AI API Key，请先在设置中配置")
                    prompt = (
                        "请从以下会议记录中提取结构化信息，返回严格JSON格式：\n"
                        "{\"date\":\"日期\",\"title\":\"会议标题\",\"resolutions\":["
                        "{\"project\":\"项目名称\",\"decision\":\"通过/有条件通过/拒绝/待定/通过评审/未通过评审/同意拨款/通过评审 + 同意拨款/提醒更新/暂无沟通/关闭/完成\",\"budget\":\"预算金额\",\"note\":\"备注\"}"
                        "]}\n\n"
                        "区分立项和里程碑评审，未通过评审绝不能写成通过。保留有条件通过及其条件。"
                        "仅在明确同意拨款时填本期比例或美元金额，评审通过不代表拨款或已付款。"
                        "立项预算只写本轮核准总额，未核准留空。"
                        "申请额、委员建议、分期金额仅在备注中按原含义记录。\n"
                        f"会议记录：\n{text[:8000]}\n\n"
                        "请只返回JSON，不要解释。"
                    )
                    content, error = _call_ai("meeting_parse", provider, api_key, prompt,
                                                                  "deepseek-ai/DeepSeek-V4-Flash", timeout=120)
                    if error:
                        raise RuntimeError(error)
                    match = re.search(r"\{.*\}", content or "", re.DOTALL)
                    if not match:
                        raise RuntimeError("AI 返回中未找到 JSON")
                    parsed = json.loads(match.group())
                    for res in parsed.get("resolutions", []):
                        raw = str(res.get("decision") or "").strip()
                        for key in ("phase", "weekly_phase", "talk_file", *execution_decisions.REPLY_FIELDS):
                            res.pop(key, None)
                        if raw in ("有条件通过", "附条件通过", "无条件通过"):
                            note = str(res.get("note") or "")
                            if not note.startswith(raw):
                                res["note"] = raw + "，" + note
                            raw = "通过" if raw == "无条件通过" else "有条件通过"
                        res["decision"] = raw if raw == "有条件通过" else legacy.standardize_decision(raw)
                    self.json(200, {"parsed": parsed})
                    return
                self.json(200, {"parsed": legacy.parse_meeting_text(text)})
                return
            if path.startswith("/api/meetings/") and path.endswith("/link-talk"):
                meeting_id = path.split("/")[3]
                data = self.body_json()
                self.json(200, legacy.link_talk(meeting_id, int(data.get("index")), str(data.get("url") or "")))
                return
            if path.startswith("/api/meetings/") and path.endswith("/refresh-posts"):
                meeting_id = path.split("/")[3]
                self.json(200, legacy.refresh_resolution_posts(meeting_id))
                return
            if path == "/api/characters/reset":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能重置人物角色")
                self.json(200, legacy.reset_characters())
                return
            if path == "/api/tone/generate":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能生成措辞知识")
                self.json(200, {"content": legacy.generate_tone_knowledge()})
                return
            if path == "/api/knowledge/scope":
                if session["role"] not in {"administrator", "operator"}:
                    raise PermissionError("无权更改知识库使用范围")
                data = self.body_json()
                path, scope = str(data.get("path") or ""), str(data.get("scope") or "")
                legacy.set_knowledge_scope(path, scope)
                STORE.audit(session["username"], "knowledge_scope", path, {"scope": scope})
                self.json(200, {"ok":True})
                return
            if path == "/api/knowledge/rebuild":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能重建知识库索引")
                count = legacy.rebuild_knowledge()
                self.json(200, {"returncode": 0, "stdout": f"已重建 {count} 个知识块", "stderr": ""})
                return
            self.json(404, {"error": "not found"})
        except chain.ChainError as exc:
            self.json(502, {"error": f"链上数据访问失败: {exc}"})
        except PermissionError as exc:
            self.json(403, {"error": str(exc)})
        except review_suggestions.ConfirmAmount as exc:
            self.json(409, {"error": str(exc), "usd_change": exc.change})
        except (PhraseConflict, ReviewConflict) as exc:
            self.json(409, {"error": str(exc)})
        except (ValueError, WorkflowInputError) as exc:
            self.json(400, {"error": str(exc)})
        except (KeyError, FileNotFoundError) as exc:
            self.json(404, {"error": str(exc)})
        except NotionConflict as exc:
            self.json(409, {"error": str(exc)})
        except Exception as exc:
            traceback.print_exc()
            self.json(500, {"error": str(exc)})

    def do_DELETE(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        try:
            session = self.require_auth()
            self.require_csrf(session)
            if session["role"] == "viewer":
                raise PermissionError("只读用户不能删除数据")
            if path.startswith("/api/tasks/"):
                task_id = int(path.split("/")[3])
                STORE.delete_task(task_id)
                STORE.audit(session["username"], "task_deleted", str(task_id), {})
                self.json(200, {"ok": True})
                return
            if path.startswith("/api/drafts/"):
                draft_id = int(path.split("/")[3])
                STORE.delete_review_draft(draft_id)
                STORE.audit(session["username"], "review_draft_deleted", str(draft_id), {})
                self.json(200, {"ok": True})
                return
            if path.startswith("/api/meetings/"):
                meeting_id = path.split("/")[3]
                self.json(200, _write_meeting(session, {}, meeting_id, delete=True))
                return
            self.json(404, {"error": "not found"})
        except PermissionError as exc:
            self.json(403, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            self.json(400, {"error": str(exc)})
        except Exception as exc:
            traceback.print_exc()
            self.json(500, {"error": str(exc)})


def main() -> None:
    parser = argparse.ArgumentParser(description="Spark Program browser workbench")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--host", choices=("127.0.0.1", "localhost"), default=HOST)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--runtime-file", type=Path)
    parser.add_argument("--auto-shutdown", action="store_true")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        if exc.errno not in {errno.EADDRINUSE, 10048}:
            raise
        print(f"Port {args.port} is already in use; selecting a free local port.", flush=True)
        server = ThreadingHTTPServer((args.host, 0), Handler)
    actual_port = int(server.server_address[1])
    # 绑定 0.0.0.0 仅为监听局域网；本机浏览器和运行文件一律使用回环地址。
    display_host = "127.0.0.1" if args.host in {"0.0.0.0", "::", ""} else args.host
    url = f"http://{display_host}:{actual_port}/"
    runtime_path = args.runtime_file.resolve() if args.runtime_file else None
    if runtime_path:
        temp = runtime_path.with_suffix(runtime_path.suffix + ".tmp")
        temp.write_text(
            f"version={BUILD_VERSION}\nnonce={LAUNCH_NONCE}\nurl={url}\n"
            f"team_mode={1 if TEAM_MODE else 0}\n",
            encoding="utf-8",
        )
        os.replace(temp, runtime_path)
    print(f"Spark Program Workbench: {url}")
    if args.auto_shutdown:
        threading.Thread(target=auto_shutdown_monitor, args=(server,), daemon=True).start()
    threading.Thread(target=scheduled_refresh_loop, daemon=True).start()
    threading.Thread(target=publication_scan_loop, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if runtime_path:
            try:
                runtime_path.unlink()
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    main()
