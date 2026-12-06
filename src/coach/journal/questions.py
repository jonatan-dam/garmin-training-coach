"""Journal questions, loaded from ``questions.json`` (shared with the phone app in journal_app/).

Validation mirrors the Worker's, so entries pulled from the app are re-checked locally. An entry is
checked against the form of its own `questions_version`: a field added later (`since_version`)
is neither required in nor allowed by an older entry, so older entries stay valid.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

QUESTIONS_PATH = Path(__file__).with_name("questions.json")
KINDS = ("morning", "session")  # the kinds with a form of questions
# Every entry kind: a strength session (M15, D103) is a log of sets, not a form, and has its own
# checks (coach.strength.log; journal_app/src/strength_entry.js).
ENTRY_KINDS = (*KINDS, "strength")


@cache
def load_questions() -> dict:
    return json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))


def current_version() -> int:
    return load_questions()["version"]


def fields(kind: str, version: int | None = None) -> list[dict]:
    """The form's fields; with a version, only those that version has."""
    every = load_questions()["forms"][kind]["fields"]
    if version is None:
        return every
    return [f for f in every if f.get("since_version", 1) <= version]


def validate_answers(kind: str, answers: object, version: int | None = None) -> list[str]:
    """Problems with an entry's answers, against the form of `version` (default: the current
    one); an empty list means valid."""
    if kind == "strength":
        from coach.strength.log import validate_answers as validate_strength

        return validate_strength(answers)
    if kind not in KINDS:
        return [f"unknown kind {kind!r}"]
    if not isinstance(answers, dict):
        return ["answers is not an object"]
    spec = {f["id"]: f for f in fields(kind, version or current_version())}
    problems = [f"unknown field {key!r}" for key in sorted(set(answers) - set(spec))]
    for field_id, field in spec.items():
        value = answers.get(field_id)
        if value is None or value == "":
            if field["required"]:
                problems.append(f"{field_id}: required")
            continue
        if field["type"] == "scale":
            in_range = (
                isinstance(value, int)
                and not isinstance(value, bool)
                and field["min"] <= value <= field["max"]
            )
            if not in_range:
                problems.append(f"{field_id}: not an integer {field['min']}–{field['max']}")
        elif field["type"] == "choice":
            if value not in {o["code"] for o in field["options"]}:
                problems.append(f"{field_id}: not one of the options")
        elif field["type"] == "text":
            if not isinstance(value, str) or len(value) > field["max_length"]:
                problems.append(f"{field_id}: not text of at most {field['max_length']} characters")
    return problems
