from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from .config import CACHE_PATH, DATA_PATH, ENV_PATH, ROOT, load_env
from .forum import clean_html, fetch_topic, fetch_topic_posts
from . import draft_situations, draft_templates, drafting_characters, meeting_drafts, pre_review, project_tracking
from . import first_payment, meeting_agenda, role_reply_templates, weekly_report


_LOCK = threading.RLock()
_SECRET_FIELDS = {"kimi_api_key", "ai_api_key", "nervos_username", "nervos_password"}
_EDITABLE_SECTIONS = {"templates", "meetings", "characters", "board_whitelist"}


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def load_data() -> dict:
    with _LOCK:
        try:
            data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for field in _SECRET_FIELDS:
            data.pop(field, None)
        data.setdefault("templates", {})
        data.setdefault("meetings", [])
        data["characters"] = drafting_characters.reconcile_profiles(data.get("characters"))
        data.setdefault("board_whitelist", {})
        data.setdefault("reply_tone_knowledge", "")
        return data


def save_data(data: dict) -> None:
    clean = dict(data)
    for field in _SECRET_FIELDS:
        clean.pop(field, None)
    with _LOCK:
        try:
            raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        # 密文字段不回填进对外数据，但必须从磁盘原样保留，
        # 否则任何一次 load→save 往返都会把 Talk 绑定 / AI Key 永久抹掉
        for field in _SECRET_FIELDS:
            if field in raw:
                clean[field] = raw[field]
        _atomic_json(DATA_PATH, clean)


def forum_binding() -> str | None:
    """Read nervos_username from the raw data file without stripping secret fields."""
    with _LOCK:
        try:
            data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    value = data.get("nervos_username")
    return str(value).strip() if value else None


def set_forum_binding(username: str) -> str:
    """Set nervos_username in the raw data file, preserving every other field (incl. secrets)."""
    username = str(username or "").strip()
    if not username:
        raise ValueError("Nervos Talk 用户名不能为空")
    with _LOCK:
        try:
            data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data["nervos_username"] = username
        _atomic_json(DATA_PATH, data)
    return username


def forum_password() -> str | None:
    """Read nervos_password from the raw data file without stripping secret fields."""
    with _LOCK:
        try:
            data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    value = data.get("nervos_password")
    return str(value) if value else None


def set_forum_password(password: str) -> None:
    """Set nervos_password in the raw data file, preserving every other field."""
    password = str(password or "")
    with _LOCK:
        try:
            data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if password:
            data["nervos_password"] = password
        else:
            data.pop("nervos_password", None)
        _atomic_json(DATA_PATH, data)


def replace_section(name: str, value: Any) -> dict:
    if name not in _EDITABLE_SECTIONS:
        raise ValueError("不允许修改该数据区")
    data = load_data()
    data[name] = value
    save_data(data)
    return {"ok": True, "section": name}


def save_tone(value: str) -> dict:
    data = load_data()
    data["reply_tone_knowledge"] = str(value)
    save_data(data)
    return {"ok": True}


def save_ai_preferences(provider: str, model: str) -> dict:
    if provider not in {"kimi", "siliconflow"}:
        raise ValueError("不支持的 AI 服务商")
    data = load_data()
    data["ai_provider"] = provider
    data["ai_model"] = str(model)
    save_data(data)
    return {"ok": True}


def load_cache() -> dict:
    with _LOCK:
        try:
            value = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}


def save_cache(value: dict) -> None:
    with _LOCK:
        _atomic_json(CACHE_PATH, value)


def apply_whitelist(board: dict, whitelist: dict) -> dict:
    """应用白名单：帖子从所有原分组移除，加入目标分组。

    目标可以是 7 个状态桶，也可以是 spark_program 子分组
    （pre_review / non_proposal / official），与桌面版一致。
    """
    classified = board.get("classified") or {}
    destinations = {"submitted", "pending", "in_progress", "rejection", "completion", "closure"}
    spark_targets = {"pre_review", "non_proposal", "official"}
    all_posts: dict[str, dict] = {}
    for posts in board.get("all_posts", {}).values():
        for post in posts:
            all_posts[str(post.get("id"))] = post
    spark = classified.setdefault("spark_program", {})
    for posts in spark.values():
        if isinstance(posts, list):
            for post in posts:
                all_posts[str(post.get("id"))] = post
    for bucket in destinations:
        for post in classified.get(bucket, []):
            all_posts[str(post.get("id"))] = post
    for raw_id, bucket in (whitelist or {}).items():
        topic_id = str(raw_id)
        if bucket not in destinations | spark_targets or topic_id not in all_posts:
            continue
        post = all_posts[topic_id]
        for existing_bucket in destinations:
            classified[existing_bucket] = [p for p in classified.get(existing_bucket, [])
                                           if str(p.get("id")) != topic_id]
        for key in spark_targets:
            spark[key] = [p for p in spark.get(key, []) if str(p.get("id")) != topic_id]
        if bucket in spark_targets:
            spark.setdefault(bucket, [])
            if not any(str(p.get("id")) == topic_id for p in spark[bucket]):
                spark[bucket].append(post)
        else:
            classified.setdefault(bucket, [])
            if not any(str(p.get("id")) == topic_id for p in classified[bucket]):
                classified[bucket].append(post)
    board["classified"] = classified
    board["board_whitelist"] = dict(whitelist or {})
    return board


def knowledge_root() -> Path:
    return ROOT / "knowledge"


def knowledge_files() -> list[dict]:
    root = knowledge_root()
    values: list[dict] = []
    if root.exists():
        for path in sorted(root.rglob("*.md")):
            values.append({"path": path.relative_to(root).as_posix(), "size": path.stat().st_size})
    skill = ROOT / "committee_phrasing_skill.md"
    if skill.exists():
        values.append({"path": "@committee_phrasing_skill.md", "size": skill.stat().st_size})
    return values


def _knowledge_path(relative: str) -> Path:
    if relative == "@committee_phrasing_skill.md":
        return (ROOT / "committee_phrasing_skill.md").resolve()
    root = knowledge_root().resolve()
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        raise ValueError("知识库路径无效")
    if target.suffix.lower() != ".md":
        raise ValueError("只能读取或保存 Markdown 文件")
    return target


def read_knowledge(relative: str) -> dict:
    target = _knowledge_path(relative)
    if not target.is_file():
        raise FileNotFoundError(relative)
    return {"path": relative, "content": target.read_text(encoding="utf-8")}


def write_knowledge(relative: str, content: str) -> dict:
    target = _knowledge_path(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(str(content), encoding="utf-8")
    os.replace(temp, target)
    return {"ok": True, "path": relative}


def ai_settings() -> dict:
    data = load_data()
    env = load_env()
    provider = data.get("ai_provider") or "siliconflow"
    model = data.get("ai_model") or ("moonshot-v1-8k" if provider == "kimi" else "deepseek-ai/DeepSeek-V3")
    return {
        "provider": provider,
        "model": model,
        "has_key": bool(env.get("SPARK_KIMI_API_KEY") if provider == "kimi" else env.get("SPARK_AI_API_KEY")),
    }


def public_state(quick_links: dict[str, str]) -> dict:
    data = load_data()
    cache = load_cache()
    return {
        "templates": merged_templates(),
        "meetings": data.get("meetings", []),
        "characters": data.get("characters", []),
        "tone": data.get("reply_tone_knowledge", ""),
        "board_whitelist": data.get("board_whitelist", {}),
        "board": cache,
        "knowledge": knowledge_files(),
        "links": quick_links,
        "ai": ai_settings(),
    }


_TRACKER_MODULE = None


def tracker_module():
    """无头加载桌面版 spark_task_tracker.py，复用其知识库/分类/Prompt 函数。"""
    global _TRACKER_MODULE
    if _TRACKER_MODULE is None:
        import importlib.util
        path = ROOT / "spark_task_tracker.py"
        spec = importlib.util.spec_from_file_location("spark_legacy_tracker", path)
        module = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(module)
        _TRACKER_MODULE = module
    return _TRACKER_MODULE


def merged_templates() -> dict:
    """内置 20 个模板（桌面版 TEMPLATES）+ 用户保存的覆盖，与桌面版行为一致。"""
    data = load_data()
    merged: dict[str, dict] = {}
    try:
        for name, info in tracker_module().TEMPLATES.items():
            text = info.get("template", "")
            structure = draft_templates.defaults(name, builtin=True)
            if not structure["sections"] and text:
                structure["sections"]["format"] = text
            merged[name] = {"desc": info.get("desc", ""), "template": text,
                            "source_text": text, "structure": structure}
    except Exception:
        pass
    simple = draft_templates.defaults(meeting_drafts.SIMPLE_TEMPLATE, builtin=True)
    merged.setdefault(meeting_drafts.SIMPLE_TEMPLATE, {
        "desc": "只整理单项委员会决议、已有理由和必要下一步的简短通知",
        "template": "Decision: [本次决议]", "source_text": "Decision: [本次决议]",
        "structure": simple,
    })
    payment_reference = "Hi [@{username}](https://talk.nervos.org/u/{username}),\n\n" + first_payment.BODY + (
        "\n\nBest,\\\n{signer}\\\nOn behalf of the Spark Program Committee")
    merged[first_payment.NAME] = {
        "desc": "首笔已付通知。根据本次记录填入付款比例、CKB 金额、多签地址和交易哈希。",
        "template": payment_reference, "source_text": payment_reference,
        "structure": {"kind": "reply", "opening": "off", "knowledge": "off", "ending_language": "off",
                      "sections": {"format": first_payment.BODY, "closing": draft_templates.LIAISON_SIGNATURE}},
    }
    merged.update(role_reply_templates.library())
    for name, custom in (data.get("templates") or {}).items():
        info = custom if isinstance(custom, dict) else {"template": str(custom)}
        original = merged.get(name, {})
        structure = info.get("structure")
        text = str(info.get("template") or "")
        # Old overrides retain their own body format, including overrides of built-ins.
        resolved = draft_templates.defaults(name)
        if isinstance(structure, dict):
            try:
                resolved = draft_templates.validate_structure(structure)
            except ValueError:
                pass
        if not resolved["sections"] and text:
            resolved["sections"]["format"] = text
        merged[name] = {"desc": info.get("desc", original.get("desc", "")), "template": text,
                        "source_text": info.get("source_text", text), "structure": resolved}
        if original.get("role_template"):
            merged[name]["role_template"] = original["role_template"]
    return merged


def save_template(name: str, original: str, desc: str, content: str,
                  structure: dict | None = None) -> dict:
    name, original = str(name or "").strip(), str(original or "").strip()
    if not name or len(name) > 120:
        raise ValueError("模板名称不能为空且不能超过 120 字")
    if len(content) > 100_000:
        raise ValueError("模板内容不能超过 100000 字")
    if len(desc) > 2000:
        raise ValueError("模板说明不能超过 2000 字")
    with _LOCK:
        merged = merged_templates()
        if original and original not in merged:
            raise ValueError("原模板不存在，请刷新页面后重试")
        if name != original and name in merged:
            raise ValueError("模板名称已存在")
        if name != original and merged.get(original, {}).get("role_template"):
            raise ValueError("角色模板名称用于固定匹配，可编辑模板内容")
        data = load_data()
        custom = data.setdefault("templates", {})
        source_text = content
        if structure is not None:
            structure = draft_templates.validate_structure(structure)
        elif isinstance(custom.get(original), dict):
            structure = custom[original].get("structure")
            if structure is not None:
                structure = merged[original]["structure"]
        if structure:
            effective_format, _ = draft_templates.body_reference(structure, content)
            content = content if content.strip() else effective_format
        if not content.strip():
            raise ValueError("模板内容不能为空")
        if original and original != name:
            custom.pop(original, None)
        custom[name] = {"desc": desc, "template": content}
        if structure is not None:
            custom[name]["structure"] = structure
            custom[name]["source_text"] = source_text
        save_data(data)
        return {"ok": True, "name": name, "templates": merged_templates()}


def parse_post_from_topic(topic: dict) -> dict:
    """把 Talk 主题 JSON 解析为起草用的 post 结构（对齐桌面版 _parse_talk_post）。"""
    import html as _html
    posts = topic.get("post_stream", {}).get("posts", [])
    first = next((post for post in posts if post.get("post_number") == 1), {})
    author = first.get("username") or ((topic.get("details") or {}).get("created_by") or {}).get("username", "")
    cooked = first.get("cooked", "")
    text = re.sub(r"<[^>]+>", "", cooked)
    text = re.sub(r"\n\s*\n", "\n\n", text).strip()
    budget_amount = None
    budget_patterns = [
        r'(?:budget|grant|total|funding|amount)\s*[:\-]?\s*\$?\s*([\d,\.]+)\s*(?:USD|CKB|\$)?',
        r'(?:budget|grant|total|funding|amount)\s*[:\-]?\s*([\d,\.]+)\s*\$',
        r'\$\s*([\d,\.]+)\s*(?:USD|CKB)?',
        r'\$\s*([\d,\.]+)',
        r'([\d,\.]+)\s*(?:USD|CKB|usd|ckb)',
        r'(?:Budget|Total Grant|Grant|Funding)\s*[:\-]?\s*([\d,\.]+)',
        r'(?:budget\s*:\s*)\$?\s*([\d,\.]+)',
        r'(?:total\s*\$\s*([\d,\.]+))',
    ]
    for pattern in budget_patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            raw = match.group(1).replace(",", "").replace(" ", "")
            try:
                val = float(raw)
                if 100 < val < 1000000:
                    budget_amount = raw
                    break
            except ValueError:
                continue
    headings = []
    for hm in re.finditer(r"<h[1-6][^>]*>(.*?)</h[1-6]>", cooked, re.IGNORECASE | re.DOTALL):
        h = _html.unescape(re.sub(r"<[^>]+>", "", hm.group(1))).strip()
        if h and len(h) < 200:
            headings.append(h)
    return {
        "title": topic.get("title", ""),
        "author": author,
        "content": text[:3000] if len(text) > 3000 else text,
        "content_full": text,
        "headings": headings,
        "github_links": pre_review.github_links(cooked),
        "full_url": topic.get("url", ""),
        "budget_amount": budget_amount,
    }


_CKBRATE_CACHE: tuple[float, float | None, float | None] = (0.0, None, None)


def get_ckb_usd_rate() -> tuple[float | None, float | None]:
    """CKB/USD 实时汇率（CoinGecko），结果缓存 30 分钟。返回 (ckb_price_usd, rate)。"""
    global _CKBRATE_CACHE
    import time
    import urllib.request
    now = time.time()
    with _LOCK:
        cached_at, price, rate = _CKBRATE_CACHE
    if price and now - cached_at < 1800:
        return price, rate
    try:
        url = "https://api.coingecko.com/api/v3/simple/price?ids=nervos-network&vs_currencies=usd"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        price = data.get("nervos-network", {}).get("usd", 0)
        if price and price > 0:
            rate = 1.0 / price
            with _LOCK:
                _CKBRATE_CACHE = (now, price, rate)
            return price, rate
    except Exception:
        pass
    return None, None


def format_resolution_info(meeting: dict | None) -> tuple[str, str]:
    """把会议决议格式化为桌面版同款文本（项目/决议/轮次/预算/备注），返回 (info, date)。"""
    if not meeting:
        return "", ""
    resolutions = meeting.get("resolutions") or []
    if not resolutions:
        return "", str(meeting.get("date", ""))
    lines = []
    for r in resolutions:
        lines.append(f"项目: {r.get('project', '')}")
        lines.append(f"决议: {r.get('decision', '')}")
        lines.append(f"轮次: {r.get('round', '')}")
        lines.append(f"预算: {r.get('budget', '')}")
        lines.append(f"备注: {r.get('note', '')}")
        lines.append("---")
    return "\n".join(lines), str(meeting.get("date", ""))


def build_ai_prompt(payload: dict) -> tuple[str, str, str]:
    """兼容旧接口：返回 (provider, model, prompt)。新代码请用 ai_draft_plan()。"""
    plan = ai_draft_plan(payload)
    return plan["provider"], plan["model"], plan["stages"][0]["prompt"]


def ai_draft_plan(payload: dict, *, forum_weekly: dict | None = None,
                  saved_pre_review: dict | None = None, forum_username: str | None = None,
                  committee_opinions: dict | None = None) -> dict:
    """Build the draft from one Talk topic and, when supplied, one verified decision."""
    data = load_data()
    settings = ai_settings()
    tracker = tracker_module()
    provider = str(payload.get("provider") or settings["provider"])
    model = str(payload.get("model") or settings["model"])
    template_name = str(payload.get("template") or "")
    automatic = template_name == role_reply_templates.AUTO_TEMPLATE
    templates = merged_templates()
    signer = drafting_characters.identity(forum_username)
    if not automatic and not templates.get(template_name, {}).get("template"):
        raise ValueError("请选择有效模板")

    topic_id = topic_id_from_url(str(payload.get("topic_url") or payload.get("topic_id") or ""))
    if committee_opinions and forum_weekly and meeting_agenda.report_week(forum_weekly) != committee_opinions["week"]:
        forum_weekly = None
    weekly_material = weekly_report.for_topic(forum_weekly, topic_id)
    topic_full = fetch_topic(topic_id)
    post = parse_post_from_topic(topic_full)
    slug = str(topic_full.get("slug") or "")
    topic_path = f"{urllib.parse.quote(slug, safe='')}/{topic_id}" if slug else topic_id
    post["full_url"] = post.get("full_url") or f"https://talk.nervos.org/t/{topic_path}"

    characters = {item["id"]: item for item in drafting_characters.reconcile_profiles(data.get("characters"))}
    requested = characters.get(str(payload.get("character") or ""))
    if requested and requested.get("enabled"):
        character = requested
    else:
        character = characters[signer["character_id"]] if signer else None
    meeting_id = str(payload.get("meeting_id") or "")
    meeting = next((x for x in data.get("meetings", []) if str(x.get("id")) == meeting_id), None)
    if meeting_id and not meeting:
        raise KeyError("会议不存在")
    resolution = None
    resolution_index = None
    draft_basis = None
    if meeting:
        batch_fields = ("resolution_index", "resolution_fingerprint")
        if any(key in payload for key in batch_fields):
            if not all(key in payload for key in batch_fields):
                raise ValueError("批量起草必须同时提供决议索引和指纹")
            try:
                resolution_index = int(payload["resolution_index"])
            except (TypeError, ValueError):
                raise ValueError("决议索引无效，请重新读取匹配清单") from None
            resolution = meeting_drafts.validated_resolution(
                meeting, meeting_id, resolution_index,
                str(payload["resolution_fingerprint"]), topic_id)
            if not resolution.get("main_post_url"):
                matched_url = find_post_by_project_name(str(resolution.get("project") or ""))
                try:
                    matched_id = topic_id_from_url(matched_url)
                except ValueError:
                    matched_id = ""
                if matched_id != topic_id:
                    raise ValueError("决议关联主帖与当前帖子不一致")
            match_reason = str(payload.get("match_reason") or "会议匹配清单确认")[:1000]
        else:
            resolution_index, resolution = meeting_drafts.unique_resolution_for_topic(meeting, topic_id)
            match_reason = "单帖按 Topic 唯一匹配会议决议"
        resolution_info, meeting_date = format_resolution_info(dict(meeting, resolutions=[resolution]))
        draft_basis = {
            "meeting_id": meeting_id,
            "meeting_date": meeting_date,
            "meeting_title": str(meeting.get("title") or ""),
            "resolution_index": resolution_index,
            "resolution": dict(resolution),
            "current_tags": meeting_drafts.topic_tags(topic_full),
            "match_reason": match_reason,
        }
    else:
        if any(key in payload for key in ("resolution_index", "resolution_fingerprint")):
            raise ValueError("单项决议参数必须关联有效会议")
        resolution_info, meeting_date = "", ""
    fallback = (saved_pre_review or {}).get("template", "")
    author = templates.get(fallback, {}).get("role_template", {}).get("author")
    if author and author != (signer or {}).get("account"):
        fallback = weekly_report.PRE_REVIEW_TEMPLATE
    supplement_content = str(payload.get("supplement") or "").strip()
    history = draft_templates.reply_history(topic_full, COMMITTEE_MEMBERS)
    choice = meeting_drafts.resolve_draft_inputs(
        templates, topic_full, history, requested=template_name, role_author=(signer or {}).get("account", ""),
        fallback=fallback, resolution=resolution, opinions=committee_opinions, supplement=supplement_content,
        matter=str(payload.get("draft_matter") or ""), outcome=str(payload.get("draft_outcome") or ""),
        pre_review_outcome=(saved_pre_review or {}).get("outcome", ""))
    template_name = choice["template"]
    template = templates[template_name]
    template_text, structure = template["template"], template["structure"]
    basis, applicant_reply = choice["draft_situation"], choice["applicant_reply"]
    payment = choice.get("payment")
    if payload.get("opinion_batch") and structure["kind"] != "reply":
        raise ValueError("会前意见批量起草请使用项目回帖模板")

    # Narrow the generation-only copy of old Pending sections for execution requests.
    if (basis["project_stage"]["id"] == "in_progress" and basis["request"]["ids"] != ["application"]
            and template_name in ("Pending (打回待完善)", "[zz] 待定与澄清")):
        structure = {**structure, "sections": {
            **structure["sections"],
            "decision": "说明本轮哪项诉求仍待确认。只写已确认的本轮处理结果。",
        }}
    if (not signer and character and character["id"] == "zz_tovarishch"
            and structure["sections"].get("closing") == draft_templates.LIAISON_SIGNATURE):
        structure = {**structure, "sections": {**structure["sections"], "closing": draft_templates.ZZ_SIGNATURE}}
    kind = structure["kind"]
    if saved_pre_review and kind != "pre_review":
        raise ValueError("请使用个人预审模板")
    mode = ("off" if payment else saved_pre_review["knowledge_mode"] if saved_pre_review else
            str(payload.get("knowledge_mode") or structure["knowledge"]))
    if mode not in draft_templates.KNOWLEDGE_MODES:
        raise ValueError("知识检索方式无效")
    opinion_notes = "\n".join(item["note"] for item in (committee_opinions or {}).get("items", []))
    notes = f"{opinion_notes}\n{(resolution or {}).get('note', '')}\n{supplement_content}"
    sources = (saved_pre_review["sources"] if saved_pre_review else
               draft_templates.select_knowledge(tracker, mode, kind, post, notes))
    routine_pre_review = payload.get("weekly_pre_review")
    if routine_pre_review or payload.get("board_pre_review"):
        if kind != "pre_review" or meeting:
            raise ValueError("周报预审须使用个人预审模板")
        if any(tag.casefold() in weekly_report.STATUS_BUCKETS for tag in meeting_drafts.topic_tags(topic_full)):
            raise weekly_report.PreReviewSkip("Talk 已有项目状态，请查看原帖后按该状态处理")
        if routine_pre_review and (history["committee_posts"] or history["liaison_posts"]):
            raise weekly_report.PreReviewSkip("已发现委员会或联络员公开回复，请查看原帖")
        if not history["history_complete"]:
            raise ValueError("未能核实完整的 Talk 回复历史，请人工核对")
    history = draft_templates.check_opening_history(history, project_tracking.stage_history(topic_id))
    direct_progress = (template_name.startswith("周报互动-")
                       or template.get("role_template", {}).get("matter") == "progress")
    opening = draft_templates.opening_text(structure, history, post.get("author") or "", greeting_only=direct_progress)
    ending_key, ending = draft_templates.reply_ending(structure, history)
    reference, _ = draft_templates.body_reference(structure, template_text)
    signature = ""
    if kind != "report":
        signature = structure["sections"].get("closing", "")
        if not signature and (ending or signer):
            _, signature = draft_templates.split_legacy_signature(reference)
        if committee_opinions and not resolution:
            signature = ""
        if signer:
            language = structure.get("ending_language")
            if language not in ("en", "zh"):
                language = structure["opening"]
            signature = drafting_characters.reply_signature(signer, language, signature, kind)
    if payment:
        opening = first_payment.greeting(post.get("author") or "")
        ending_key = ending = ""
        signature = drafting_characters.reply_signature(
            signer or drafting_characters.identity("xingtianchunyan"), "en", draft_templates.LIAISON_SIGNATURE, "reply"
        ).replace("\n", "\\\n")
    proposal_excerpt = ""
    if kind != "pre_review" and (not resolution_info or kind == "report" or sources):
        proposal_excerpt = str(post.get("content") or "")
    materials = (dict(saved_pre_review["materials"]) if saved_pre_review else
                 {"supplement": supplement_content, "proposal_excerpt": proposal_excerpt})
    if payment:
        materials["payment"] = payment
        materials.pop("proposal_excerpt", None)
    elif weekly_material:
        materials["forum_weekly"] = weekly_material
    if basis["request"].get("floor"):
        materials["applicant_reply"] = applicant_reply
    if kind != "pre_review" and resolution_info and ("Approved" in template_name or "通过" in template_name):
        price, _ = get_ckb_usd_rate()
        if price:
            materials["ckb_price_usd"] = f"{price:.8g}"
    materials.pop("closing", None)
    if signature:
        materials["closing"] = signature
    context = {"kind": kind, "history": history, "opening": opening, "knowledge_mode": mode,
               "language": "en" if payment else structure["opening"],
               "sources": sources, "materials": materials, "ending": ending, "ending_key": ending_key,
               "signer": signer, "style_character": character["id"] if character and not payment else "",
               "draft_situation": basis, "selected_template": template_name,
               "template_automatic": automatic}
    draft_basis = {"current_tags": meeting_drafts.topic_tags(topic_full), **(draft_basis or {}), "draft_context": context}
    opinion_guidance = ""
    if committee_opinions:
        draft_basis["committee_opinions"] = committee_opinions
        context["committee_opinions"] = {key: committee_opinions[key] for key in ("week", "decision", "conflict")}
        context["committee_opinions"]["count"] = len(committee_opinions["items"])
        opinion_guidance = meeting_agenda.opinion_prompt(committee_opinions,
                                                        recorded_decision=bool(resolution or saved_pre_review))

    # A selected persona supplies style; otherwise only legacy text templates
    # use a short excerpt of the workspace-wide wording guidance.
    style = "" if payment else drafting_characters.prompt_style(character)
    if not payment and not style and not any(key in structure["sections"] for key in ("decision", "reasons", "next_steps")):
        style = str(data.get("reply_tone_knowledge") or "").strip()[:800]
    fixed_body = ""
    if payment:
        if payment["first"]:
            pattern = structure["sections"].get("format") if template_name == first_payment.NAME else ""
            fixed_body = first_payment.format_body(pattern or first_payment.BODY, payment)
        else:
            fixed_body = first_payment.later_body(payment)
        stages = []
    elif saved_pre_review:
        stages = []
    elif kind == "pre_review":
        stages = [{"name": "分析", "prompt": _pre_review_analysis_prompt(
            post,
            supplement_content=supplement_content, sources=sources, topic=topic_full)
            + "\n\n" + draft_situations.prompt_context(basis)
            + ("\n\n" + opinion_guidance if opinion_guidance else "")},
                  {"name": "格式化", "prompt": None}]
    else:
        stages = [{"name": "生成", "prompt": _standard_prompt(
            template_name, template_text, post,
            resolution_info=resolution_info, supplement_content=supplement_content,
            structure=structure, opening=opening, ending=ending, signature=signature,
            sources=sources, style=style,
            proposal_excerpt=proposal_excerpt, ckb_price_usd=materials.get("ckb_price_usd", ""),
            applicant_reply=materials.get("applicant_reply"),
            situation=basis, opinion_guidance=opinion_guidance)}]
    if weekly_material and stages:
        stages[0]["prompt"] += "\n\n" + weekly_report.prompt_material(weekly_material)

    return {
        "provider": provider, "model": model, "stages": stages,
        "template_name": template_name, "template_text": reference,
        "fixed_body": fixed_body,
        "post": {key: post.get(key, "") for key in ("title", "author", "full_url", "budget_amount")},
        "meeting_date": meeting_date, "is_pre_review": kind == "pre_review",
        "topic_id": topic_id, "opening": opening, "style": style,
        "ending": ending, "signature": signature,
        "resolution_index": resolution_index, "draft_basis": draft_basis,
        "draft_context": context, "opinion_guidance": opinion_guidance,
    }


def pre_review_format_prompt(template_name: str, template_text: str, analysis: str,
                             post: dict, tone_knowledge: str = "", supplement_content: str = "",
                             opening: str = "", ending: str = "", signature: str = "",
                             outcome: str = "", signer: dict | None = None,
                             situation: dict | None = None, language: str = "en", opinion_guidance: str = "") -> str:
    """预审阶段二：把分析报告严格按预审反馈模板格式化为 Markdown 回复。"""
    extra = ""
    speaker = "你是 Spark Program 联络员（行天春彦 / xingtianchunyan）。"
    if signer:
        speaker = f"你在为 Spark Program 委员 {signer['name']}（@{signer['account']}）起草个人预审意见。"
        template_text = re.sub(r" in my role as the program liaison\b", "", template_text, flags=re.IGNORECASE)
    if opening:
        template_text = draft_templates.without_opening(template_text)
        extra += "\n工作台会添加称呼和致谢。省略模板中的称呼和致谢，直接从个人预审说明开始。\n"
    if ending:
        template_text = draft_templates.without_ending(template_text)
        extra += "\n工作台会在正文后添加收尾。正文保留已有的具体行动要求，省略结尾寒暄和署名。\n"
    elif signature:
        template_text, _ = draft_templates.split_legacy_signature(template_text)
        extra += "\n工作台会添加署名，请省略模板中的署名。\n"
    if situation:
        extra += "\n" + draft_situations.prompt_context(situation) + "\n"
    if opinion_guidance:
        extra += "\n" + opinion_guidance + "\n"
    if tone_knowledge:
        extra += f"\n## 措辞参考\n{tone_knowledge}\n"
    if supplement_content:
        extra += f"\n## 补充内容（必须参考并体现）\n{supplement_content}\n"
    if outcome == "建议优化":
        extra += "\n本次回复仅提出分析中会影响判断的优化项，最多两项。\n"
    elif outcome == "直接拒绝":
        extra += "\n以个人预审口吻说明本轮不建议提交委员会评议的具体依据，不邀请为了过审而修改，不把个人预审写成委员会正式拒绝。\n"
    language_rule = ("正文使用中文，技术专有名词沿用原文" if language == "zh" else
                     "全英文输出（专有名词、章节名保留模板原文），不要使用中文")
    max_length = "600 个汉字" if language == "zh" else "350 英文单词"
    evidence = ("预审分析报告（结合上方与决议一致的委员意见）" if opinion_guidance else
                "预审分析报告（回复中的所有意见必须来自此报告，不得凭空新增）")
    facts_rule = ("来自上方委员意见或分析报告，涉及拨款、承诺及时间的正式安排仍须已有确认记录" if opinion_guidance else
                  "能在分析报告中找到；不得新增分析报告之外的意见、承诺、日期或后续安排")
    suggestion_basis = "委员意见或分析报告中的关键发现" if opinion_guidance else "分析报告关键发现"
    return f"""# Spark Program 预审反馈格式化输出任务（阶段二：按模板输出最终回复）

## 背景
{speaker}
你已完成对一份提案帖子的预审分析（见下方分析报告）。现在需要将分析结果转化为一份**发给申请人的预审反馈回复**。
回复以**个人名义**发出，只说明需要核实的实质事项或已经看到的具体证据，不涉及任何提案状态判定，不使用 Pending / Rejection / Approved 等委员会结论性措辞。
{extra}
## 输出模板（沿用适用的语言和措辞，无实质内容的小节可以省略）
```markdown
{template_text}
```

## {evidence}
```markdown
{analysis}
```

## 帖子基本信息
- **帖子标题**: {post.get('title', '')}
- **申请人**: {post.get('author', '')}
- **帖子链接**: {post.get('full_url', '')}
- **检测到的申请金额（原帖核实币种）**: {post.get('budget_amount') or '未检测到'}

## 输出要求
1. 简短、具体。只保留会影响判断的关键问题，不逐节审格式，不要求申请人按模板改写。已有充分证据时可简短确认，无须硬凑建议
2. 使用标准 Markdown：**加粗**章节标题、`-` 列表逐条列意见、编号列表列建议（Nervos Talk 支持 Markdown 渲染）
3. 至多提出两个能改变判断的核实问题。证据不足时如实指出，避免承诺修完即可进入评审或默认邀请修改重提
4. 金额、档位、技术判断和证据必须{facts_rule}
5. Suggestions 只保留与{suggestion_basis}直接对应、可立即执行的动作，按优先级排序。内部处理建议和等级不对外引用；待核实事项写成具体问题，历史案例仅在报告已验证与提案有直接关系时才引用。申请人的邮箱和联系方式不在公开回复中复述
6. 将模板占位符（[申请人]、[项目名称] 等）替换为实际信息；分析报告未覆盖、无法确认的信息用【】标注，方便手动补充
7. 用发言者的个人口吻，专业、礼貌、有建设性。省略身份自我介绍、署名、重复寒暄和亮点复述
8. {language_rule}
9. 每条意见不超过 1 句，整篇不超过 {max_length}；只压缩和格式化已有分析，不扩写

请直接输出最终回复正文（Markdown），不要输出内部分析过程，不要任何额外解释。"""


def _pre_review_analysis_prompt(post: dict, supplement_content: str = "", sources=(), *,
                                topic: dict | None = None) -> str:
    tracker = tracker_module()
    return pre_review.build_analysis_prompt(
        post, tracker.load_funding_rules_text(),
        review_knowledge=format_knowledge(sources), supplement=supplement_content, topic=topic)


def format_knowledge(sources) -> str:
    return "\n\n".join(f"[{item['file']}] {item['heading']}\n{item['content']}" for item in sources)


def _standard_prompt(template_name: str, template_text: str,
                     post: dict, resolution_info: str = "", supplement_content: str = "", *,
                     structure: dict | None = None, opening: str = "", ending: str = "",
                     signature: str = "", sources=(), style: str = "",
                     proposal_excerpt: str = "", ckb_price_usd: str = "", applicant_reply: dict | None = None,
                     situation: dict | None = None, opinion_guidance: str = "") -> str:
    structure = structure or draft_templates.defaults(template_name)
    reference, structured_body = draft_templates.body_reference(structure, template_text)
    sections = [
        "# Spark Program 回复起草",
        "只能忠实压缩、整理和格式化已有委员会意见。正式结论、理由、金额、比例、"
        "日期和安排来自本次决议；提案和知识库只用于事实核对。缺失的必要字段用【】标记。",
        "以本次事实和决议决定各段内容，模板示例仅供格式和句式参考。"
        "条件成立时才借用对应句式。省略无依据的可选句和可选段，不补写示例里的安排、数值、验证结果或身份。"
        "保留模板约定的语言，仅输出正文。",
    ]
    if opinion_guidance:
        sections.insert(2, opinion_guidance)
    else:
        sections[1] += "未关联会议时，仅可根据人工补充中明确记录的决定写正式结论。"
    if structure["kind"] == "report":
        sections.append("按报告模板逐节整理已核实的材料，区分申请人自述、验证情况和委员会结论。")
    else:
        sections.append("先说清本轮事项，按模板组织已经确认的事实和待办。需要说明理由时最多三条；"
                        "理由或下一步没有记录时直接省略。")
    if structured_body and structure["opening"] in ("en", "zh"):
        sections.append("正文使用英文。" if structure["opening"] == "en" else "正文使用中文。")
    if opening:
        sections.append("工作台会添加称呼，并按模板决定是否添加问候。正文从本次事项开始，省略重复称呼、"
                        "泛泛致谢和推测的沟通历史。对最近已核实更新的具体回应可以保留。")
    if opening and not structured_body:
        reference = draft_templates.without_opening(reference)
    if ending:
        sections.append("工作台会按委员会公开回复历史添加收尾及相应署名。"
                        "正文保留有依据的行动要求，省略身份自我介绍、结尾寒暄、署名和未确认的后续承诺。")
        if not structured_body:
            reference = draft_templates.without_ending(reference)
    elif signature:
        sections.append("工作台会在正文后添加署名，请省略身份自我介绍和落款。")
        if not structured_body:
            reference, _ = draft_templates.split_legacy_signature(reference)
    if situation:
        sections.append(draft_situations.prompt_context(situation))
    sections.append(f"## {'模板段落' if structured_body else '格式参考'} · {template_name}\n{reference}")
    facts = [f"项目：{post.get('title', '')}", f"申请人：{post.get('author', '')}",
             f"主帖：{post.get('full_url', '')}"]
    if proposal_excerpt:
        facts.append(proposal_excerpt)
    if applicant_reply:
        facts.append(f"申请人跟帖 #{applicant_reply['floor']}（仅用于核对诉求）：\n{applicant_reply['text']}")
    sections.append("## 项目事实\n" + "\n".join(facts))
    if resolution_info:
        sections.append(f"## 本项目单项决议\n{resolution_info}")
    if supplement_content:
        sections.append(f"## 本次人工补充（与决议一致时采用）\n{supplement_content}")
    if sources:
        sections.append("## 相关技术参考（仅核实事实）\n" + format_knowledge(sources))
    if style:
        sections.append(f"## 措辞参考（仅语言风格）\n{style}")
    if ckb_price_usd:
        sections.append(f"## 换算参考\n1 CKB = {ckb_price_usd} USD。只有确认金额、币种及换算要求后才使用。")
    return "\n\n".join(sections)


def topic_id_from_url(value: str) -> str:
    match = re.search(r"/t/(?:[^/]+/)?(\d+)", value or "")
    if not match and str(value).isdigit():
        return str(value)
    if not match:
        raise ValueError("请输入有效的 Nervos Talk 帖子 URL 或 topic ID")
    return match.group(1)


def topic_text(value: str) -> dict:
    topic_id = topic_id_from_url(value)
    topic = fetch_topic(topic_id)
    posts = topic.get("post_stream", {}).get("posts", [])
    normalized = [{
        "post_number": p.get("post_number"),
        "username": p.get("username", ""),
        "created_at": p.get("created_at", ""),
        "text": clean_html(p.get("cooked", "")),
    } for p in posts]
    return {
        "id": topic_id,
        "title": topic.get("title", ""),
        "url": f"https://talk.nervos.org/t/{topic.get('slug','')}/{topic_id}",
        "posts": normalized,
    }


def add_manual_project(value: str, bucket: str) -> dict:
    allowed = {"submitted", "pending", "in_progress", "rejection", "completion", "closure"}
    if bucket not in allowed:
        raise ValueError("无效的项目分组")
    topic = topic_text(value)
    first = (topic.get("posts") or [{}])[0]
    post = {
        "id": int(topic["id"]), "title": topic["title"], "url": topic["url"],
        "author": first.get("username", ""), "created_at": first.get("created_at", ""),
        "posts_count": len(topic.get("posts") or []), "tags": [],
    }
    data = load_data()
    whitelist = dict(data.get("board_whitelist") or {})
    whitelist[str(topic["id"])] = bucket
    data["board_whitelist"] = whitelist
    save_data(data)
    board = load_cache()
    classified = board.setdefault("classified", {})
    for name in allowed:
        classified[name] = [p for p in classified.get(name, []) if str(p.get("id")) != topic["id"]]
    classified.setdefault(bucket, []).append(post)
    board.setdefault("all_posts", {}).setdefault("manual", []).append(post)
    board["last_update"] = dt.datetime.now(dt.timezone.utc).isoformat()
    save_cache(board)
    return post


def timeline(board: dict) -> list[dict]:
    return sorted(_all_cached_posts(board), key=lambda x: x.get("created_at", ""), reverse=True)


def _all_cached_posts(board: dict | None = None) -> list[dict]:
    """合并标签抓取、分区分类与白名单后的完整帖子集合。"""
    board = board if board is not None else load_cache()
    posts: dict[str, dict] = {}
    for items in (board.get("all_posts") or {}).values():
        for post in items or []:
            if post.get("id") is not None:
                posts[str(post["id"])] = post
    classified = board.get("classified") or {}
    for key in ("submitted", "pending", "in_progress", "rejection", "completion", "closure"):
        for post in classified.get(key) or []:
            if post.get("id") is not None:
                posts[str(post["id"])] = post
    for items in (classified.get("spark_program") or {}).values():
        for post in items or []:
            if post.get("id") is not None:
                posts[str(post["id"])] = post
    return list(posts.values())


_PROJECT_NOISE = {"spark", "program", "proposal", "project", "mini", "grant", "the", "a", "an"}


def _project_words(value: str) -> list[str]:
    text = re.sub(r"<[^>]+>|https?://\S+", " ", str(value or "").lower())
    text = text.replace("wi-fi", "wifi")
    return [word for word in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text)
            if word not in _PROJECT_NOISE and len(word) > 1]


def _project_match_score(project_name: str, post: dict) -> float:
    explicit = re.search(r"(?:/t/(?:[^/]+/)?|#)(\d{3,})", project_name or "")
    if explicit:
        return 100.0 if str(post.get("id")) == explicit.group(1) else -1.0
    wanted, title = _project_words(project_name), _project_words(post.get("title", ""))
    if not wanted or not title:
        return 0.0
    compact_wanted, compact_title = "".join(wanted), "".join(title)
    if compact_wanted in compact_title or compact_title in compact_wanted:
        return 10.0 + min(len(compact_wanted), len(compact_title)) / 100
    overlap = set(wanted) & set(title)
    if len(overlap) < min(2, len(set(wanted))):
        return 0.0
    return len(overlap) / len(set(wanted)) + len(overlap) / len(set(title))


def new_meeting(payload: dict) -> dict:
    data = load_data()
    meeting = {
        "id": os.urandom(4).hex(),
        "date": str(payload.get("date") or dt.date.today().isoformat()),
        "title": str(payload.get("title") or "委员会会议"),
        "talk_topic_url": str(payload.get("talk_topic_url") or ""),
        "resolutions": payload.get("resolutions") or [],
        "transcript": str(payload.get("transcript") or ""),
        "ai_summary": str(payload.get("ai_summary") or ""),
        "meet_link": str(payload.get("meet_link") or ""),
        "created": dt.date.today().isoformat(),
    }
    data.setdefault("meetings", []).append(meeting)
    save_data(data)
    return meeting


def update_meeting(meeting_id: str, payload: dict) -> dict:
    data = load_data()
    for meeting in data.get("meetings", []):
        if str(meeting.get("id")) == str(meeting_id):
            for key in ("date", "title", "talk_topic_url", "resolutions", "transcript", "ai_summary", "meet_link"):
                if key in payload:
                    meeting[key] = payload[key]
            save_data(data)
            return meeting
    raise KeyError("会议不存在")


def delete_meeting(meeting_id: str) -> dict:
    data = load_data()
    before = len(data.get("meetings", []))
    data["meetings"] = [x for x in data.get("meetings", []) if str(x.get("id")) != str(meeting_id)]
    if len(data["meetings"]) == before:
        raise KeyError("会议不存在")
    save_data(data)
    return {"ok": True}


# ---------------------------------------------------------------------------
# 会议纪要文本解析（移植自桌面版 _parse_meeting_text / _parse_meeting_numbered_format）
# ---------------------------------------------------------------------------

def standardize_decision(raw: str) -> str:
    """标准化决议为5种：通过/待定/拒绝/关闭/完成。"""
    mapping = {
        "通过": "通过", "approved": "通过", "pass": "通过", "approve": "通过",
        "拒绝": "拒绝", "rejected": "拒绝", "reject": "拒绝", "否决": "拒绝",
        "不通过": "拒绝", "fail": "拒绝",
        "待定": "待定", "pending": "待定", "延期": "待定", "补充材料": "待定",
        "关闭": "关闭", "close": "关闭", "closed": "关闭",
        "完成": "完成", "completed": "完成", "done": "完成", "finish": "完成",
    }
    return mapping.get((raw or "").strip().lower(), "待定")


def parse_meeting_numbered_format(text: str) -> list[dict]:
    """解析委员会纪要的真实编号格式：
        2026.07.28 委员会决议纪要
        In-progress / Pending / Submitted 等状态小节
        1. 项目名：决议或预算（备注可跨行，支持 - 开头的补充行）
    返回决议列表；未识别到编号条目时返回空列表（由调用方回退到其他格式）。
    """
    SECTION_WORDS = {"in-progress", "in progress", "inprogress", "pending",
                     "submitted", "rejection", "completion", "closure",
                     "进行中", "待定", "已提交", "拒绝", "完成", "关闭"}
    SECTION_DEFAULT_DECISION = {"pending": "待定", "待定": "待定"}
    DECISION_PATTERNS = [
        (re.compile(r'拒绝|否决|不通过|reject', re.IGNORECASE), "拒绝"),
        (re.compile(r'中期打款|里程碑打款|打款'), "通过"),
        (re.compile(r'通过|approved|pass', re.IGNORECASE), "通过"),
        (re.compile(r'完成结项|结项|完成|complet|done|finish', re.IGNORECASE), "完成"),
        (re.compile(r'关闭|close', re.IGNORECASE), "关闭"),
        (re.compile(r'待定|pending', re.IGNORECASE), "待定"),
    ]
    BUDGET_RE = re.compile(
        r'(\$\s*\d[\d,]*(?:\.\d+)?'
        r'|\d[\d,]*(?:\.\d+)?\s*(?:CKB|USD|USDT|美金|美元)'
        r'|\d[\d,]*(?:\.\d+)?\s*U(?![A-Za-z0-9_]))',
        re.IGNORECASE)
    item_re = re.compile(r'^\s*(\d{1,2})\s*[.、．]\s*(.+?)\s*[:：]\s*(.*)$')

    lines = text.split('\n')
    items = []
    current_section = ""
    current = None

    def flush():
        nonlocal current
        if current:
            items.append(current)
            current = None

    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        sec_key = stripped.lower().rstrip(':：')
        if sec_key in SECTION_WORDS and len(stripped) < 20:
            flush()
            current_section = sec_key
            continue
        m = item_re.match(stripped)
        if m and '|' not in m.group(2) and '\t' not in m.group(2):
            flush()
            current = {"project": m.group(2).strip(), "head": m.group(3).strip(),
                       "body": [], "section": current_section}
            continue
        if current is not None:
            current["body"].append(stripped)
    flush()

    resolutions = []
    for it in items:
        project = it["project"].strip()
        if not project or len(project) < 1:
            continue
        head = it["head"]
        body_lines = it["body"]
        full_text = "\n".join([head] + body_lines).strip()

        decision = ""
        for pat, std in DECISION_PATTERNS:
            if pat.search(head):
                decision = std
                break
        if not decision and body_lines:
            for pat, std in DECISION_PATTERNS:
                if pat.search(body_lines[0]):
                    decision = std
                    break
        if not decision:
            decision = SECTION_DEFAULT_DECISION.get(it["section"], "")

        budget = ""
        bm = BUDGET_RE.search(head) or BUDGET_RE.search(full_text)
        if bm:
            budget = bm.group(1).strip()

        note_parts = []
        head_rest = head
        for pat, _ in DECISION_PATTERNS:
            head_rest = pat.sub('', head_rest)
        if budget:
            head_rest = head_rest.replace(budget, '')
        head_rest = head_rest.strip(' \t-—:：,，')
        if head_rest:
            note_parts.append(head_rest)
        note_parts.extend(body_lines)

        resolutions.append({
            "project": project,
            "decision": decision,
            "budget": budget,
            "note": "\n".join(note_parts).strip(),
        })

    return resolutions


def parse_meeting_text(text: str) -> dict:
    """从文本中解析会议日期、标题和决议列表。支持多种常见格式。"""
    result = {"date": "", "title": "", "resolutions": []}

    date_match = re.search(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})', text)
    if date_match:
        y, mo, d = date_match.groups()
        result["date"] = f"{y}-{int(mo):02d}-{int(d):02d}"
    else:
        result["date"] = dt.date.today().isoformat()

    lines = [l.strip() for l in text.split('\n') if l.strip()]
    if lines:
        first = lines[0]
        title_candidate = re.sub(r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', '', first).strip()
        if title_candidate and len(title_candidate) > 2:
            result["title"] = title_candidate
        elif len(lines) > 1:
            result["title"] = lines[1][:40]
        else:
            result["title"] = "委员会评审会议"
    else:
        result["title"] = "委员会评审会议"

    numbered = parse_meeting_numbered_format(text)
    if numbered:
        result["resolutions"] = numbered
        return result

    pattern1 = re.compile(
        r'(?:^|\n)\s*(?:\d+[\.、]\s*)?'
        r'([^|\n]+?)\s*[|\t]\s*'
        r'(通过|拒绝|待定|关闭|完成|延期|补充材料|否决|不通过|approved|rejected|pending|close|completed|pass|fail|done|finish)\s*[|\t]\s*'
        r'([^|\n]*)\s*(?:[|\t]\s*(.*))?',
        re.IGNORECASE
    )

    for m in pattern1.finditer(text):
        project = m.group(1).strip()
        budget = m.group(3).strip() if m.group(3) else ""
        note = m.group(4).strip() if m.group(4) else ""
        decision = standardize_decision(m.group(2))
        project = re.sub(r'^[\s\-]*(?:项目|Project)[\s:：]+', '', project, flags=re.IGNORECASE).strip()
        result["resolutions"].append({
            "project": project,
            "decision": decision,
            "budget": budget,
            "note": note
        })

    if not result["resolutions"]:
        for line in lines:
            m = re.search(
                r'(?:项目|Project)[\s:：]+([^|]+)\s*[|\t]\s*'
                r'(?:决议|Decision)[\s:：]+(通过|拒绝|待定|关闭|完成|延期|补充材料)\s*[|\t]\s*'
                r'(?:预算|Budget)[\s:：]+([^|]*)\s*(?:[|\t]\s*(?:备注|Note)[\s:：]+(.*))?',
                line, re.IGNORECASE
            )
            if m:
                result["resolutions"].append({
                    "project": m.group(1).strip(),
                    "decision": standardize_decision(m.group(2).strip()),
                    "budget": m.group(3).strip(),
                    "note": m.group(4).strip() if m.group(4) else ""
                })

    if not result["resolutions"]:
        for line in lines[1:]:
            decision_keywords = {"通过": "通过", "拒绝": "拒绝", "待定": "待定",
                                 "关闭": "关闭", "完成": "完成",
                                 "延期": "待定", "补充材料": "待定",
                                 "否决": "拒绝", "不通过": "拒绝"}
            found_decision = None
            for kw, std in decision_keywords.items():
                if kw in line:
                    found_decision = std
                    break
            if found_decision:
                parts = line.split(kw)
                if len(parts) >= 2:
                    project_part = parts[0].strip()
                    project_part = re.sub(r'^[\s\-\d\.\、]+', '', project_part).strip()
                    budget_match = re.search(r'(\d[\d,\.]+)', line)
                    budget = budget_match.group(1) if budget_match else ""
                    note = "".join(parts[1:]).strip()
                    note = re.sub(r'^[\s:：|]+', '', note).strip()
                    if project_part and len(project_part) > 1:
                        result["resolutions"].append({
                            "project": project_part,
                            "decision": found_decision,
                            "budget": budget,
                            "note": note
                        })

    return result


# ---------------------------------------------------------------------------
# 决议主帖匹配 / Talk 关联（移植自桌面版）
# ---------------------------------------------------------------------------

def find_post_by_project_name(project_name: str) -> str:
    """从完整看板缓存中按 topic ID / 规范化标题查找最佳帖子 URL。"""
    if not project_name:
        return ""
    cache = load_cache()
    if not cache:
        return ""
    scored = sorted(((_project_match_score(project_name, post), post)
                     for post in _all_cached_posts(cache)), key=lambda item: item[0], reverse=True)
    if not scored or scored[0][0] <= 0:
        return ""
    if len(scored) > 1 and scored[0][0] < 10 and abs(scored[0][0] - scored[1][0]) < 0.05:
        return ""  # 模糊同分时宁可留空，避免错链
    return scored[0][1].get("url", "")


def refresh_resolution_posts(meeting_id: str) -> dict:
    """重新从看板数据匹配所有决议的主帖 URL。"""
    data = load_data()
    for m in data.get("meetings", []):
        if str(m.get("id")) == str(meeting_id):
            resolutions = m.get("resolutions", [])
            matched = 0
            for r in resolutions:
                proj_name = r.get("project", "")
                if not proj_name:
                    continue
                matched_url = find_post_by_project_name(proj_name)
                if matched_url:
                    r["main_post_url"] = matched_url
                    matched += 1
            save_data(data)
            return {"matched": matched, "total": len(resolutions)}
    raise KeyError("会议不存在")


def _talk_content_from_url(url: str, limit: int = 1500) -> str:
    """抓取 Talk 帖子（主帖）正文纯文本。"""
    tid = topic_id_from_url(url)
    if not tid:
        return ""
    try:
        topic = fetch_topic(tid)
    except Exception:
        return ""
    posts = topic.get("post_stream", {}).get("posts", [])
    if not posts:
        return ""
    return clean_html(posts[0].get("cooked", ""))[:limit]


def link_talk(meeting_id: str, index: int, url: str) -> dict:
    """获取 Talk 帖子内容并保存到本地，关联到指定决议项。"""
    url = (url or "").strip()
    m = re.search(r"/t/([^/]+)/(\d+)", url)
    if not m:
        raise ValueError("URL 格式不正确，应为 https://talk.nervos.org/t/slug/1234")
    slug, post_id = m.group(1), m.group(2)
    json_topic = fetch_topic(post_id)
    posts = json_topic.get("post_stream", {}).get("posts", [])
    if not posts:
        raise ValueError("未获取到帖子内容")
    text = clean_html(posts[0].get("cooked", ""))
    title = json_topic.get("title", "")

    data = load_data()
    for meeting in data.get("meetings", []):
        if str(meeting.get("id")) == str(meeting_id):
            resolutions = meeting.get("resolutions", [])
            if not (0 <= int(index) < len(resolutions)):
                raise KeyError("决议项不存在")
            date = meeting.get("date", "unknown")
            safe_date = re.sub(r'[\\/:*?"<>|]', '_', date)
            dir_path = ROOT / "meetings" / safe_date
            dir_path.mkdir(parents=True, exist_ok=True)
            filepath = dir_path / f"{slug}_{post_id}.md"
            filepath.write_text(
                f"# {title}\n\nURL: {url}\n\nDate: {date}\n\n{text}",
                encoding="utf-8")
            resolutions[int(index)]["talk_url"] = url
            resolutions[int(index)]["talk_file"] = str(filepath)
            save_data(data)
            return {"file": str(filepath), "title": title}
    raise KeyError("会议不存在")


# ---------------------------------------------------------------------------
# 回复措辞知识库（移植自桌面版 _update_tone_knowledge）
# ---------------------------------------------------------------------------

def ai_credentials() -> tuple[str, str, str]:
    """返回 (provider, api_key, model)，key 取自 .env。"""
    data = load_data()
    provider = (data.get("ai_provider") or "siliconflow").strip()
    env = load_env()
    if provider == "kimi":
        key = (env.get("SPARK_KIMI_API_KEY") or "").strip()
        model = (data.get("ai_model") or env.get("SPARK_KIMI_MODEL") or "moonshot-v1-8k").strip()
    else:
        provider = "siliconflow"
        key = (env.get("SPARK_AI_API_KEY") or "").strip()
        model = (data.get("ai_model") or env.get("SPARK_AI_MODEL") or "deepseek-ai/DeepSeek-V3").strip()
    return provider, key, model


def generate_tone_knowledge() -> str:
    """调用 AI 分析所有会议决议纪要（含主帖、关联帖内容），生成回复措辞知识库。"""
    meetings = load_data().get("meetings", [])
    if not meetings:
        raise ValueError("暂无会议纪要，无法生成知识库")
    provider, key, _model = ai_credentials()
    if not key:
        raise ValueError("未配置 API Key，请先在设置中配置 SPARK_AI_API_KEY / SPARK_KIMI_API_KEY")
    tracker = tracker_module()
    call_ai = getattr(tracker, "call_ai_api", None) if tracker else None
    if not call_ai:
        raise RuntimeError("无法加载本地工具模块的 AI 接口")

    all_lines = []
    for m in meetings:
        all_lines.append(f"## 会议: {m.get('title', '')} ({m.get('date', '')})")
        for r in m.get("resolutions", []):
            all_lines.append(f"项目: {r.get('project', '')} | 决议: {r.get('decision', '')} | 轮次: {r.get('round', '')}")
            all_lines.append(f"备注: {r.get('note', '')}")
            main_url = r.get("main_post_url", "")
            if main_url:
                main_text = _talk_content_from_url(main_url)
                if main_text:
                    all_lines.append(f"主帖内容摘要: {main_text}")
            talk_url = r.get("talk_url", "")
            talk_file = r.get("talk_file", "")
            talk_text = ""
            if talk_file and os.path.exists(talk_file):
                try:
                    talk_text = Path(talk_file).read_text(encoding="utf-8")[:1500]
                except Exception:
                    talk_text = ""
            elif talk_url:
                talk_text = _talk_content_from_url(talk_url)
            if talk_text:
                all_lines.append(f"关联帖内容摘要: {talk_text}")
            all_lines.append("")
        all_lines.append("")
    all_content = "\n".join(all_lines)
    if len(all_content) > 8000:
        all_content = all_content[:8000] + "\n\n[内容截断，仅展示前 8000 字]"

    prompt = f"""你是一位专业的委员会联络员语气分析师。

请根据以下所有委员会评审决议纪要（包含项目主帖内容、关联帖内容、备注等），深度总结并提炼出回复申请人时的语气、立场、口吻、内容范围等关键要素。

要求输出格式为结构化的知识库，包含以下维度：
1. 语气特征（如：专业、礼貌、鼓励、严谨、委婉、直接等）
2. 立场原则（如：中立客观、支持创新、审慎评估、结果导向等）
3. 口吻风格（如：正式/非正式、主动/被动、以委员会身份发言、个人化等）
4. 内容范围（如：必须包含的要素、可选的要素、应避免的内容等）
5. 特殊规则（如：通过/拒绝/待定时的措辞差异、预算相关表述、技术方案评估措辞等）
6. 各项目差异（如：不同项目类型是否需要不同措辞风格）

请尽量精炼，控制在 300-500 字以内，便于后续作为 Prompt 上下文直接使用。

所有决议纪要（含主帖与关联帖内容）:
{all_content}"""
    content, err = call_ai(provider, key, prompt, "deepseek-ai/DeepSeek-V4-Flash")
    if err or not content:
        raise RuntimeError(f"AI 分析失败: {err or '空返回'}")
    save_tone(content.strip())
    return content.strip()


# ---------------------------------------------------------------------------
# 上会项目（移植自桌面版 _refresh_meeting_items / _ai_summarize_meeting_items）
# ---------------------------------------------------------------------------

COMMITTEE_MEMBERS = {"zz_tovarishch", "xingtianchunyan", "yixiu.ckbfans.bit", "hanssen"}

_MEETING_STATUS_BUCKETS = ("in_progress", "pending", "submitted")
_MEETING_BUCKETS = (*_MEETING_STATUS_BUCKETS, "pre_review")
_MEETING_ITEMS: dict = {"items": {key: [] for key in _MEETING_BUCKETS}, "updated_at": ""}


def _parse_talk_time(value: str) -> dt.datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return dt.datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def meeting_items_refresh() -> dict:
    """刷新上会项目列表：获取帖子详情、判断是否需要上会。结果带时间戳缓存。"""
    cache = load_cache()
    classified = (cache or {}).get("classified") or {}
    all_posts = [(key, post) for key in _MEETING_STATUS_BUCKETS for post in classified.get(key, [])]
    spark = classified.get("spark_program") or {}
    with_status = {
        str(post.get("id")) for key in (*_MEETING_STATUS_BUCKETS, "rejection", "completion", "closure")
        for post in classified.get(key, [])
    }
    all_posts.extend(
        ("pre_review", post) for post in spark.get("pre_review", [])
        if str(post.get("id")) not in with_status
    )

    meeting_items: dict[str, list] = {key: [] for key in _MEETING_BUCKETS}

    for cat_key, post in all_posts:
        post_id = post.get("id")
        url = post.get("url", "")
        if not post_id or not url:
            continue
        try:
            posts_list = fetch_topic_posts(str(post_id))
        except Exception:
            continue
        if not posts_list:
            continue

        op_username = (posts_list[0].get("username") or "").lower()
        if not op_username:
            continue
        op_posts = [p for p in posts_list if (p.get("username") or "").lower() == op_username]
        if not op_posts:
            continue

        last_op_post = max(op_posts, key=lambda p: p.get("post_number", 0))
        last_op_post_number = last_op_post.get("post_number", 0)
        last_op_time = last_op_post.get("created_at", "")

        committee_after_op = False
        committee_last_reply_time = ""
        for p in posts_list:
            if p.get("post_number", 0) > last_op_post_number:
                author = (p.get("username") or "").lower()
                if author in COMMITTEE_MEMBERS:
                    committee_after_op = True
                    if not committee_last_reply_time or p.get("created_at", "") > committee_last_reply_time:
                        committee_last_reply_time = p.get("created_at", "")

        needs_meeting = False
        overdue_7d = False
        # 判定规则（按行天要求）：帖子最近一条回复在 7 天内、且作者是
        # zz_tovarishch / xingtianchunyan 之一 → 委员会已回复，不上会；
        # 否则保持原本「OP 最后一条之后没有委员会回复」的判断。
        now = dt.datetime.now()
        committee_replied_recent = False
        last_topic_post = max(posts_list, key=lambda p: p.get("post_number", 0))
        last_topic_time = _parse_talk_time(last_topic_post.get("created_at", ""))
        if last_topic_time and (now - last_topic_time).days < 7:
            if (last_topic_post.get("username") or "").lower() in {"zz_tovarishch", "xingtianchunyan"}:
                committee_replied_recent = True
        if not committee_replied_recent:
            if not committee_after_op:
                needs_meeting = True
            elif cat_key == "in_progress" and committee_last_reply_time:
                committee_time = _parse_talk_time(committee_last_reply_time)
                if committee_time and (now - committee_time).days > 7:
                    needs_meeting = True
                    overdue_7d = True

        if needs_meeting:
            latest_op_content = clean_html(last_op_post.get("cooked", ""))
            irrelevant_mark = ""
            if len(op_posts) > 1:
                op_post_numbers = sorted([p.get("post_number", 0) for p in op_posts])
                for i in range(len(op_post_numbers) - 1):
                    for p in posts_list:
                        pn = p.get("post_number", 0)
                        if op_post_numbers[i] < pn < op_post_numbers[i + 1]:
                            author = (p.get("username") or "").lower()
                            if author not in COMMITTEE_MEMBERS and author != op_username:
                                irrelevant_mark = "[无关] "
                                break
                    if irrelevant_mark:
                        break

            meeting_items[cat_key].append({
                "post_id": post_id,
                "title": post.get("title", ""),
                "author": post.get("original_poster_username") or post.get("author", ""),
                "url": url,
                "latest_op_content": latest_op_content[:300] if latest_op_content else "",
                "latest_op_floor": last_op_post_number,
                "irrelevant_mark": irrelevant_mark,
                "last_op_time": last_op_time,
                "overdue_7d": overdue_7d,
                "ai_summary": "",
            })

    for key in meeting_items:
        meeting_items[key].sort(key=lambda x: x.get("last_op_time", ""), reverse=False)

    _MEETING_ITEMS["items"] = meeting_items
    _MEETING_ITEMS["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    return dict(_MEETING_ITEMS)


def meeting_items_get(*, refresh_if_empty: bool = True) -> dict:
    """读取缓存的上会项目列表。"""
    if refresh_if_empty and not _MEETING_ITEMS.get("updated_at"):
        return meeting_items_refresh()
    return dict(_MEETING_ITEMS)


def meeting_items_summarize() -> dict:
    """对缓存中尚无 AI 总结的上会项目逐条生成一句话总结（≤30字）。"""
    items = _MEETING_ITEMS.get("items") or {}
    provider, key, model = ai_credentials()
    if not key:
        return {"summarized": 0, "error": "未配置 API Key"}
    tracker = tracker_module()
    call_ai = getattr(tracker, "call_ai_api", None) if tracker else None
    if not call_ai:
        return {"summarized": 0, "error": "无法加载本地工具模块的 AI 接口"}

    summarized = 0
    for cat_key in _MEETING_BUCKETS:
        for item in items.get(cat_key, []):
            if item.get("ai_summary"):
                continue
            content = item.get("latest_op_content", "")
            if not content:
                continue
            prompt = f"""请用一句话（不超过30个字）简要总结以下Spark Program项目帖子的最新回复内容：

{content[:500]}

只输出总结，不要其他内容。"""
            try:
                summary, err = call_ai(provider, key, prompt, model)
                if summary and not err:
                    item["ai_summary"] = summary.strip().strip('"').strip("'").strip()
                    summarized += 1
            except Exception:
                continue
    _MEETING_ITEMS["items"] = items
    return {"summarized": summarized, "items": dict(_MEETING_ITEMS["items"]), "updated_at": _MEETING_ITEMS["updated_at"]}


# ---------------------------------------------------------------------------
# 知识库浏览 / 索引重建
# ---------------------------------------------------------------------------

def knowledge_chunks(tag: str | None = None) -> list[dict]:
    """列出知识块（可按标签过滤），供前端浏览。"""
    tracker = tracker_module()
    if not tracker:
        return []
    chunks = tracker.load_knowledge_chunks() or []
    out = []
    for ch in chunks:
        tags = ch.get("tags") or []
        if tag and tag not in tags:
            continue
        content = ch.get("content") or ""
        out.append({
            "id": ch.get("id", ""),
            "file": ch.get("file", ""),
            "heading": ch.get("heading", ""),
            "tags": tags,
            "chars": ch.get("chars", len(content)),
            "preview": content[:300],
        })
    return out


def knowledge_chunk_content(chunk_id: str) -> dict:
    """按 id 读取单个知识块全文。"""
    tracker = tracker_module()
    if not tracker:
        raise RuntimeError("无法加载本地工具模块")
    for ch in tracker.load_knowledge_chunks() or []:
        if ch.get("id") == chunk_id:
            return {"id": ch.get("id"), "file": ch.get("file"), "heading": ch.get("heading"),
                    "tags": ch.get("tags") or [], "content": ch.get("content") or ""}
    raise KeyError("知识块不存在")


def knowledge_index() -> list[dict]:
    """标签 → 知识块数量 统计。"""
    counts: dict[str, int] = {}
    for ch in knowledge_chunks():
        for t in ch["tags"]:
            counts[t] = counts.get(t, 0) + 1
    return [{"tag": t, "count": n} for t, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


# ---------------------------------------------------------------------------
# 白名单批量操作 / AI 分类后的自动建任务
# ---------------------------------------------------------------------------

def add_whitelist(ids: list, target: str) -> dict:
    """批量把帖子加入白名单目标分组，并重放白名单到看板缓存。"""
    destinations = {"submitted", "pending", "in_progress", "rejection", "completion", "closure"}
    spark_targets = {"pre_review", "non_proposal", "official"}
    if target not in destinations | spark_targets:
        raise ValueError("不支持的白名单目标分组")
    data = load_data()
    whitelist = data.setdefault("board_whitelist", {})
    added = []
    for raw_id in ids:
        topic_id = str(raw_id)
        if whitelist.get(topic_id) != target:
            whitelist[topic_id] = target
            added.append(topic_id)
    save_data(data)
    board = load_cache()
    if board:
        apply_whitelist(board, whitelist)
        save_cache(board)
    return {"ok": True, "added": added, "whitelist": whitelist}


def auto_create_review_tasks(store) -> list[str]:
    """根据看板缓存中的 spark_program 分类结果自动创建【预审】/【删除标签】任务。"""
    cache = load_cache()
    classified = (cache or {}).get("classified") or {}
    spark = classified.get("spark_program") or {}
    specs = []
    for post in spark.get("pre_review", []):
        specs.append((f"【预审】{post.get('title', '未知帖子')}", "预审", post,
                      f"帖子: {post.get('url', '')}\n作者: {post.get('author', '')}\n仅带Spark-Program标签，需要预审反馈"))
    for post in spark.get("non_proposal", []):
        specs.append((f"【删除标签】{post.get('title', '未知帖子')}", "删除标签", post,
                      f"帖子: {post.get('url', '')}\n作者: {post.get('author', '')}\nAI判断为非提案，需删除Spark-Program标签"))
    added = []
    for title, task_type, post, note in specs:
        if store.query("SELECT 1 FROM tasks WHERE title = ?", (title,)):
            continue
        store.create_task({
            "title": title,
            "type": task_type,
            "project": post.get("title", ""),
            "deadline": "",
            "note": note,
            "link": post.get("url", ""),
            "done": False,
        })
        added.append(title)
    return added


def reset_characters() -> dict:
    """重置人物角色为桌面版默认（DEFAULT_CHARACTERS）。"""
    tracker = tracker_module()
    defaults = getattr(tracker, "DEFAULT_CHARACTERS", None)
    if not defaults:
        raise RuntimeError("无法加载默认人物角色")
    data = load_data()
    data["characters"] = [dict(c) for c in defaults]
    save_data(data)
    return {"ok": True, "characters": data["characters"]}
