"""`coach strength replay` and `coach strength review` (M15 scope 9, D105).

The replay recomputes each stored plan from its stored inputs (the lifts and the log up to its
time) and its own rules copy, with its settings plus any `--set` changes, and lists the
prescriptions that would differ. With unchanged settings it reproduces every stored plan. It
shows where the plans would have differed given what you lifted, not what you would have lifted.

The review describes a period and claims no causes.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

import pandas as pd

from coach.strength.log import SessionDone
from coach.strength.planner import PLANNER_VERSION, lift_harder, make_plans, poor_session, rm_letter
from coach.strength.rules_file import Lift, check_files, letter_index
from coach.strength.settings import StrengthSettings, with_changes
from coach.strength.store import StrengthStore
from coach.strength.texts import day_text

COMPARED = ("kg", "reps", "letter", "sets", "range")


def _key(lift: dict) -> dict:
    out = {name: lift.get(name) for name in COMPARED}
    out["branches"] = [
        (b["letter"], b["kind"], b["reps"], b["goal"], b["cap"]) for b in lift.get("branches") or []
    ]
    return out


def _direction(old: dict, new: dict) -> str:
    """Lighter, heavier or mixed: weight first, then reps, then the follow-ups' goal and cap."""
    signs = []
    for name in ("kg", "reps", "sets"):
        a, b = old.get(name), new.get(name)
        if a is not None and b is not None and a != b:
            signs.append(1 if b > a else -1)
    if old.get("letter") and new.get("letter") and old["letter"] != new["letter"]:
        signs.append(1 if letter_index(new["letter"]) > letter_index(old["letter"]) else -1)
    for a, b in zip(old["branches"], new["branches"], strict=False):
        if a[3:] != b[3:]:
            signs.append(1 if sum(b[3:]) > sum(a[3:]) else -1)
    if not signs:
        return "mixed"
    if all(s > 0 for s in signs):
        return "heavier"
    if all(s < 0 for s in signs):
        return "lighter"
    return "mixed"


def _describe(old: dict, new: dict) -> str:
    parts = []
    for name in ("kg", "reps", "letter", "sets"):
        if old.get(name) != new.get(name):
            parts.append(f"{name} {old.get(name)} → {new.get(name)}")
    if old["branches"] != new["branches"]:
        parts.append(
            "follow-ups "
            + ", ".join(
                f"{a[0]} {a[3]}/{a[4]} → {b[3]}/{b[4]}"
                for a, b in zip(old["branches"], new["branches"], strict=False)
                if a != b
            )
        )
    return "; ".join(parts)


def replay_text(store: StrengthStore, changes: dict, sessions: int) -> str:
    """Recompute the stored plans made over the last `sessions` logged sessions."""
    plans = store.plans()
    if not plans:
        return "No stored strength plans yet: plans are stored once `[strength] mode = live`."
    latest_history = plans[-1].inputs.get("history") or []
    dates = sorted({h["date"] for h in latest_history})
    start = dates[-sessions] if len(dates) >= sessions else (dates[0] if dates else None)
    chosen = [p for p in plans if start is None or p.as_of >= start]
    described = ", ".join(f"{k}={v}" for k, v in changes.items()) or "their own settings"
    lines, differ, other_version = [], Counter(), 0
    for stored in chosen:
        if stored.planner_version != PLANNER_VERSION:
            other_version += 1
            continue
        files = store.rules_files(stored.rules_sha256)
        rules = check_files(files).rules if files else None
        if rules is None:
            lines.append(f"Plan {stored.id}: its rules copy no longer checks; skipped.")
            continue
        settings = with_changes(StrengthSettings.from_dict(stored.settings), changes)
        inputs = stored.inputs
        lifts = [Lift.from_dict(item) for item in inputs["lifts"]]
        history = [SessionDone.from_dict(item) for item in inputs["history"]]
        new = make_plans(rules, settings, lifts, history, date.fromisoformat(inputs["as_of"]))
        old_lifts = {
            (s["session"], x["lift"]): x for s in stored.plan["sessions"] for x in s["lifts"]
        }
        for session in new.sessions:
            for lift in session["lifts"]:
                old = old_lifts.get((session["session"], lift["lift"]))
                if old is None:
                    continue
                a, b = _key(old), _key(lift)
                if a != b:
                    way = _direction(a, b)
                    differ[way] += 1
                    made = pd.Timestamp(stored.made_at)
                    lines.append(
                        f"Plan {stored.id} ({day_text(made.date())} {made:%H:%M}), session "
                        f"{session['session']}, {lift['lift']}: {_describe(a, b)} ({way})"
                    )
    total = sum(differ.values())
    head = f"Replay of {len(chosen)} stored plans with {described}: "
    if not changes:
        head += "all reproduced." if not total else f"{total} prescriptions differ."
    else:
        head += (
            f"{total} prescription{'' if total == 1 else 's'} would differ (lighter "
            f"{differ['lighter']}, heavier {differ['heavier']}, mixed {differ['mixed']})."
        )
    if other_version:
        head += f" {other_version} made by another planner version were skipped."
    tail = (
        "This shows where the plans would have differed given what you lifted, not what you "
        "would have lifted."
    )
    return "\n".join([head, *lines, tail])


# --- the review -------------------------------------------------------------------------------

CAUSE_PREFIXES = (
    ("Garmin's phase", "Garmin's phase"),
    ("running up", "running up"),
    ("watch:", "watch"),
    ("check-ins:", "check-in stretch"),
    ("your check-in: an injury", "injury limits strength"),
    ("your check-in:", "the day's answers"),
    ("the last ", "poor sessions in a row"),
    ("no rest day", "too soon: the floor"),
    ("fewer than", "too soon: the floor"),
    ("your answer: a long or hard run", "the leg question"),
)


def _cause(part: str) -> str:
    if "strength sessions in the" in part:
        return "the 7-day cap: the floor"
    for prefix, name in CAUSE_PREFIXES:
        if part.startswith(prefix):
            return name
    return "other"


def _next_day(journal: pd.DataFrame | None, day: date) -> tuple[str | None, str | None]:
    if journal is None or journal.empty:
        return None, None
    rows = journal[journal["entry_date"] == pd.Timestamp(day + timedelta(days=1))]
    if rows.empty:
        return None, None
    row = rows.iloc[-1]

    def value(name):
        found = row.get(name) if name in row else None
        return None if found is None or pd.isna(found) else str(found)

    return value("yesterday_training"), value("yesterday_vs_card")


def review_text(
    sessions: list[SessionDone],
    journal: pd.DataFrame | None,
    start: date,
    end: date,
    tier3_letter: str | None,
    poor_lifts: int,
    store: StrengthStore | None = None,
    micro_lines: list[str] | tuple = (),
) -> str:
    """A descriptive review of a period (D105): counts only, no causes claimed. `micro_lines`:
    the office micro-sessions on their own (D109, micro.micro_review_lines)."""
    part = [s for s in sessions if start.isoformat() <= s.date <= end.isoformat()]
    days = (end - start).days + 1
    lines = [
        f"Strength review, {day_text(start)} .. {day_text(end)} ({days} days). It counts what "
        "happened and does not say why.",
    ]
    if not part:
        lines.append("No strength sessions logged in this period.")
        lines.extend(micro_lines)
        return "\n".join(lines)
    modes = Counter(s.mode for s in part)
    lines.append(
        f"Sessions: {len(part)} (" + ", ".join(f"{m} {n}" for m, n in sorted(modes.items())) + ")."
    )
    rungs = Counter(s.rung for s in part)
    lines.append("Rungs: " + ", ".join(f"rung {r} {n}" for r, n in sorted(rungs.items())) + ".")
    causes = Counter(c for s in part for c in dict.fromkeys(causes_of(list(s.parts))))
    lines.append(
        "What added steps (sessions): "
        + (", ".join(f"{k} {n}" for k, n in causes.most_common()) or "none")
        + "."
    )
    lines.append("Per lift, RMs over time (weight × reps, letter) and the forms of progress:")
    by_lift: dict[str, list] = {}
    for session in part:
        for lift in session.lifts:
            by_lift.setdefault(lift.lift, []).append((session, lift))
    for name, items in by_lift.items():
        rms = [(s.date, x.rm) for s, x in items if x.rm is not None]
        text = ", ".join(
            f"{day_text(date.fromisoformat(d))} {rm.kg:g}×{rm.reps} {rm_letter(rm)}"
            if rm.kg is not None
            else f"{day_text(date.fromisoformat(d))} ×{rm.reps} {rm_letter(rm)}"
            for d, rm in rms
        )
        forms = Counter()
        for (_, a), (_, b) in zip(rms, rms[1:], strict=False):
            if a.kg is None or b.kg is None:
                continue
            if b.kg > a.kg:
                forms["more weight"] += 1
            elif b.kg == a.kg and b.reps > a.reps:
                forms["more reps at a weight"] += 1
            elif (
                b.kg == a.kg
                and b.reps == a.reps
                and letter_index(rm_letter(b)) < letter_index(rm_letter(a))
            ):
                forms["the same RM at an easier letter"] += 1
        progress = ", ".join(f"{k} {n}" for k, n in forms.items()) or "none seen"
        ranges = [x for _, x in items if x.tier == 3]
        if ranges:
            totals = [sum(s.reps for s in x.range_sets) for x in ranges]
            text = "range sets, total reps " + ", ".join(str(t) for t in totals)
        lines.append(f"  {name}: {text or 'no RM'}; progress: {progress}.")
    extra = sum(1 for s in part for x in s.lifts for y in x.sets if y.kind == "extra")
    past = sum(1 for s in part for x in s.lifts for y in x.sets if y.past)
    lines.append(
        f"Sets past a cap (logged as extra): {extra}. Sets harder than the rung allowed: {past}."
    )
    harder = sum(1 for s in part for x in s.lifts if lift_harder(x, tier3_letter))
    easier = sum(
        1
        for s in part
        for x in s.lifts
        if x.rm is not None
        and x.target
        and x.reps
        and x.rm.reps >= x.reps
        and letter_index(rm_letter(x.rm)) < letter_index(x.target)
    )
    lines.append(f"Lifts harder than planned: {harder}; easier than planned: {easier}.")
    poor = sum(1 for s in part if poor_session(s, poor_lifts, tier3_letter))
    lines.append(f"Poor sessions ({poor_lifts} or more lifts harder than planned): {poor}.")
    pains = sum(1 for s in part for x in s.lifts if x.ended == "pain")
    lines.append(f"Lifts ended by pain: {pains}.")
    felt, vs_card = Counter(), Counter()
    for session in part:
        a, b = _next_day(journal, date.fromisoformat(session.date))
        felt[a or "no answer"] += 1
        vs_card[b or "no answer"] += 1
    lines.append(
        "Next morning, yesterday's training felt: "
        + ", ".join(f"{k} {n}" for k, n in sorted(felt.items()))
        + "."
    )
    lines.append(
        "Next morning, compared with the card: "
        + ", ".join(f"{k} {n}" for k, n in sorted(vs_card.items()))
        + "."
    )
    lines.extend(micro_lines)
    if store is not None:
        for note in store.notes():
            when = pd.Timestamp(note["noted_at"]).date()
            if start <= when <= end:
                lines.append(f"Note, {day_text(when)}: {note['text']}")
    return "\n".join(lines)


def causes_of(parts: list[str]) -> list[str]:
    return [_cause(p) for p in parts]
