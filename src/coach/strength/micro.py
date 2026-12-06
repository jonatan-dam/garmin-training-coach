"""Office micro-sessions (D109): ten minutes or less of easy work on working days.

The PC prepares the candidates (`micro_block`, in the snapshot's `strength.micro`): every item
of the micro list (micro.csv) and every lift moved out of its main session (lifts.csv `micro` =
move), each with its weight, reps and the date it was last done. The phone picks the day's items
by its own date, check-in and leg answer (`micro_plan`; journal_app/public/strength.js holds the
same rules, and shared fixtures keep the two equal):

- **None** on a day M9 calls none, and on days that are not micro days (Monday to Friday by
  default). **Mobility only** at rung 3 or more, or with M9's illness or injury answers; the
  micro rung is M9's steps alone (no poor-session step, no floor: D104 ignores micro-sessions).
- **The candidates** drop lower-body items after a yes to the leg question, and the barbell
  practice of a lift whose main session is logged or due that day. A moved lift is a candidate
  while it still owes sets this week (Monday to Sunday).
- **The order:** moved lifts with sets owed first, then the rest; within each, the item done
  longest ago first (never done first), then the listing order.
- **The budget:** one item, then a second if allowed (one for the first weeks, `start small`)
  and it fits. At most one barbell practice. A practice item first counts at its lightest weight
  (the empty bar, no warm-up); once the items are chosen it gets the heaviest weight whose
  warm-up, sets and rests still fit beside the others.

Every set aims at the easy letter; no item has an RM. Micro-sessions never feed the main lifts:
the main planner reads only main sessions (log.sessions_from_entries).

Add items and moved lifts progress by the range rule at the easy letter (the app's judgement,
D61): the sets done as planned at the easy letter add a rep (at most every
`reps_every_sessions` sessions of the item); every set at the top of the range adds the step and
goes back to the low end (at most once in `load_every_days`); a total below the low end by the
rules file's margin takes a step off; a set rated harder than easy holds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from coach.recommend import card as referee_card
from coach.strength import texts
from coach.strength.dose import day_for
from coach.strength.log import MICRO, MicroDone, MicroItemDone, SessionDone
from coach.strength.planner import Plans, floor_to, warm_up
from coach.strength.rules_file import Lift, MicroItem, RuleSet
from coach.strength.settings import StrengthSettings

MICRO_SCHEMA = 1
SEEN_KEEP = 20  # micro entries the PC names as planned from
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


# --- the timing model -------------------------------------------------------------------------


def timing_of(s: StrengthSettings) -> dict:
    return {
        "budget_s": s.micro_budget_s,
        "rep_s": s.micro_rep_s,
        "setup_s": s.micro_setup_s,
        "rest_s": s.micro_rest_s,
        "warm_up_s": s.micro_warm_up_s,
        "change_s": s.micro_change_s,
        "between_s": s.micro_between_s,
    }


def sets_seconds(reps: list[int], t: dict) -> int:
    """Working sets: each set up and done, with a rest between sets."""
    if not reps:
        return 0
    return len(reps) * t["setup_s"] + sum(reps) * t["rep_s"] + (len(reps) - 1) * t["rest_s"]


def warm_up_seconds(count: int, t: dict) -> int:
    """Warm-up sets, each with the plate change after it."""
    return count * (t["warm_up_s"] + t["change_s"])


def item_seconds(item: dict, t: dict) -> int:
    """A planned item (as `micro_plan` gives it)."""
    if item["kind"] == "mobility":
        return item["minutes"] * 60
    return warm_up_seconds(len(item["warmup"]), t) + sets_seconds([item["reps"]] * item["goal"], t)


def plan_seconds(items: list[dict], t: dict) -> int:
    if not items:
        return 0
    return sum(item_seconds(item, t) for item in items) + (len(items) - 1) * t["between_s"]


# --- progression of add items and moved lifts -------------------------------------------------


@dataclass
class RangeState:
    kg: float | None
    reps: int
    low: int
    high: int
    increment: float
    sessions: int = 0
    reps_up_at: int = 0
    last_load_change: str | None = None
    change: str | None = None


def apply_range(
    state: RangeState, done: MicroItemDone, day: str, s: StrengthSettings, margin: int
) -> None:
    """One micro-session's sets of the item, by the range rule at the easy letter."""
    sets = list(done.sets)
    state.change = "hold"
    if not sets:
        return
    state.sessions += 1
    if sets[0].kg is not None:
        state.kg = sets[0].kg
    if done.harder:
        return
    count, total = len(sets), sum(x.reps for x in sets)
    planned = done.goal or count
    paced = (
        state.last_load_change is None
        or (date.fromisoformat(day) - date.fromisoformat(state.last_load_change)).days
        >= s.load_every_days
    )
    if count >= planned and all(x.reps >= state.high for x in sets):
        if paced and state.kg is not None:
            state.kg = round(state.kg + state.increment, 3)
            state.reps, state.reps_up_at = state.low, state.sessions
            state.last_load_change, state.change = day, "heavier"
        return
    if total <= count * state.low - margin and state.kg is not None:
        state.kg = max(0.0, round(state.kg - state.increment, 3))
        state.reps, state.last_load_change, state.change = state.low, day, "lighter"
        return
    target = done.reps if done.reps is not None else state.reps
    if count >= planned and all(x.reps >= target for x in sets):
        if state.sessions - state.reps_up_at >= s.reps_every_sessions and state.reps < state.high:
            state.reps, state.reps_up_at, state.change = state.reps + 1, state.sessions, "more_reps"


def range_state(
    start_kg: float | None,
    low: int,
    high: int,
    increment: float,
    name: str,
    micro: list[MicroDone],
    s: StrengthSettings,
    margin: int,
) -> RangeState:
    state = RangeState(start_kg, low, low, high, increment)
    for done in micro:
        for item in done.items:
            if item.item == name and item.kind in ("add", "move"):
                apply_range(state, item, done.date, s, margin)
    return state


# --- the candidates (the PC) ------------------------------------------------------------------


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def moved_weekly_sets(lift: Lift, rules: RuleSet, s: StrengthSettings) -> int:
    """What the main session planned for a tier-3 lift each week (D109)."""
    if lift.sets:
        return lift.sets
    span = rules.tiers[3].sets or (2, 3)
    return span[0] if s.tier3_low_end else span[1]


def easy_weight(lift: str, history: list[SessionDone]) -> float | None:
    """The lift's latest weight logged at the easy letter in a main session."""
    found = None
    for session in history:
        for done in session.lifts:
            if done.lift != lift:
                continue
            for x in done.sets:
                if x.letter == "easy" and x.kg is not None and x.kg > 0:
                    found = x.kg
    return found


def practice_variants(kg: float, rules: RuleSet, increment: float) -> list[list]:
    """The weights a practice item can take, heaviest first: from `kg` down to the empty bar,
    the heaviest weight for each smaller number of plain warm-up sets below it."""
    bar = rules.warm_up_floor_kg
    out: list[list] = []
    weight = max(kg, bar)
    while True:
        ladder = warm_up(weight, rules.plain_ladder, bar, increment)
        if not out or len(ladder) < len(out[-1][1]):
            out.append([weight, [[x["kg"], x["reps"]] for x in ladder]])
        if weight <= bar:
            break
        weight = max(round(weight - increment, 3), bar)
    return out


def micro_block(
    rules: RuleSet,
    s: StrengthSettings,
    lifts: list[Lift],
    items: list[MicroItem],
    plans: Plans,
    history: list[SessionDone],
    micro: list[MicroDone],
    as_of: date,
    start: str | None,
) -> dict | None:
    """The snapshot's `strength.micro`: None while no weekday is set (`micro_days`)."""
    if not s.micro_days:
        return None
    micro = sorted(micro, key=lambda m: (m.date, m.submitted_at, m.entry_id))
    margin = rules.tiers[3].total_margin or 0
    last: dict[str, str] = {}
    for done in micro:
        for item in done.items:
            last[item.item] = max(last.get(item.item, ""), done.date)
    week = monday(as_of)
    out: list[dict] = []
    for lift in lifts:
        if not lift.moved:
            continue
        main = plans.states.get(lift.lift)
        kg = main.kg if main is not None else None
        state = range_state(
            kg, lift.range_from, lift.range_to, lift.increment_kg, lift.lift, micro, s, margin
        )
        weekly = moved_weekly_sets(lift, rules, s)
        done_sets = sum(
            len(item.sets)
            for m in micro
            if week <= date.fromisoformat(m.date) <= as_of
            for item in m.items
            if item.item == lift.lift
        )
        out.append(
            {
                "item": lift.lift,
                "kind": "move",
                "lift": lift.lift,
                "session": lift.session,
                "region": lift.region,
                "last": last.get(lift.lift),
                "kg": state.kg,
                "reps": state.reps,
                "range": [state.low, state.high],
                "weekly": weekly,
                "owed": max(0, weekly - done_sets),
            }
        )
    by_name = {lift.lift: lift for lift in lifts}
    for item in items:
        base = {"item": item.item, "kind": item.kind, "region": item.region}
        base["last"] = last.get(item.item)
        if item.kind == "add":
            state = range_state(
                item.start_kg,
                item.range_from,
                item.range_to,
                item.increment_kg,
                item.item,
                micro,
                s,
                margin,
            )
            out.append(
                {
                    **base,
                    "kg": state.kg,
                    "reps": state.reps,
                    "range": [state.low, state.high],
                    "count": item.sets,
                }
            )
        elif item.kind == "mobility":
            out.append({**base, "minutes": item.minutes})
        else:
            lift = by_name.get(item.lift)
            if lift is None:
                continue
            from_kg, source = easy_weight(lift.lift, history), "easy"
            if from_kg is None:
                main = plans.states.get(lift.lift)
                from_kg, source = (main.kg if main is not None else None), "plan"
            if from_kg is None:
                continue
            target = floor_to(from_kg * s.micro_share_pct / 100, lift.increment_kg)
            variants = practice_variants(target, rules, lift.increment_kg)
            for index, (kg, ladder) in enumerate(variants):
                out.append(
                    {
                        **base,
                        "lift": lift.lift,
                        "session": lift.session,
                        "from_kg": from_kg,
                        "from": source,
                        "variant": index,
                        "kg": kg,
                        "warmup": ladder,
                    }
                )
    return {
        "schema": MICRO_SCHEMA,
        "days": list(s.micro_days),
        "start": start,
        "start_weeks": s.micro_start_weeks,
        "items_max": s.micro_items,
        "share": s.micro_share_pct,
        "practice_sets": s.micro_practice_sets,
        "practice_reps": s.micro_practice_reps,
        "moved_sets": s.micro_moved_sets,
        "timing": timing_of(s),
        "week": week.isoformat(),
        "items": out,  # the snapshot carries them as `strength.micro_items` (its depth limit)
        "seen": [m.entry_id for m in micro[-SEEN_KEEP:]],
        "log_until": max((m.submitted_at for m in micro), default=None),
        "texts": micro_texts(s),
    }


def micro_texts(s: StrengthSettings) -> dict:
    return {
        "title": texts.MICRO_TITLE.format(minutes=s.micro_budget_s // 60),
        "easy": texts.MICRO_EASY,
        "not_today": texts.MICRO_NOT_TODAY,
        "no_items": texts.MICRO_NO_ITEMS,
        "mobility": texts.MICRO_MOBILITY,
        "why_rung": texts.MICRO_WHY_RUNG,
        "why_illness": texts.MICRO_WHY_ILLNESS,
        "why_injury": texts.MICRO_WHY_INJURY,
        "leg_yes": texts.MICRO_LEG_YES,
        "start_small": texts.MICRO_START_SMALL,
        "practice_easy": texts.MICRO_PRACTICE_EASY,
        "practice_plan": texts.MICRO_PRACTICE_PLAN,
        "lighter": texts.MICRO_LIGHTER,
        "moved": texts.MICRO_MOVED,
        "no_kg": texts.MICRO_NO_WEIGHT,
        "speed": texts.MICRO_SPEED,
        "speeds": [{"speed": code, "label": label} for code, label in texts.MICRO_SPEEDS],
        "done": texts.MICRO_DONE,
        "edit": texts.MICRO_EDIT,
        "time_up": texts.MICRO_TIME_UP,
        "judgement": texts.MICRO_JUDGEMENT,
    }


# --- the day's micro-session (the phone; strength.js `microPlan` is the same) -----------------


def _fill(template: str, **values) -> str:
    text = template
    for name, value in values.items():
        text = text.replace(f"{{{name}}}", str(value))
    return text


def _add_days(iso: str, days: int) -> str:
    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat()


def _monday(iso: str) -> str:
    return monday(date.fromisoformat(iso)).isoformat()


def _kg_text(kg) -> str:
    return f"{kg:g} kg"


def _strength_entries(entries: list[dict], micro: bool) -> list[dict]:
    return [
        e
        for e in entries
        if e.get("kind") == "strength"
        and not e.get("deleted_at_utc")
        and ((e.get("answers") or {}).get("type") == MICRO) == micro
    ]


def _unseen(entries: list[dict], seen: list[str], until: str | None) -> list[dict]:
    known = set(seen or [])
    found = [
        e
        for e in entries
        if e["id"] not in known and (until is None or e["submitted_at_utc"] > until)
    ]
    return sorted(found, key=lambda e: e["entry_date"] + e["submitted_at_utc"])


def main_due(block: dict, day: str, entries: list[dict]) -> str | None:
    """The main session the Strength tab shows for `day`, if it is due by then (as
    strength.js nextSession picks it)."""
    unseen = _unseen(_strength_entries(entries, False), block["seen"], block.get("log_until"))
    keys = [x["session"] for x in block["sessions"]]
    key = block["next"]
    if unseen:
        last = unseen[-1]["answers"].get("session")
        index = keys.index(last) if last in keys else -1
        key = keys[(index + 1) % len(keys)] if keys else None
    session = next((x for x in block["sessions"] if x["session"] == key), None)
    return key if session is not None and session["due"] <= day else None


def micro_dose(block: dict, day: str, answers: dict | None) -> dict:
    """M9's steps alone with the day's check-in: no poor-session step and no floor (D104 ignores
    micro-sessions). `flagged`: why the day is mobility only, or None."""
    t = block["texts"]
    entry, info = day_for(block["days"], date.fromisoformat(day))
    info = [t["no_day_dose"] if x == texts.NO_DAY_DOSE else t["no_phase_day"] for x in info]
    if entry is None:
        return {
            "none": True,
            "text": t["no_plan_day"],
            "steps": 0,
            "rung": None,
            "parts": [],
            "info": [t["no_day_dose"]],
            "flagged": None,
        }
    strength = {**block["dose"], **{k: entry[k] for k in ("none", "base", "parts")}}
    resolved = referee_card.strength_steps(
        {"strength": strength, "cutoffs": block["cutoffs"]}, answers
    )
    if answers is None:
        info = [*info, t["no_check_in"]]
    if resolved["none"]:
        return {
            "none": True,
            "text": resolved["text"],
            "steps": 0,
            "rung": None,
            "parts": [],
            "info": info,
            "flagged": None,
        }
    steps = resolved["steps"]
    rung = min(sum(1 for start in block["context"]["rung_starts"] if steps >= start), 4)
    mt = block["micro"]["texts"]
    checked = referee_card.check_in_answers(answers) or {}
    why = []
    if rung >= 3:
        why.append(_fill(mt["why_rung"], rung=rung))
    if checked.get("illness") == "above_neck":
        why.append(mt["why_illness"])
    if checked.get("injury_strength") == "limits":
        why.append(mt["why_injury"])
    return {
        "none": False,
        "text": None,
        "steps": steps,
        "rung": rung,
        "parts": list(resolved["parts"]),
        "info": info,
        "flagged": "; ".join(why) or None,
    }


def items_max_for(micro: dict, day: str) -> int:
    """Start small: one item until `start_weeks` weeks after the first day offered (always
    one while that day is not recorded, as in practice mode)."""
    weeks = micro["start_weeks"]
    if weeks > 0 and (micro["start"] is None or day < _add_days(micro["start"], 7 * weeks)):
        return 1
    return micro["items_max"]


def _owed(item: dict, micro: dict, day: str, unseen: list[dict]) -> int:
    week = _monday(day)
    base = item["weekly"] if week > micro["week"] else item["owed"]
    done = sum(
        len(found.get("sets") or [])
        for e in unseen
        if _monday(e["entry_date"]) == week and e["entry_date"] <= day
        for found in e["answers"].get("items") or []
        if found.get("item") == item["item"]
    )
    return max(0, base - done)


def _candidate(item: dict, micro: dict, owed: int | None, variants: list[dict]) -> dict:
    t = micro["timing"]
    out = {
        "item": item["item"],
        "kind": item["kind"],
        "lift": item.get("lift"),
        "region": item["region"],
        "kg": None,
        "reps": None,
        "range": item.get("range"),
        "goal": 0,
        "warmup": [],
        "minutes": None,
        "notes": [],
    }
    if item["kind"] == "mobility":
        out["minutes"] = item["minutes"]
        out["seconds"] = out["minutes"] * 60
        return out
    if item["kind"] == "practice":
        work = sets_seconds([micro["practice_reps"]] * micro["practice_sets"], t)
        out["variants"] = [
            {
                "kg": v["kg"],
                "warmup": [list(pair) for pair in v["warmup"]],
                "seconds": warm_up_seconds(len(v["warmup"]), t) + work,
            }
            for v in variants
        ]
        lightest = out["variants"][-1]
        out.update(
            kg=lightest["kg"],
            reps=micro["practice_reps"],
            goal=micro["practice_sets"],
            warmup=lightest["warmup"],
            seconds=lightest["seconds"],
        )
        template = micro["texts"]["practice_easy" if item["from"] == "easy" else "practice_plan"]
        out["notes"].append(_fill(template, share=micro["share"], kg=_kg_text(item["from_kg"])))
        return out
    count = item["count"] if item["kind"] == "add" else min(micro["moved_sets"], owed)
    out.update(kg=item["kg"], reps=item["reps"], goal=count)
    out["seconds"] = sets_seconds([item["reps"]] * count, t)
    if item["kind"] == "move":
        out["notes"].append(
            _fill(
                micro["texts"]["moved"], owed=owed, weekly=item["weekly"], session=item["session"]
            )
        )
    if out["kg"] is None:  # a moved lift the main sessions never weighed: the phone asks
        out["notes"].append(micro["texts"]["no_kg"])
    return out


def micro_plan(
    block: dict, day: str, answers: dict | None, leg: str | None, entries: list[dict]
) -> dict:
    """The micro-session for `day` (the phone's date) with its check-in (None: none), the leg
    answer (None: not asked yet) and the entries on the phone (sent and queued)."""
    micro = block.get("micro")
    if not micro:
        return {"none": True, "text": None, "items": []}
    mt, t = micro["texts"], micro["timing"]
    weekday = date.fromisoformat(day).isoweekday()
    if weekday not in micro["days"]:
        days = ", ".join(WEEKDAYS[d - 1] for d in micro["days"])
        return {"none": True, "text": _fill(mt["not_today"], days=days), "items": []}
    dose = micro_dose(block, day, answers)
    if dose["none"]:
        return {"none": True, "text": dose["text"], "items": [], "info": dose["info"]}
    listed = block.get("micro_items") or []
    unseen = _unseen(_strength_entries(entries, True), micro["seen"], micro["log_until"])
    last = {item["item"]: item["last"] for item in listed}
    for e in unseen:
        for found in e["answers"].get("items") or []:
            name = found.get("item")
            if name in last and (last[name] is None or e["entry_date"] > last[name]):
                last[name] = e["entry_date"]
    logged = {
        lift.get("lift")
        for e in _strength_entries(entries, False)
        if e["entry_date"] == day
        for lift in e["answers"].get("lifts") or []
    }
    due = main_due(block, day, entries)
    flagged = dose["flagged"]
    variants: dict[str, list[dict]] = {}
    for item in listed:
        if item["kind"] == "practice":
            variants.setdefault(item["item"], []).append(item)
    candidates = []
    for index, item in enumerate(listed):
        kind = item["kind"]
        if kind == "practice" and item["variant"] != 0:
            continue
        if (kind == "mobility") != (flagged is not None):
            continue
        if leg == "yes" and item["region"] == "lower":
            continue
        if kind == "practice" and (item["lift"] in logged or item["session"] == due):
            continue
        owed = _owed(item, micro, day, unseen) if kind == "move" else None
        if kind == "move" and owed <= 0:
            continue
        group = 0 if kind == "move" and owed else 1
        candidates.append(((group, last[item["item"]] or "", index), item, owed))
    candidates.sort(key=lambda c: c[0])
    budget, between = t["budget_s"], t["between_s"]
    most = items_max_for(micro, day)
    chosen, total, practice = [], 0, None
    for _key, item, owed in candidates:
        if len(chosen) >= most:
            break
        if item["kind"] == "practice" and practice is not None:
            continue
        found = _candidate(item, micro, owed, variants.get(item["item"], []))
        need = found["seconds"] + (between if chosen else 0)
        if total + need > budget:
            continue
        chosen.append(found)
        total += need
        if found["kind"] == "practice":
            practice = found
    if practice is not None:
        others = total - practice["seconds"]
        for variant in practice["variants"]:
            if others + variant["seconds"] <= budget:
                break
        if variant is not practice["variants"][0]:
            practice["notes"].append(_fill(mt["lighter"], minutes=budget // 60))
        practice.update(kg=variant["kg"], warmup=variant["warmup"], seconds=variant["seconds"])
        total = others + variant["seconds"]
        del practice["variants"]
    for found in chosen:
        found.pop("variants", None)
    notes = []
    if most == 1 and micro["items_max"] > 1 and micro["start_weeks"] > 0 and micro["start"]:
        until = _add_days(micro["start"], 7 * micro["start_weeks"])
        notes.append(_fill(mt["start_small"], date=until, items=micro["items_max"]))
    parts = list(dose["parts"])
    if flagged:
        notes.insert(0, _fill(mt["mobility"], why=flagged))
    if leg == "yes":
        parts.append(mt["leg_yes"])
    return {
        "none": not chosen,
        "text": None if chosen else mt["no_items"],
        "rung": dose["rung"],
        "steps": dose["steps"],
        "parts": parts,
        "info": dose["info"],
        "mobility": flagged is not None,
        "ask_leg": leg is None and any(x["region"] == "lower" for x in chosen),
        "budget_s": budget,
        "seconds": total,
        "notes": notes,
        "items": chosen,
    }


# --- the entry ----------------------------------------------------------------------------------


def micro_entry_answers(
    block: dict,
    plan: dict,
    leg: str | None,
    started_at: str | None,
    form: list[dict] | None = None,
    time_up: bool = False,
) -> dict:
    """The `strength` entry of type micro: "Done as planned" (no form), or the edited form: per
    item its sets ({kg, reps, letter}), the speed tap and whether it was skipped. A set harder
    than easy ends its item: the sets after it are dropped."""
    items = []
    for index, item in enumerate(plan["items"]):
        edit = form[index] if form is not None and index < len(form) else None
        if item["kind"] == "mobility":
            sets = []
            ended = "skipped" if edit is not None and edit.get("skipped") else "done"
        else:
            planned = [{"kg": item["kg"], "reps": item["reps"], "letter": "easy"}] * item["goal"]
            given = planned if edit is None else edit.get("sets") or []
            sets = []
            for x in given:
                sets.append({"kg": x["kg"], "reps": x["reps"], "letter": x["letter"]})
                if x["letter"] != "easy":
                    break
            if any(x["letter"] != "easy" for x in sets):
                ended = "harder"
            elif not sets or (edit is not None and edit.get("skipped")):
                sets, ended = [], "skipped"
            elif len(sets) < item["goal"] and time_up:
                ended = "time"
            else:
                ended = "done"
        found = {"item": item["item"], "kind": item["kind"], "region": item["region"]}
        if item.get("lift"):
            found["lift"] = item["lift"]
        if item["kind"] == "mobility":
            found["minutes"] = item["minutes"]
        else:
            found.update(kg=item["kg"], reps=item["reps"], goal=item["goal"])
            if item.get("range"):
                found["range"] = list(item["range"])
            if item["kind"] == "practice":
                found["warm_ups"] = len(item["warmup"])
                speed = edit.get("speed") if edit is not None else None
                if speed:
                    found["speed"] = speed
        found["ended"] = ended
        found["sets"] = sets
        items.append(found)
    answers = {
        "format": 1,
        "type": MICRO,
        "plan": block["plan"],
        "mode": "live" if started_at else "card",
        "rung": plan["rung"] or 0,
        "steps": plan["steps"],
        "parts": [p[:300] for p in plan["parts"][:12]],
    }
    if leg:
        answers["leg"] = leg
    if started_at:
        answers["started_at"] = started_at
    answers["items"] = items
    return answers


# --- the record: minutes and the load estimate (D109 point 10) ---------------------------------

MICRO_SESSION_COLUMNS = {
    "entry_id": "string",
    "date": "datetime64[us]",
    "first_utc": "datetime64[us, UTC]",  # the countdown's start, else the save
    "last_utc": "datetime64[us, UTC]",  # the save: the last tap
    "minutes": "float64",  # from the taps (capped at the budget), else the timing model
    "minutes_source": "string",  # log / model
    "rung": "Int64",
    "mobility_only": "boolean",
    "items": "Int64",
    "practice_items": "Int64",
    "add_items": "Int64",
    "move_items": "Int64",
    "mobility_items": "Int64",
    "working_sets": "Int64",  # add and moved sets: the weekly volume's
    "practice_sets": "Int64",  # bar-speed singles and doubles: not working sets
    "harder_items": "Int64",
    "speed_fast": "Int64",
    "speed_usual": "Int64",
    "speed_slow": "Int64",
}


def logged_seconds(done: MicroDone, t: dict) -> int:
    """The timing model applied to what was logged (when the taps give no time)."""
    seconds, count = 0, 0
    for item in done.items:
        if item.kind == "mobility":
            if item.ended != "skipped" and item.minutes:
                seconds, count = seconds + item.minutes * 60, count + 1
            continue
        if not item.sets:
            continue
        seconds += warm_up_seconds(item.warm_ups or 0, t)
        seconds += sets_seconds([x.reps for x in item.sets], t)
        count += 1
    return min(seconds + max(count - 1, 0) * t["between_s"], t["budget_s"])


def micro_sessions_table(micro: list[MicroDone], s: StrengthSettings) -> pd.DataFrame:
    """`micro_sessions.parquet`: one row per micro-session, with its minutes for the load
    estimate (the taps' span, at most the budget; else the timing model on the sets logged)."""
    t = timing_of(s)
    rows = []
    for done in micro:
        last = pd.Timestamp(done.submitted_at)
        first = pd.Timestamp(done.started_at) if done.started_at else last
        span = (last - first).total_seconds()
        if done.started_at and span > 0:
            minutes, source = min(span, t["budget_s"]) / 60, "log"
        else:
            minutes, source = logged_seconds(done, t) / 60, "model"
        kinds = [item.kind for item in done.items]
        speeds = [item.speed for item in done.items if item.speed]
        rows.append(
            {
                "entry_id": done.entry_id,
                "date": pd.Timestamp(done.date),
                "first_utc": first,
                "last_utc": last,
                "minutes": minutes,
                "minutes_source": source,
                "rung": done.rung,
                "mobility_only": all(k == "mobility" for k in kinds),
                "items": len(kinds),
                "practice_items": kinds.count("practice"),
                "add_items": kinds.count("add"),
                "move_items": kinds.count("move"),
                "mobility_items": kinds.count("mobility"),
                "working_sets": sum(len(i.sets) for i in done.items if i.kind in ("add", "move")),
                "practice_sets": sum(len(i.sets) for i in done.items if i.kind == "practice"),
                "harder_items": sum(1 for i in done.items if i.harder),
                "speed_fast": speeds.count("fast"),
                "speed_usual": speeds.count("usual"),
                "speed_slow": speeds.count("slow"),
            }
        )
    frame = pd.DataFrame(rows, columns=list(MICRO_SESSION_COLUMNS))
    if frame.empty:
        return frame.astype(MICRO_SESSION_COLUMNS)
    for column in ("first_utc", "last_utc"):
        frame[column] = pd.to_datetime(frame[column], utc=True)
    return frame.astype(MICRO_SESSION_COLUMNS)


# --- the reviews (D109: micro-sessions on their own line) ---------------------------------------


def micro_review_lines(
    micro: pd.DataFrame | None, sessions: pd.DataFrame | None, start: date, end: date
) -> list[str]:
    """The micro-sessions of a period on their own: how often, the minutes, the sets and the
    bar-speed taps; and the load estimate against the measured TRIMP where a watch activity was
    matched, so `[load] micro_load_per_min` can be tuned (D64). Counts only, no reading."""
    if micro is None or micro.empty:
        return []
    days = micro["date"].dt.date
    part = micro[(days >= start) & (days <= end)]
    if part.empty:
        return []
    from_log = int((part["minutes_source"] == "log").sum())
    lines = [
        f"Micro-sessions (the app's log): {len(part)} on {part['date'].nunique()} days, "
        f"{part['minutes'].sum():.0f} minutes ({from_log} timed by the taps, "
        f"{len(part) - from_log} by the timing model); {int(part['working_sets'].sum())} working "
        f"sets (added and moved items), {int(part['practice_sets'].sum())} practice sets, "
        f"{int(part['mobility_only'].sum())} mobility only; "
        f"{int(part['harder_items'].sum())} items ended by a set harder than easy; bar speed: "
        f"fast {int(part['speed_fast'].sum())}, as usual {int(part['speed_usual'].sum())}, "
        f"slow {int(part['speed_slow'].sum())}."
    ]
    if sessions is None or "micro_session" not in sessions:
        return lines
    found = sessions[
        sessions["micro_session"].astype("boolean").fillna(False).astype(bool)
        & sessions["log_entry_id"].isin(part["entry_id"])
    ]
    measured = found[found["activity_id"].notna() & found["trimp"].notna()]
    if measured.empty:
        lines.append(
            "No micro-session had a watch activity with TRIMP: the load estimate has nothing "
            "to compare with."
        )
    else:
        lines.append(
            f"Micro-sessions with a watch activity: {len(measured)}; estimated load "
            f"{measured['load_estimate'].sum():.1f} against measured TRIMP "
            f"{measured['trimp'].sum():.1f} ([load] micro_load_per_min sets the estimate)."
        )
    return lines
