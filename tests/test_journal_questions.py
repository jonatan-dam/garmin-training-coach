"""questions.json must match docs/journal.md exactly: same fields, order, required flags, and
scale/option wording."""

import re

import pytest

from coach.config import REPO_ROOT
from coach.journal.questions import KINDS, fields, load_questions, validate_answers

SECTIONS = {"morning": "## Morning check-in", "session": "## Post-session entry"}


def spec_rows(kind: str) -> list[tuple[str, str, str]]:
    """(field id, required/optional, scale cell) rows of a section's table in journal.md."""
    text = (REPO_ROOT / "docs" / "journal.md").read_text(encoding="utf-8")
    section = text.split(SECTIONS[kind], 1)[1].split("\n## ", 1)[0]
    rows = []
    for line in section.splitlines():
        match = re.fullmatch(r"\| `(\w+)` \| (required|optional) \| (.*) \|", line.strip())
        if match:
            rows.append(match.groups())
    return rows


@pytest.mark.parametrize("kind", KINDS)
def test_fields_match_spec_table(kind):
    rows = spec_rows(kind)
    assert rows, "spec table not found"
    actual = [
        (f["id"], "required" if f["required"] else "optional", f["spec"]) for f in fields(kind)
    ]
    assert actual == rows


@pytest.mark.parametrize("kind", KINDS)
def test_structured_values_agree_with_spec_text(kind):
    for f in fields(kind):
        if f["type"] == "scale":
            assert f"{f['min']}–{f['max']}" in f["spec"], f["id"]
            for value, text in f["anchors"].items():
                assert f"{value} = {text}" in f["spec"], (f["id"], value)
                assert f["min"] <= int(value) <= f["max"]
        elif f["type"] == "choice":
            assert " / ".join(o["text"] for o in f["options"]) in f["spec"], f["id"]
            codes = [o["code"] for o in f["options"]]
            assert len(set(codes)) == len(codes)
        else:
            assert f["type"] == "text" and f["max_length"] > 0


def test_version_is_set():
    assert load_questions()["version"] == 3


def test_fields_added_later_say_since_when():
    """A field added after logging started carries `since_version` (never above the current
    version); every field of version 1 has none, so the original form is unchanged."""
    version = load_questions()["version"]
    added = {f["id"]: f["since_version"] for f in fields("morning") if "since_version" in f}
    assert added == {"yesterday_training": 2, "yesterday_vs_card": 3}
    assert all(1 < v <= version for v in added.values())
    every = [f["id"] for f in fields("morning")]
    assert [f["id"] for f in fields("morning", 1)] == [i for i in every if i not in added]
    assert [f["id"] for f in fields("morning", 2)] == [i for i in every if i != "yesterday_vs_card"]


def test_compared_with_the_card_follows_how_yesterday_felt():
    """M12's note, section 2: right after `yesterday_training`, required from version 3."""
    every = [f["id"] for f in fields("morning")]
    assert every.index("yesterday_vs_card") == every.index("yesterday_training") + 1
    field = next(f for f in fields("morning") if f["id"] == "yesterday_vs_card")
    assert field["required"] is True and field["type"] == "choice"


def note_question_row() -> tuple[str, list[tuple[str, str]]]:
    """The label and (code, text) options of the question's row in M12's note, section 2."""
    text = (REPO_ROOT / "docs" / "preregistration" / "m12.md").read_text(encoding="utf-8")
    section = text.split("## 2. The new check-in question", 1)[1].split("\n## ", 1)[0]
    row = next(line for line in section.splitlines() if line.startswith("| `yesterday_vs_card`"))
    _, label, options = (cell.strip() for cell in row.strip().strip("|").split("|"))
    pairs = [re.fullmatch(r"`(\w+)`: (.+)", part.strip()).groups() for part in options.split(";")]
    return label, pairs


def test_compared_with_the_card_matches_the_note_word_for_word():
    field = next(f for f in fields("morning") if f["id"] == "yesterday_vs_card")
    label, options = note_question_row()
    assert field["label"] == label == "Yesterday's training, compared with the card"
    assert [(o["code"], o["text"]) for o in field["options"]] == options
    assert [code for code, _ in options] == ["as_said", "more", "less", "not_seen"]
    note = (REPO_ROOT / "docs" / "preregistration" / "m12.md").read_text(encoding="utf-8")
    assert f'"{field["spec"]}"' in note  # the `spec` sentence, verbatim


def valid_morning(**changes):
    answers = {
        "recovery": 6,
        "sleep_quality": 3,
        "fatigue": 2,
        "soreness": 1,
        "stress": 3,
        "yesterday_training": "about_right",
        "yesterday_vs_card": "as_said",
        "illness": "none",
        "injury_running": "none",
        "injury_strength": "niggle",
        "saw_garmin_first": "no",
    }
    answers.update(changes)
    return answers


def version_2_morning(**changes):
    answers = valid_morning(**changes)
    answers.pop("yesterday_vs_card", None)
    return answers


def version_1_morning(**changes):
    answers = version_2_morning(**changes)
    answers.pop("yesterday_training", None)
    return answers


def test_older_entries_stay_valid_without_the_new_question():
    assert validate_answers("morning", version_1_morning(), 1) == []
    assert validate_answers("morning", version_1_morning()) == [
        "yesterday_training: required",
        "yesterday_vs_card: required",
    ]
    with_new = version_2_morning(yesterday_training="too_much")
    assert validate_answers("morning", with_new, 1) == ["unknown field 'yesterday_training'"]
    assert validate_answers("morning", with_new, 2) == []


def test_version_2_entries_stay_valid_without_compared_with_the_card():
    """An entry queued on the phone before the version 3 deploy is still accepted."""
    assert validate_answers("morning", version_2_morning(), 2) == []
    assert validate_answers("morning", version_2_morning()) == ["yesterday_vs_card: required"]
    with_new = valid_morning(yesterday_vs_card="less")
    assert validate_answers("morning", with_new, 2) == ["unknown field 'yesterday_vs_card'"]
    assert validate_answers("morning", with_new, 3) == []


@pytest.mark.parametrize("code", ["too_light", "about_right", "too_much", "no_training"])
def test_new_question_takes_its_four_options(code):
    assert validate_answers("morning", valid_morning(yesterday_training=code)) == []
    assert validate_answers("morning", valid_morning(yesterday_training="fine")) == [
        "yesterday_training: not one of the options"
    ]


@pytest.mark.parametrize("code", ["as_said", "more", "less", "not_seen"])
def test_compared_with_the_card_takes_its_four_options(code):
    assert validate_answers("morning", valid_morning(yesterday_vs_card=code)) == []
    assert validate_answers("morning", valid_morning(yesterday_vs_card="As it said")) == [
        "yesterday_vs_card: not one of the options"
    ]
    assert validate_answers("morning", valid_morning(yesterday_vs_card=None)) == [
        "yesterday_vs_card: required"
    ]


def test_valid_answers_pass():
    assert validate_answers("morning", valid_morning()) == []
    assert validate_answers("morning", valid_morning(notes="travel", pain_location=None)) == []
    assert validate_answers("session", {"sport": "run", "session_rpe": 0, "performance": 3}) == []


@pytest.mark.parametrize(
    "answers, problem",
    [
        (valid_morning(recovery=11), "recovery: not an integer 0–10"),
        (valid_morning(recovery=True), "recovery: not an integer 0–10"),
        (valid_morning(recovery="5"), "recovery: not an integer 0–10"),
        (valid_morning(fatigue=0), "fatigue: not an integer 1–5"),
        (valid_morning(illness="None"), "illness: not one of the options"),
        (valid_morning(soreness=None), "soreness: required"),
        (valid_morning(extra=1), "unknown field 'extra'"),
        (valid_morning(notes="x" * 2001), "notes: not text of at most 2000 characters"),
    ],
)
def test_invalid_answers_are_reported(answers, problem):
    assert problem in validate_answers("morning", answers)


def test_unknown_kind():
    assert validate_answers("evening", {}) == ["unknown kind 'evening'"]
