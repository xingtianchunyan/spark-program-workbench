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
        "display_name": "📋 xingtianchunyan（预审联络员）",
        "description": "联络员风格，详细、结构化、礼貌、鼓励性。预审反馈分点列出，注重引导。",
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
- 即使拒绝也会先肯定价值，语气温暖但坚定。""",
    },
    _profile("Hanssen", "Hanssen（技术评审）",
             "核对技术边界、互操作、可复现性和可用的演示流程。"),
    _profile("yixiu.ckbfans.bit", "yixiu.ckbfans.bit（生态与社区）",
             "围绕使用者、参与路径和维护成本组织事实与意见。"),
]

# Match the shipped profiles exactly so users keep their own edits.
_LEGACY_CONTENT = {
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
        else:
            profile = {**default, **current, "id": default["id"]}
        characters.append(profile)
    return characters + list(stored.values())


def prompt_style(profile: dict | None) -> str:
    content = str((profile or {}).get("content") or "").strip()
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
