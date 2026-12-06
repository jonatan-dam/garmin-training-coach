"""The planner (M15 scope 3, D99): each lift's next prescription from its log.

`make_plans(rules, settings, lifts, history, as_of, ...)` is pure: the same rules, settings,
lifts and log always give the same plans, which the replay relies on (D105). It walks each
lift's sessions in order and applies the rules file's grades and next steps, with the app's
judgement where the rules file leaves a choice:

- a rated RM replaces the starting estimate (and the first sessions aim at the easy letter);
- a missed RM keeps the weight and target, and a second miss in a row goes lighter (J11);
- harder than planned holds, and again in a row cuts the RM's reps (J1);
- the easy letter with 4 or more left jumps further next time (J1);
- otherwise the grade of the follow-ups done picks the next step, by the lift's phase where the
  grade leaves a choice (J4), one change per lift per session;
- the pace caps a load increase and more reps (D104); re-entry after a gap (J9);
- a session at rung 2 or more, or ended by pain, moves the lift neither forward nor back.

Sets past a cap never count (`LiftDone.counted`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from coach.strength import texts
from coach.strength.log import LiftDone, SessionDone
from coach.strength.rules_file import (
    LETTERS,
    Lift,
    RuleSet,
    harder_than,
    letter_index,
)
from coach.strength.settings import StrengthSettings

PLANNER_VERSION = 1


def _day(text: str) -> date:
    return date.fromisoformat(text)


def floor_to(kg: float, step: float) -> float:
    """Down to a multiple of `step` (weights are never rounded up)."""
    return round(math.floor(kg / step + 1e-9) * step, 3)


@dataclass
class State:
    """A lift's position, built from its sessions in order."""

    kg: float | None
    reps: int | None
    span: tuple[int, int] | None
    phase: str
    estimate: bool
    extra: int = 0  # follow-ups above the table's goal
    phase_since: str | None = None
    rated: int = 0
    sessions: int = 0
    last_date: str | None = None
    last_load_up: str | None = None
    reps_up_at: int | None = None
    misses: int = 0
    harder: int = 0
    lowest_good: int = 0
    reentry_left: int = 0
    no_progress: int = 0
    previous: tuple | None = None  # (kg, reps, letter index, counted) of the last rated RM
    change: str | None = None  # what the last session changed, as text


def initial_state(lift: Lift, rules: RuleSet) -> State:
    kg = floor_to(lift.estimate_kg, lift.increment_kg) if lift.estimate_kg is not None else None
    span = (lift.range_from, lift.range_to) if lift.tier == 3 else None
    return State(kg, lift.rm_reps, span, rules.phases.start, lift.estimate_kg is not None)


# --- harder than planned, and progress --------------------------------------------------------


def rm_letter(done) -> str:
    """The RM's letter as the rules read it: broken form counts as the hard letter."""
    return "hard" if done.form else done.letter


def lift_harder(lift: LiftDone, tier3_letter: str | None) -> bool:
    """J1: harder than planned. Tier 1 and 2: the RM's letter harder than its target, its reps
    missed, or a "draining" tap. Tier 3: a set harder than its target letter."""
    if lift.tier == 3:
        target = lift.target or tier3_letter
        return target is not None and any(harder_than(s.letter, target) for s in lift.range_sets)
    rm = lift.rm
    if rm is None or lift.target is None or lift.reps is None:
        return False
    return rm.reps < lift.reps or harder_than(rm_letter(rm), lift.target) or rm.draining


def poor_session(session: SessionDone, poor_lifts: int, tier3_letter: str | None) -> bool:
    """J13: a poor session has `poor_lifts` or more lifts harder than planned."""
    return sum(1 for lift in session.lifts if lift_harder(lift, tier3_letter)) >= poor_lifts


# --- applying one session ---------------------------------------------------------------------


def _band_ok(rules: RuleSet, tier: int, reps: int) -> bool:
    return reps >= 1 and tier in rules.tiers_for(reps)


def _main_sets(rules: RuleSet, lift: Lift, reps: int, letter: str):
    kind = rules.kind_for(lift.tier, reps, letter)
    return rules.sets_for(reps, kind.name) if kind else None


class _Session:
    """One application of a session's result to a lift's state."""

    def __init__(self, state: State, lift: Lift, rules: RuleSet, s: StrengthSettings, day: str):
        self.state, self.lift, self.rules, self.s, self.day = state, lift, rules, s, day

    def note(self, key: str, **values) -> None:
        self.state.change = texts.change_text(key, **values)

    # --- the actions --------------------------------------------------------------------------

    def heavier(self, increments: int = 1, reentry: bool = False) -> None:
        st = self.state
        if reentry:
            self.note("reentry_load")
            return
        if (
            st.last_load_up
            and (_day(self.day) - _day(st.last_load_up)).days < self.s.load_every_days
        ):
            self.note("pace_load", days=self.s.load_every_days)
            return
        if st.kg is None:
            self.note("hold")
            return
        st.kg = round(st.kg + increments * self.lift.increment_kg, 3)
        st.last_load_up = self.day
        st.extra = 0
        if increments == 1:
            self.note("heavier")
        else:
            self.note("heavier_more", n=increments)

    def lighter(self, increments: int = 1, key: str = "lighter", **values) -> None:
        st = self.state
        if st.kg is not None:
            st.kg = max(0.0, round(st.kg - increments * self.lift.increment_kg, 3))
        st.extra = 0
        self.note(key, **values)

    def more_reps(self) -> bool:
        st = self.state
        if st.reps_up_at is not None and st.sessions - st.reps_up_at < self.s.reps_every_sessions:
            self.note("pace_reps", n=self.s.reps_every_sessions)
            return True
        if st.reps is None or not _band_ok(self.rules, self.lift.tier, st.reps + 1):
            return False
        st.reps += 1
        st.reps_up_at = st.sessions
        st.extra = 0
        self.note("more_reps")
        return True

    def more_follow_ups(self) -> bool:
        st = self.state
        main = _main_sets(self.rules, self.lift, st.reps, self.rules.rm.letter)
        if main is None or main.sets + st.extra + 1 > main.limit:
            return False
        st.extra += 1
        self.note("more_follow_ups")
        return True

    def fewer_reps(self, cut: int, times: int | None = None) -> None:
        """Fewer reps on the RM: J1's "effort too high" (`times` harder in a row), or a grade's
        next step (`times` None). Never out of the lift's tier band."""
        st = self.state
        if st.reps is None or cut < 1 or not _band_ok(self.rules, self.lift.tier, st.reps - cut):
            self.note("harder" if times else "hold")
            return
        st.reps -= cut
        st.extra = 0
        if times:
            self.note("fewer_reps", n=cut, times=times)
        else:
            self.note("fewer_reps_grade", n=cut)

    def switch_to_intensifying(self, reentry: bool = False) -> bool:
        st, phases = self.state, self.rules.phases
        if reentry or not self._phase_old_enough():
            return False
        reps = (st.reps or 0) + phases.switch_reps
        if not _band_ok(self.rules, self.lift.tier, reps):
            return False
        if st.last_load_up and (
            (_day(self.day) - _day(st.last_load_up)).days < self.s.load_every_days
        ):
            return False
        st.reps = reps
        if st.kg is not None:
            st.kg = round(st.kg + phases.switch_load * self.lift.increment_kg, 3)
            st.last_load_up = self.day
        st.extra = 0
        st.phase, st.phase_since, st.lowest_good = "intensifying", self.day, 0
        self.note("to_intensifying", reps=reps, n=phases.switch_load)
        return True

    def _phase_old_enough(self) -> bool:
        since = self.state.phase_since
        if since is None:
            return False
        return (_day(self.day) - _day(since)).days >= 7 * self.rules.phases.min_weeks

    def act(self, action: str, reentry: bool) -> None:
        """One change per lift per session (J4); a blocked change falls back to the next lever,
        then to holding."""
        st, phases = self.state, self.rules.phases
        if action == "by_phase":
            action = (
                phases.accumulating_step if st.phase == "accumulating" else phases.intensifying_step
            )
        if action == "heavier":
            self.heavier(reentry=reentry)
        elif action == "lighter":
            self.lighter()
        elif action == "fewer_reps":
            self.fewer_reps(1)
        elif action == "more_reps":
            if not self.more_reps() and not self._extend_or_switch(reentry):
                self.note("hold")
        elif action == "more_follow_ups":
            if not self._extend_or_switch(reentry):
                self.note("hold")
        else:
            self.note("hold")

    def _extend_or_switch(self, reentry: bool = False) -> bool:
        if self.more_follow_ups():
            return True
        return self.state.phase == "accumulating" and self.switch_to_intensifying(reentry)


def _progress(state: State, kg: float | None, reps: int, letter: str, counted: int) -> bool:
    """W1's forms the log can show: more weight, more reps at a weight, the same RM at an easier
    letter, or more follow-ups at the same RM."""
    if state.previous is None:
        return True
    p_kg, p_reps, p_letter, p_counted = state.previous
    if kg is None or p_kg is None:
        return False
    if kg > p_kg:
        return True
    if kg < p_kg:
        return False
    if reps != p_reps:
        return reps > p_reps
    if letter_index(letter) != p_letter:
        return letter_index(letter) < p_letter
    return counted > p_counted


def apply_session(
    state: State,
    lift: Lift,
    done: LiftDone,
    session: SessionDone,
    rules: RuleSet,
    s: StrengthSettings,
) -> None:
    """Update `state` with one session's result for this lift."""
    day = session.date
    gap = (_day(day) - _day(state.last_date)).days if state.last_date else None
    if gap is not None and gap >= s.reentry_days:
        state.reentry_left = s.reentry_sessions
    reentry = state.reentry_left > 0
    # What the phone actually used: held repeats and re-entry variants change the plan there.
    if lift.tier < 3:
        if done.kg is not None:
            state.kg = done.kg
        if done.reps is not None:
            state.reps = done.reps
    state.sessions += 1
    state.last_date = day
    if state.phase_since is None:
        state.phase_since = day
    step = _Session(state, lift, rules, s, day)
    if done.ended == "pain":
        step.note("pain")
    elif not done.done:
        step.note("skipped")
    elif done.held:
        step.note("held")
    elif lift.tier == 3:
        _apply_range(step, done, reentry)
    else:
        _apply_rm(step, done, reentry)
    if done.done and state.reentry_left > 0:
        state.reentry_left -= 1


def _apply_rm(step: _Session, done: LiftDone, reentry: bool) -> None:
    st, rules = step.state, step.rules
    rm = done.rm
    if rm is None:
        step.note("hold")
        return
    st.rated += 1
    st.estimate = False
    if rm.kg is not None:
        st.kg = rm.kg
    target = done.target or rules.rm.letter
    reps_target = done.reps or st.reps or rm.reps
    letter = rm_letter(rm)
    counted = done.counted
    progressed = _progress(st, rm.kg, rm.reps, letter, counted)
    st.no_progress = 0 if progressed else st.no_progress + 1
    st.previous = (rm.kg, rm.reps, letter_index(letter), counted)
    missed = rm.reps < reps_target
    if missed:
        st.misses += 1
        st.harder += 1
        if st.misses >= rules.rm.missed_lighter_after:
            st.misses = 0
            step.lighter(1, "missed_lighter", n=rules.rm.missed_lighter_after)
        else:
            step.note("missed")
        return
    st.misses = 0
    if harder_than(letter, target) or rm.draining:
        st.harder += 1
        if st.harder >= rules.rm.harder_in_a_row:
            times = st.harder
            st.harder = 0
            step.fewer_reps(rules.phases.effort_cut, times)
        else:
            step.note("harder")
        return
    st.harder = 0
    if letter == "easy" and rm.left4:
        step.heavier(rules.rm.far_easier_load, reentry=reentry)
        return
    grade = rules.grade_for(done.tier, reps_target, counted)
    if grade is None:
        step.note("hold")
        return
    if st.phase == "intensifying":
        st.lowest_good = st.lowest_good + 1 if grade == rules.phases.lowest_good else 0
        if st.lowest_good >= rules.phases.ends_after and step._phase_old_enough():
            st.phase, st.phase_since, st.lowest_good = "accumulating", step.day, 0
            step.note("to_accumulating", n=rules.phases.ends_after)
            return
    grade_step = rules.grade_steps[grade]
    action = grade_step.action(done.tier) or "hold"
    if grade_step.stalling and st.no_progress >= step.s.stall_sessions:
        action = grade_step.stalling
    step.act(action, reentry)


def _apply_range(step: _Session, done: LiftDone, reentry: bool) -> None:
    st, rules = step.state, step.rules
    sets = done.range_sets
    if not sets:
        step.note("hold")
        return
    st.rated += 1
    st.estimate = False
    if sets[0].kg is not None:
        st.kg = sets[0].kg
    low, high = done.range or st.span
    count = len(sets)
    total = sum(s.reps for s in sets)
    margin = rules.tiers[3].total_margin or 0
    planned = done.goal or count
    if total >= count * high + margin:
        step.heavier(reentry=reentry)
    elif total <= count * low - margin:
        step.lighter()
    elif rules.range_heavier_all_top and count >= planned and all(s.reps >= high for s in sets):
        step.heavier(reentry=reentry)
    else:
        step.note("hold")


# --- the prescription -------------------------------------------------------------------------


def warm_up(kg: float | None, ladder, floor_kg: float, increment: float) -> list[dict]:
    """The ladder's sets below the RM's weight, rounded down to the lift's increment, at least
    the floor weight, no weight twice."""
    if kg is None or not ladder:
        return []
    out: list[dict] = []
    for percent, reps in ladder:
        weight = max(floor_to(kg * percent / 100, increment), floor_kg)
        if weight >= kg or (out and weight <= out[-1]["kg"]):
            continue
        out.append({"kg": weight, "reps": reps})
    return out


def _branch(rules: RuleSet, s: StrengthSettings, lift: Lift, reps: int, letter: str, extra: int):
    kind = rules.kind_for(lift.tier, reps, letter)
    sets = rules.sets_for(reps, kind.name)
    goal = min(sets.sets + extra, sets.limit)
    cap = min(goal + s.cap_beyond_goal, sets.limit)
    return {
        "letter": letter,
        "kind": kind.name,
        "label": kind.label,
        "reps": rules.reps_for(reps, kind),
        "goal": goal,
        "cap": cap,
        "stop_from": kind.stop_from,
    }


def missed_table(rules: RuleSet) -> list[dict]:
    """J6: after a missed RM, the follow-ups for the reps reached, up to their goal, never
    extended. Rows for every tier-1 and tier-2 RM the bands allow, so the phone can pick."""
    rows = []
    for tier in (1, 2):
        for band in rules.bands:
            if tier not in band.tiers:
                continue
            for rm in range(band.rm_from, (band.rm_to or band.rm_from) + 1):
                for letter in LETTERS:
                    kind = rules.kind_for(tier, rm, letter)
                    sets = rules.sets_for(rm, kind.name)
                    rows.append(
                        {
                            "tier": tier,
                            "rm": rm,
                            "letter": letter,
                            "kind": kind.name,
                            "reps": rules.reps_for(rm, kind),
                            "goal": sets.sets,
                        }
                    )
    return rows


@dataclass
class LiftPlan:
    data: dict
    state: State


def prescribe(
    lift: Lift,
    state: State,
    due: date,
    rules: RuleSet,
    s: StrengthSettings,
    hard_allowed: bool,
) -> dict:
    """The lift's prescription for a session on `due`, with the alternatives the phone picks."""
    tier = rules.tiers[lift.tier]
    gap = (due - _day(state.last_date)).days if state.last_date else None
    reentry = state.reentry_left > 0 or (gap is not None and gap >= s.reentry_days)
    lighter = gap is not None and gap >= s.reentry_lighter_days
    kg = state.kg
    if lighter and kg is not None:
        kg = max(0.0, round(kg - lift.increment_kg, 3))
    reasons = []
    if state.estimate:
        reasons.append(texts.estimate_reason(lift.estimate_note))
    elif kg is None:
        reasons.append(texts.NO_ESTIMATE)
    if state.change:
        reasons.append(texts.change_reason(state.change))
    if state.no_progress >= s.stall_sessions:
        reasons.append(texts.stall_reason(state.no_progress))
    data: dict = {
        "lift": lift.lift,
        "tier": lift.tier,
        "region": lift.region,
        "lower": lift.lower,
        "added_load": lift.bodyweight,  # the weights shown are added load only (D52)
        "increment": lift.increment_kg,
        "kg": kg,
        "phase": state.phase,
        "estimate": state.estimate,
        "reentry": reentry,
        "rest": list(tier.rest_s),
    }
    ladder = rules.ladder(lift.warm_up)
    warm = tier.warm_up and not lift.bodyweight
    if reentry:
        reasons.append(texts.reentry_reason(gap or 0, lighter))
    if lift.tier == 3:
        low, high = state.span
        sets = lift.sets or (tier.sets[0] if s.tier3_low_end else tier.sets[1])
        data |= {
            "letter": tier.letter,
            "range": [low, high],
            "sets": sets,
            "warmup": warm_up(kg, ladder, rules.warm_up_floor_kg, lift.increment_kg)
            if warm
            else [],
        }
    else:
        letter = rules.rm.letter
        if state.rated < rules.rm.first_sessions:
            letter = "easy"
            reasons.append(texts.FIRST_SESSIONS)
        if reentry:
            letter = "easy"
        if letter == "hard" and not hard_allowed:
            letter = "middle"
        data |= {
            "letter": letter,
            "reps": state.reps,
            "rm_rest": list(tier.rm_rest_s or tier.rest_s),
            "branches": [
                _branch(rules, s, lift, state.reps, found, state.extra) for found in LETTERS
            ],
            "warmup": warm_up(kg, ladder, rules.warm_up_floor_kg, lift.increment_kg)
            if warm
            else [],
        }
    if not reentry and state.last_date:
        last = _day(state.last_date)
        lighter_kg = None if kg is None else max(0.0, round(kg - lift.increment_kg, 3))
        data |= {
            "gap_easy_from": (last + timedelta(days=s.reentry_days)).isoformat(),
            "gap_lighter_from": (last + timedelta(days=s.reentry_lighter_days)).isoformat(),
            "lighter_kg": lighter_kg,
            "lighter_warmup": (
                warm_up(lighter_kg, ladder, rules.warm_up_floor_kg, lift.increment_kg)
                if warm
                else []
            ),
        }
    data["phase_text"] = texts.phase_reason(state.phase, state.phase_since)
    data["reasons"] = reasons
    return data


# --- the rotation -----------------------------------------------------------------------------


def due_dates(
    sessions: tuple[str, ...],
    done_dates: list[date],
    last_session: str | None,
    as_of: date,
    s: StrengthSettings,
) -> list[tuple[str, date]]:
    """The next occurrence of each session in rotation order, by sessions done, not by weekday
    (J3): never more than `max_sessions_7d` in any 7 days, with `min_rest_days` between."""
    start = 0
    if last_session in sessions:
        start = (sessions.index(last_session) + 1) % len(sessions)
    order = [sessions[(start + i) % len(sessions)] for i in range(len(sessions))]
    dates = sorted(done_dates)
    out = []
    for key in order:
        day = as_of
        if dates:
            day = max(day, dates[-1] + timedelta(days=1 + s.min_rest_days))
        while sum(1 for d in dates if day - timedelta(days=6) <= d < day) >= s.max_sessions_7d:
            day += timedelta(days=1)
        out.append((key, day))
        dates.append(day)
    return out


@dataclass
class Plans:
    sessions: list[dict]  # in rotation order, the next first
    states: dict[str, State] = field(default_factory=dict)
    poor_steps: int = 0
    poor_part: str | None = None
    recent: list[str] = field(default_factory=list)  # the latest session dates, newest last
    seen: list[str] = field(default_factory=list)  # entry ids planned from
    log_until: str | None = None  # the latest submission planned from (UTC)


def history_by_lift(history: list[SessionDone]) -> dict[str, list[tuple[SessionDone, LiftDone]]]:
    out: dict[str, list] = {}
    for session in history:
        for done in session.lifts:
            out.setdefault(done.lift, []).append((session, done))
    return out


def lift_states(
    lifts: list[Lift], history: list[SessionDone], rules: RuleSet, s: StrengthSettings
) -> dict[str, State]:
    by_lift = history_by_lift(history)
    states = {}
    for lift in lifts:
        state = initial_state(lift, rules)
        for session, done in by_lift.get(lift.lift, []):
            if done.tier != lift.tier:
                continue  # the lift changed tier in the setup: its old sessions do not apply
            apply_session(state, lift, done, session, rules, s)
        states[lift.lift] = state
    return states


def make_plans(
    rules: RuleSet,
    s: StrengthSettings,
    lifts: list[Lift],
    history: list[SessionDone],
    as_of: date,
) -> Plans:
    """The next occurrence of every session in the rotation, from the log as given. A lift
    moved to micro-sessions (D109) leaves its session while micro-sessions are offered; its
    state is still kept, as the micro-sessions' starting point."""
    history = sorted(history, key=lambda x: (x.date, x.submitted_at, x.entry_id))
    states = lift_states(lifts, history, rules, s)
    done_dates = sorted({_day(x.date) for x in history})
    last = history[-1].session if history else None
    keys = tuple(k for k in rules.sessions if any(x.session == k for x in lifts))
    schedule = due_dates(keys or rules.sessions, done_dates, last, as_of, s)
    hard_dates = [
        _day(x.date)
        for x in history
        for done in x.lifts
        if done.target == "hard" and done.rm is not None
    ]
    sessions = []
    hard_used = False
    for key, due in schedule:
        recent_hard = any(due - timedelta(days=s.hard_every_days) < d <= due for d in hard_dates)
        planned = []
        here = [x for x in lifts if x.session == key and not (x.moved and s.micro_days)]
        for lift in here:
            allowed = rules.rm.letter == "hard" and not recent_hard and not hard_used
            data = prescribe(lift, states[lift.lift], due, rules, s, allowed)
            if data.get("letter") == "hard" and lift.tier < 3:
                hard_used = True
            planned.append(data)
        sessions.append({"session": key, "due": due.isoformat(), "lifts": planned})
    plans = Plans(sessions, states)
    plans.recent = [d.isoformat() for d in done_dates[-(s.max_sessions_7d + 2) :]]
    plans.seen = [x.entry_id for x in history[-12:]]
    plans.log_until = max((x.submitted_at for x in history), default=None)
    if s.poor_sessions and len(history) >= s.poor_in_a_row:
        tier3 = rules.tiers[3].letter
        last_sessions = history[-s.poor_in_a_row :]
        if all(poor_session(x, s.poor_lifts, tier3) for x in last_sessions):
            plans.poor_steps = s.poor_sessions_steps
            plans.poor_part = texts.poor_part(s.poor_in_a_row, s.poor_sessions_steps)
    return plans
