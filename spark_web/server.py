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
import sqlite3
import time
import traceback
import urllib.parse
import webbrowser
from contextlib import ExitStack, nullcontext
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import approval_notice, first_payment, grant_quote, liaison_corpus, mcp_access
from .config import NOTION_ENABLED, AUTO_NOTION, BUILD_VERSION, DATA_DIR, DISPLAY_HOST, HOST, NOTION_TOKEN, PORT, ROOT, SESSION_SECRET, TEAM_MODE, load_workspace_config, load_env, setting_bool
from . import access_codes, ai_usage, chain, backups, draft_situations, template_catalog, drafting_characters, role_reply_templates
from .forum import (ai_json, extract_completion, extract_new_project, extract_weekly_update,
                    fetch_topic, normalized_posts)
from . import forum_refresh, legacy, meeting_agenda, meeting_drafts, committee_agenda, project_tracking, review_basis, review_import, review_publication, wallet_auth, weekly_report
from . import minutes_authority, personal_ai, ai_providers
from . import weekly_coverage, committee_contract, committee_minutes_tasks, committee_task_evidence
from .integration_policy import NotionConflict, NotionError, refresh_policy
from . import business_records, panel_details, agenda_status, tracking_review, committee_tasks
from . import async_scene, execution_context, execution_signals, execution_funds, update_agreements, review_materials
from . import agenda_rounds, review_suggestions, live_meeting, weekly_minutes, voice_provider, voice_vocabulary
from . import execution_decisions, minute_suggestion, minutes_brief, minutes_edit, minutes_view, topic_titles, weekly_roster
from .storage import PRE_REVIEW_META_PREFIX, PhraseConflict, ReviewConflict, Store, checksum, utcnow, weekly_span
from .workflow_input import WorkflowInputError, payload_from_json, REQUIRED_NEW_PROJECT, weekly_payload
from . import publication_work, review_calendar, review_reconcile, review_window, manual_text, notice_scope, review_matters


# Keep the legacy connector optional, including on machines with no adapter files.
if NOTION_ENABLED:
    from . import notion_confirmation, notion_preview
    from .notion import NotionClient
    from .workflows import NotionAutomation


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
            # A manual edit must never borrow fields from a different floor.
            if payload.get("update_key"):
                first, last = weekly_span(payload["update_key"])
                if first != last:
                    return payload
            else:
                last = int(payload.get("post_number") or 0)
            rows = _weekly_posts(topic_id, topic, last - 1)
            base = _extract_one_weekly(topic_id, topic, rows[last]) if last >= 2 else {}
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
_RECOVERY_REQUIRED = False
try:
    legacy.recover_meeting_journal(STORE)
except (legacy.DataFileError, OSError) as exc:
    # Preserve the files for diagnosis. Health and static routes must still work.
    print("会议纪要恢复未完成，请保留数据目录并核对备份。", exc, flush=True)
WALLET_BINDINGS = wallet_auth.bindings(legacy.COMMITTEE_MEMBERS) if TEAM_MODE else {}
WALLET_ONLY_LOGIN = TEAM_MODE and setting_bool("SPARK_WALLET_ONLY_LOGIN")
_SETTINGS_LOCK = threading.Lock()  # AI and local switches both rewrite the same .env file.
PUBLIC_BOARD_BUCKETS = ("submitted", "pending", "in_progress", "rejection", "completion", "closure")
PUBLIC_SPARK_BUCKETS = ("pre_review", "non_proposal", "official")
LOCAL_CSRF = secrets.token_urlsafe(32)
TRACKER_MODULE = None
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


def _committee_access(session: dict) -> bool:
    role = session.get("role")
    if not TEAM_MODE:
        return role == "administrator"  # Only a direct local request gets this session.
    # Shared configuration does not grant voting or minutes privileges.
    return (role in {"operator", "approver", "administrator"}
            and _committee_talk_name(session.get("forum_username")) in legacy.COMMITTEE_MEMBERS)


def _can_manage_ai_settings(session: dict) -> bool:
    return _committee_access(session)


def _personal_ai_member(session: dict) -> str | None:
    if TEAM_MODE and _can_manage_ai_settings(session):
        return _committee_talk_name(session["forum_username"])
    return None


def _update_personal_ai(session: dict, data: dict) -> dict:
    member = _personal_ai_member(session)
    actor = session["username"]
    if not member:
        STORE.audit(actor, "personal_ai_settings", "self", {"result": "denied"})
        raise PermissionError("仅有写入权限的联络员和表决委员可配置个人 AI")
    try:
        result = personal_ai.save(STORE.path.parent, member, data)
    except ValueError:
        STORE.audit(actor, "personal_ai_settings", "self", {"result": "invalid"})
        raise ValueError("请检查个人 AI 服务商、模型和地址。首次配置或更换服务商、地址时须填写自己的 API Key") from None
    except Exception:
        STORE.audit(actor, "personal_ai_settings", "self", {"result": "failed"})
        raise RuntimeError("个人 AI 设置保存失败，请检查服务器的加密依赖、密钥与存储权限") from None
    STORE.audit(actor, "personal_ai_settings", "self", {"result": "cleared" if data.get("clear") else "saved"})
    return result


def _update_ai_settings(session: dict, data: dict) -> dict:
    actor = session["username"]
    if not _can_manage_ai_settings(session):
        STORE.audit(actor, "ai_settings", "shared", {"result": "denied"})
        raise PermissionError("仅有写入权限的联络员和表决委员可修改共用 AI 设置")
    provider = data.get("provider")
    model = data.get("model", "")
    key = data.get("api_key", "")
    fields = ["provider", "model"]
    try:
        if set(data) - {"provider", "model", "base_url", "api_key"} or not isinstance(provider, str):
            raise ValueError
        model, base_url = ai_providers.validate(provider, model, data.get("base_url", ""))
        key = personal_ai.normalize_api_key(key) if key != "" else ""
    except ValueError:
        STORE.audit(actor, "ai_settings", "shared", {"result": "invalid"})
        raise ValueError("请检查 AI 服务商、模型、地址和密钥格式") from None
    if base_url:
        fields.append("base_url")
    if key:
        fields.append("api_key")
    try:
        with _SETTINGS_LOCK:
            result = legacy.configure_shared_ai(provider, model, key, base_url)
    except legacy.MissingSharedAIKey:
        STORE.audit(actor, "ai_settings", "shared", {"result": "invalid"})
        raise
    except Exception:
        # Never return a provider exception or record submitted values in the audit trail.
        STORE.audit(actor, "ai_settings", "shared", {"result": "failed", "fields": fields})
        raise RuntimeError("共用 AI 设置保存失败，请重新载入并核对配置") from None
    STORE.audit(actor, "ai_settings", "shared", {"result": "saved", "fields": fields})
    return result


def _test_ai_connection(session: dict, data: dict) -> dict:
    if not _can_manage_ai_settings(session):
        raise PermissionError("仅限有 AI 设置权限的委员会成员测试连接")
    if set(data) != {"scope"} or data["scope"] not in ("personal", "shared"):
        raise ValueError("请选择已保存的个人或共用 AI 配置")
    scope = data["scope"]
    if scope == "personal":
        if not _personal_ai_member(session):
            raise PermissionError("当前会话不可使用个人配置")
        credentials = personal_ai.credentials()
        if not credentials:
            raise ValueError("请先保存并启用本人的个人 AI 配置")
    else:
        credentials = legacy.shared_ai_credentials()
    if not credentials[1]:
        raise ValueError("请先保存对应服务商的 API Key")
    try:
        return ai_providers.probe(*credentials, scope)
    except ValueError:
        raise  # The provider layer exposes only safe diagnostics.
    except Exception:
        raise RuntimeError("AI 连接测试未完成，请检查服务商和已保存的配置") from None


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
        "config": {"team_mode": True, "notion_enabled": False},
    }


def _team_token_hash(token: str) -> str:
    # Previous sessions may have been issued for non-committee or local-password logins.
    return hashlib.sha256(("talk-committee-v1:" + token).encode()).hexdigest()


def _wallet_login_available() -> bool:
    return bool(WALLET_BINDINGS) or (WALLET_ONLY_LOGIN and wallet_auth.available())


def _primary_https_origin() -> str:
    return (os.environ.get("SPARK_TEAM_HTTPS_ORIGIN") or
            load_env().get("SPARK_TEAM_HTTPS_ORIGIN", "")).rstrip("/")


def _web_origin_allowed(origin: str) -> bool:
    """Only wallet-only team sites can opt into a second, exact HTTPS origin."""
    primary = _primary_https_origin()
    if not primary.startswith("https://"):
        return False
    if origin == primary:
        return True
    alias = os.environ.get("SPARK_WEB_ALIAS_ORIGIN", "")
    return (TEAM_MODE and WALLET_ONLY_LOGIN and origin == alias and
            re.fullmatch(r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", alias) is not None)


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


def _draft_prompt(plan, sources):
    """Build exactly one prompt for both authenticated preview and generation."""
    context = plan["draft_context"]
    if not plan["stages"]:
        return ""
    prompt = plan["stages"][0]["prompt"]
    if not context.get("approval") and not context.get("clarification_body"):
        controlled = context.get("proposal_outcome")
        prompt = review_basis.annotate_prompt(prompt, {k: v for k, v in sources.items()
                                                      if not (controlled and k == "D")})
    if plan.get("check_supplement"):
        plan["check_supplement"](prompt)
    return prompt


def _render_draft(plan):
    sources = review_basis.generation_sources(plan)
    approval = plan["draft_context"].get("approval")
    if not plan["stages"]:
        content = plan.get("interim_text") or plan.get("fixed_body") or ""
        if plan.get("interim_text"):
            prompt = ("按已确认的超时关停决定生成申请关闭通知，未调用模型。"
                      if plan["template_name"] == "立项 · 因超时关停" else "按阶段性回复模板确认收到材料，未调用模型。")
        elif approval:
            prompt = "按已核对的范围和金额分段生成立项通知，未调用模型。"
        elif plan.get("fixed_body"):
            prompt = f"按「{plan['template_name']}」固定模板填入本次付款记录。"
        else:
            prompt = "按本轮已确认的执行决议生成通知，未调用模型。"
    else:
        prompt = _draft_prompt(plan, sources)
        provider = plan["provider"]
        own = personal_ai.credentials()
        if own:
            if own[0] != provider:
                raise ValueError("个人 AI 服务商已更改，请重新载入起草页面")
            api_key = own[1]
        else:
            _, api_key, _ = legacy.shared_ai_credentials(provider)
        timeout = 300 if "超时" in plan["template_name"] or "[zz]" in plan["template_name"] else 120
        plan["_draft_stage"] = "provider"
        content, error = _call_ai("reply_draft", provider, api_key, prompt, plan["model"], timeout=timeout)
        if error:
            raise RuntimeError(error)
        if (not content or not content.strip()) and not plan.get("proposal_rejection"):
            raise RuntimeError("AI 返回空草稿")
    plan["_draft_stage"] = "validation"
    if not approval:
        content = business_records.take_minutes(plan, content or "")
    if not plan.get("interim_text"):
        content = review_basis.finish_draft(plan, content, sources)
    review_basis.check_evidence(plan, content, sources)
    return prompt, content


def _cache_review_draft(plan: dict, content: str, analysis: str = "", *, week: str = "", target: dict | None = None,
                        minutes_guard=None, manual_new=False) -> int | None:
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
                                   minutes_guard=minutes_guard, manual_new=manual_new)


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


def _forum_weekly_payload(report, board=None):
    try:
        rows = weekly_report.agenda(report, legacy.load_cache() if board is None else board)
    except (KeyError, TypeError):
        # Some early title indexes lack priority or links. Keep the original for lookup.
        if not report or all(isinstance(e, dict) and {"topic_id", "priority", "title", "links"} <= e.keys()
                             for e in report.get("entries") or ()):
            raise
        rows = []
    return {"report": report, "agenda": rows}


def _weekly_agenda(week, board=None):
    report = _current_forum_weekly()
    if not report:
        return []
    try:
        when = meeting_agenda.validate_week(report["agenda_week"]) if report.get("agenda_week") else meeting_agenda.report_week(report)
    except (KeyError, ValueError, TypeError, OverflowError):
        return []  # An undated legacy report never establishes attendance.
    return _forum_weekly_payload(report, board)["agenda"] if when == week else []


def _agenda_decision(row: dict) -> dict:
    record = json.loads(row["value"])
    record["storage_id"] = row["key"][len(PRE_REVIEW_META_PREFIX):]
    if "week" not in record:
        timestamp = record["report_version"] or record["created_at"]
        record["week"] = meeting_agenda.report_week({"period": record["report_period"],
                                                    "imported_at": timestamp})
    return record


def _pre_review_decisions(topic_id: str = "", *, connection=None) -> list[dict]:
    query = connection.execute if connection is not None else STORE.query
    prefix = PRE_REVIEW_META_PREFIX
    if topic_id:
        rows = query("SELECT key,value FROM meta WHERE key=? OR key GLOB ? ORDER BY key",
                           (prefix + topic_id, prefix + "????-??-??:" + topic_id))
    else:
        rows = query("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key", (prefix + "*",))
    records = {}
    for row in rows:
        record = _agenda_decision(row)
        key = (record["week"], record["topic_id"])
        if key not in records or ":" in record["storage_id"]:
            records[key] = record
    return list(records.values())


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


def _check_legacy_invitation(plan, week):
    """A votes-only draft may not use two historical ballots over recorded minutes."""
    writing = plan.get("writing") or {}
    if not writing.get("invitation") or writing.get("recorded"):
        return
    weekly = _weekly_meeting("async-" + week)
    meetings = legacy.load_data().get("meetings", [])
    for meeting in [*meetings, weekly]:
        if not meeting or business_records.date_week(meeting.get("date")) != week:
            continue
        if any(business_records.meeting_topic(row) == plan["topic_id"]
               and row.get("decision") not in ("", None, "反馈", "预审")
               for row in meeting.get("resolutions") or []):
            raise ValueError("本周已有该项目的决议，请从周纪要起草并核对重提许可")


def _opinion_records(week):
    """Bind votes to this round's saved minutes. Do not infer a link from the title."""
    meetings = [m for m in legacy.load_data().get("meetings", []) if not m.get("automatic")]
    weekly = weekly_minutes.meeting(STORE, "async-" + week)
    if weekly:
        meetings.append(weekly)
    with STORE.read_snapshot() as conn:
        rounds = {row["topic_id"]: json.loads(row["data"])
                  for row in conn.execute("SELECT topic_id,data FROM agenda_rounds WHERE week=?", (week,))}
        for topic in live_meeting.queued_topics(conn, week):
            if live_meeting.pending(conn, topic, week):
                rounds.setdefault(topic, {})["pending_host"] = True
    return meeting_drafts.opinion_records(week, meetings, rounds)


def _opinion_source(topic, week):
    return _opinion_records(week).get(topic, meeting_drafts.OpinionSource())


def _draft_opinions(payload: dict) -> tuple[dict | None, str, dict | None]:
    topic_id = legacy.topic_id_from_url(str(payload.get("topic_url") or payload.get("topic_id") or ""))
    if meeting_drafts.standalone_request(payload):
        # The queue still needs a Beijing week, even when the draft has no review source.
        return None, _meeting_week(None), None
    meeting_id = str(payload.get("meeting_id") or "")
    meeting = None
    if meeting_id:
        meeting = _find_meeting(meeting_id)
        week = _meeting_week(meeting)
    else:
        week = str(payload.get("opinion_week") or _meeting_week(None))
    meeting_agenda.opinion_key(topic_id, week)
    # Direct meeting drafts must respect the same mismatch as the weekly table.
    if meeting and any(r.get("decision") == "提醒更新" and business_records.meeting_topic(r) == topic_id
                       for r in meeting.get("resolutions", ())):
        _, rows, _ = _weekly_rows({"week": week})
        for row in rows.values():
            if (row["topic_id"] == topic_id and row.get("reminder_conflict")
                    and row["meeting_id"] == meeting_id):
                raise ReviewConflict(row["reason"])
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


def _completion_sources(topic_id, actor):
    """Find explicit topic links only. Do not infer a decision from a project name or today's week."""
    from . import settlement

    meetings = [m for m in legacy.load_data().get("meetings", []) if not m.get("automatic")]
    with STORE.read_snapshot() as conn:
        meetings.extend(weekly_minutes.build(week, rows) for week, rows in weekly_minutes.by_week(conn).items())
    sources = {}
    for meeting in meetings:
        week = business_records.date_week(meeting.get("date"))
        meeting_id = str(meeting.get("id") or "")
        if not week or not meeting_id:
            continue
        for index, row in enumerate(meeting.get("resolutions") or []):
            if not settlement.applicable(row) or business_records.meeting_topic(row) != topic_id:
                continue
            fingerprint = meeting_drafts.resolution_fingerprint(meeting_id, index, row)
            source = dict(week=week, meeting_id=meeting_id, meeting_title=meeting.get("title"),
                          resolution_index=index, resolution_fingerprint=fingerprint,
                          decision=row["decision"], round=row.get("round"), budget=row.get("budget"),
                          payout_ckb=row.get("payout_ckb"), drafts=[])
            try:
                opinions, _, current = _draft_opinions(dict(topic_id=topic_id, meeting_id=meeting_id))
                if topic_id in (current or {}).get("manual_topics", ()):
                    continue
                source["opinion_fingerprint"] = (opinions or {}).get("fingerprint", "")
            except ReviewConflict as exc:
                source["blocked"] = str(exc)
            sources[week, fingerprint] = source

    for draft in STORE.draft_generation_choices(topic_id, "", actor, completion_history=True):
        key = draft["week"], draft["resolution_fingerprint"]
        if key not in sources:
            sources[key] = {k: draft[k] for k in ("week", "meeting_id", "meeting_title", "decision",
                                                  "resolution_index", "resolution_fingerprint")}
            sources[key].update(drafts=[], blocked="原结项决议已变化或找不到对应主帖，请到会议纪要核对。原稿仍可查看。")
        source = sources[key]
        if draft["status"] != "published" and draft["opinion_fingerprint"] != source.get("opinion_fingerprint", ""):
            source.setdefault("blocked", "原稿对应的委员意见已变化，请到会议纪要核对后再起草。")
        source["drafts"].append(draft)
    for source in sources.values():
        if any(other["week"] == source["week"] and other is not source and other["drafts"]
               for other in sources.values()):
            source.setdefault("blocked", "同周已有其他结项决议的文稿，请先在会议纪要和审阅队列核对。")
    return sorted(sources.values(), key=lambda item: item["week"], reverse=True)


def _manual_destination(data):
    """The single-topic editor selects a destination independently of the writing source."""
    manual = data.get("manual_destination", False)
    replace = data.get("replace_body_only", False)
    if type(manual) is not bool or type(replace) is not bool:
        raise ValueError("请重新选择草稿保存方式")
    if manual and any(k in data for k in ("minutes_batch", "minutes_selection", "opinion_batch")):
        raise ValueError("批量起草不能选择单帖保存位置")
    if replace != (manual and "target_id" in data):
        raise ValueError("请明确选择新建或覆盖目标草稿")
    return manual


def _draft_target(data, topic_id):
    """Bind a rewrite to the stored document before looking up the review week."""
    if "target_id" not in data:
        return None
    if type(data["target_id"]) is not int or not isinstance(data.get("target_revision"), str):
        raise ValueError("请选择要重新生成的草稿及其版本")
    target = STORE.draft_generation_target(topic_id, None, data["target_id"], data["target_revision"])
    if data.get("target_round_token", target["round_token"]) != target["round_token"]:
        raise ReviewConflict("草稿的批注或审阅已更新，请查看原稿后重新选择")
    if data.get("replace_body_only"):
        if not data.get("target_round_token"):
            raise ReviewConflict("请重新选择要覆盖的草稿")
        # Never inject this destination's meeting, opinions or terms into the prompt.
        return target
    previous = target.get("basis") or {}
    if data.get("standalone") and meeting_drafts.protected_source(previous):
        raise ReviewConflict("该草稿已有评审或决议依据，请从原来源重新生成，或新建不关联的单帖")
    if not data.get("standalone") and notice_scope.standalone(previous):
        raise ReviewConflict("该草稿为独立单帖，请选择不关联重新生成，或为决议新建草稿")
    resolution = previous.get("resolution") or {}
    kind = previous.get("notice_format")
    if not kind or resolution.get("review_scene") != "final":
        if data.get("notice_format"):
            raise ReviewConflict("结项文稿不能替换普通回复，请从结项决议单独起草")
        return target
    template = data.get("template")
    if ((template not in (None, "", role_reply_templates.AUTO_TEMPLATE, target["template"])
         and meeting_drafts.completion_format(template) != kind)
            or data.get("notice_format", kind) != kind):
        raise ReviewConflict("结项短回复和正式结项报告分别保存，请选择原文档类型，或另建一份文稿")
    meeting_id, index = previous.get("meeting_id"), previous.get("resolution_index")
    fingerprint = meeting_drafts.resolution_fingerprint(meeting_id, index, resolution)
    if (not meeting_id or type(index) is not int or (data.get("meeting_id") or meeting_id) != meeting_id
            or (data.get("opinion_week") or target["reply_week"]) != target["reply_week"]
            or data.get("resolution_index", index) != index
            or data.get("resolution_fingerprint", fingerprint) != fingerprint):
        raise ReviewConflict("所选会议、周次或决议与原稿不符，请在 AI 起草中重新选择原结项决议")
    opinions = (previous.get("committee_opinions") or {}).get("fingerprint", "")
    if data.get("opinion_fingerprint", opinions) != opinions:
        raise ReviewConflict("原稿对应的委员意见已变化，请核对会议纪要")
    data.update(meeting_id=meeting_id, resolution_index=index, resolution_fingerprint=fingerprint,
                opinion_fingerprint=opinions, notice_format=kind, template=target["template"])
    return target


def _pre_topics(week):
    topics = set(_board_candidates(week))
    for row in STORE.query("SELECT topic_id,bucket FROM agenda_rounds WHERE week=?",(week,)):
        if row["bucket"]=="pre_review":
            topics.add(row["topic_id"])
        else:
            topics.discard(row["topic_id"])
    if week == _meeting_week(None):
        topics.difference_update(committee_agenda.stages((legacy.load_cache() or {}).get("classified") or {}))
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
    if template_catalog.retired_review(template, templates.get(template, {})):
        raise ValueError("AI 预审决议已归档，请使用立项评审模板")
    if template and template != role_reply_templates.AUTO_TEMPLATE and template not in templates:
        raise ValueError("请选择有效模板")


_BOARD_CANDIDATE_PREFIX = "agenda_candidate:"


def _board_candidates(week: str) -> dict[str, str]:
    """Selections are independent of any AI result or previous week's classification."""
    prefix = _BOARD_CANDIDATE_PREFIX + meeting_agenda.validate_week(week) + ":"
    rows = STORE.query("SELECT value FROM meta WHERE key GLOB ? ORDER BY rowid", (prefix + "*",))
    return {item["topic_id"]: item["title"] for item in (json.loads(row["value"]) for row in rows)}


def _add_board_candidates(week: str, ids: list) -> int:
    if not isinstance(ids, list) or not ids:
        raise ValueError("请从看板选择要导入的提案")
    topics = list(dict.fromkeys(str(value) for value in ids))
    board = (legacy.load_cache() or {}).get("classified") or {}
    spark = board.get("spark_program") or {}
    proposals = {str(item["id"]): item["title"] for item in spark.get("pre_review") or []}
    excluded = {str(item["id"]) for status in weekly_report.STATUS_BUCKETS
                for item in board.get(status.replace("-", "_")) or []}
    excluded.update(str(item["id"]) for key in ("official", "non_proposal") for item in spark.get(key) or [])
    if any(not re.fullmatch(r"[1-9][0-9]{0,14}", topic) or topic not in proposals or topic in excluded
           for topic in topics):
        raise ValueError("部分提案已有正式状态或已移出候选列表，请刷新看板后重试")
    with STORE.transaction() as conn:
        # Keep the initial selection and its title intact across retries and concurrent imports.
        return conn.executemany("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING", [
            (f"{_BOARD_CANDIDATE_PREFIX}{week}:{topic}",
             json.dumps(dict(topic_id=topic, title=proposals[topic], week=week), ensure_ascii=False))
            for topic in topics
        ]).rowcount


def _save_forum_weekly(report: dict) -> None:
    """Keep the previous report, including any legacy pre-review metadata, byte for byte."""
    with STORE.transaction() as conn:
        previous = conn.execute("SELECT value FROM meta WHERE key=?", (weekly_report.META_KEY,)).fetchone()
        if previous:
            key = "forum_weekly_archive:" + hashlib.sha256(previous[0].encode()).hexdigest()
            conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING",
                         (key, previous[0]))
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (weekly_report.META_KEY, json.dumps(report, ensure_ascii=False)))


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


def _records(*, connection=None, tracking=None, board=None):
    if connection is None:
        with STORE.read_snapshot() as conn:
            return _records(connection=conn, tracking=tracking, board=board)
    meetings = legacy.decision_meetings(connection)
    versions = minutes_edit.revisions(meetings)
    records = business_records.project(STORE, meetings, _pre_review_decisions(connection=connection),
                                       project_tracking.load() if tracking is None else tracking,
                                       connection=connection, board=legacy.load_cache() if board is None else board,
                                       current_week=_meeting_week(None))
    return {"records": records, "meetings": meetings, **versions}


def _can_confirm_week(session):
    return session.get("role") in {"operator", "approver", "administrator"} and (
        not TEAM_MODE or _committee_talk_name(session.get("forum_username")) == "xingtianchunyan")


def _tracking_view(snapshot, session, board=None, *, connection=None):
    with (STORE.read_snapshot() if connection is None else nullcontext(connection)) as conn:
        return tracking_review.preview(snapshot, legacy.load_cache() if board is None else board,
                                       can_review=session["role"] in {"operator", "administrator"},
                                       conn=conn, week=_meeting_week(None),
                                       include_funds=_committee_access(session) and session.get("auth_method") != "demo")


def _display_agreements(conn, cards, week, *, board=None, snapshot=None):
    # Decorate only outgoing current cards, never the saved meeting, ballot
    # checksum, historical minutes, AI context or legacy execution cache.
    targets = [c for c in cards if c and c.get("bucket") == "in_progress" and not c.get("archived")]
    if not targets:
        return
    if snapshot is None:
        snapshot = project_tracking.load()
    rows = {str(r.get("topic_id")): r for r in snapshot.get("projects") or []}
    statuses = project_tracking._board_posts(legacy.load_cache() if board is None else board)[1]
    for card in targets:
        topic = str(card.get("topic_id") or "")
        stage = statuses.get(topic, "")
        row = rows.get(topic) or {"topic_id": topic, "current_status": "In-Progress"}
        if row.get("current_status") != "In-Progress" or stage not in ("", "In-Progress"):
            continue
        view = update_agreements.presentation(row, stage, conn=conn, week=week)
        card["execution"] = {**(card.get("execution") or {}), **view}


def _live_view(value):
    if value.get("current") and not value.get("stale"):
        with STORE.read_snapshot() as conn:
            _display_agreements(conn, [value["current"]], value["week"])
    return value


def _include_weeks(value, session, *, connection=None):
    with (STORE.read_snapshot() if connection is None else nullcontext(connection)) as conn:
        value["weeks"] = minutes_view.build(value["meetings"], value["records"], memos=minutes_edit.memos(conn))
        value["agenda"] = _current_agenda(value["meetings"], connection=conn)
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
    minutes_authority.require_recorder(_can_confirm_week(session))
    # Serialize the source check and the single-item update with other edits.
    with legacy.meeting_transaction(STORE) as conn:
        week, rows, _ = _weekly_rows(data, connection=conn)
        row = _checked_week_row(rows, data)
        if row.get("reconcile_required"):
            raise ReviewConflict("请先核对跨周归并后的意见与原决议")
        if row.get("continuation_week"):
            raise ReviewConflict("此事项在原期继续，请打开 " + row["continuation_week"] + " 的纪要")
        if "ai_suggestion" in data:
            if not (mcp_access.enabled() and session.get("auth_method") == "wallet" and _can_confirm_week(session)):
                raise PermissionError("请由联络员使用绑定钱包核对建议")
            from .mcp_tools import consume_minutes
            consume_minutes(conn, session["username"], str(data["ai_suggestion"]), WALLET_BINDINGS, week, row)
        result = minutes_edit.save(conn, week, row, data, team=TEAM_MODE)
        if row["topic_id"] and not row["past_round"] and not result.get("memo"):
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                         ("minutes_saved:"+week+":"+row["topic_id"], utcnow()))
        if week == _meeting_week(None) and row["phase"] in weekly_roster.RECURRING:
            # A note can be the week's first edit, before the first agenda sync.
            weekly_roster.capture(conn, week, classified=(legacy.load_cache() or {}).get("classified") or {})
        evidence = result.pop("audit_details", {})
        STORE.audit_in(conn, session["username"], "weekly_minutes_edited", row["topic_id"],
                       {"week": week, "source": row["source"], "round": row["round"],
                        **evidence, **result})
    return result


def _approval_evidence(conn, before, after, data):
    if not TEAM_MODE:
        return {}
    return minutes_authority.verify(conn, minutes_authority.changes(before, after), data)


def _check_meeting_changes(conn, before, after):
    linked = review_reconcile.links(conn)
    if linked:
        def protected(meetings):
            for meeting in meetings:
                if not isinstance(meeting, dict):
                    continue
                week = business_records.date_week(meeting.get("date"))
                for row in meeting.get("resolutions") or ():
                    if isinstance(row, dict):
                        pair = linked.get((week, business_records.meeting_topic(row)))
                        if pair and (week == pair["later"] or pair["review_required"]):
                            yield (meeting.get("id"), meeting.get("date"), row)
        if list(protected(before)) != list(protected(after)):
            raise ReviewConflict("请在跨周评审归并中核对后，回到原期修改决议")

    def closures(meetings):
        return [(m.get("id"), m.get("date"), r) for m in meetings if isinstance(m, dict)
                for r in (m.get("resolutions") or []) if isinstance(r, dict)
                and (r.get("decision") == "因超时关停" or r.get("timeout_basis"))]
    if closures(before) != closures(after):
        raise ValueError("请在周纪要中核对 Pending 提案的超时关停依据")

    def structured(meetings):
        return any(isinstance(row, dict) and row.get("review_scene") for m in meetings
                   if isinstance(m, dict) and isinstance(m.get("resolutions"), list)
                   for row in m["resolutions"])
    if structured(before) or structured(after):
        execution_funds.validate_meetings(conn, before, after)


def _write_meeting(session, payload, meeting_id="", *, delete=False):
    """Validate the document the editor actually displayed, including deletes."""
    minutes_authority.require_recorder(_can_confirm_week(session))
    with legacy.meeting_transaction(STORE) as conn:
        before = legacy.load_data().get("meetings", [])
        if not delete:
            if "resolutions" in payload and not isinstance(payload["resolutions"], list):
                raise ValueError("会议决议必须为数组")
            legacy._validate_execution_rows(payload.get("resolutions"))
        current = minutes_edit.checked_meeting(before, meeting_id, payload.get("revision")) if meeting_id else {}
        after = [m for m in before if m is not current]
        if not delete:
            proposed = dict(current, **{key: payload[key] for key in
                                       ("title", "date", "resolutions", *legacy._HISTORICAL_MEETING_FIELDS)
                                       if key in payload})
            if not meeting_id:
                proposed["date"] = proposed.get("date") or dt.date.today().isoformat()
            proposed["id"] = meeting_id or "new"
            if current:
                after = [proposed if m is current else m for m in before]
            else:
                after.append(proposed)
        _check_meeting_changes(conn, before, after)
        proof = _approval_evidence(conn, before, after, payload)
        if delete:
            saved = legacy.delete_meeting(meeting_id)
        else:
            saved = legacy.update_meeting(meeting_id, payload) if meeting_id else legacy.new_meeting(payload)
        action = "meeting_deleted" if delete else ("meeting_updated" if meeting_id else "meeting_created")
        STORE.audit_in(conn, session["username"], action, meeting_id or saved["id"],
                       {"before": checksum(current) if current else "", "after": "" if delete else checksum(saved), **proof})
        return saved


def _meeting_posts(session, meeting_id, data, *, link):
    minutes_authority.require_recorder(_can_confirm_week(session))
    attachment = None
    if link:
        minutes_edit.checked_meeting(legacy.load_data().get("meetings", []), meeting_id, data.get("revision"))
        attachment = legacy.fetch_talk_attachment(str(data.get("url") or ""))
    with legacy.meeting_transaction(STORE) as conn:
        from copy import deepcopy
        source = legacy.load_data()
        before = source["meetings"]
        current = minutes_edit.checked_meeting(before, meeting_id, data.get("revision"))
        proposed = deepcopy(current)
        result = (legacy.attach_talk(proposed, int(data["index"]), attachment) if link
                  else legacy.refresh_resolution_posts(proposed))
        source["meetings"] = [proposed if m is current else m for m in before]
        _check_meeting_changes(conn, before, source["meetings"])
        proof = _approval_evidence(conn, before, source["meetings"], data)
        legacy.save_data(source)
        STORE.audit_in(conn, session["username"], "meeting_linked" if link else "meeting_posts_refreshed",
                       meeting_id, {"before": checksum(current), "after": checksum(proposed), **proof})
        return result


def _replace_section(session, data):
    name, value = str(data.get("section") or ""), data.get("value")
    if name in {"templates", "core_templates"}:
        raise ValueError("请从回复模板编辑器逐项保存，不能整体覆盖模板或历史归档")
    if name != "meetings":
        return legacy.replace_section(name, value)
    minutes_authority.require_recorder(_can_confirm_week(session))
    with legacy.meeting_transaction(STORE) as conn:
        if not isinstance(value, list) or not all(isinstance(m, dict) for m in value):
            raise ValueError("JSON 顶层必须是会议数组")
        before = legacy.load_data().get("meetings", [])
        seen = set()
        for meeting in value:
            if "resolutions" in meeting and not isinstance(meeting["resolutions"], list):
                raise ValueError("会议决议必须为数组")
            legacy._validate_execution_rows(meeting.get("resolutions"), options_only=True)
            if not meeting.get("id"):
                meeting["id"] = secrets.token_hex(8)
            identifier = str(meeting["id"])
            if identifier in seen:
                raise ValueError("导入文件中会议编号重复，请核对后重试")
            seen.add(identifier)
        _check_meeting_changes(conn, before, value)
        if data.get("revision") != checksum(before):
            raise ReviewConflict("原纪要已更新或缺少版本，未覆盖。请刷新核对，再重新选择导入文件。")
        proof = _approval_evidence(conn, before, value, data)
        result = legacy.replace_section(name, value)
        STORE.audit_in(conn, session["username"], "meetings_imported", "meetings",
                       {"before": checksum(before), "after": checksum(value), "count": len(value), **proof})
        return result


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
        STORE.audit_in(conn, session["username"], "weekly_minutes_confirmed", row["topic_id"],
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


def _manual_source(topic, source):
    """Resolve only a server-owned, still undrafted resolution for this topic."""
    if not isinstance(source, dict):
        raise ValueError("请重新选择对应评审事项")

    def lookup(conn=None):
        week, rows, _ = _weekly_rows(source, connection=conn)
        row = _checked_week_row(rows, source)
        if not row["selectable"] or row["topic_id"] != topic or not row["meeting_id"]:
            raise ReviewConflict("原事项已起草、决议已变化或帖子不匹配，请刷新后核对")
        return week, row

    week, row = lookup()
    meeting = _find_meeting(row["meeting_id"])
    if not meeting or _meeting_week(meeting) != week:
        raise ReviewConflict("纪要已变更，请重新核对")
    resolution = meeting_drafts.validated_resolution(meeting, row["meeting_id"], row["resolution_index"],
                                                       row["resolution_fingerprint"], topic)
    basis = dict(meeting_id=row["meeting_id"], meeting_date=meeting["date"],
                 resolution=resolution, resolution_index=row["resolution_index"], manual_reply=True)
    return dict(basis=basis, reply_week=week, minutes_guard=lookup)


def _review_context(draft, session=None, *, connection=None):
    record = next((r for r in _records(connection=connection)["records"] if r["topic_id"] == draft["topic_id"]
                   and r["week"] == draft["reply_week"]), {})
    if not topic_titles.usable_title(draft.get("title"), draft["topic_id"]):
        draft["title"] = record.get("title") or "#" + draft["topic_id"]
    item = next((d for d in record.get("drafts", []) if d["id"] == draft["id"]), {})
    draft.update(record_alerts=item.get("reasons", []), record_notices=item.get("notices", []),
                 decision_stamp=item.get("decision_stamp"), publish_stage=publication_work.progress(item, draft))
    if (draft.get("basis") or {}).get("manual_full_text"):
        draft["record_notices"] = [*draft["record_notices"], manual_text.NOTICE]
    if session and draft["comments"]:
        query = "SELECT username,forum_username FROM users"
        users = connection.execute(query) if connection is not None else STORE.query(query)
        review_suggestions.decorate(draft, session, {row["username"]: row["forum_username"] for row in users},
                                    local=not TEAM_MODE)
    return draft


def _agenda_title(topic_id, week):
    selected = _board_candidates(week)
    if topic_id in selected:
        return selected[topic_id]
    for item in _weekly_agenda(week):
        if str(item.get("topic_id")) == topic_id and item.get("bucket") in agenda_rounds.BUCKETS:
            return item.get("title") or "#" + topic_id
    if week == _meeting_week(None):
        cached = weekly_roster.current_agenda(week, legacy.meeting_items_get(refresh_if_empty=False) or {})
        items = cached.get("items") or {}
        for bucket in agenda_rounds.BUCKETS:
            for item in items.get(bucket, []):
                if str(item.get("post_id")) == topic_id:
                    return item.get("title") or "#" + topic_id
    return ""


def _agenda_sources(week, refreshed=None):
    if refreshed is None:
        refreshed = legacy.meeting_items_get(refresh_if_empty=False)
    board = legacy.load_cache() or {}
    weekly = _weekly_agenda(week, board)
    classified = board.get("classified") or {}
    return committee_agenda.Agenda(week, refreshed, classified, weekly, _board_candidates(week))


def _reconcile(session, week=None, data=None):
    if not _can_confirm_week(session):
        raise PermissionError("请由联络员处理跨周归并")
    current = _meeting_week(None)
    if data is not None:
        if not isinstance(data,dict):
            raise ValueError("请检查归并请求")
        week = data.get("week")
    later = meeting_agenda.validate_week(str(week or current))
    if later > current:
        raise ValueError("不能归并未来评审期")
    with (STORE.transaction() if data is not None else STORE.read_snapshot()) as conn, legacy._LOCK:
        if data is not None:
            review_reconcile.change(conn,current,data,_records(connection=conn),session["username"],utcnow())
        return review_reconcile.preview(conn,later,current,_records(connection=conn))


def _calendar(session, data=None):
    if data is not None and not _can_confirm_week(session):
        raise PermissionError("请由联络员维护委员会日程")
    if data is not None and not isinstance(data, dict):
        raise ValueError("请检查会议日程参数")
    week, now = _meeting_week(None), utcnow()
    action = (data or {}).get("action")
    writing = data is not None and action != "preview_window"
    plan = None
    with (STORE.transaction() if writing else STORE.read_snapshot()) as conn, legacy._LOCK:
        if data is not None:
            keep = ()
            if data.get("action") == "finish":
                work = review_calendar.check_work(conn, data.get("week"), _records(connection=conn))
                if data.get("work_version") != work["work_version"]:
                    raise ReviewConflict("议项或决议刚刚有更新，请刷新后再结束本期")
                keep = work["keep"]
            if action in ("preview_window", "window"):
                plan = review_window.configure(conn, week, data, _records(connection=conn), session["username"], now)
                if not writing:
                    return plan
            else:
                review_calendar.change(conn, week, data, now, keep=keep)
            if data.get("action") != "settings":
                source = _agenda_sources(week)
                agenda = source.project(conn, *agenda_rounds.weekly_context(conn, week))
                review_calendar.capture(conn, week, agenda, cached_only=not source.cached.get("updated_at"))
            conn.execute("INSERT INTO audit_events(actor,action,target,details_json,created_at) VALUES(?,?,?,?,?)",
                         (session["username"], "meeting_calendar_" + data["action"], data["week"],
                          json.dumps(review_calendar.event(conn, data["week"])), now))
        result = review_calendar.view(conn, week, now)
        result["can_manage"] = _can_confirm_week(session)
        result["can_reconcile"] = result["can_manage"]
        if plan:
            result["applied_window"] = plan
        if result["can_manage"]:
            records = _records(connection=conn)
            result["comparisons"] = review_calendar.comparisons(conn, week)
            for period in result["periods"]:
                period.update(review_calendar.check_work(conn, period["week"], records))
                if period["window"] and period["week"] == review_calendar.earlier(week):
                    period["window_items"] = review_window.summary(conn, week, period, records)
    return result


def _live_week():
    with STORE.read_snapshot() as conn:
        return review_calendar.live_week(conn, _meeting_week(None))


def _current_agenda(meetings=None, *, connection=None):
    source = _agenda_sources(_meeting_week(None))
    with (STORE.read_snapshot() if connection is None else nullcontext(connection)) as conn:
        agenda = source.project(conn, *agenda_rounds.weekly_context(conn, source.week), meetings=meetings)
        review_calendar.attach(conn, agenda, utcnow())
        for group in agenda["items"].values():
            for card in group:
                card["materials"] = review_materials.status(conn, str(card["post_id"]),
                                                            card.get("review_week") or source.week, bucket=card.get("bucket"))
        return agenda


def _sync_scanned_agenda(board, agenda_topics, result):
    from . import agenda_scan
    agenda_scan.catch_up(STORE, board, agenda_topics, result, fetch=fetch_topic, clock=utcnow)


def _sync_agenda(refreshed):
    _close_due_reviews()
    week = _meeting_week(None)
    source = _agenda_sources(week, refreshed)
    refreshed = source.cached
    with STORE.transaction() as conn:
        _, previous = agenda_rounds.weekly_context(conn, week)
        cards = source.cards(previous)
        for topic, card in review_calendar.open_pre_reviews(conn, week):
            if topic not in source.stages:
                cards.setdefault(topic, card)
        for old in conn.execute("SELECT * FROM applicant_floors"):
            if old["topic_id"] in cards:
                cards[old["topic_id"]]["previous_floor"] = max(json.loads(old["floors"]),default=0)
        panel_details.remember_posts(conn, refreshed)
        from . import pending_timeout
        pending_timeout.capture(conn, refreshed)
        execution_signals.capture(conn, week, refreshed, cards=cards)
        source.index_cards()
        agenda_rounds.sync(conn, week, cards, (), utcnow())
        agenda = source.project(conn, *agenda_rounds.weekly_context(conn, week))
        review_calendar.capture(conn, week, agenda, cached_only=not source.cached.get("updated_at"))
        panel = committee_agenda.topics(agenda)
        weekly_roster.capture(conn, week, classified=source.board, panel=panel, refreshed=refreshed,
                              quiet_pending=[r["post_id"] for r in agenda["items"]["pending"] if r.get("quiet")])
        if review_calendar.get(conn, review_calendar.EVENT + review_calendar.earlier(week)).get("window"):
            with legacy._LOCK:
                review_window.on_sync(conn, week, _records, utcnow())
        review_calendar.attach(conn, agenda, utcnow())
        if refreshed.get("updated_at"):
            # _MEETING_ITEMS is in memory. Keep just the visible, ordered IDs
            # across deploys, never treating the whole project tracker as due.
            conn.execute("INSERT OR REPLACE INTO meta VALUES('panel_agenda',?)",
                         (json.dumps(dict(week=week, order=source.order)),))
        if mcp_access.enabled():
            from .mcp_tools import save_agenda
            save_agenda(conn, refreshed, legacy.applicant_snapshot())
    return agenda


def _scene_edit(conn, topic, week, current, info, execution, now):
    return async_scene.control(conn, topic, week, current, now, info, execution,
                               legacy.decision_meetings(conn),
                               (legacy.load_cache() or {}).get("classified") or {})


def _switch_async_scene(session, data):
    if not _can_confirm_week(session):
        raise PermissionError("请由联络员调整异步评审事项")
    if not isinstance(data, dict) or set(data) != {"topic_id", "week", "number", "token", "review_scene"}:
        raise ValueError("请确认项目、评审期、轮次和本次评审事项")
    topic, week = meeting_agenda.opinion_key(str(data["topic_id"]), str(data["week"]))
    with STORE.transaction() as conn, legacy._LOCK:
        now = utcnow()
        current = meeting_agenda.week_start(now)
        info = STORE.agenda_context(topic, week, connection=conn)
        if info.get("bucket") != "in_progress":
            raise ReviewConflict("仅可调整进行中项目的评审事项，请刷新上会项目")
        execution = execution_context.describe(conn, topic, week)
        edit = _scene_edit(conn, topic, week, current, info, execution, now)
        async_scene.switch(conn, topic, week, current, now, _meeting_opinion_identity(session),
                           data, info, execution, edit)
    return _meeting_opinion_payload(topic, week, session)


def _can_check_topic(session):
    return _can_confirm_week(session) or _meeting_opinion_can_vote(session)


def _check_source(topic):
    return fetch_topic(topic, ingest=False)


def _meeting_opinion_payload(topic_id: str, week: str, session: dict) -> dict:
    with STORE.read_snapshot() as conn:
        info = STORE.agenda_context(topic_id, week, connection=conn)
        stage = info.get("bucket")
        if not stage:
            board = (legacy.load_cache() or {}).get("classified") or {}
            stage = next((k for k, post in legacy.meeting_sources(board) if str(post.get("id")) == topic_id), None)
        active = (stage in agenda_rounds.BUCKETS and week == _meeting_week(None)
                  and not review_calendar.live_week(conn, "") and not info["closed"]
                  and not review_calendar.closed_for(review_calendar.get(conn, review_calendar.EVENT + week), topic_id))
        extra = dict(materials=review_materials.status(conn, topic_id, week, bucket=stage),
                     can_check_topic=active and _can_check_topic(session),
                     can_refresh_topic=active and _can_confirm_week(session))
        if info.get("bucket") == "in_progress":
            execution = execution_context.describe(conn, topic_id, week)
            current = _meeting_week(None)
            if _can_confirm_week(session):
                extra["scene_edit"] = _scene_edit(conn, topic_id, week, current, info, execution, utcnow())
            if week == current:
                card = dict(topic_id=topic_id, bucket="in_progress", execution=execution)
                _display_agreements(conn, [card], week)
                execution = card["execution"]
            extra["execution"] = execution
            extra["matters"] = review_matters.view(conn, topic_id, week, info, execution,
                                                   _meeting_opinion_identity(session),
                                                   _can_confirm_week(session), utcnow(),
                                                   voter=_meeting_opinion_can_vote(session))
            if not _committee_access(session):
                extra["matters"]["question_corrections"] = []
        suspended = review_materials.suspended(conn, topic_id, week)
        period_closed = review_calendar.closed_for(review_calendar.get(conn, review_calendar.EVENT + week), topic_id)
    items = meeting_agenda.opinion_items(info["items"])
    member = _meeting_opinion_identity(session)
    own = next((r for r in items if r["username"] == member), {})
    if own.get("origin_week") and own.get("decision"):
        extra["carried_confirmation_required"] = True
    period = agenda_rounds.period_reviews(info, items)
    if suspended:
        pending = {r["username"] for r in items if r.get("decision")}
        period["pending_reviewers"] = sorted(pending.union(period["pending_reviewers"]))
    if extra.get("matters"):
        review_matters.include_period(period, items, extra["matters"])
    return {**extra, **period, "suspended": suspended, "period_closed": period_closed,
            "material": review_calendar.opinion_material(info, topic_id, week, member, items),
            "items": items, "number": info.get("number", 1),
            "ballot_rules": meeting_agenda.ballot_rules(), **meeting_agenda.ballot_summary([] if suspended else items),
            "floor":info.get("floor"),"change":info.get("change",""),"bucket":info.get("bucket"),
            "token":info["token"],"warning":info.get("warning",""),"closed":info["closed"],
            "can_restart":bool(info.get("bucket") and week==_meeting_week(None)
                               and session["role"] in ("operator","administrator","approver")),
            "username": member, "can_vote": _meeting_opinion_can_vote(session)}


def _review_panel(session, *, structured=False):
    """Current, visible committee work only. No dashboard, settings, or credentials for other services."""
    member = _meeting_opinion_identity(session)
    week = _meeting_week(None)
    cards = []
    source = _agenda_sources(week)
    weekly = list(source.weekly.values())
    notes = {str(row["topic_id"]): "\n".join(e["summary"] for e in row.get("entries", []) if e.get("summary"))
             for row in weekly if row["bucket"] in live_meeting.BUCKETS}
    with STORE.read_snapshot() as conn:
        meetings = legacy.decision_meetings(conn)
        opinions, rounds = agenda_rounds.weekly_context(conn, week)
        agenda = source.project(conn, opinions, rounds, meetings=meetings)
        review_calendar.attach(conn, agenda, utcnow())
        calendar = review_calendar.view(conn, week, utcnow())
        topics = committee_agenda.topics(agenda)
        visible = {item["post_id"]: item for rows in agenda["items"].values() for item in rows}
        # Use the same publication, deferral and reply gates as minutes and MCP.
        # Do not expose general task records or synthesize a vote for the liaison.
        records = {}
        if member == committee_contract.LIAISON and (topics or structured):
            minutes = _records(connection=conn)
            records = {(r["week"], r["topic_id"]): r for r in minutes["records"]}
        for topic in topics:
            info = rounds.get(topic)
            card = visible[topic]
            target = card.get("review_week", week)
            if target != week:
                info = agenda_rounds.read(conn, topic, target)
                opinions[topic] = agenda_rounds.effective(conn, topic, target)
            if not info or info["bucket"] != card["bucket"]:
                # A board read can precede round sync. Show the new seat, but
                # do not allow an action against an absent or superseded round.
                if topic in source.formal and card["bucket"] in weekly_roster.RECURRING:
                    cards.append(dict(topic_id=topic, title=card["title"], bucket=card["bucket"],
                                      summary="", update="", closed=True, number=0, floor=None,
                                      inherited=False, voted=False, review_optional=True,
                                      agenda_label="待同步", agenda_hint="刷新上会项目后可评审。",
                                      warning="当前阶段尚未同步评审轮次"))
                continue
            own = next((v for v in opinions.get(topic, []) if v["username"] == member), {})
            cards.append(dict(topic_id=topic, title=info.get("title") or topic, bucket=info["bucket"],
                              summary=notes.get(topic) or card.get("ai_summary") or "",
                              update=str(card.get("latest_op_content") or "")[:1600],
                              closed=bool(info.get("prior_publication") or agenda_rounds.closed(conn, topic, target, info)),
                              number=info["number"], floor=info.get("floor"), warning=info.get("warning"),
                              inherited=bool(own.get("origin_week")), voted=bool(own.get("decision"))))
            cards[-1].update({k: card[k] for k in agenda_status.FIELDS if k in card})
            cards[-1].update({k: card[k] for k in ("review_week", "review_change", "previous_week", "stale") if k in card})
            record = records.get((target, topic), {})
            if record:
                cards[-1].update(business_records.liaison_followup(record, closed=cards[-1]["closed"]))
            if info["bucket"] == "in_progress":
                cards[-1]["execution"] = (execution_context.describe(conn, topic, target, meetings=meetings)
                                         if target != week else record.get("execution") or card.get("execution") or {})
                progress = []
                due = review_matters.pending_members(conn, topic, target, info, cards[-1]["execution"],
                                                     progress=progress)
                if due:
                    cards[-1]["matter_pending"] = sorted(due)
                    if progress:
                        cards[-1]["matter_progress"] = progress
        _display_agreements(conn, cards, week)
        tasks = committee_tasks.build(conn, cards=cards, opinions=opinions, member=member,
                                      username=session.get("username", member), week=week, now=utcnow(),
                                      structured=structured)
        if structured:
            if member == committee_contract.LIAISON:
                committee_minutes_tasks.enrich(tasks, records=minutes["records"], meetings=minutes["meetings"],
                                               week=week, conn=conn)
            else:
                committee_minutes_tasks.suppress_deferred(tasks, rounds=rounds, opinions=opinions,
                                                          week=week, conn=conn)
            committee_task_evidence.enrich(tasks, cards=cards, visible=visible, week=week, member=member,
                                           conn=conn, records=records)
    if structured:
        return committee_contract.tasks(dict(member=member, week=week, tasks=tasks))
    # Include the full agenda in the detail directory, without reviving archived candidates.
    directory = [row for row in panel_details.choices(topics, rounds, agenda, weekly)
                 if row["topic_id"] in visible or
                 source.stages.get(row["topic_id"], row["bucket"]) in weekly_roster.RECURRING]
    for row in directory:
        topic = row["topic_id"]
        row["bucket"] = visible.get(topic, {}).get("bucket") or source.stages.get(topic, row["bucket"])
    return dict(member=member, can_vote=_meeting_opinion_can_vote(session), week=week,
                csrf_token=session["csrf_token"], projects=cards, meeting_topics=topics, build_version=BUILD_VERSION,
                focus_schema="spark.review.focus.v1", detail_projects=directory, calendar=calendar,
                refresh_status=refresh_status(), tasks=tasks)


def _proposal_detail(session, topic, *, structured=False):
    week = _meeting_week(None)
    board = legacy.load_cache() or {}
    weekly = _weekly_agenda(week, board)
    cached = weekly_roster.current_agenda(week, legacy.meeting_items_get(refresh_if_empty=False) or {})
    pre = _pre_review_decisions(topic)
    with STORE.read_snapshot() as conn:
        meetings = legacy.decision_meetings(conn)
        snapshot = project_tracking.load()
        records = business_records.project(STORE, list(meetings), pre, snapshot,
                                           connection=conn, board=board, current_week=week)
        detail = panel_details.detail(conn, topic=topic, member=_meeting_opinion_identity(session),
                                      week=week, cached=cached, board=board, weekly=weekly, pre_reviews=pre,
                                      records=records, meetings=meetings, structured=structured)
        _display_agreements(conn, [detail], week, board=board, snapshot=snapshot)
        if detail:
            panel_details.with_agreement(detail)
            if structured:
                return committee_contract.detail(detail)
        return detail


SCHEDULER_INTERVAL = forum_refresh.INTERVAL_SECONDS
SCHEDULER_TZ = forum_refresh.BEIJING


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


def _has_live_page():
    now = time.monotonic()
    with CLIENT_LOCK:
        return any(now - seen <= CLIENT_STALE_AFTER for seen in CLIENTS.values())


def refresh_status(board=None, *, finished=False):
    return forum_refresh.status(STORE, legacy.load_cache() if board is None else board,
                                _has_live_page(), finished=finished)


def _close_due_reviews():
    if not _RECOVERY_REQUIRED:
        return review_calendar.close_due(STORE, utcnow(), _records)


def review_deadline_loop():
    """Independent of browser heartbeats, forum connectivity and scan duration."""
    while True:
        time.sleep(30)
        try:
            _close_due_reviews()
        except Exception:
            traceback.print_exc()


def scheduled_refresh_loop() -> None:
    """A connected workbench must still be sending heartbeats when the timer fires."""
    while True:
        time.sleep(SCHEDULER_INTERVAL)
        try:
            if _has_live_page() and refresh_status()["schedule"]["eligible"]:
                refresh_board(actor="scheduler", scheduled=True)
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
        if (should_stop or no_page_timeout) and active == 0:
            print("No active browser pages; stopping local service.", flush=True)
            server.shutdown()
            return


def tracker_module():
    global TRACKER_MODULE
    if TRACKER_MODULE is None:
        TRACKER_MODULE = legacy.tracker_module()
    return TRACKER_MODULE


def automation() -> NotionAutomation:
    if not NOTION_ENABLED:
        raise PermissionError("已停用 Notion 集成")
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
    return values if NOTION_ENABLED else {k: v for k, v in values.items() if "notion." not in str(v).lower()}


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
    if not NOTION_ENABLED:
        raise PermissionError("已停用 Notion 集成")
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
    if not NOTION_ENABLED:
        return dict(state, jobs=[])
    projects = {str(row["topic_id"]): row for row in state.get("projects") or []}
    posts = _board_posts()
    # Older topic-list snapshots used the last responder as "author".
    # Only trust a confirmed opening post or an explicit poster identity.
    checked = {str(item.get("post_id")): item["author"]
               for group in (legacy.meeting_items_get(refresh_if_empty=False).get("items") or {}).values()
               for item in group if item.get("author") and item.get("latest_op_floor")}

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
        applicant = checked.get(topic_id) or post.get("original_poster_username")
        if not applicant and "original_poster_id" not in post:
            applicant = post.get("author")
        if applicant:
            job["applicant"] = applicant
        if job.get("workflow") != "weekly" and job.get("status") in ("queued", "ready", "needs_input", "partial"):
            pair = (topic_id, normalize(job.get("workflow") or ""))
            if any((str(other.get("topic_id") or ""), normalize(other.get("workflow") or "")) == pair
                   and other.get("status") in covering
                   and other.get("idempotency_key") != job.get("idempotency_key")
                   for other in jobs):
                job["stale"] = True
    weekly_coverage.mark_overlaps(jobs)
    state["jobs"] = jobs
    return state


def _weekly_posts(topic_id, topic, cursor):
    if str(topic.get("id")) != topic_id or topic.get("_fetch_error") or topic.get("_fetch_incomplete"):
        raise WorkflowInputError("周报主题不符或回帖未抓全，请重新刷新")
    posts = topic.get("post_stream", {}).get("posts", [])
    if (len(posts) < int(topic.get("posts_count") or 0)
            or max((int(p["post_number"]) for p in posts), default=0) < int(topic.get("highest_post_number") or 0)):
        raise WorkflowInputError("周报回帖未抓全，请重新刷新")
    rows = {}
    for post in posts:
        if str(post.get("topic_id", topic_id)) != topic_id:
            raise WorkflowInputError("周报楼层所属主题不符")
        number = int(post["post_number"])
        if number > max(1, cursor):
            if number in rows:
                raise WorkflowInputError("周报楼层重复，请核对原帖")
            rows[number] = post
    return rows


_weekly_revision = weekly_coverage.revision


def _extract_one_weekly(topic_id, topic, post):
    number = int(post["post_number"])
    single = dict(topic, post_stream={"posts": [post]})
    update = None
    if len(json.dumps(normalized_posts(single), ensure_ascii=False)) <= 45000:
        with ai_usage.operation("notion_weekly_update"):
            update = extract_weekly_update(single, number - 1)
    if not update or not str(update.get("progress") or "").strip():
        update = dict(progress="")
    if not update.get("date"):
        update["date"] = (post.get("created_at") or "")[:10]
    return dict(update, topic_id=topic_id, update_key=f"posts-{number}-{number}", post_number=number,
                source_url=review_publication.reply_url(topic_id, number), source_revision=_weekly_revision(post))


def _sync_weekly(project, topic, result):
    topic_id = str(project["topic_id"])
    cursor = int(project.get("last_forum_post_number") or 0)
    posts = _weekly_posts(topic_id, topic, cursor)
    jobs = STORE.weekly_jobs(topic_id)
    floors, review = weekly_coverage.pending_floors(topic_id, cursor, posts, jobs)
    if review:
        result.setdefault("weekly_review", []).extend(review)
    for number in floors:
        update = dict(_extract_one_weekly(topic_id, topic, posts[number]), project_name=project["title"])
        if not update.get("progress"):
            STORE.queue_job(topic_id, "weekly", update, status="needs_input",
                            message=f"第 {number} 楼未识别到进展，请核对原帖后忽略或补充周报")
            continue
        update = weekly_payload(update)
        STORE.queue_job(topic_id, "weekly", update, status="ready",
                        message=f"已提取第 {number} 楼周报，请核对后手动确认")
        if topic_id not in result["weekly_updates"]:
            result["weekly_updates"].append(topic_id)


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


def refresh_board(actor: str = "local-admin", *, timeline_only=False, scheduled=False) -> dict:
    """One owner from the first forum request through the final sync operation."""
    source = "timeline" if timeline_only else "scheduler" if actor == "scheduler" else "manual"
    if not forum_refresh.claim(source):
        board = legacy.load_cache()
        return dict(status="busy", message="已有刷新任务正在运行，本次未重复执行。", errors=[],
                    snapshot_updated=False, board=board, timeline=legacy.timeline(board),
                    refresh_status=refresh_status(board))
    try:
        # The timer may have become ineligible between checking and claiming.
        if scheduled:
            schedule = forum_refresh.schedule(forum_refresh.history(STORE).get("last_full_at"),
                                              _has_live_page(), False)
            if not schedule["eligible"]:
                return {"status": "skipped", "reason": schedule["reason"]}
        result = dict(new_projects=[], weekly_updates=[], transitions=[], errors=[], snapshot_updated=False,
                      notion_configured=bool(NOTION_TOKEN), auto_notion=False)
        board = None
        stage = "论坛读取"
        try:
            candidate = tracker_module().fetch_nervos_talk_projects()
            if candidate.get("errors") or candidate.get("_fetch_error") or candidate.get("_fetch_incomplete"):
                result["errors"] = list(candidate.get("errors") or ["论坛数据未读取完整"])
                result.update(status="partial", message=forum_refresh.scan_error(result["errors"]))
            else:
                if not timeline_only:
                    stage = "帖子分类"
                    _classify_board(candidate, result)
                stage = "快照校验或保存"
                board = legacy.publish_board(candidate)
                stage = "快照发布后处理"
                result["snapshot_updated"] = True
                if timeline_only:
                    STORE.audit(actor, "timeline_refreshed", "nervos_talk", {"posts": len(legacy.timeline(board))})
                else:
                    _sync_board(actor, board, result)
        except Exception as exc:
            print(f"{stage}失败 ({type(exc).__name__})", flush=True)
            if board is not None:
                result["errors"].append("快照已更新，后续处理未完成，请核对任务和同步记录。")
            else:
                message = stage + ("超时" if isinstance(exc, TimeoutError) else "失败")
                result.update(status="failed", message=f"{message}，本次未替换快照，未触发同步。")
                result["errors"].append(result["message"])
        if board is None:
            board = legacy.load_cache()
        else:
            result.update(status="partial" if result["errors"] else "ok",
                          message="论坛快照已更新，部分后续处理未完成，请核对任务和同步记录。"
                                  if result["errors"] else "论坛快照已更新。")
        forum_refresh.record(STORE, result)
        if timeline_only or result["status"] != "ok":
            result.update(board=board, timeline=legacy.timeline(board))
        result["refresh_status"] = refresh_status(board, finished=True)
        return result
    finally:
        forum_refresh.release()


def _classify_board(board, result):
    classified = board["classified"]
    provider, api_key, model = legacy.ai_credentials()
    classify = getattr(tracker_module(), "classify_spark_posts_with_ai", None)
    if api_key and classify:
        classify(classified, api_key, provider, model)
        result["ai_classified"] = True


def _sync_board(actor, board, result):
    with refresh_policy(lambda: False), (notion_confirmation.exclusive(STORE) if NOTION_ENABLED else nullcontext()):
        classified = board["classified"]
        result["scanned"] = len(legacy.timeline(board))
        if result.get("ai_classified"):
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
        with STORE.transaction() as conn:
            weekly_roster.capture(conn, _meeting_week(None), classified=classified)
        seeded = STORE.get_meta("board_seeded_v1")
        states = {"in_progress": "in_progress", "completion": "completion", "closure": "closure"}
        whitelist = board.get("board_whitelist") or {}
        def proposal_post(post: dict) -> bool:
            return not project_tracking._related_whitelist_status(
                post, str(whitelist.get(str(post.get("id"))) or ""))
        if NOTION_ENABLED:
            _legacy_sync(actor, board, result, classified, proposal_post, states, seeded)
        else:
            from .independent_scan import scan
            scan(STORE, board, result, proposal_post, fetch_topic, utcnow)
        STORE.audit(actor, "board_refreshed", "nervos_talk", result)
        result["board_counts"] = {
            "pre_review": len((classified.get("spark_program") or {}).get("pre_review", [])),
            **{name: len(classified.get(name, [])) for name in ("submitted", "pending", "in_progress", "rejection", "completion", "closure")},
        }


def _legacy_sync(actor, board, result, classified, proposal_post, states, seeded):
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

    agenda_topics = {}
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
                agenda_topics[topic_id] = topic
                with ai_usage.operation("notion_new_project"):
                    payload = enrich_notion_payload("new-project", extract_new_project(topic))
                STORE.set_job_payload(key, payload)
                STORE.set_job_status(key, "ready", "已提取入库数据，请核对后手动确认")
                STORE.advance_forum_cursor(topic_id, max((p.get("post_number", 0) for p in topic.get("post_stream", {}).get("posts", [])), default=0))
                result["new_projects"].append(topic_id)
            except Exception as exc:
                STORE.set_job_status(key, "needs_input", str(exc))
                result["errors"].append(f"{topic_id}: {exc}")
        else:
            project = existing[0]
            # Pending onboarding is a review item, not a replay queue. A
            # later reply still deserves its own distinct weekly review.
            cursor = int(project.get("last_forum_post_number") or 0)
            if max(int(post.get("posts_count") or 0), int(post.get("highest_post_number") or 0)) > cursor:
                try:
                    topic = fetch_topic(topic_id)
                    agenda_topics[topic_id] = topic
                    _sync_weekly(project, topic, result)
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
            # Never overwrite corrections, prior failures or confirmations.
            if STORE.query("SELECT 1 FROM sync_jobs WHERE topic_id=? AND workflow=? LIMIT 1",
                           (topic_id, bucket)):
                continue
            key = STORE.queue_job(topic_id, bucket)
            try:
                topic = fetch_topic(topic_id)
                base = _base_payload(topic_id)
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
                STORE.set_job_status(key, "ready", "已提取结项数据，请核对后手动确认")
                result["transitions"].append(topic_id)
            except Exception as exc:
                STORE.set_job_status(key, "needs_input", str(exc))
                result["errors"].append(f"{bucket} {topic_id}: {exc}")
    _sync_scanned_agenda(board, agenda_topics, result)


def _reject_retired_endpoint(handler, *, write=False):
    if TEAM_MODE and not handler._session():
        handler.json(403 if write else 401, {"error": "请先登录"})
        return
    handler.json(409, {"error": "Notion 同步已停用，请在工作台核对项目资料和资金记录。",
                       "integration_disabled": True})


def _disabled_integration(path):
    return not NOTION_ENABLED and (
        path.startswith(("/api/notion/", "/api/chain/", "/notion-view", *NOTION_PROXY_PREFIXES))
        or path in {"/api/jobs/dismiss", "/api/project-tracking/sync-funding",
                    "/api/project-tracking/import-notion", "/api/project-tracking/import-zip"}
        or (not path.startswith("/api/") and is_notion_page_path(path)))


_FUND_READ_PATHS = ("/api/funds/overview", "/api/funds/alerts")
_REVIEW_FOCUS = "/api/meeting-items/focus"
_REVIEW_THREAD = "/api/meeting-items/thread"
_LIFECYCLE = "/api/projects/lifecycle"
_HISTORY_READ_PATHS = (_LIFECYCLE, "/api/history/projects", "/api/history/unassigned")


def _fund_review_payload(raw):
    """Reject ambiguous fields before handing an authenticated review to the recorder."""
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("重复字段")
        return obj

    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    required = {"revision", "issue_id", "action", "reason"}
    if (not isinstance(data, dict) or not required <= data.keys() <= required | {"evidence"}
            or not all(isinstance(v, str) for v in data.values())):
        raise ValueError("复核字段无效")
    if not all(re.fullmatch("[a-f0-9]{64}", data[k]) for k in ("revision", "issue_id")):
        raise ValueError("复核编号或版本无效")
    data.setdefault("evidence", "")
    if (data["action"] not in {"confirm", "dispute", "supplement", "reopen"}
            or not data["reason"].strip()
            or (data["action"] in {"confirm", "supplement"} and not data["evidence"].strip())
            or any(len(data[k]) > 500 or re.search(r"[\x00\ud800-\udfff]", data[k])
                   for k in ("reason", "evidence"))):
        raise ValueError("复核操作、理由或凭证无效")
    return data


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
        if (self.client_address[0] in ("127.0.0.1", "::1") and
                _web_origin_allowed(origin)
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
        with backups.snapshot(STORE, DATA_DIR, legacy.knowledge_root()) as archive:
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

    def _serve_history(self, parsed):
        from . import history_query
        session = self._session()
        if not session or self._guest_session():
            self.json(401, {"error": "请先登录工作台"})
            return
        if not _committee_access(session):
            self.json(403, {"error": "仅限委员会成员查阅历史资料"})
            return
        if parsed.params or parsed.fragment:
            self.json(400, {"error": "历史资料查询参数无效"})
            return
        try:
            with STORE.read_snapshot() as conn:
                conn.execute("PRAGMA query_only=ON")
                if parsed.path == _LIFECYCLE:
                    from . import project_lifecycle
                    try:
                        result = project_lifecycle.query(conn, parsed.query)
                    except project_lifecycle.Unknown:
                        self.json(404, {"error": "未找到该项目档案"})
                        return
                else:
                    result = history_query.query(conn, parsed.query, unassigned=parsed.path.endswith("/unassigned"))
        except history_query.Conflict as exc:
            self.json(409, {"error": str(exc)})
        except history_query.Invalid as exc:
            self.json(400, {"error": str(exc)})
        except (ValueError, KeyError, TypeError, sqlite3.Error, RecursionError):
            self.json(503, {"error": "历史资料校验失败，请核对备份", "recovery_required": True})
        else:
            self.json(200, result)

    def _serve_fund_reviews(self, parsed, *, write=False):
        from . import fund_review
        try:
            session = self.require_auth() if write else self._session()
            if not session or self._guest_session():
                self.json(403 if write else 401, {"error": "请先登录工作台"})
                return
            if not _committee_access(session):
                self.json(403, {"error": "仅限委员会成员复核资金记录"})
                return
            if write:
                self.require_csrf(session)
            if parsed.params or parsed.fragment or (write and parsed.query):
                self.json(400, {"error": "复核接口参数无效"})
                return
            if parsed.path in _FUND_READ_PATHS:
                from . import fund_query
                with STORE.read_snapshot() as conn:
                    result = fund_query.query(conn, parsed.query, alerts=parsed.path.endswith("/alerts"))
            elif write:
                if self.headers.get("Content-Type", "").partition(";")[0].strip().lower() != "application/json":
                    self.json(415, {"error": "请使用 application/json"})
                    return
                try:
                    data = _fund_review_payload(self.body_bytes(16000, "复核请求"))
                except (ValueError, RecursionError):
                    self.json(400, {"error": "请核对复核版本、事项、操作、理由和凭证"})
                    return
                result = fund_review.record(STORE, actor=session["username"], **data)
            else:
                topic = ""
                if parsed.query:
                    match = re.fullmatch(r"topic_id=([1-9][0-9]{0,17})", parsed.query)
                    if not match:
                        self.json(400, {"error": "请仅指定一个有效的主题编号，或不带参数读取整批复核"})
                        return
                    topic = match[1]
                with STORE.read_snapshot() as conn:
                    result = fund_review.view(conn, topic=topic)
        except fund_review.Conflict as exc:
            self.json(409, {"error": str(exc)})
        except fund_review.Invalid as exc:
            self.json(400, {"error": str(exc)})
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            self.json(503, {"error": "资金复核资料校验失败，请核对备份", "recovery_required": True})
        else:
            self.json(200, result)

    def _serve_committee(self, parsed, session, *, panel):
        """Both clients opt in explicitly. The caller has already checked its own session gate."""
        is_detail = parsed.path.endswith("/detail")
        is_queue = parsed.path.endswith("/drafts")
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        structured = "contract" in query
        if structured or is_queue:
            allowed = {"contract"}
            if is_detail:
                allowed.add("topic_id")
            if is_queue:
                allowed.add("status")
            if query.get("contract") != [committee_contract.VERSION] or query.keys() - allowed:
                self.json(400, {"error": "请使用单个 contract=v1 和该接口支持的参数"})
                return
        if parsed.path == "/api/refresh/status":
            status = forum_refresh.status(STORE, legacy.load_cache(), _has_live_page(), structured=True)
            self.json(200, committee_contract.scan(_meeting_opinion_identity(session), status))
            return
        if is_queue:
            values = query.get("status", ["pending"])
            if len(values) != 1 or values[0] not in committee_contract.DRAFT_FILTERS:
                self.json(400, {"error": "无效的审阅队列状态"})
                return
            with STORE.read_snapshot() as conn:
                rows = STORE.review_drafts(values[0], session["username"], connection=conn)
                topic_titles.fill(rows, conn)
                committee_tasks.attach_review_rounds(conn, rows, "id")
            self.json(200, committee_contract.drafts(_meeting_opinion_identity(session), rows, values[0]))
            return
        if is_detail:
            try:
                topic = panel_details.topic_key(query)
            except ValueError as exc:
                self.json(400, {"error": str(exc)})
                return
            card = _proposal_detail(session, topic, structured=structured)
            if card is None:
                self.json(404, {"error": "工作台尚未收录这篇提案，请核对 Talk 主帖或在上会项目刷新。"})
                return
            self.json(200, card)
            return
        data = _review_panel(session, structured=structured)
        if not panel and not structured:
            data = {key: data[key] for key in ("member", "week", "tasks")}
        self.json(200, data)

    def do_GET(self) -> None:
        if _RECOVERY_REQUIRED:
            path = urllib.parse.urlparse(self.path).path
            if path not in ("/", "/api/health", "/api/ready") and not path.startswith("/static/"):
                self.json(503, {"error": legacy._RECOVERY_HINT, "recovery_required": True})
                return
        try:
            self._get()
        except legacy.DataFileError as exc:
            self.json(503, {"error": str(exc), "recovery_required": True})

    def _get(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if _disabled_integration(path):
            _reject_retired_endpoint(self)
            return
        if path == "/api/ready":
            self.json(503 if _RECOVERY_REQUIRED else 200,
                      {"ok": not _RECOVERY_REQUIRED, "recovery_required": _RECOVERY_REQUIRED,
                       "launch_nonce": LAUNCH_NONCE})
            return
        if path == "/api/health":
            self.json(200, {"ok": not _RECOVERY_REQUIRED, "recovery_required": _RECOVERY_REQUIRED,
                            "version": BUILD_VERSION, "launch_nonce": LAUNCH_NONCE,
                            "team_mode": TEAM_MODE, "notion_configured": bool(NOTION_TOKEN), "notion_enabled": NOTION_ENABLED,
                            "auto_notion": False})
            return
        if path in {"/api/talk-follow.zip", "/api/review-panel.zip"}:
            # An older, already-open tab may still have a download link.
            self.json(410, {"error": "扩展已迁移到 Chrome 应用商店，请刷新工作台后点击「安装/更新扩展」。",
                            "store_url": "https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca"})
            return
        scan_contract = path == "/api/refresh/status" and "contract" in urllib.parse.parse_qs(
            parsed.query, keep_blank_values=True)
        if path == "/api/refresh/status" and not scan_contract:
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"refresh_status": refresh_status()})
            return
        if path == "/api/state":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            state = enrich_jobs_state(STORE.list_state())
            state["ai_providers"] = ai_providers.catalog()
            state["session"] = {"username": session["username"], "role": session["role"],
                                "csrf_token": session["csrf_token"]}
            state["config"] = {"version": BUILD_VERSION, "team_mode": TEAM_MODE, "notion_configured": bool(NOTION_TOKEN), "notion_enabled": NOTION_ENABLED,
                               "auto_notion": False}
            self.json(200, state)
            return
        if path == "/api/knowledge/ecosystem":
            session = self._session()
            if not session or self._guest_session() or session.get("role") == "guest":
                self.json(401, {"error": "请先登录工作台"})
                return
            member = _committee_talk_name(session.get("forum_username"))
            if member not in legacy.COMMITTEE_MEMBERS:
                self.json(403, {"error": "仅限已绑定的委员会成员"})
                return
            from . import mcp_tools
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            words = query.get("query", [""])
            offsets = query.get("offset", ["0"])
            if (len(words) != 1 or not 1 <= len(words[0].strip()) <= 120 or len(offsets) != 1
                    or not re.fullmatch(r"[0-9]{1,6}", offsets[0])):
                self.json(400, {"error": "请检查检索位置并输入 1 至 120 字的关键词"})
                return
            try:
                with STORE.read_snapshot() as conn:
                    result = mcp_tools.ecosystem(conn, {"member": member}, words[0].strip(), offset=int(offsets[0]))
            except ValueError as exc:
                self.json(400, {"error": str(exc)})
                return
            self.json(200, {**result, "member": member})
            return
        if scan_contract or path in {"/api/committee-tasks", "/api/committee-tasks/detail", "/api/committee-tasks/drafts"}:
            session = self._session()
            if not session or self._guest_session() or session.get("role") == "guest":
                self.json(401, {"error": "请先登录工作台"})
                return
            if _committee_talk_name(session.get("forum_username")) not in legacy.COMMITTEE_MEMBERS:
                self.json(403, {"error": "仅限已绑定的委员会成员"})
                return
            return self._serve_committee(parsed, session, panel=False)
        if path in {"/api/review-panel", "/api/review-panel/detail"}:
            session = self._session()
            if not session or session.get("auth_method") != "wallet":
                self.json(401, {"error": "请使用已绑定的委员会钱包登录工作台"})
                return
            if _committee_talk_name(session.get("forum_username")) not in legacy.COMMITTEE_MEMBERS:
                self.json(403, {"error": "仅限已绑定的委员会成员"})
                return
            return self._serve_committee(parsed, session, panel=True)
        if path == "/api/project-tracking/preview":
            session = self._session()
            if not session or self._guest_session():
                self.json(401, {"error": "请先登录工作台"})
                return
            self.json(200, _tracking_view(project_tracking.load(), session))
            return
        if path in _HISTORY_READ_PATHS:
            return self._serve_history(parsed)
        if path == "/api/funds/reviews" or path in _FUND_READ_PATHS:
            return self._serve_fund_reviews(parsed)
        if path == "/api/funds/ledger":
            session = self._session()
            if not session or self._guest_session():
                self.json(401, {"error": "请先登录工作台"})
                return
            if not _committee_access(session):
                self.json(403, {"error": "仅限委员会成员查阅"})
                return
            from . import fund_ledger
            try:
                args = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                topics = args.get("topic_id", [])
                if set(args) != {"topic_id"} or len(topics) != 1 or not re.fullmatch("[1-9][0-9]{0,17}", topics[0]):
                    self.json(400, {"error": "请指定一个有效的主题编号"})
                    return
                with STORE.read_snapshot() as conn:
                    value = fund_ledger.snapshot(conn, topics[0])
            except (ValueError, TypeError, KeyError, sqlite3.DatabaseError):
                self.json(503, {"error": "资金台账校验失败，请核对备份", "recovery_required": True})
                return
            self.json(200, value)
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
            if session["role"] in {"operator", "approver", "administrator"}:
                value["business_backup"] = backups.status(STORE)
            value.update(enrich_jobs_state(STORE.list_state()))
            value["timeline"] = legacy.timeline(value.get("board") or {})
            value["refresh_status"] = refresh_status(value.get("board") or {})
            value["project_tracking"] = project_tracking.load()
            with STORE.read_snapshot() as conn:
                value.update(_records(connection=conn, tracking=value["project_tracking"], board=value.get("board")))
                value["project_tracking"] = _tracking_view(value["project_tracking"], session, value.get("board"),
                                                          connection=conn)
                _include_weeks(value, session, connection=conn)
            value["draft_situation_options"] = {
                "matters": {key: label for key, label in draft_situations.MATTERS.items()
                            if key not in {"unknown", "pre_review"}},
                "outcomes": {key: label for key, label in draft_situations.OUTCOMES.items()
                             if key not in {"unknown", "itemized"}},
            }
            value["ballot_rules"] = meeting_agenda.ballot_rules()
            value["can_vote"] = _meeting_opinion_can_vote(session)
            value["can_manage_ai_settings"] = _can_manage_ai_settings(session)
            value["ai_providers"] = ai_providers.catalog()
            if not value["can_manage_ai_settings"]:
                value.get("ai", {}).pop("base_url", None)
            member = _personal_ai_member(session)
            value["can_manage_personal_ai"] = bool(member)
            value["effective_ai"] = dict(value.get("ai") or {}, scope="shared")
            if member:
                own = personal_ai.settings(STORE.path.parent, member)
                value["personal_ai"] = own
                if own["enabled"]:
                    value["effective_ai"] = {k: v for k, v in own.items() if k != "enabled"}
                    value["effective_ai"]["scope"] = "personal"
            value["mcp_enabled"] = mcp_access.enabled() and session.get("auth_method") == "wallet"
            if value["mcp_enabled"] and (primary := _primary_https_origin()).startswith("https://"):
                # The optional browser alias never changes the OAuth issuer or token audience.
                value["mcp_endpoint"] = primary + "/mcp"
            value["session"] = {"username": session["username"], "role": session["role"],
                                "csrf_token": session["csrf_token"],
                                "auth_method": session.get("auth_method"),
                                "forum_username": session.get("forum_username"),
                                "committee_member": _committee_talk_name(session.get("forum_username")) in legacy.COMMITTEE_MEMBERS,
                                "draft_identity": drafting_characters.identity(session.get("forum_username"))}
            value["config"] = {"version": BUILD_VERSION, "team_mode": TEAM_MODE, "notion_configured": bool(NOTION_TOKEN), "notion_enabled": NOTION_ENABLED,
                               "auto_notion": False}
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
        if NOTION_ENABLED and is_notion_page_path(path):
            # Notion 前端地址栏规范化后的整页跳转（见 _NOTION_PAGE_PATH 说明），
            # 按同路径代理 SPA HTML 壳，浏览器地址栏与 Notion 路由完全一致。
            self._proxy_notion(parsed, target=path.lstrip("/"))
            return
        if path == "/api/chain/scan-main":
            session = self._session()
            if not session:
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
                if NOTION_TOKEN and notion_confirmation.can_write(session) and result.get("missing"):
                    result["ticket"] = notion_confirmation.issue(session, "chain-main", result["missing"])
                result.pop("known_multisig", None)
                result["updated_at"] = chain.cached_main().get("updated_at")
                self.json(200, result)
            except chain.ChainError as exc:
                self.json(502, {"error": f"链上检索失败: {exc}"})
            return
        if path == "/api/chain/scan-multisig":
            session = self._session()
            if not session:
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
                if NOTION_TOKEN and notion_confirmation.can_write(session) and any(m.get("rows") for m in result):
                    payload["ticket"] = notion_confirmation.issue(session, "chain-multisig", result)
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
        if path == "/api/drafts/archive":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
            elif session["role"] not in {"operator", "approver", "administrator"}:
                self.json(403, {"error": "当前角色无权查看草稿回收站"})
            else:
                self.json(200, {"items": STORE.archived_review_drafts()})
            return
        if path == "/api/drafts":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            query = urllib.parse.parse_qs(parsed.query)
            status = (query.get("status") or [None])[0]
            response = {}
            if query.get("work") == ["1"]:
                with STORE.read_snapshot() as conn:
                    drafts = STORE.review_drafts(status or None, session["username"], connection=conn)
                    view = _records(connection=conn)
                    publication_work.decorate(drafts, view["records"])
                    weeks = minutes_view.build(view["meetings"], view["records"], memos=minutes_edit.memos(conn))
                    response["undrafted"] = publication_work.agenda_choices(weeks)
            elif status == "pending" and session["role"] in {"operator", "approver", "administrator"}:
                # The personal pending badge can be empty while reviewed drafts still need posting.
                all_drafts = STORE.review_drafts(None, session["username"])
                response["publication_due"] = sum(d["publish_due"] in ("逾期", "今日计划") for d in all_drafts)
                drafts = [d for d in all_drafts if d["viewer_status"] == "pending"]
            else:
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
            self.json(200, dict(response, drafts=drafts))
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
        if path == "/api/review-reconcile":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            try:
                week = urllib.parse.parse_qs(parsed.query).get("week", [""])[0]
                self.json(200, _reconcile(session, week))
            except PermissionError as exc:
                self.json(403, {"error": str(exc)})
            except ValueError as exc:
                self.json(400, {"error": str(exc)})
            return
        if path == "/api/meeting-calendar":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
            else:
                self.json(200, _calendar(session))
            return
        if path in {"/api/live-meeting", "/api/voice", "/api/voice/vocabulary"}:
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            try:
                member = _live_member(session, speech=path != "/api/live-meeting")
                if path == "/api/live-meeting":
                    result = _live_view(live_meeting.state(STORE, member, _live_week()))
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
            self.json(200, {"items": _pre_review_decisions(), "current_week": _meeting_week(None),
                            "imports": {}, "archived": True})
            return
        if path in (_REVIEW_FOCUS, _REVIEW_THREAD):
            from . import review_focus, review_thread
            session = self._session()
            if not session or self._guest_session():
                self.json(401, {"error": "请先登录工作台"})
                return
            try:
                if not _committee_access(session):
                    raise PermissionError
                if parsed.params or parsed.fragment:
                    raise ValueError
                with STORE.read_snapshot() as conn:
                    conn.execute("PRAGMA query_only=ON")
                    handler = review_thread if path == _REVIEW_THREAD else review_focus
                    result = handler.query(conn, parsed.query, _meeting_opinion_identity(session))
            except PermissionError:
                self.json(403, {"error": "仅限委员会成员"})
            except review_focus.Changed:
                self.json(409, {"error": "材料已变化，请从首页重读" if path == _REVIEW_THREAD
                                else "定位依据已变化，请保留输入并重新核对"})
            except (TypeError, KeyError, IndexError, sqlite3.Error):
                self.json(503, {"error": "暂时无法核对评审资料"})
            except LookupError:
                self.json(404, {"error": "未找到项目"})
            except ValueError:
                self.json(400, {"error": "请核对项目、评审期、楼层和事项"})
            else:
                self.json(200, result)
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
            with STORE.read_snapshot() as conn:
                result = _include_weeks(_records(connection=conn), session, connection=conn)
            self.json(200, result)
            return
        if path == "/api/meeting-items":
            if not self._session():
                self.json(401, {"error": "请先登录"})
                return
            # A cold GET must not perform a cross-project material adoption.
            self.json(200, legacy.meeting_items_get(refresh_if_empty=False))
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
        if _RECOVERY_REQUIRED:
            self.json(503, {"error": legacy._RECOVERY_HINT, "recovery_required": True})
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path in (_REVIEW_FOCUS, _REVIEW_THREAD):
            self.json(405, {"error": "整帖查询仅支持 GET" if path == _REVIEW_THREAD else "项目定位仅支持 GET"})
            return
        if path in _HISTORY_READ_PATHS:
            self.json(405, {"error": "历史资料查询仅支持 GET"})
            return
        if path in _FUND_READ_PATHS:
            self.json(405, {"error": "资金查询仅支持 GET"})
            return
        if _disabled_integration(path):
            _reject_retired_endpoint(self, write=True)
            return
        if any(path.startswith(prefix) for prefix in NOTION_PROXY_PREFIXES):
            # loadCachedPageChunkV2 等 Notion 前端 XHR：请求体原样转发，不做会话校验
            self._proxy_notion_prefix(parsed)
            return
        request_context = ExitStack()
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
            if path == "/api/funds/reviews":
                return self._serve_fund_reviews(parsed, write=True)
            session = self.require_auth()
            self.require_csrf(session)
            request_context.enter_context(personal_ai.request_scope(STORE.path.parent, _personal_ai_member(session)))
            request_context.enter_context(legacy.shared_ai_scope())
            if path.startswith(("/api/meeting-", "/api/review-", "/api/weekly-minutes/", "/api/live-meeting", "/api/refresh")):
                _close_due_reviews()
            if path == "/api/meeting-items/matters":
                data = self.body_json(max_bytes=24000)
                if not isinstance(data, dict):
                    raise ValueError("请检查事项参数")
                from . import review_references
                if (data.get("action") in review_matters.review_questions.ACTIONS
                        or review_references.FIELDS.intersection(data)) and not _committee_access(session):
                    raise PermissionError("仅限委员会成员")
                topic, week = meeting_agenda.opinion_key(str(data.get("topic_id", "")), str(data.get("week", "")))
                review_matters.submit(STORE, topic, week, _meeting_opinion_identity(session),
                                      _can_confirm_week(session), data, voter=_meeting_opinion_can_vote(session),
                                      fetch=fetch_topic, clock=utcnow)
                self.json(200, _meeting_opinion_payload(topic, week, session))
                return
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
            if path == "/api/review-reconcile":
                self.json(200, _reconcile(session, data=self.body_json(max_bytes=4096)))
                return
            if path == "/api/meeting-calendar":
                self.json(200, _calendar(session, self.body_json(max_bytes=4096)))
                return
            if path == "/api/weekly-minutes/history-draft":
                from . import history_drafts
                minutes_authority.require_recorder(_can_confirm_week(session))
                self.json(200, history_drafts.handle(
                    STORE, session["username"], self.body_json(max_bytes=96000),
                    weekly_rows=_weekly_rows, checked_row=_checked_week_row,
                    manual_source=_manual_source, call_ai=_call_ai))
                return
            if path == "/api/weekly-minutes/edit":
                self.json(200, _edit_week_row(session, self.body_json(max_bytes=256000)))
                return
            if path in {"/api/weekly-minutes/confirm", "/api/weekly-minutes/suggest"}:
                self.json(200, _week_action(session, self.body_json(max_bytes=64000),
                                            preview=path.endswith("/suggest")))
                return
            if path == "/api/live-meeting/suggest":
                self.json(200, minute_suggestion.suggest(STORE, _live_member(session), _live_week(),
                                                         self.body_json(max_bytes=4000), _call_ai))
                return
            if path == "/api/live-meeting":
                member = _live_member(session)
                data = self.body_json(max_bytes=64000)
                if data.get("action") == "start":
                    agenda = _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                    with STORE.read_snapshot() as conn:
                        schedule = review_calendar.view(conn, agenda["week"], utcnow())
                    target = data.get("review_week") or schedule["meeting_week"]
                    if target not in {p["week"] for p in schedule["periods"]}:
                        raise ReviewConflict("会议归属已变化，请刷新")
                    data["topics"] = review_calendar.meeting_topics(agenda, target)
                    data["material_week"] = agenda["week"]
                else:
                    target = _live_week()
                self.json(200, _live_view(live_meeting.action(STORE, member, target, data)))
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
            if path == "/api/data/daily-backup":
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前账号不能配置备份")
                enabled = self.body_json(max_bytes=500).get("enabled")
                self.json(200, backups.configure(STORE, enabled, session["username"]))
                return
            if path == "/api/data/export":
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前账号不能导出全部数据")
                self._export_data()
                return
            if path == "/api/forum-weekly":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入论坛巡查周报")
                started_at = utcnow()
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
                value = _forum_weekly_payload(report)
                _save_forum_weekly(report)
                _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                STORE.audit(session["username"], "forum_weekly_imported", report["period"] or report["title"],
                            {"entries": len(report["entries"]),
                             "proposals": sum(item["bucket"] == "pre_review" for item in value["agenda"])})
                self.json(200, value)
                return
            if path == "/api/meeting-items/pre-review/import":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入上会候选项目")
                week = _meeting_week(None)
                count = _add_board_candidates(week, self.body_json().get("ids"))
                _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                STORE.audit(session["username"], "agenda_candidates_imported", week, {"count": count})
                self.json(200, {"week": week, "count": count})
                return
            if path == "/api/meeting-items/continuity":
                self.body_json()
                _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                self.json(200, {"ok": True})
                return
            if path in ("/api/meeting-items/check-topic", "/api/meeting-items/refresh-topic"):
                check = path.endswith("/check-topic")
                if check and not _can_check_topic(session):
                    raise PermissionError("仅委员会成员可检查项目材料")
                if not check and not _can_confirm_week(session):
                    raise PermissionError("请由联络员更新本项目材料")
                data = self.body_json(max_bytes=1024)
                required = {"topic_id", "week"}
                if not isinstance(data, dict) or set(data) not in (required, required | {"version"}):
                    raise ValueError("请核对项目和评审期")
                version = data.get("version")
                if "version" in data and (check or not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version)):
                    raise ValueError("请核对材料版本")
                topic, week = meeting_agenda.opinion_key(str(data["topic_id"]), str(data["week"]))
                if week != _meeting_week(None):
                    raise ReviewConflict("请从当前材料周更新项目")
                result = review_materials.refresh(STORE, topic, week, _meeting_opinion_identity(session),
                    fetch=_check_source if check or version else fetch_topic, clock=utcnow, check=check, version=version)
                value = _meeting_opinion_payload(topic, week, session)
                if check:
                    value["topic_check"] = result
                self.json(200, value)
                return
            if path == "/api/meeting-items/scene":
                self.json(200, _switch_async_scene(session, self.body_json(max_bytes=2048)))
                return
            if path == "/api/meeting-items/restart":
                data = self.body_json()
                topic_id,week = meeting_agenda.opinion_key(str(data.get("topic_id","")), str(data.get("week","")))
                if session["role"] not in ("operator","administrator","approver") or week!=_meeting_week(None):
                    raise PermissionError("仅可对本周项目开启新一轮评审")
                STORE.restart_agenda(topic_id,week,data.get("token"),session["username"])
                self.json(200,_meeting_opinion_payload(topic_id,week,session))
                return
            if path == "/api/meeting-items/opinions":
                data = self.body_json()
                if not isinstance(data, dict):
                    raise ValueError("请检查评审参数")
                from . import review_references
                references = review_references.patch(data, _committee_access(session))
                if "confirm_carried" in data and (data["confirm_carried"] is not True or "decision" not in data):
                    raise ValueError("请明确选择表态或仅更新留言")
                topic_id, week = meeting_agenda.opinion_key(str(data.get("topic_id") or ""), str(data.get("week") or ""))
                decision, note = meeting_agenda.validate_opinion(data.get("decision", ""), data.get("note", ""))
                if (decision or data.get("budget")) and not _meeting_opinion_can_vote(session):
                    raise PermissionError("当前账号可留言，快速表态仅开放给有投票权的委员")
                if "decision" not in data and any(data.get(key, "") != "" for key in
                                                  ("review_scene", "budget", "budget_basis")):
                    raise ValueError("仅修改留言时请勿同时更改评审事项或金额")
                username = _meeting_opinion_identity(session)
                # A ballot opened on Tuesday can be the first write after midnight.
                # Refresh from the local cache only. Revalidate ownership inside the vote transaction.
                if "meeting" not in data and data.get("number"):
                    with STORE.read_snapshot() as conn:
                        rollover = review_calendar.rollover_due(conn, _meeting_week(None))
                    if rollover:
                        _sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))
                def guard_opinion(conn):
                    if references is not None:
                        review_references.primary(conn, topic_id, week, username,
                                                  agenda_rounds.read(conn, topic_id, week), data)
                    if "meeting" in data:
                        if week != review_calendar.live_week(conn, _meeting_week(None)):
                            raise ReviewConflict("会议周次已变化，请刷新后重试")
                        live_meeting.guard_opinion(conn, _live_member(session), week, topic_id,
                                                   data.get("number"), data["meeting"])
                    else:
                        review_calendar.validate_target(conn, topic_id, _meeting_week(None), week, data, utcnow(),
                                                        member=username)
                    # Old clients send the preselected vote even when only the note changed.
                    # Inspect the effective ballot under the same write lock as the version guard.
                    if "decision" in data:
                        own = next((row for row in agenda_rounds.effective(conn, topic_id, week)
                                    if row["username"] == username), {})
                        carried = bool(own.get("origin_week") and own.get("decision"))
                        if carried != (data.get("confirm_carried") is True):
                            raise ReviewConflict("留言和表态均未保存。请保留输入，到工作台核对沿用票，"
                                                 "仅补留言时请勿重新选择表态。")
                    if decision in meeting_agenda.LEGACY_BALLOTS and not any(
                            v["username"] == username and v["decision"] == decision
                            for v in agenda_rounds.effective(conn, topic_id, week)):
                        raise ValueError("该旧表态仅供历史记录使用，请刷新后重新选择")
                # An omitted choice edits only the note. An explicit empty choice withdraws the vote.
                STORE.save_meeting_opinion(
                    topic_id, week, username, decision if "decision" in data else None, note,
                    agenda_title=_agenda_title(topic_id, week), round_number=data.get("number"),
                    guard=guard_opinion, review_scene=data.get("review_scene", ""),
                    budget=data.get("budget", ""), budget_basis=data.get("budget_basis", ""),
                    audit_vote=True, references=references)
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
                self.json(200, refresh_board(session["username"], timeline_only=True))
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
            if re.fullmatch(r"/api/tasks/[0-9]+/restore", path):
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能恢复任务")
                self.body_json()
                STORE.restore_pre_review_task(int(path.split("/")[3]), session["username"])
                self.json(200, {"ok": True})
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
            if path == "/api/project-tracking/funding":
                from . import tracking_funding
                if session["role"] not in {"operator", "administrator"}:
                    raise PermissionError("只有操作员或管理员可修改跟踪金额")
                data = self.body_json(max_bytes=8192)
                try:
                    value = tracking_funding.decide(data, session["username"], STORE, legacy.load_cache)
                except tracking_review.Conflict as exc:
                    self.json(409, {"error": str(exc)})
                    return
                STORE.audit(session["username"], "project_tracking_funding", str(data["topic_id"]),
                            {"fields": sorted(data["changes"])})
                self.json(200, _tracking_view(value, session))
                return
            if path in {"/api/project-tracking/review", "/api/project-tracking/agreement"}:
                if session["role"] not in {"operator", "administrator"}:
                    raise PermissionError("请由操作员或管理员核对项目记录")
                data = self.body_json(max_bytes=8192)
                agreement = path.endswith("/agreement")
                try:
                    if agreement:
                        value = update_agreements.decide(data, session["username"], legacy.load_cache)
                    else:
                        value = tracking_review.decide(data, session["username"], legacy.load_cache,
                                                       project_result=False)
                except tracking_review.Conflict as exc:
                    self.json(409, {"error": str(exc)})
                    return
                STORE.audit(session["username"], "project_tracking_agreement" if agreement else "project_tracking_review",
                            str(data["topic_id"]), {"field": "agreement" if agreement else data["field"],
                                                   "action": data["action"]})
                self.json(200, _tracking_view(value, session))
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
                self.json(200, _tracking_view(value, session))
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
                self.json(200, _tracking_view(value, session))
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
                self.json(200, _tracking_view(value, session))
                return
            if path == "/api/project-tracking/update-weekday":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能编辑约定更新星期")
                data = self.body_json()
                value = project_tracking.set_update_weekday(
                    str(data.get("topic_id") or ""), int(data.get("index", -1)), str(data.get("weekday") or ""))
                STORE.audit(session["username"], "project_tracking_weekday_updated", str(data.get("topic_id") or ""),
                            {"index": data.get("index"), "weekday": data.get("weekday")})
                self.json(200, _tracking_view(value, session))
                return
            if path == "/api/project-tracking/import-notion":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入旧表")
                value = project_tracking.import_notion_once(automation().notion, legacy.load_cache() or {})
                STORE.audit(session["username"], "project_tracking_imported", "notion",
                            {"imported": value.get("imported", 0),
                             "errors": value.get("import_errors") or []})
                self.json(200, _tracking_view(value, session))
                return
            if path == "/api/project-tracking/import-text":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能导入旧表")
                value = project_tracking.import_text(str(self.body_json().get("text") or ""),
                                                     legacy.load_cache() or {})
                STORE.audit(session["username"], "project_tracking_imported", "text",
                            {"imported": value.get("imported", 0)})
                self.json(200, _tracking_view(value, session))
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
                self.json(200, _tracking_view(value, session))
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
                    records_by_topic=_opinion_records(week),
                    topic_loader=legacy.fetch_topic, role_author=account, committee_members=legacy.COMMITTEE_MEMBERS,
                    requested_template=requested,
                    pre_review_topics=_pre_topics(week),
                    draft_guard=lambda topic_id, template: _draft_choice_hint(topic_id, week))
                self.json(200, result)
                return
            if path == "/api/ai/drafts/completions":
                data = self.body_json()
                topic_id = legacy.topic_id_from_url(str(data.get("topic_url") or data.get("topic_id") or ""))
                self.json(200, {"topic_id": topic_id, "sources": _completion_sources(topic_id, session["username"])})
                return
            if path == "/api/ai/drafts/choices":
                data = self.body_json()
                manual = _manual_destination(data)
                topic_id = legacy.topic_id_from_url(str(data.get("topic_url") or data.get("topic_id") or ""))
                _, week, _ = _draft_opinions(data)
                drafts = STORE.draft_generation_choices(topic_id, week, session["username"],
                                                         standalone=data.get("standalone", False),
                                                         manual_destination=manual)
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
            if path in {"/api/ai/weekly-pre-review/plan", "/api/ai/pre-review/decision",
                        "/api/meeting-items/pre-review/retry"}:
                self.json(410, {"error": "AI 预审决议已归档，请在上会项目中由委员直接评审。"})
                return
            if path == "/api/ai/approval-quote":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能起草立项通知")
                self.body_json()
                self.json(200, grant_quote.preview())
                return
            if path == "/api/ai/draft":
                data = self.body_json()
                preview = data.get("preview_only", False)
                if not isinstance(preview, bool):
                    raise ValueError("preview_only 必须是布尔值")
                if preview and session["role"] == "viewer":
                    raise PermissionError("只读用户不能预览起草请求")
                manual_destination = _manual_destination(data)
                standalone = meeting_drafts.standalone_request(data)
                data.pop("minutes_batch", None)
                data.pop("minutes_phase", None)
                plan = {}
                forum_username = session.get("forum_username")
                try:
                    if data.get("weekly_pre_review") or data.get("pre_review_decision_id"):
                        raise ValueError("AI 预审为内部材料，请从上会项目按委员会立项评审起草。")
                    topic_id = legacy.topic_id_from_url(str(data.get("topic_url") or data.get("topic_id") or ""))
                    # Batch minutes only create new drafts. Do not look up an
                    # existing document before validating the selected rows.
                    target = None if "minutes_selection" in data else _draft_target(data, topic_id)
                    replacement = None
                    if data.get("replace_body_only"):
                        if session["role"] not in {"operator", "approver", "administrator"}:
                            raise PermissionError("需要草稿管理权限才能覆盖草稿并开启新一轮审阅")
                        original = _review_context(target)
                        basis = original.get("basis") or {}
                        replacement = {key: original[key] for key in (
                            "id", "revision", "round_token", "decision_stamp", "reply_number", "template")}
                        replacement.update(week=original["reply_week"], meeting_id=basis.get("meeting_id"),
                                           notice_format=basis.get("notice_format"),
                                           standalone=notice_scope.standalone(basis),
                                           first_notice=bool(notice_scope.first_notice(basis, original["draft_content"])),
                                           decision=(basis.get("resolution") or {}).get("decision"))
                        target = None
                    opinions, week, meeting = _draft_opinions(data)
                    if standalone and target and notice_scope.standalone(target.get("basis")):
                        # Queue regeneration keeps the document in its original week.
                        week = target["reply_week"]
                    if target and week != target["reply_week"]:
                        raise ReviewConflict("该草稿不属于此评审周，请重新选择")
                    if data.get("notice_format") and "resolution_fingerprint" in data:
                        try:
                            saved = meeting_drafts.validated_resolution(
                                meeting or {}, data.get("meeting_id"), data.get("resolution_index"),
                                data["resolution_fingerprint"], topic_id)
                        except ValueError as exc:
                            raise ReviewConflict("原结项决议已更新，请刷新起草页并核对会议纪要") from exc
                        if (business_records.meeting_topic(saved) != topic_id or topic_id in meeting.get("manual_topics", ())
                                or (data.get("opinion_week") and data["opinion_week"] != week)):
                            raise ReviewConflict("所选主帖或评审周与结项决议不一致，请核对会议纪要")
                    if data.get("confirm_formal_review") is True and (
                            not opinions or not data.get("opinion_fingerprint")
                            or data.get("draft_outcome") not in {"approved", "deferred", "rejected"}):
                        raise ValueError("请根据最新的委员意见确认本次结论")
                    if "minutes_selection" in data:
                        phases = _minutes_selection(session, data, topic_id=topic_id)
                        if data.get("week") != week:
                            raise ReviewConflict("起草周次不一致，请刷新周纪要")
                        data["minutes_batch"] = True
                        data["minutes_phase"] = phases[data["resolution_index"]]
                    opinion_source = _opinion_source(topic_id, week) if opinions and not meeting else None
                    evidence = opinion_source.version() if opinion_source else None
                    plan = legacy.ai_draft_plan(
                        data, forum_weekly=_current_forum_weekly() if data.get("use_weekly_report") is True else None,
                        forum_username=forum_username, committee_opinions=opinions, target=target,
                        opinion_source=opinion_source,
                        initial_candidate=not standalone and topic_id in _pre_topics(week),
                        weekly_meeting=meeting if meeting and meeting.get("automatic") else None)
                    if (target and plan["draft_basis"].get("notice_format")
                            and not (target.get("basis") or {}).get("notice_format")):
                        raise ReviewConflict("结项文稿不能替换普通回复，请从结项决议单独起草")
                    if meeting and meeting.get("supplement_week"):
                        plan["draft_basis"]["supplement_week"] = meeting["supplement_week"]
                    if plan["is_pre_review"]:
                        raise ValueError("个人预审模板已归档，请使用立项评审模板。")
                    def audit_details(**extra):
                        return {"template": plan["template_name"], "provider": plan["provider"],
                                "model": plan["model"], "meeting_id": str(data.get("meeting_id") or ""),
                                "resolution_index": plan.get("resolution_index"), **extra}

                    _check_legacy_invitation(plan, week)
                    if preview:
                        context = plan["draft_context"]
                        self.json(200, {
                            "preview_only": True, "topic_id": topic_id, "template": plan["template_name"],
                            "core_template": context.get("core_template", ""), "language": context["language"],
                            "meeting_id": plan["draft_basis"].get("meeting_id", ""),
                            "resolution_index": plan["resolution_index"], "generation": context["generation"],
                            "warnings": list(dict.fromkeys((plan.get("writing") or {}).get("warnings", []) +
                                                           context.get("quality_warnings", []) +
                                                           context.get("reply_brief", {}).get("warnings", []))),
                            "prompt": _draft_prompt(plan, review_basis.generation_sources(plan)),
                        })
                        return
                    prompt, content = _render_draft(plan)
                    plan["_draft_stage"] = "recheck"
                    _check_legacy_invitation(plan, week)
                    if evidence is not None and evidence != _opinion_source(topic_id, week).version():
                        raise ReviewConflict("生成期间正式纪要已变化，请先重新核对本轮结论")
                    source = plan.get("draft_basis") or {}
                    if (not data.get("minutes_batch") and source.get("meeting_id")
                            and (source.get("notice_format") or plan["draft_context"].get("approval") or source["meeting_id"].startswith("async-")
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
                    if replacement:
                        # A preview has no side effects on either draft. The user reviews the actual
                        # text before the existing guarded edit endpoint archives the destination.
                        self.json(200, {"content": content, "prompt": prompt, "replacement": replacement,
                                        "topic_id": topic_id, "draft_context": plan["draft_context"]})
                        return
                    plan["_draft_stage"] = "save"
                    draft_id = _cache_review_draft(plan, content, week=week, target=target,
                                                   minutes_guard=guard, manual_new=manual_destination)
                    if not draft_id:
                        raise RuntimeError("草稿未进入审阅队列")
                    plan["_draft_stage"] = "receipt"
                    STORE.audit(session["username"], "ai_draft_generated", str(data.get("topic_url") or ""),
                                audit_details(draft_id=draft_id))
                    self.json(200, {"content": content, "prompt": prompt,
                                    "draft_id": draft_id,
                                    "topic_id": topic_id, "draft_basis": plan.get("draft_basis"),
                                    "draft_context": plan["draft_context"]})
                    return
                except first_payment.ConfirmFirstPayment as exc:
                    self.json(409, {"error": str(exc), "first_payment_confirmation": exc.details})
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
                        # Only server-selected identifiers and a failure category go to runtime logs.
                        status = {"stage": plan.get("_draft_stage", "prepare"), "error_type": type(exc).__name__,
                                  "topic_id": plan.get("topic_id"), "resolution_index": plan.get("resolution_index")}
                        print("spark_draft_failure " + json.dumps(status), flush=True)
                        STORE.audit(session["username"], "ai_draft_failed", str(data.get("topic_url") or ""),
                                    {**status, "meeting_id": str(data["meeting_id"]),
                                     "resolution_index": data.get("resolution_index"),
                                     "template": str(data.get("template") or "")})
                    raise
            if path == "/api/ai/translate":
                data = self.body_json()
                text = str(data.get("text") or "").strip()
                if not text:
                    raise ValueError("没有可翻译内容")
                provider, api_key, model = legacy.ai_credentials()
                prompt = "将下列内容在中文和英文之间互译，保持 Markdown、链接、数字和专有名词；只输出译文：\n\n" + text
                content, error = _call_ai("translate", provider, api_key, prompt, model, timeout=120)
                if error:
                    raise RuntimeError(error)
                self.json(200, {"content": content})
                return
            if path == "/api/ai/test-connection":
                self.json(200, _test_ai_connection(session, self.body_json(max_bytes=512)))
                return
            if path == "/api/settings/ai/personal":
                self.json(200, _update_personal_ai(session, self.body_json(max_bytes=8192)))
                return
            if path == "/api/settings/ai":
                self.json(200, _update_ai_settings(session, self.body_json(max_bytes=8192)))
                return
            if path == "/api/settings/local":
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改运行开关")
                data = self.body_json()
                from .setup import write_env
                changed = []
                restart_required = False
                if "auto_notion" in data and data["auto_notion"] is not False:
                    raise ValueError("已停用 Notion 自动写入，请在同步页逐项核对并确认")
                changes = {"SPARK_NOTION_AUTO_EXECUTE": "0"}
                if "team_mode" in data:
                    new_mode = bool(data.get("team_mode"))
                    if new_mode != TEAM_MODE:
                        restart_required = True
                    changes["SPARK_TEAM_MODE"] = "1" if new_mode else "0"
                    changed.append("team_mode")
                with _SETTINGS_LOCK:
                    write_env({**load_env(), **changes})
                STORE.audit(session["username"], "local_settings_updated", "", {"changed": changed})
                self.json(200, {"ok": True, "changed": changed, "restart_required": restart_required,
                                "auto_notion": False})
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
                if "source" in data:
                    if notice_scope.first_notice({}, content):
                        raise ValueError("首款通知应选择独立草稿，不占用评审决议")
                source = _manual_source(topic_id, data["source"]) if "source" in data else {}
                draft_id = STORE.save_review_draft(
                    topic_id, str(data.get("title") or ""),
                    topic_url if topic_url.lower().startswith("https://") else canonical_url,
                    str(data.get("template") or ""), content, str(data.get("analysis") or ""),
                    replace_untouched=False, **source)
                STORE.audit(session["username"], "review_draft_saved", topic_id, {"draft_id": draft_id})
                self.json(200, {"ok": True, "id": draft_id})
                return
            if path == "/api/drafts/restore":
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前角色无权恢复草稿")
                data = self.body_json()
                if type(data.get("id")) is not int or type(data.get("archive_id")) is not int:
                    raise ValueError("请选择需要恢复的草稿和归档记录")
                restored = STORE.restore_review_draft(data["id"], data["archive_id"], session["username"])
                self.json(200, {"id": restored["id"], "viewer_status": restored["viewer_status"]})
                return
            if path == "/api/drafts/plan":
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前角色无权修改发布计划")
                data = self.body_json()
                if type(data.get("id")) is not int or not isinstance(data.get("previous"), str):
                    raise ValueError("缺少草稿编号或原计划日期")
                doc = STORE.plan_draft_publication(data["id"], session["username"], data.get("revision"),
                                                   data["previous"], data.get("publish_on"))
                STORE.audit(session["username"], "draft_publication_planned", str(data["id"]),
                            {"previous": data["previous"], "publish_on": doc["publish_on"]})
                self.json(200, _review_context(doc, session))
                return
            if path in {"/api/drafts/publication", "/api/drafts/publication/revoke"}:
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前角色无权更新发布关联")
                data = self.body_json()
                draft_id, revision = data.get("id"), data.get("revision")
                if type(draft_id) is not int or not isinstance(revision, str):
                    raise ValueError("缺少草稿编号或版本")
                draft = STORE.review_document(draft_id, session["username"])
                # Reject stale pages before fetching Talk. The transactional write
                # rechecks the revision, which also covers the old post and floor.
                if ("previous_post_id" not in data or data["previous_post_id"] != draft["published_post_id"]
                        or revision != draft["revision"]):
                    raise ReviewConflict("缺少原楼层信息或发布关联已变化，请刷新后重新核对")
                post = None
                if path == "/api/drafts/publication":
                    if draft["viewer_status"] not in {"reviewed", "published"}:
                        raise ReviewConflict("请先完成草稿审阅")
                    post = review_publication.resolve_reply(str(data.get("url") or ""), draft["topic_id"])
                result = STORE.set_draft_publication(draft_id, revision, session["username"], post)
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
                    manual = data.get("manual_full_text") is True
                    replace = data.get("replace_body_only") is True
                    can_manage = session["role"] in {"operator", "approver", "administrator"}
                    if replace and not can_manage:
                        raise PermissionError("需要草稿管理权限才能覆盖草稿并开启新一轮审阅")
                    if manual and not can_manage:
                        raise PermissionError("需要草稿管理权限才能确认人工全文稿")

                    def check_decision(conn, doc):
                        if replace and str(data.get("topic_id") or "") != doc["topic_id"]:
                            raise ReviewConflict("所选草稿与项目不一致，请重新选择")
                        current = _review_context(doc, connection=conn)
                        if "decision_stamp" not in data or current["decision_stamp"] != data["decision_stamp"]:
                            raise ReviewConflict("决议有更新。请先保留编辑内容，再重新打开核对。")

                    try:
                        result = STORE.edit_review_draft(
                            draft_id, revision, content, actor=session["username"], offer_manual=can_manage,
                            manual_guard=check_decision if manual else None, round_token=data.get("round_token"),
                            replace_guard=check_decision if replace else None)
                    except manual_text.ConfirmationRequired as exc:
                        self.json(400, {"error": str(exc), "manual_save": exc.prompt})
                        return
                    action = "review_draft_full_text_saved" if manual else "review_draft_edited"
                    if replace:
                        action = "review_draft_body_replaced"
                        details["manual_full_text"] = manual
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
                            kind=data.get("kind"), round_token=data.get("round_token"))
                        action = "review_comment_updated"
                    else:
                        result = STORE.delete_review_comment(
                            draft_id, comment_id, revision, session["username"], round_token=data.get("round_token"))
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
                    result = STORE.reopen_review_draft(
                        draft_id, session["username"], round_token=data.get("round_token"))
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
            if path == "/api/notion/inspect":
                notion_confirmation.permitted(session)
                self.body_json(max_bytes=500)
                overview, snapshot = notion_confirmation.inspection(automation(), session)
                ticket = notion_confirmation.issue(session, "repair", snapshot)
                self.json(200, dict(overview, ticket=ticket))
                return
            if path == "/api/notion/reconcile":
                data = self.body_json(max_bytes=500)
                digest = notion_confirmation.consume(session, "repair", data)
                with notion_confirmation.exclusive(STORE):
                    runner = automation()
                    _, current = notion_confirmation.inspection(runner, session)
                    notion_confirmation.verify(digest, current)
                    if current["conflicts"]:
                        raise NotionConflict("对账发现项目身份冲突，请先核实相关记录再执行修补")
                    self.json(200, runner.reconcile_notion(session["username"]))
                return
            if path == "/api/notion/plan":
                notion_confirmation.permitted(session)
                data = self.body_json()
                route, payload = data.get("workflow"), data.get("payload")
                if not isinstance(route, str) or route not in notion_confirmation.WORKFLOWS or not isinstance(payload, dict):
                    raise ValueError("请指定作业类型和 JSON 对象")
                with refresh_policy(lambda: False):
                    enriched = enrich_notion_payload(route, payload)
                    plan = notion_confirmation.preview(automation(), session, route, enriched, data.get("selected"))
                self.json(200, plan)
                return
            if path in {"/api/notion/new-project", "/api/notion/weekly", "/api/notion/completion"}:
                notion_confirmation.permitted(session)
                data = self.body_json()
                if data.get("confirm") is not True:
                    raise ValueError("请先查看作业差异，再确认写入")
                def check_weekly(payload):
                    topic_id, floor = payload["topic_id"], payload["post_number"]
                    posts = _weekly_posts(topic_id, fetch_topic(topic_id), floor - 1)
                    if floor not in posts or _weekly_revision(posts[floor]) != payload["source_revision"]:
                        raise NotionConflict("周报提取后来源楼层已发生变化，请核对后重试")
                self.json(200, notion_confirmation.execute(automation(), session, path.rsplit("/", 1)[1],
                                                           data, check_weekly))
                return
            if path in {"/api/notion/preview-edit-plan", "/api/notion/preview-edit"}:
                notion_confirmation.permitted(session)
                if not NOTION_TOKEN:
                    raise ValueError("未配置 NOTION_TOKEN，无法写回 Notion")
                data = self.body_json()
                preview = path.endswith("-plan")
                digest = None if preview else notion_confirmation.consume(session, "cell", data)
                preview_cfg = ROOT / "notion_preview.json"
                if not preview_cfg.is_file():
                    self.json(404, {"error": "未配置预览页面"})
                    return
                config = json.loads(preview_cfg.read_text(encoding="utf-8"))
                try:
                    if preview:
                        cell = notion_confirmation.cell_snapshot(config, data)
                        ticket = notion_confirmation.issue(session, "cell", cell)
                        self.json(200, dict(cell, ticket=ticket))
                        return
                    with notion_confirmation.exclusive(STORE):
                        cell = notion_confirmation.cell_snapshot(config, data)
                        notion_confirmation.verify(digest, cell)
                        column = {"name": cell["column"], "type": cell["column_type"]}
                        notion_preview.edit_cell(automation().notion, cell["row_id"], column, cell["value"])
                        notion_preview._table_cache.pop(cell["key"], None)
                except notion_preview.PreviewError as exc:
                    self.json(400, {"error": str(exc)})
                    return
                except NotionConflict:
                    raise
                except NotionError as exc:
                    self.json(502, {"error": f"Notion 写入失败: {exc}"})
                    return
                STORE.audit(session["username"], "notion_preview_edit", cell["row_id"],
                            {"table": cell["key"], "column": cell["column"], "value": cell["value"][:200]})
                self.json(200, {"ok": True})
                return
            if path == "/api/chain/apply-main":
                data = self.body_json()
                digest = notion_confirmation.consume(session, "chain-main", data)
                only = data.get("only")
                if not isinstance(only, list) or not only:
                    raise ValueError("需要指定交易，不能批量写入全部记录")
                with notion_confirmation.exclusive(STORE):
                    notion = automation().notion
                    records = chain.main_records_for_apply(chain_rpc())
                    current = chain.scan_main(notion, WORKSPACE, records=records)
                    notion_confirmation.verify(digest, notion_confirmation.main_snapshot(current, only))
                    result = chain.apply_main(notion, WORKSPACE, records, only=only)
                STORE.audit(session["username"], "chain_apply_main", "",
                            {"created": result["created"], "updated": result["updated"],
                             "preserved": result["preserved"],
                             "errors": result["errors"]})
                self.json(200, result)
                return
            if path == "/api/chain/apply-multisig":
                digest = notion_confirmation.consume(session, "chain-multisig", self.body_json())
                with notion_confirmation.exclusive(STORE):
                    notion, rpc = automation().notion, chain_rpc()
                    results = chain.scan_multisig(notion, WORKSPACE, rpc)
                    notion_confirmation.verify(digest, results)
                    result = chain.apply_multisig(notion, WORKSPACE, rpc, results=results)
                STORE.audit(session["username"], "chain_apply_multisig", "",
                            {"written": len(result["written"]), "errors": result["errors"]})
                self.json(200, result)
                return
            if path == "/api/jobs/dismiss":
                notion_confirmation.permitted(session)
                data = self.body_json()
                key = str(data.get("key") or "")
                with notion_confirmation.exclusive(STORE):
                    rows = STORE.query("SELECT idempotency_key,status FROM sync_jobs WHERE idempotency_key=?", (key,))
                    if not rows:
                        self.json(404, {"error": "作业不存在"})
                        return
                    if rows[0]["status"] in ("verified", "core_verified", "ignored"):
                        raise ValueError("作业已核验或忽略，请重载")
                    STORE.set_job_status(key, "ignored", "用户手动忽略")
                STORE.audit(session["username"], "job_dismissed", key, {"previous_status": rows[0]["status"]})
                self.json(200, {"ok": True, "key": key})
                return
            if path.startswith("/api/tasks/") and path.endswith("/toggle"):
                if session["role"] == "viewer":
                    raise PermissionError("只读用户不能修改任务")
                task_id = int(path.split("/")[3])
                with STORE.transaction() as conn:
                    task = conn.execute("SELECT * FROM active_tasks WHERE id=?", (task_id,)).fetchone()
                    if not task:
                        raise KeyError("任务不存在或已归档")
                    if task["verification_gated"]:
                        raise PermissionError("该任务只能在 Notion 回读验证成功后自动完成")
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
                    with STORE.transaction() as conn:
                        for task_id in ids:
                            changed = conn.execute("""UPDATE tasks SET done=1,completed_at=?
                                WHERE verification_gated=0 AND id IN (SELECT id FROM active_tasks WHERE id=?)""",
                                (utcnow(), task_id))
                            (completed if changed.rowcount else skipped).append(task_id)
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
                rows = STORE.query("SELECT * FROM active_tasks WHERE id=?", (task_id,))
                if not NOTION_ENABLED and rows and rows[0].get("automation_step") == "contacts":
                    raise PermissionError("旧联系人外链已停用")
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
                            if NOTION_ENABLED:
                                STORE.create_workflow_tasks(topic_id, post.get("title", ""), quick_links())
                            else:
                                from .independent_scan import contact
                                with STORE.transaction() as conn:
                                    contact(conn, topic_id, post.get("title", ""), utcnow())
                STORE.audit(session["username"], "board_whitelist_updated", target, {"ids": ids})
                self.json(200, value)
                return
            if path == "/api/meeting-items/refresh":
                if not _can_check_topic(session):
                    raise PermissionError("仅委员会成员可检查项目材料")
                self.body_json()
                refreshed = review_materials.check_all(STORE, _meeting_week(None), _meeting_opinion_identity(session),
                                                        fetch=_check_source, clock=utcnow, on_ready=_sync_agenda)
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
                    if len(text) > 8000 and data.get("allow_partial") is not True:
                        raise ValueError(f"原文共 {len(text)} 字，AI 单次最多解析 8000 字。请分段、使用正则解析全文或明确同意只解析前 8000 字。")
                    provider, api_key, model = legacy.ai_credentials()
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
                    content, error = _call_ai("meeting_parse", provider, api_key, prompt, model, timeout=120)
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
                    self.json(200, {"parsed": parsed, "total_chars": len(text), "read_chars": min(len(text), 8000),
                                    "truncated": len(text) > 8000})
                    return
                self.json(200, {"parsed": legacy.parse_meeting_text(text), "total_chars": len(text),
                                "read_chars": len(text), "truncated": False})
                return
            if path.startswith("/api/meetings/") and path.endswith(("/link-talk", "/refresh-posts")):
                self.json(200, _meeting_posts(session, path.split("/")[3], self.body_json(),
                                              link=path.endswith("/link-talk")))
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
        except minutes_authority.ConfirmationRequired as exc:
            self.json(409, {"error": str(exc), "minutes_confirmation": exc.details})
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
        finally:
            request_context.close()

    def do_DELETE(self) -> None:
        if _RECOVERY_REQUIRED:
            self.json(503, {"error": legacy._RECOVERY_HINT, "recovery_required": True})
            return
        path = urllib.parse.urlparse(self.path).path
        try:
            session = self.require_auth()
            self.require_csrf(session)
            if session["role"] == "viewer":
                raise PermissionError("只读用户不能删除数据")
            if re.fullmatch(r"/api/tasks/[0-9]+", path):
                task_id = int(path.split("/")[3])
                STORE.delete_task(task_id)
                STORE.audit(session["username"], "task_deleted", str(task_id), {})
                self.json(200, {"ok": True})
                return
            if re.fullmatch(r"/api/drafts/[0-9]+", path):
                if session["role"] not in {"operator", "approver", "administrator"}:
                    raise PermissionError("当前角色无权移除草稿")
                draft_id = int(path.split("/")[3])
                version = re.fullmatch(r'"([0-9a-f]{64})"', self.headers.get("If-Match", ""))
                if not version:
                    raise ReviewConflict("缺少草稿版本，请刷新后再移入回收站")
                STORE.delete_review_draft(draft_id, version[1], session["username"])
                self.json(200, {"ok": True})
                return
            if re.fullmatch(r"/api/meetings/[^/]+", path):
                meeting_id = path.split("/")[3]
                version = re.fullmatch(r'"([0-9a-f]{64})"', self.headers.get("If-Match", ""))
                if not version:
                    raise ReviewConflict("缺少原纪要版本，请刷新核对后再删除")
                self.json(200, _write_meeting(session, {"revision": version[1]}, meeting_id, delete=True))
                return
            self.json(404, {"error": "not found"})
        except PermissionError as exc:
            self.json(403, {"error": str(exc)})
        except ReviewConflict as exc:
            self.json(409, {"error": str(exc)})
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
    from . import decision_store, fund_ledger, history_store
    global _RECOVERY_REQUIRED
    try:
        with STORE.read_snapshot() as conn:
            history_store.validate(conn, ledger=fund_ledger.validate(conn))
        decision_store.initialize(STORE)
    except (legacy.DataFileError, OSError, ValueError, KeyError, TypeError, sqlite3.DatabaseError) as exc:
        _RECOVERY_REQUIRED = True
        print("决议或台账校验失败，已停用业务接口和定时任务。", type(exc).__name__, flush=True)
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
    if not _RECOVERY_REQUIRED:
        _close_due_reviews()
        threading.Thread(target=review_deadline_loop, daemon=True).start()
        threading.Thread(target=backups.run_schedule, args=(STORE, DATA_DIR, legacy.knowledge_root), daemon=True).start()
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
