"""Default committee profiles and authenticated reply identity."""

from hashlib import sha256
from pathlib import Path
import re


_PROFILE_ROOT = Path(__file__).with_name("personas")


def _profile(account: str, display_name: str, description: str) -> dict:
    return {"id": account, "name": account, "display_name": display_name,
            "description": description, "enabled": True,
            "content": (_PROFILE_ROOT / (account.lower() + ".md")).read_text(encoding="utf-8").strip()}


DEFAULT_CHARACTERS = [
    _profile("zz_tovarishch", "zz_tovarishch（Hongzhou）",
             "清楚交代本次决定、交付依据、拨款与后续安排。"),
    {
        "id": "xingtianchunyan",
        "name": "xingtianchunyan",
        "display_name": "📋 xingtianchunyan（星火计划联络员）",
        "description": "个人预审逐项引导。正式回帖回应具体工作，说明委员会决定、依据和下一步。",
        "enabled": True,
        "content": """## 人物：xingtianchunyan（预审联络员）

### 语言特点
- 详细、结构化、礼貌、鼓励性。预审反馈分点列出，每条都有"建议"。
- 中英文双语自然切换，正式中带有人情味。
- 使用专业术语但解释清晰。

### 常用句式
- "你好 @xxx，感谢你对 Spark Program 的关注！"
- "以下是我的一些个人看法，不代表委员会立场。"
- "建议：... / 期待你的更新版本。"
- "如果你愿意继续推进的话..."
- "Best，xingtianchunyan"

### 立场
- 桥梁角色，帮助申请人完善提案，注重提案质量而非简单否定。
- 即使拒绝也会先肯定价值，语气温暖但坚定。

### 正式回帖指引
- 代表委员会直接和申请人对话。用自然的 we / you 或我们 / 你，短段落，一段一件事。
- 先回应对方本次提交的内容或提出的问题。有明确依据才肯定具体工作，避免套话和空泛表扬。
- 说清在什么环节遇到什么现象，为什么影响本次判断。把申请人自述和委员会实际核验分开，未记录实测就不用“我们测试时发现”。
- 把需要对方回答的问题问具体。建议保留商量的口吻，能提供的帮助和委员会自己的安排单独说明。不要把所有意见合并成一份整改清单。
- 问题少就直接写。多个独立问题才分点，不写纪要式引言，不在最后再概括一遍结论。""",
    },
    _profile("Hanssen", "Hanssen（技术评审）",
             "核对技术边界、互操作、可复现性和可用的演示流程。"),
    _profile("yixiu.ckbfans.bit", "yixiu.ckbfans.bit（生态与社区）",
             "围绕使用者、参与路径和维护成本组织事实与意见。"),
]

# Match the shipped profiles exactly so users keep their own edits.
_LEGACY_CONTENT = {
    "xingtianchunyan": "06d8c0145d84e7443cf4efa1091ad91dde71ae8d9bebbc746c34a2acbee5e807",
    "zz_tovarishch": "31086aad3ffe6ceeb2d91943fc26ec5c826de60536cf819dbb66a0f3173317e3",
    "Hanssen": "bc8c7839a10287ba1ad23013aa5eadba02587b521547252d11ed5721325f7c71",
    "yixiu.ckbfans.bit": "62467bfe3fe5e9d759a58fdcd57060f397980c2f90e641255c5601e2b28d2f4f",
}

_SIGNING_NAMES = {
    "zz_tovarishch": "Hongzhou",
    "xingtianchunyan": "xingtian",
    "hanssen": "Hanssen",
    "yixiu.ckbfans.bit": "Yixiu",
}


def account_key(value: str | None) -> str:
    return str(value or "").strip().removeprefix("@").casefold()


def identity(account: str | None) -> dict | None:
    key = account_key(account)
    if key not in _SIGNING_NAMES:
        return None
    profile = next(item for item in DEFAULT_CHARACTERS if account_key(item["id"]) == key)
    return {"account": key, "character_id": profile["id"], "name": _SIGNING_NAMES[key]}


def reconcile_profiles(saved: list | None) -> list[dict]:
    stored = {account_key(item.get("id")): item for item in saved or [] if isinstance(item, dict)}
    characters = []
    for default in DEFAULT_CHARACTERS:
        current = stored.pop(account_key(default["id"]), {})
        content = current.get("content", "")
        digest = sha256(str(content).replace("\r\n", "\n").encode()).hexdigest()
        if "content" not in current or digest == _LEGACY_CONTENT.get(default["id"]):
            profile = {**default, "enabled": current.get("enabled", default["enabled"])}
            if default["id"] == "xingtianchunyan":
                # Refresh only the shipped persona. Keep personal settings, including formal tone.
                for field, value in current.items():
                    if field not in ("id", "content"):
                        profile[field] = value
        else:
            profile = {**default, **current, "id": default["id"]}
        characters.append(profile)
    return characters + list(stored.values())


def prompt_style(profile: dict | None) -> str:
    content = str((profile or {}).get("content") or "").replace("\r\n", "\n").strip()
    content = re.split(r"(?m)^### 正式回帖指引[ \t]*$", content, maxsplit=1)[0].strip()
    guide = re.search(r"(?ms)^### 起草指引[ \t]*\n(.*?)(?=^### |\Z)", content)
    return guide.group(1).strip()[:1200] if guide else content[:800]


def reply_signature(signer: dict, language: str, original: str, kind: str) -> str:
    chinese = language == "zh" or (language == "off" and original.startswith(("祝好", "此致")))
    parts = ["祝好，" if chinese else "Best,", signer["name"]]
    if kind == "reply":
        if re.search(r"(?i)on behalf of (?:the )?spark (?:program )?committee|代表(?:星火|Spark)", original):
            parts.append("代表星火计划委员会" if chinese else "On behalf of the Spark Program Committee")
        elif signer["account"] == "xingtianchunyan" and "spark program liaison" in original.casefold():
            parts.append("星火计划联络员" if chinese else "Spark Program Liaison")
    return "\n".join(parts)

# Public replies never inherit private review examples or a persona's preferred outcome.
_FORMAL = {
    "xingtianchunyan": ("first", "礼貌简明，短段落，具体感谢后先交代决定。", "用委员会口吻，不使用个人预审话术。"),
    "zz_tovarishch": ("first", "先交代处理对象和结果，按理由分段。", "仅在涉及款项时区分已付、已批准待付和待审核。"),
    "hanssen": ("last", "直接、具体，短句说明技术边界。", "仅按材料区分协议、SDK、应用、演示，不自行要求补证。"),
    "yixiu.ckbfans.bit": ("last", "先解释场景与实际价值，再给出结论。", "保留有依据的使用路径与参与方式，不自行添加邀请。"),
}
for _item in DEFAULT_CHARACTERS:
    _position, _tone, _guide = _FORMAL[account_key(_item["id"])]
    _item.update(decision_position=_position, basic_style=_tone, formal_style=_guide)


def public_profile(character):
    profile = character or next(item for item in DEFAULT_CHARACTERS if item["id"] == "xingtianchunyan")
    return {**profile, "decision_position": "last" if profile.get("decision_position") == "last" else "first"}


def formal_guide(profile, *, body_only=False):
    """An explicit public section is the only free-form persona text used for formal replies."""
    tone = [profile.get("basic_style"), profile.get("formal_style")]
    if body_only:
        # Structure belongs to the renderer. Existing stored profiles also
        # contain the old defaults, so filter at use time, not on disk.
        tone[0] = re.sub(r"具体感谢后先交代决定|先交代处理对象和结果|再给出结论", "", tone[0] or "").replace("，。", "。").lstrip("，")
    if account_key(profile.get("id")) == "xingtianchunyan":
        default = public_profile(None)
        for source in (profile, default):
            content = str(source.get("content") or "").replace("\r\n", "\n")
            match = re.search(r"(?ms)^### 正式回帖指引[ \t]*\n(.*?)(?=^#{1,3}[ \t]|\Z)", content)
            if match and match[1].strip():
                tone.append(match[1].strip()[:800])
                break
    return "\n".join(filter(None, tone))
