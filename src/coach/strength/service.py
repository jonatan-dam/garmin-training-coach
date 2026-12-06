"""Making the strength plans (M15 scope 3, 5, 9 and 10): the folder, the log and the dose
together, for `coach strength plan`, `coach update` and `coach publish`.

- `load_setup`: the rules file, the tables and the lifts, checked. Without a valid set the
  planner is off and the referee's own strength rules stay live.
- `history`: the strength sessions in the journal, as available when the plan is made.
- `make`: the plans for the next occurrence of every session, the dose for today, tomorrow and
  the days after, and the snapshot's `strength` block. With `[strength] mode = live` the plan is
  stored (unless a change still needs its note, D105); practice stores nothing (D106).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import pandas as pd

from coach.recommend import rules as referee_rules
from coach.recommend.facts import RecordView
from coach.strength import texts
from coach.strength.dose import dose_days
from coach.strength.engine import context_from
from coach.strength.log import MicroDone, SessionDone, micro_from_entries, sessions_from_entries
from coach.strength.micro import micro_block
from coach.strength.planner import PLANNER_VERSION, Plans, make_plans
from coach.strength.rules_file import (
    LETTERS,
    Lift,
    MicroItem,
    RuleSet,
    check_folder,
    read_lifts,
    read_micro,
)
from coach.strength.settings import StrengthConfig, StrengthSettings
from coach.strength.store import StrengthStore, fingerprint, plan_ref

SNAPSHOT_SCHEMA = 1


def strength_folder(settings) -> Path:
    folder = settings.strength.folder
    return Path(folder) if folder else settings.data_dir / "strength"


@dataclass
class Setup:
    rules: RuleSet | None
    lifts: list[Lift]
    problems: list[str]
    notes: list[str]
    parts: list[tuple[str, str]]
    # D109: the micro list. Its problems turn micro-sessions off, never the main plans.
    micro_items: list[MicroItem] = field(default_factory=list)
    micro_problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.rules is not None and bool(self.lifts) and not self.problems


def load_setup(folder: Path, s: StrengthSettings) -> Setup:
    check = check_folder(folder)
    if not check.ok:
        return Setup(None, [], check.problems, check.notes, check.parts)
    lifts = read_lifts(folder, check.rules, s.tier_limits())
    micro = read_micro(folder, lifts.lifts)
    return Setup(
        check.rules,
        lifts.lifts,
        lifts.problems,
        check.notes,
        check.parts,
        micro.items,
        micro.problems,
    )


def plan_lifts(setup: Setup, s: StrengthSettings) -> tuple[list[Lift], bool]:
    """The lifts as the plans use them, and whether micro-sessions are on (D109): with a
    weekday set (`micro_days`), something to plan (a micro item or a moved lift) and micro.csv
    checking. While they are off, a lift marked `move` stays in its main session."""
    moved = any(lift.moved for lift in setup.lifts)
    on = bool(s.micro_days) and not setup.micro_problems and (bool(setup.micro_items) or moved)
    if on:
        return setup.lifts, True
    return [replace(lift, micro=None) if lift.moved else lift for lift in setup.lifts], False


def _entries(journal_db: Path, made_at: datetime) -> list:
    """Journal entries submitted by `made_at` (no look-ahead)."""
    if not journal_db.exists():
        return []
    from coach.journal.store import JournalStore

    with JournalStore(journal_db) as journal:
        entries = journal.entries()
    limit = pd.Timestamp(made_at).tz_convert("UTC")
    return [e for e in entries if pd.Timestamp(e.submitted_at_utc) <= limit]


def history(journal_db: Path, made_at: datetime) -> tuple[list[SessionDone], list[str]]:
    """Main strength sessions submitted by `made_at` (no look-ahead), and invalid entries'
    ids. Micro-sessions are not in it (D109)."""
    return sessions_from_entries(_entries(journal_db, made_at))


def micro_history(journal_db: Path, made_at: datetime) -> list[MicroDone]:
    """Micro-sessions submitted by `made_at` (D109)."""
    return micro_from_entries(_entries(journal_db, made_at))


def referee_record(settings, made_at: datetime) -> RecordView | None:
    """Garmin's phases from the referee's record (read only), for the dose."""
    if not settings.referee_db_path.exists():
        return None
    from coach.recommend.store import RefereeStore

    with RefereeStore(settings.referee_db_path) as store:
        return store.record_view(made_at, made_at.date())


def inputs_of(
    lifts: list[Lift],
    sessions: list[SessionDone],
    as_of: str,
    micro_items: list[MicroItem] | None = None,
    micro: list[MicroDone] | None = None,
) -> dict:
    """What a plan was made from. The micro list and micro-sessions only once micro-sessions
    are offered (D109), so plans made before keep their inputs."""
    out = {
        "as_of": as_of,
        "lifts": [lift.as_dict() for lift in lifts],
        "history": [session.as_dict() for session in sessions],
    }
    if micro_items is not None:
        out["micro_items"] = [item.as_dict() for item in micro_items]
        out["micro_history"] = [done.as_dict() for done in micro or []]
    return out


def plan_output(plans: Plans, micro: dict | None = None) -> dict:
    out = {
        "sessions": plans.sessions,
        "poor_steps": plans.poor_steps,
        "poor_part": plans.poor_part,
        "recent": plans.recent,
        "seen": plans.seen,
        "log_until": plans.log_until,
    }
    if micro is not None:
        out["micro"] = micro
    return out


def _pairs(sets: list[dict]) -> list[list]:
    return [[item["kg"], item["reps"]] for item in sets]


def _lift_for_phone(lift: dict, session: str) -> dict:
    """A prescription as the phone carries it: labels by kind, warm-ups as [kg, reps] pairs."""
    out = {key: value for key, value in lift.items() if key not in ("warmup", "lighter_warmup")}
    out["session"] = session
    out["warmup"] = _pairs(lift.get("warmup") or [])
    if "lighter_warmup" in lift:
        out["lighter_warmup"] = _pairs(lift["lighter_warmup"])
    if "branches" in lift:
        out["branches"] = [
            {k: v for k, v in branch.items() if k not in ("label", "stop_from")}
            for branch in lift["branches"]
        ]
    return out


def snapshot_block(
    rules: RuleSet,
    config: StrengthConfig,
    plan: dict,
    constants: dict,
    days: list[dict],
    ref: str,
    made_at: str,
    problems: list[str] | None = None,
) -> dict:
    """The snapshot's `strength` key (D102 widens D52): every number the phone can show."""
    s = config.settings
    lifts, sessions = [], []
    for session in plan["sessions"]:
        indices = []
        for lift in session["lifts"]:
            indices.append(len(lifts))
            lifts.append(_lift_for_phone(lift, session["session"]))
        sessions.append({"session": session["session"], "due": session["due"], "lifts": indices})
    return {
        "schema": SNAPSHOT_SCHEMA,
        "mode": config.mode,
        "made_at": made_at,
        "plan": ref,
        "session_mode": config.session_mode,
        "rules_version": rules.version,
        "rules_date": rules.date,
        "letters": [
            {"letter": letter, "label": rules.label(letter), "text": rules.letter_texts[letter]}
            for letter in LETTERS
        ],
        "next": plan["sessions"][0]["session"] if plan["sessions"] else None,
        "sessions": sessions,
        "lifts": lifts,
        "poor_steps": plan["poor_steps"],
        "poor_part": plan["poor_part"],
        "recent": plan["recent"],
        "seen": plan["seen"],
        "log_until": plan.get("log_until"),
        "dose": constants,
        "days": days,
        "cutoffs": referee_rules.cutoffs(),
        "context": context_from(rules, s),
        "problems": list(problems or []),
        **(
            {
                "micro": {k: v for k, v in plan["micro"].items() if k != "items"},
                "micro_items": plan["micro"]["items"],
            }
            if plan.get("micro")
            else {}
        ),
        "texts": {
            "card_title": rules.card_title,
            "card_rules": list(rules.card_rules),
            "rungs": list(texts.RUNG_TEXTS),
            "leg_question": texts.LEG_QUESTION,
            "leg_yes": texts.LEG_YES,
            "heavy": texts.HEAVY_PART,
            "warm_up_question": texts.WARM_UP_QUESTION,
            "not_seen": texts.NOT_SEEN,
            "no_day_dose": texts.NO_DAY_DOSE,
            "no_phase_day": texts.NO_PHASE_DAY,
            "no_check_in": texts.NO_CHECK_IN,
            "no_plan_day": texts.NO_PLAN_DAY,
            "floor_sessions": texts.FLOOR_SESSIONS,
            "floor_rest_one": texts.FLOOR_REST_ONE,
            "floor_rest": texts.FLOOR_REST,
            "judgement": texts.JUDGEMENT,
            "footer": texts.FOOTER,
        },
    }


@dataclass
class Made:
    """The outcome of making plans: the block for the snapshot (None: nothing to publish),
    whether a plan was stored, and texts on what could not be done."""

    block: dict | None
    plan_id: int | None = None
    stored: bool = False
    problems: list[str] = field(default_factory=list)
    plans: Plans | None = None
    setup: Setup | None = None


def make(
    settings,
    tables,
    made_at: datetime,
    *,
    store: StrengthStore | None = None,
    dry_run: bool = False,
) -> Made:
    """The plans as of `made_at` (aware). Stores only with mode live and a store, never on a dry
    run; a change without its note publishes the last stored plan instead (D105)."""
    config: StrengthConfig = settings.strength
    s = config.settings
    setup = load_setup(settings.strength_dir, s)
    if not setup.ok:
        return Made(None, problems=setup.problems, setup=setup)
    rules = setup.rules
    entries = _entries(settings.journal_db_path, made_at)
    sessions, invalid = sessions_from_entries(entries)
    micro = micro_from_entries(entries)
    as_of = made_at.date()
    lifts, micro_on = plan_lifts(setup, s)
    plans = make_plans(rules, s, lifts, sessions, as_of)
    stamp = made_at.isoformat(timespec="seconds")
    constants, days = dose_days(
        tables, made_at, settings.referee.settings, referee_record(settings, made_at), s.phase_days
    )
    problems = (
        [f"strength entries that fail the checks, left out: {len(invalid)}"] if invalid else []
    )
    if s.micro_days and setup.micro_problems:
        problems.append(
            f"micro.csv has {len(setup.micro_problems)} problem"
            f"{'' if len(setup.micro_problems) == 1 else 's'}: no micro-sessions until it checks "
            "(`coach strength check` on the PC)."
        )
    storing = store is not None and config.mode == "live" and not dry_run
    start = store.micro_start() if store is not None and config.mode == "live" else None
    if micro_on and storing and start is None and not store.needs_note(rules.sha256, s.as_dict()):
        start = as_of.isoformat()
        store.add_switch(stamp, "micro", start)
    block_micro = (
        micro_block(rules, s, lifts, setup.micro_items, plans, sessions, micro, as_of, start)
        if micro_on
        else None
    )
    inputs = inputs_of(
        lifts,
        sessions,
        as_of.isoformat(),
        setup.micro_items if micro_on else None,
        micro if micro_on else None,
    )
    output = plan_output(plans, block_micro)
    ref = plan_ref(fingerprint(PLANNER_VERSION, rules.sha256, s.as_dict(), inputs))
    stored, plan_id = False, None
    if storing:
        if store.needs_note(rules.sha256, s.as_dict()):
            latest = store.latest_plan()
            problems.append(
                "The rules file, a table or a setting changed: no new plan until `coach strength "
                'note "reason"`. The phone keeps the last published plan.'
            )
            old_rules = check_files_cached(store, latest.rules_sha256)
            block = snapshot_block(
                old_rules or rules,
                config,
                latest.plan,
                constants,
                days,
                latest.ref,
                latest.made_at,
                problems,
            )
            return Made(block, latest.id, False, problems, plans, setup)
        store.add_rules(rules.sha256, rules.version, rules.date, rules.files, stamp)
        plan_id, stored = store.add_plan(
            stamp,
            as_of.isoformat(),
            PLANNER_VERSION,
            rules.sha256,
            rules.version,
            s.as_dict(),
            inputs,
            output,
        )
    block = snapshot_block(rules, config, output, constants, days, ref, stamp, problems)
    return Made(block, plan_id, stored, problems, plans, setup)


def recorded_switch(path: Path) -> str | None:
    """The switch date recorded in `strength.sqlite`; None without the file (none is made)."""
    if not path.exists():
        return None
    with StrengthStore(path) as store:
        return store.switch_date()


def record_switch(store: StrengthStore, config: StrengthConfig, now: datetime) -> None:
    """The switch (D106): the day `live` is first seen is recorded, once."""
    if config.mode == "live" and store.switch_date() is None:
        day = config.switch_date or now.date().isoformat()
        store.add_switch(now.isoformat(timespec="seconds"), "live", day)


def card_facts(
    block: dict,
    switch_date: str,
    reviews: list[dict],
    review_weeks: tuple[int, ...],
    made_at: datetime,
    micro_start: str | None = None,
) -> dict:
    """The planner's facts for the referee's cards from the switch date on (rules version 3,
    D106): the session the phone shows next, from the published block, with what turns the
    day's steps into its rung, and what makes a review of the strength plans due. Reviews done
    after `made_at` are not seen (no look-ahead)."""
    made = made_at.isoformat(timespec="seconds")
    done = [r["done_at"][:10] for r in reviews if r["done_at"] <= made]
    context = block["context"]
    return {
        "switch_date": switch_date,
        "plan": block["plan"],
        "session": block["next"],
        "poor_steps": block["poor_steps"],
        "poor_part": block["poor_part"],
        "session_dates": list(block["recent"]),
        "rung_starts": list(context["rung_starts"]),
        "max_sessions_7d": context["max_sessions_7d"],
        "min_rest_days": context["min_rest_days"],
        "review_weeks": list(review_weeks),
        "last_review": max(done) if done else None,
        # D109: rules version 4 from the first day micro-sessions are offered, on its days.
        **(
            {"micro_from": micro_start, "micro_days": list(block["micro"]["days"])}
            if micro_start and block.get("micro")
            else {}
        ),
    }


def plan_for_update(settings, tables, now: datetime) -> tuple[Made, dict | None]:
    """What `coach update`, `coach publish` and `coach today` make (D106). Live: the switch is
    recorded once, the plan stored (D105's note gate applies), and the planner's facts for the
    referee's cards returned. Practice: nothing is stored and the cards keep M9's strength line
    (None). Without a valid setup there is no block, and no facts either."""
    config: StrengthConfig = settings.strength
    if config.mode != "live":
        return make(settings, tables, now), None
    with StrengthStore(settings.strength_db_path) as store:
        record_switch(store, config, now)
        made = make(settings, tables, now, store=store)
        if made.stored:
            store.backup_to(settings.backup_dir / settings.strength_db_path.name)
        if made.block is None or made.block["next"] is None:
            return made, None
        weeks = config.settings.review_weeks
        facts = card_facts(
            made.block, store.switch_date(), store.reviews(), weeks, now, store.micro_start()
        )
        return made, facts


def check_files_cached(store: StrengthStore, sha: str) -> RuleSet | None:
    from coach.strength.rules_file import check_files

    files = store.rules_files(sha)
    if files is None:
        return None
    return check_files(files).rules
