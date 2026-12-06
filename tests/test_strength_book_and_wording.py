"""M15 acceptance 1 and 14.

1. Nothing of the book in the repository (D98): a list of the book's own terms, kept in the
   knowledge folder outside the repository, is searched for in every file Git would commit;
   the tests' made-up rules differ from the user's. Both are skipped where those files are
   absent, so the repository itself never holds the list.
14. Wording: no causal words and no words for the person's state, judgement labelled, and the
    footer on every card and session.
"""

from __future__ import annotations

import re
import subprocess
from datetime import date
from pathlib import Path

import pytest

from coach.config import REPO_ROOT, default_values
from coach.strength import texts
from coach.strength.card import card_text
from coach.strength.engine import count_text
from coach.strength.reports import review_text
from tests.strength_data import FIXTURE, rm_lift, session
from tests.test_recovery import CAUSAL
from tests.test_referee_rules import PERSON_STATE
from tests.test_strength_engine import BLOCK

TERMS_NAME = "book-terms.txt"


def data_dir() -> Path:
    try:
        from coach.config import load_settings

        return load_settings().data_dir
    except Exception:  # no config on this machine: the default place
        return Path(default_values()["data_dir"])


def committed_files() -> list[Path]:
    """Every file Git tracks or would add (ignored files excluded)."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [REPO_ROOT / line for line in out.splitlines() if line.strip()]


def terms(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def pattern(term: str) -> re.Pattern:
    left = r"\b" if re.match(r"\w", term) else ""
    right = r"\b" if re.search(r"\w$", term) else ""
    return re.compile(left + re.escape(term) + right, re.IGNORECASE)


def test_no_book_term_in_the_repository():
    path = data_dir() / "knowledge" / TERMS_NAME
    if not path.exists():
        pytest.skip(f"no list of the book's terms at {path}")
    found = terms(path)
    assert found, "the list of terms is empty"
    patterns = [(term, pattern(term)) for term in found]
    hits = []
    for file in committed_files():
        if not file.is_file() or file.stat().st_size > 5_000_000:
            continue
        data = file.read_bytes()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="ignore")
        hits += [f"{file.relative_to(REPO_ROOT)}: {term}" for term, p in patterns if p.search(text)]
    assert hits == [], "book terms in the repository (names only): " + "; ".join(hits)


def test_the_tests_rules_differ_from_yours():
    mine = data_dir() / "strength"
    if not (mine / "rules.toml").exists():
        pytest.skip(f"no rules file at {mine}")
    pairs = [("rules.toml", "rules.toml")] + [
        (f"tables/{p.name}", f"tables/{p.name}") for p in (FIXTURE / "tables").glob("*.csv")
    ]
    for ours, yours in pairs:
        theirs = mine / yours
        if theirs.exists():
            assert (FIXTURE / ours).read_text(encoding="utf-8") != theirs.read_text(
                encoding="utf-8"
            ), ours


# --- wording (acceptance 14) ------------------------------------------------------------------


def every_text() -> list[str]:
    found = [
        texts.FOOTER,
        texts.JUDGEMENT,
        texts.LEG_QUESTION,
        texts.LEG_YES,
        texts.HEAVY_PART,
        texts.WARM_UP_QUESTION,
        texts.NONE_TEXT,
        texts.NO_DAY_DOSE,
        texts.NO_PHASE_DAY,
        texts.NO_CHECK_IN,
        texts.NOT_SEEN,
        texts.NO_ESTIMATE,
        texts.FIRST_SESSIONS,
        *texts.RUNG_TEXTS,
        texts.floor_rest(1),
        texts.floor_rest(2),
        texts.floor_sessions(3, 7),
        texts.poor_part(2, 1),
        texts.reentry_reason(15, True),
        texts.stall_reason(3),
        texts.estimate_reason("made up"),
    ]
    found += [template.format(n=2, days=7, times=3, reps=4) for template in texts.CHANGES.values()]
    for key in ("X", "Y", "Z"):
        for rung in (None, 0, 1, 2, 3, 4):
            found.append(card_text(BLOCK, key, date(2026, 12, 1), rung, ["made up: 1"], []))
    done = [session(date(2026, 12, 1), rm_lift(rm=(4, "hard")), rm_lift(ended="pain"))]
    found.append(review_text(done, None, date(2026, 11, 30), date(2026, 12, 6), "middle", 2))
    return found


def test_no_causal_words_and_no_words_for_the_persons_state():
    for text in every_text():
        assert CAUSAL.search(text) is None, text
        assert PERSON_STATE.search(text) is None, text


def test_judgement_and_the_footer_on_every_card():
    for key in ("X", "Y", "Z"):
        for rung in (None, 0, 1, 2, 3, 4):
            text = card_text(BLOCK, key, date(2026, 12, 1), rung, [], [])
            assert text.endswith(texts.FOOTER) and texts.JUDGEMENT in text
    assert "judgement" in texts.JUDGEMENT and "Not medical advice" in texts.FOOTER
    assert BLOCK["texts"]["footer"] == texts.FOOTER  # the phone shows it on every session
    assert all("judgement" in t for t in (texts.floor_rest(1), texts.floor_sessions(3, 7)))


def test_counts_of_one_read_in_the_singular():
    assert count_text(1, "set", "sets") == "1 set" and count_text(2, "set", "sets") == "2 sets"
    for key in ("X", "Y", "Z"):
        for rung in (None, 0, 1, 2, 3, 4):
            text = card_text(BLOCK, key, date(2026, 12, 1), rung, [], [])
            assert re.search(r"1 (sets|reps|follow-ups)", text) is None, text
    # At the floor a tier-3 lift does one set, and the card says so.
    assert "1 set of" in card_text(BLOCK, "X", date(2026, 12, 1), 4, [], [])
