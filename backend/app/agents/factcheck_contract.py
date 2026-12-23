"""The model judges text. Only Python resolves references and publication policy."""

import json
import os
import re

from backend.app.agents.evidence_quality import incomplete_line


VERDICTS = ("SUPPORTED", "CONTRADICTED", "INSUFFICIENT")
TECHNICAL = {"CLAIM_ID_MISMATCH", "INVALID_RESPONSE", "LLM_TIMEOUT", "LLM_UNAVAILABLE", "SOURCE_MISSING"}


def factcheck_mode():
    return "balanced" if os.getenv("FACTCHECK_MODE", "balanced").strip().lower() == "balanced" else "strict"


def verdict_tool(count):
    return {
        "name": "submit_verdicts",
        "description": "Return one independent verdict for each numbered claim.",
        "parameters": {
            "type": "object", "required": ["verdicts"], "additionalProperties": False,
            "properties": {"verdicts": {
                "type": "array", "items": {
                    "type": "object", "required": ["id", "verdict"], "additionalProperties": False,
                    "properties": {
                        "id": {"type": "integer", "enum": list(range(1, count + 1))},
                        "verdict": {"type": "string", "enum": list(VERDICTS)},
                    },
                },
            }},
        },
    }


def decode(reply, count):
    """Match only exact integer keys. Isolate a malformed or duplicate row."""
    invalid = ["INVALID_RESPONSE"] * count
    if reply.tool_call:
        if reply.tool_call.name != "submit_verdicts":
            return invalid
        data = reply.tool_call.arguments
    else:
        data = reply.content
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return invalid
    if not isinstance(data, dict) or set(data) != {"verdicts"} or not isinstance(data["verdicts"], list):
        return invalid
    rows = {}
    malformed = False
    for row in data["verdicts"]:
        if not isinstance(row, dict) or type(row.get("id")) is not int:
            malformed = True
            continue
        key = row["id"]
        if not 1 <= key <= count:
            continue
        # A conflicting duplicate must never reactivate a rejected claim.
        pair = (row.get("verdict"), rows.get(key))
        if "CONTRADICTED" in pair:
            rows[key] = "CONTRADICTED"
        elif "INSUFFICIENT" in pair:
            rows[key] = "INSUFFICIENT"
        elif key in rows:
            rows[key] = "CLAIM_ID_MISMATCH"
        elif set(row) != {"id", "verdict"} or row["verdict"] not in VERDICTS:
            rows[key] = "INVALID_RESPONSE"
        else:
            rows[key] = row["verdict"]
    missing = "INVALID_RESPONSE" if malformed or not data["verdicts"] else "CLAIM_ID_MISMATCH"
    return [rows.get(key, missing) for key in range(1, count + 1)]


def terms(text):
    """Rank nearby passages by names, word stems and quantities, without deciding truth."""
    return {word.replace(",", ".") if word[0].isdigit() else word[:5]
            for word in re.findall(r"[^\W\d_]{4,}|\d+(?:[.,]\d+)?", text.casefold().replace("ё", "е"))
            if word not in {"года", "году", "песня", "песни", "также", "была", "были", "группы", "после"}}


def related_materials(text, rows):
    words = terms(text)
    ranked = []
    for row in rows:
        lines = [line for line in row["fragment"].splitlines() if line.strip() and not incomplete_line(line)]
        if not lines:
            continue
        def score(line):
            shared = words & terms(line)
            return sum(2 if token[0].isdigit() else 1 for token in shared)
        ordered = sorted(lines, key=score, reverse=True)
        ranked.append((score(ordered[0]), row["evidence_id"], ordered[0]))
    ranked.sort(key=lambda entry: -entry[0])
    if not ranked:
        return []
    # Keep an alternative for translation or complementary details, never a whole unrelated list.
    best = ranked[0][0]
    return [entry for entry in ranked[:2] if entry[0] == best or entry[0] >= max(2, best * .75)]
