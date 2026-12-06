"""The session engine (M15 scope 5, D102): a session set by set, from the PC's prepared numbers.

`run(session, context, events)` replays the entries made so far and returns the state: every
set logged, each lift's status, and what to show next. It only picks among numbers the PC
prepared (D63's pattern): the warm-up, the RM, the follow-ups for the letter given (or, after a
missed RM, for the reps reached), the stops, the caps, the rest, and the changes allowed between
sets. journal_app/public/strength.js holds the same engine; shared fixtures of made-up sessions,
entry by entry, keep the two equal (pytest writes them, vitest checks them).

Events, in order (the phone timestamps them and measures the rest between them):

    {"type": "leg", "answer": "yes" | "no"}
    {"type": "warm_up", "feel": "usual" | "heavy"}
    {"type": "rm", "reps": 5, "letter": "middle", "kg"?: 100, "form"?: true, "left4"?: true,
     "draining"?: true, "rest_s"?: 140, "at"?: "<UTC>"}
    {"type": "set", "reps": 3, "letter": "easy", "kg"?: 100, "slipping"?: true,
     "too_hard"?: true, "rest_s"?: 95, "at"?: "<UTC>"}
    {"type": "extra", "lift": 0, "reps": 3, "letter": "middle", ...}   # past a stop or cap
    {"type": "pain"} | {"type": "skip"} | {"type": "end"}

`kg` is needed only where the plan has no weight (no estimate yet): the RM, or the first set.
"""

from __future__ import annotations

import copy

from coach.strength.rules_file import (
    LETTERS,
    harder_than,
    max_letter,
    min_letter,
    one_harder,
)

ALLOWED_BY_RUNG = ("hard", "middle", "middle", "easy", "easy")


def context_from(rules, settings) -> dict:
    """The values the engine reads besides the session, as the snapshot carries them."""
    from coach.strength.planner import missed_table

    return {
        "stops_lowest": rules.stops_lowest,
        "rest_bounds_extra": rules.rest_bounds_extra,
        "adjust_order": list(rules.adjust_order),
        "extra_rest_s": rules.longer_rest_s,
        "harder_rest_top": rules.harder_rest_top,
        "harder_shift_letter": rules.harder_shift_letter,
        "harder_cap_at_goal": rules.harder_cap_at_goal,
        "rung_starts": list(settings.rung_starts()),
        "heavy_warm_up": settings.heavy_warm_up,
        "heavy_warm_up_steps": settings.heavy_warm_up_steps,
        "max_sessions_7d": settings.max_sessions_7d,
        "min_rest_days": settings.min_rest_days,
        "kinds": [
            {"kind": k.name, "label": k.label, "stop_from": k.stop_from}
            for k in rules.kinds.values()
        ],
        "missed": missed_table(rules),
    }


def kind_of(context: dict, name: str) -> dict:
    """A follow-up kind's label and stop rule, by name."""
    return next(k for k in context["kinds"] if k["kind"] == name)


def rung_for(starts: list[int], steps: int) -> int:
    return sum(1 for start in starts if steps >= start)


def count_text(n: int, one: str, many: str) -> str:
    """`1 set`, `2 sets`: the phone's countText says the same."""
    return f"{n} {one if n == 1 else many}"


def _follow_ups(n: int) -> str:
    return count_text(n, "follow-up", "follow-ups")


def _sets(n: int) -> str:
    return count_text(n, "set", "sets")


def tier3_sets(planned: int, rung: int) -> int:
    """Tier-3 sets by rung: one fewer from rung 2, half that from rung 3, one at the floor."""
    if rung <= 1:
        return planned
    fewer = max(1, planned - 1)
    if rung == 2:
        return fewer
    if rung == 3:
        return max(1, fewer // 2)
    return 1


def letter_target(letter: str, rung: int) -> str:
    if rung >= 3:
        return "easy"
    return min_letter(letter, "middle") if rung >= 1 else letter


def _missed_row(context: dict, tier: int, reps: int, letter: str) -> dict | None:
    rows = [r for r in context["missed"] if r["tier"] == tier and r["letter"] == letter]
    if not rows:
        return None
    exact = next((r for r in rows if r["rm"] == reps), None)
    if exact:
        return exact
    below = [r for r in rows if r["rm"] <= reps]
    return max(below, key=lambda r: r["rm"]) if below else min(rows, key=lambda r: r["rm"])


def _new_lift(index: int, plan: dict) -> dict:
    return {
        "index": index,
        "lift": plan["lift"],
        "tier": plan["tier"],
        "status": "waiting",
        "rung": None,
        "warm_up": "none",
        "target": None,
        "kg": plan.get("kg"),
        "reps": plan.get("reps"),
        "range": plan.get("range"),
        "goal": None,
        "cap": None,
        "kind": None,
        "label": None,
        "follow_reps": None,
        "stop": None,
        "allowed": None,
        "rest": list(plan["rest"]),
        "adjust": 0,
        "harder": False,
        "stop_text": None,
        "sets": [],
    }


class _Run:
    def __init__(self, session: dict, context: dict):
        self.session, self.context = session, context
        self.dose = session["dose"]
        self.leg = None
        self.ended = False
        self.lifts = [_new_lift(i, plan) for i, plan in enumerate(session["lifts"])]
        self.plans = session["lifts"]
        self.current = 0 if self.lifts else None
        self.problems: list[str] = []

    # --- moving through the lifts -------------------------------------------------------------

    def plan(self, lift: dict) -> dict:
        return self.plans[lift["index"]]

    def needs_leg(self) -> bool:
        return self.leg is None and any(p.get("lower") for p in self.plans)

    def start_lift(self, lift: dict) -> None:
        plan = self.plan(lift)
        rung = self.dose["rung"]
        if self.leg == "yes" and plan.get("lower"):
            rung = 4
        lift["rung"] = rung
        lift["status"] = "warm_up" if plan.get("warmup") else "ready"
        if lift["status"] == "ready":
            self.ready(lift)

    def ready(self, lift: dict) -> None:
        """After the warm-up: the RM, or the follow-ups without one, or the range sets."""
        plan = self.plan(lift)
        rung = lift["rung"]
        lift["allowed"] = ALLOWED_BY_RUNG[rung]
        if plan["tier"] == 3:
            lift["target"] = letter_target(plan["letter"], rung)
            lift["goal"] = lift["cap"] = tier3_sets(plan["sets"], rung)
            lift["status"] = "range"
            return
        lift["target"] = letter_target(plan["letter"], rung)
        if rung <= 2:
            lift["status"] = "rm"
            return
        branch = self.branch(plan, plan["letter"])
        goal = max(1, branch["goal"] // 2) if rung == 3 else 1
        self.set_follow_ups(lift, branch, goal, goal, "middle")

    def branch(self, plan: dict, letter: str) -> dict:
        return next(b for b in plan["branches"] if b["letter"] == letter)

    def set_follow_ups(self, lift: dict, branch: dict, goal: int, cap: int, stop: str) -> None:
        lift.update(
            {
                "kind": branch["kind"],
                "label": kind_of(self.context, branch["kind"])["label"],
                "follow_reps": branch["reps"] or 1,
                "goal": goal,
                "cap": cap,
                "stop": stop,
                "status": "follow" if cap > 0 else "done",
            }
        )
        if cap <= 0:
            lift["stop_text"] = "no follow-ups"

    def advance(self) -> None:
        while self.current is not None and self.lifts[self.current]["status"] in (
            "done",
            "pain",
            "skipped",
            "session_end",
        ):
            nxt = self.current + 1
            self.current = nxt if nxt < len(self.lifts) else None
        if self.current is not None and self.lifts[self.current]["status"] == "waiting":
            self.start_lift(self.lifts[self.current])

    # --- the events ---------------------------------------------------------------------------

    def apply(self, event: dict) -> None:
        kind = event.get("type")
        if self.ended:
            if kind == "extra":
                self.extra(event)
            return
        if kind == "leg":
            if event.get("answer") in ("yes", "no") and self.leg is None:
                self.leg = event["answer"]
                self.advance()
            return
        if kind == "end":
            for lift in self.lifts:
                if lift["status"] not in ("done", "pain", "skipped"):
                    lift["status"] = "session_end"
            self.current = None
            self.ended = True
            return
        if kind == "extra":
            self.extra(event)
            return
        if self.needs_leg() or self.current is None:
            return
        lift = self.lifts[self.current]
        if kind == "pain":
            lift["status"] = "pain"
            lift["stop_text"] = "pain: this lift ends for today"
        elif kind == "skip":
            lift["status"] = "skipped" if not lift["sets"] else "done"
        elif kind == "warm_up" and lift["status"] == "warm_up":
            heavy = event.get("feel") == "heavy"
            lift["warm_up"] = "heavy" if heavy else "usual"
            if heavy and self.context["heavy_warm_up"] and lift["rung"] < 4:
                steps = self.dose["steps"] + self.context["heavy_warm_up_steps"]
                lift["rung"] = max(
                    lift["rung"], min(rung_for(self.context["rung_starts"], steps), 4)
                )
            lift["status"] = "ready"
            self.ready(lift)
        elif kind == "rm" and lift["status"] == "rm":
            self.rm(lift, event)
        elif kind == "set" and lift["status"] == "follow":
            self.follow(lift, event)
        elif kind == "set" and lift["status"] == "range":
            self.range_set(lift, event)
        self.advance()

    def _weight(self, lift: dict, event: dict) -> float | None:
        """The weight used: the one entered with the set (never below 0), else the lift's
        current one. An entered weight becomes the lift's weight for the sets after it."""
        kg = event.get("kg")
        if isinstance(kg, int | float) and not isinstance(kg, bool) and kg >= 0:
            lift["kg"] = float(kg)
        return lift["kg"]

    def _log(self, lift: dict, kind: str, event: dict, kg, **flags) -> dict:
        done = {"kind": kind, "kg": kg, "reps": int(event["reps"]), "letter": event["letter"]}
        for key in ("rest_s", "at"):
            if event.get(key) is not None:
                done[key] = event[key]
        for key, value in flags.items():
            if value:
                done[key] = True
        lift["sets"].append(done)
        return done

    def rm(self, lift: dict, event: dict) -> None:
        plan = self.plan(lift)
        if event.get("letter") not in LETTERS or not isinstance(event.get("reps"), int):
            return
        kg = self._weight(lift, event)
        form = bool(event.get("form"))
        left4 = bool(event.get("left4")) and event["letter"] == "easy"
        draining = bool(event.get("draining"))
        past = harder_than("hard" if form else event["letter"], lift["allowed"])
        self._log(lift, "rm", event, kg, form=form, left4=left4, draining=draining, past=past)
        reps, target = event["reps"], lift["target"]
        letter = "hard" if form else event["letter"]
        shifted = one_harder(letter) if draining and self.context["harder_shift_letter"] else letter
        lift["harder"] = reps < plan["reps"] or harder_than(letter, target) or draining
        if reps <= 0:
            lift["status"], lift["stop_text"] = "done", "no reps on the RM: no follow-ups"
            return
        if reps < plan["reps"]:
            row = _missed_row(self.context, plan["tier"], reps, shifted)
            if row is None:
                lift["status"], lift["stop_text"] = "done", "no follow-ups for these reps"
                return
            goal, cap, branch = row["goal"], row["goal"], row
        else:
            branch = self.branch(plan, shifted)
            goal, cap = branch["goal"], branch["cap"]
        if lift["rung"] >= 2 or (lift["harder"] and self.context["harder_cap_at_goal"]):
            cap = min(cap, goal)
        stop_from = kind_of(self.context, branch["kind"])["stop_from"]
        reference = target if stop_from == "target" else letter
        stop = max_letter(reference, self.context["stops_lowest"])
        if lift["rung"] >= 1:
            stop = min_letter(stop, "middle")
        if lift["harder"] and self.context["harder_rest_top"]:
            lift["rest"] = [lift["rest"][1], lift["rest"][1]]
        self.set_follow_ups(lift, branch, goal, cap, stop)

    def follow(self, lift: dict, event: dict) -> None:
        if event.get("letter") not in LETTERS or not isinstance(event.get("reps"), int):
            return
        kg = self._weight(lift, event)
        past = harder_than(event["letter"], lift["allowed"])
        slipping, too_hard = bool(event.get("slipping")), bool(event.get("too_hard"))
        self._log(lift, "follow", event, kg, slipping=slipping, too_hard=too_hard, past=past)
        done = sum(1 for s in lift["sets"] if s["kind"] == "follow")
        letter = event["letter"]
        if letter == lift["stop"] or harder_than(letter, lift["stop"]):
            lift["status"] = "done"
            lift["stop_text"] = f"stop: the stop letter reached, {_follow_ups(done)}"
            return
        if done >= lift["cap"]:
            lift["status"] = "done"
            lift["stop_text"] = f"stop: at the cap, {_follow_ups(done)}"
            return
        if slipping and done >= lift["goal"]:
            lift["status"] = "done"
            lift["stop_text"] = f"stop: technique slipping past the goal, {_follow_ups(done)}"
            return
        if slipping or too_hard:
            lift["adjust"] += 1
            order = self.context["adjust_order"]
            if lift["adjust"] > len(order):
                lift["status"] = "done"
                lift["stop_text"] = f"stop: still too hard after the changes, {_follow_ups(done)}"
                return
            change = order[lift["adjust"] - 1]
            if change == "longer_rest":
                top = lift["rest"][1] + self.context["extra_rest_s"]
                lift["rest"] = [top, top]
            elif change == "fewer_reps":
                lift["follow_reps"] = max(1, lift["follow_reps"] - 1)
            elif change == "lighter" and lift["kg"] is not None:
                step = self.plan(lift)["increment"]
                lift["kg"] = max(0.0, round(lift["kg"] - step, 3))
            return
        rest = event.get("rest_s")
        if (
            done >= lift["goal"]
            and self.context["rest_bounds_extra"]
            and isinstance(rest, int)
            and rest > self.plan(lift)["rest"][1]
            and lift["adjust"] == 0
        ):
            lift["status"] = "done"
            lift["stop_text"] = (
                f"stop: past the goal the rest went beyond the tier's, {_follow_ups(done)}"
            )

    def range_set(self, lift: dict, event: dict) -> None:
        if event.get("letter") not in LETTERS or not isinstance(event.get("reps"), int):
            return
        plan = self.plan(lift)
        kg = self._weight(lift, event)
        past = harder_than(event["letter"], lift["allowed"])
        self._log(lift, "range", event, kg, past=past)
        done = sum(1 for s in lift["sets"] if s["kind"] == "range")
        low, high = plan["range"]
        if kg is not None:
            if event["reps"] < low:
                lift["kg"] = max(0.0, round(kg - plan["increment"], 3))
            elif event["reps"] > high:
                lift["kg"] = round(kg + plan["increment"], 3)
        if past:
            lift["status"] = "done"
            lift["stop_text"] = f"stop: harder than this rung allows, {_sets(done)}"
        elif done >= lift["cap"]:
            lift["status"] = "done"
            lift["stop_text"] = f"done: {_sets(done)}"

    def extra(self, event: dict) -> None:
        index = event.get("lift")
        if not isinstance(index, int) or not 0 <= index < len(self.lifts):
            return
        lift = self.lifts[index]
        if lift["status"] not in ("done", "session_end") or not lift["sets"]:
            return
        if event.get("letter") not in LETTERS or not isinstance(event.get("reps"), int):
            return
        kg = event["kg"] if isinstance(event.get("kg"), int | float) else lift["kg"]
        self._log(lift, "extra", event, kg)

    # --- what the phone shows next ------------------------------------------------------------

    def next_step(self) -> dict:
        if self.ended:
            return {"type": "done"}
        if self.needs_leg():
            return {"type": "leg"}
        if self.current is None:
            return {"type": "done"}
        lift = self.lifts[self.current]
        plan = self.plan(lift)
        base = {"lift": lift["index"], "rung": lift["rung"]}
        status = lift["status"]
        if status == "warm_up":
            return {"type": "warm_up", **base, "sets": copy.deepcopy(plan["warmup"])}
        if status == "rm":
            return {
                "type": "rm",
                **base,
                "kg": lift["kg"],
                "reps": plan["reps"],
                "letter": lift["target"],
                "rest": list(plan.get("rm_rest") or plan["rest"]),
            }
        if status == "follow":
            done = sum(1 for s in lift["sets"] if s["kind"] == "follow")
            return {
                "type": "follow",
                **base,
                "number": done + 1,
                "goal": lift["goal"],
                "cap": lift["cap"],
                "kg": lift["kg"],
                "reps": lift["follow_reps"],
                "label": lift["label"],
                "stop": lift["stop"],
                "rest": list(lift["rest"]),
            }
        if status == "range":
            done = sum(1 for s in lift["sets"] if s["kind"] == "range")
            return {
                "type": "range",
                **base,
                "number": done + 1,
                "sets": lift["cap"],
                "kg": lift["kg"],
                "range": list(plan["range"]),
                "letter": lift["target"],
                "rest": list(plan["rest"]),
            }
        return {"type": "done"}


def for_day(lifts: list[dict], day: str) -> list[dict]:
    """The lifts as prescribed for a session on `day` (YYYY-MM-DD): after a gap the PC's
    prepared re-entry variant (J9): the easy letter, and from the longer gap one increment
    lighter with its own warm-up."""
    out = []
    for plan in lifts:
        plan = copy.deepcopy(plan)
        lighter = plan.get("gap_lighter_from")
        easy = plan.get("gap_easy_from")
        if lighter and day >= lighter:
            plan["kg"] = plan.get("lighter_kg")
            plan["warmup"] = plan.get("lighter_warmup") or []
            plan["reentry"] = True
        if easy and day >= easy:
            plan["reentry"] = True
            if plan["tier"] < 3:
                plan["letter"] = "easy"
        out.append(plan)
    return out


def run(session: dict, context: dict, events: list[dict]) -> dict:
    """The state after `events`. `session` is one session's plan plus its resolved dose:
    {"session", "lifts", "dose": {"rung", "steps"}}. Pure: the same inputs always give the same
    state, and the inputs are not changed."""
    state = _Run(copy.deepcopy(session), context)
    if state.dose.get("rung") is None:
        return {"none": True, "leg": None, "ended": False, "lifts": [], "next": {"type": "done"}}
    if not state.needs_leg():
        state.advance()
    for event in events:
        state.apply(event)
    return {
        "none": False,
        "leg": state.leg,
        "ended": state.ended,
        "lifts": [{k: v for k, v in lift.items()} for lift in state.lifts],
        "next": state.next_step(),
    }


def entry_lifts(state: dict, plans: list[dict]) -> list[dict]:
    """The `lifts` of the strength entry, from the engine's state (log.py's format)."""
    out = []
    for lift, plan in zip(state["lifts"], plans, strict=True):
        status = lift["status"]
        ended = {"waiting": "session_end", "warm_up": "session_end", "ready": "session_end"}
        ended = ended.get(
            status, status if status in ("pain", "skipped", "session_end") else "done"
        )
        if status in ("rm", "follow", "range"):
            ended = "session_end"
        found = next((s["kg"] for s in lift["sets"] if s.get("kg") is not None), None)
        item = {
            "lift": lift["lift"],
            "tier": lift["tier"],
            "rung": lift["rung"] if lift["rung"] is not None else 0,
            "target": lift["target"],
            "kg": plan.get("kg") if plan.get("kg") is not None else found,
            "reps": plan.get("reps"),
            "range": plan.get("range"),
            "goal": lift["goal"],
            "cap": lift["cap"],
            "warm_up": lift["warm_up"],
            "ended": ended,
            "sets": copy.deepcopy(lift["sets"]),
        }
        out.append(item)
    return out
