"""Public reply precedents organized by the actual posting account."""

from __future__ import annotations

import json
from pathlib import Path

from . import drafting_characters, draft_templates


AUTO_TEMPLATE = "__role_auto__"
_LIBRARY_PATH = Path(__file__).with_name("personas") / "reply_templates.json"


def library() -> dict:
    templates = {}
    for case in json.loads(_LIBRARY_PATH.read_text(encoding="utf-8")):
        key = f"角色 · {case['author']} · {case['title']}"
        kind = case.get("kind", "reply")
        language = case.get("language", "en")
        sections = dict(case["sections"])
        if kind != "report":
            signer = drafting_characters.identity(case["author"])
            reference = draft_templates.LIAISON_SIGNATURE if case.get("committee") else ""
            sections["closing"] = drafting_characters.reply_signature(signer, language, reference, kind)
        templates[key] = {
            "desc": case["description"], "template": case["example"], "source_text": case["example"],
            "structure": {"kind": kind, "opening": language, "knowledge": "auto",
                          "ending_language": language, "sections": sections},
            "role_template": {field: case[field] for field in ("author", "title", "matter", "outcomes", "sources")},
        }
    return templates


def match(templates: dict, author: str, basis: dict, kind: str = "reply") -> str:
    subjects = basis["request"]["ids"]
    outcome = basis["conclusion"]["id"]
    if len(subjects) != 1 or subjects[0] == "unknown":
        return ""
    if (subjects[0] == "application" and basis["request"].get("floor")
            and basis["project_stage"]["id"] in {"in_progress", "completion", "closure"}):
        return ""
    for key, template in templates.items():
        case = template.get("role_template")
        if (case and case["author"] == author and template["structure"]["kind"] == kind
                and subjects[0] == case["matter"] and outcome in case["outcomes"]):
            return key
    return ""
