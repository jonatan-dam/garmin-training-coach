"""The card (M15 scope 7, option 1): a session to run yourself, as text and as a page for printing.

For each lift it lists the warm-up, the weight, the RM's target reps and letter, the follow-ups
by the RM's letter (kind, reps per set, goal and cap), and the rest; for tier 3, the sets and
their range. Above them the session's rung and its reasons, below them the in-session rules in
the rules file's own words. The caps print on the card and hold for the plan (D101).
"""

from __future__ import annotations

import html
from datetime import date

from coach.strength import texts
from coach.strength.engine import (
    ALLOWED_BY_RUNG,
    count_text,
    for_day,
    letter_target,
    tier3_sets,
)


def _reps(reps: int | None) -> str:
    return f"{reps} rep{'' if reps == 1 else 's'}"


def _minutes(seconds: int) -> str:
    if seconds % 60 == 0:
        return f"{seconds // 60}"
    return f"{seconds / 60:.1f}".rstrip("0").rstrip(".")


def rest_text(rest: list[int]) -> str:
    low, high = rest
    if high < 120:
        return f"{low}–{high} s"
    return f"{_minutes(low)}–{_minutes(high)} min"


def _labels(block: dict) -> tuple[dict, dict]:
    letters = {item["letter"]: item["label"] for item in block["letters"]}
    kinds = {item["kind"]: item["label"] for item in block["context"]["kinds"]}
    return letters, kinds


def _warm(lift: dict) -> str:
    if not lift.get("warmup"):
        return "Warm-up: as you like" if lift["tier"] == 3 else "Warm-up: none planned"
    return "Warm-up: " + ", ".join(f"{kg:g}×{reps}" for kg, reps in lift["warmup"])


def lift_lines(lift: dict, rung: int | None, block: dict) -> list[str]:
    """One lift on the card, at the session's rung (None: the rung is not known yet)."""
    letters, kinds = _labels(block)
    weight = texts.kg_text(lift.get("kg"), lift.get("added_load", False))
    shown_rung = 0 if rung is None else rung
    lines = []
    if lift["tier"] == 3:
        sets = tier3_sets(lift["sets"], shown_rung)
        letter = letters[letter_target(lift["letter"], shown_rung)]
        low, high = lift["range"]
        lines.append(
            f"{lift['lift']} (tier 3): {weight}, {count_text(sets, 'set', 'sets')} of "
            f"{low}–{high} reps at {letter}; "
            f"the first set aims at {high}. Below {low}: the next set lighter; above {high}: "
            "heavier."
        )
        lines.append(f"  {_warm(lift)} · rest {rest_text(lift['rest'])}")
    else:
        target = letters[letter_target(lift["letter"], shown_rung)]
        lines.append(f"{lift['lift']} (tier {lift['tier']}): {weight}")
        lines.append(f"  {_warm(lift)}")
        if shown_rung <= 2:
            lines.append(
                f"  RM: {_reps(lift['reps'])} at {target}, rest {rest_text(lift['rm_rest'])}"
            )
            parts = []
            for branch in lift["branches"]:
                cap = branch["goal"] if shown_rung >= 2 else branch["cap"]
                parts.append(
                    f"{letters[branch['letter']]}: {kinds[branch['kind']]}, "
                    f"{_reps(branch['reps'])}, goal {branch['goal']}, at most {cap}"
                )
            lines.append("  Then, by the RM's letter: " + "; ".join(parts))
        else:
            branch = next(b for b in lift["branches"] if b["letter"] == lift["letter"])
            goal = max(1, branch["goal"] // 2) if shown_rung == 3 else 1
            lines.append(
                f"  No RM: {goal} × {_reps(branch['reps'])} of {kinds[branch['kind']]} at "
                f"{letters['easy']}"
            )
        lines.append(f"  Rest between follow-ups {rest_text(lift['rest'])}")
    if lift.get("lower") and rung is None:
        lines.append("  If yes to the leg question: one set at the easy letter.")
    for reason in lift.get("reasons") or []:
        lines.append(f"  ({reason})")
    return lines


def session_lines(
    block: dict, session_key: str, day: date, rung: int | None, parts: list[str], info: list[str]
) -> list[str]:
    session = next(s for s in block["sessions"] if s["session"] == session_key)
    lifts = for_day([block["lifts"][i] for i in session["lifts"]], day.isoformat())
    letters, _ = _labels(block)
    lines = [texts.rung_line(session_key, rung, parts) + f" · {texts.day_text(day)}"]
    if rung is not None:
        lines.append(f"Rung {rung}: {block['texts']['rungs'][rung]}.")
        lines.append(f"Hardest letter allowed today: {letters[ALLOWED_BY_RUNG[rung]]}.")
    lines.extend(info)
    lines.append("")
    if rung is not None:
        if any(lift.get("lower") for lift in lifts):
            lines.append(f"{block['texts']['leg_question']} Yes: lower-body lifts at the floor.")
        for lift in lifts:
            lines.extend(lift_lines(lift, rung, block))
    lines.append("")
    lines.append(block["texts"]["card_title"])
    lines.extend(f"- {rule}" for rule in block["texts"]["card_rules"])
    lines.append("")
    lines.append(block["texts"]["judgement"])
    lines.append(block["texts"]["footer"])
    return lines


def card_text(block: dict, session_key: str, day: date, rung, parts, info) -> str:
    return "\n".join(session_lines(block, session_key, day, rung, parts, info))


_STYLE = """
body { font: 11pt/1.35 system-ui, sans-serif; margin: 1.5cm; color: #111; background: #fff; }
h1 { font-size: 15pt; margin: 0 0 .4em; }
p { margin: .15em 0; }
.lift { margin-top: .5em; font-weight: 600; }
.small { font-size: 9.5pt; color: #333; }
ul { margin: .3em 0 .3em 1.2em; padding: 0; }
@media print { body { margin: 1cm; } }
"""


def card_html(block: dict, session_key: str, day: date, rung, parts, info) -> str:
    """The card as a self-contained page for printing: no scripts, no outside files."""
    lines = session_lines(block, session_key, day, rung, parts, info)
    body = [f"<h1>{html.escape(lines[0])}</h1>"]
    in_rules = False
    for line in lines[1:]:
        if not line:
            if in_rules:
                body.append("</ul>")
                in_rules = False
            continue
        text = html.escape(line)
        if line.startswith("- "):
            if not in_rules:
                body.append("<ul>")
                in_rules = True
            body.append(f"<li>{html.escape(line[2:])}</li>")
        elif line.startswith("  "):
            body.append(f'<p class="small">{text.strip()}</p>')
        elif "(tier " in line:
            body.append(f'<p class="lift">{text}</p>')
        else:
            body.append(f"<p>{text}</p>")
    if in_rules:
        body.append("</ul>")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>Strength card, session {html.escape(session_key)}</title>"
        f"<style>{_STYLE}</style></head><body>\n" + "\n".join(body) + "\n</body></html>\n"
    )
