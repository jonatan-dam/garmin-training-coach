"""`coach strength …` (M15 scope 12 and 14): init, check, setup, plan, card, replay, review and
note. The rules file, tables and lifts live in the data folder's `strength` (D98)."""

from __future__ import annotations

import codecs
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from coach.config import ConfigError, load_settings
from coach.strength.card import card_html, card_text
from coach.strength.dose import session_dose
from coach.strength.rules_file import (
    LIFTS_FILE,
    LIFTS_PROPOSED,
    RULES_FILE,
    check_folder,
    parse_rules_toml,
    read_lifts,
    show_tables,
    write_templates,
)
from coach.strength.settings import parse_set, with_changes

CARD_NAME = "strength_card.html"


def _now() -> datetime:
    return datetime.now().astimezone()


def _tables(settings):
    from coach.analysis import views

    tables = views.load_tables(settings.processed_dir)
    if tables.busy:
        raise ConfigError("A rebuild is replacing tables right now. Try again in a moment.")
    return tables


def cmd_init(_args) -> int:
    settings = load_settings()
    folder = settings.strength_dir
    written = write_templates(folder)
    if written:
        say(f"Wrote {len(written)} empty templates into {folder}:")
        for path in written:
            say(f"  {path.relative_to(folder)}")
    else:
        say(f"Nothing to write: the templates already exist in {folder}.")
    say(
        "Type the tables' values from your copy, then `coach strength check`. The rules file "
        "(rules.toml) is drafted separately and reviewed by you."
    )
    return 0


def cmd_check(args) -> int:
    settings = load_settings()
    folder = settings.strength_dir
    check = check_folder(folder)
    say(f"Strength folder: {folder}")
    if check.rules is not None:
        r = check.rules
        say(f"Rules file: version {r.version} of {r.date}, SHA-256 {r.sha256[:12]}…")
    for problem in check.problems:
        say(f"  problem: {problem}")
    for note in check.notes:
        say(f"  note: {note}")
    lifts_ok, micro_status = False, None
    if check.rules is not None:
        lifts = read_lifts(folder, check.rules, settings.strength.settings.tier_limits())
        for problem in lifts.problems:
            say(f"  problem: {problem}")
        lifts_ok = lifts.ok
        if lifts.lifts:
            counts = {}
            for lift in lifts.lifts:
                counts[lift.session] = counts.get(lift.session, 0) + 1
            say(
                f"Lifts: {len(lifts.lifts)} ("
                + ", ".join(f"session {k} {n}" for k, n in counts.items())
                + ")."
            )
        micro_status = _check_micro(folder, lifts.lifts, settings.strength.settings)
    say("What can run:")
    for part, status in check.parts:
        say(f"  {part}: {status}")
    if check.rules is not None and not lifts_ok:
        say("  The planner: off until lifts.csv checks too")
    micro_ok = True
    if micro_status is not None:
        micro_ok, status = micro_status
        if micro_ok and not lifts_ok:
            status = "off while the planner is off"
        say(f"  Micro-sessions: {status}")
    if args.show:
        say()
        say(show_tables(folder).rstrip())
    return 0 if check.ok and lifts_ok and micro_ok else 1


def _check_micro(folder, lifts, s) -> tuple[bool, str]:
    """micro.csv against lifts.csv, and whether micro-sessions can run (D109): (checks, what
    can run). Its problems turn micro-sessions off, never the main plans."""
    from coach.strength.micro import WEEKDAYS
    from coach.strength.rules_file import MICRO_FILE, MICRO_KINDS, read_micro

    micro = read_micro(folder, lifts)
    for problem in micro.problems:
        say(f"  problem: {problem}")
    moved = sum(1 for lift in lifts if lift.moved)
    if micro.text is not None or moved:
        kinds = ", ".join(
            f"{sum(item.kind == kind for item in micro.items)} {kind}" for kind in MICRO_KINDS
        )
        say(
            f"Micro list: {len(micro.items)} item{'' if len(micro.items) == 1 else 's'} "
            f"({kinds}); {moved} lift{'' if moved == 1 else 's'} moved from the main sessions."
        )
    if micro.problems:
        return False, f"off until {MICRO_FILE} checks (the main plans are not affected)"
    if not s.micro_days:
        return True, "off (no weekdays set: `micro_days`)"
    if not micro.items and not moved:
        return True, f"off (nothing to plan: no {MICRO_FILE} items and no lift marked `move`)"
    days = ", ".join(WEEKDAYS[d - 1] for d in s.micro_days)
    return True, f"on ({days})"


def cmd_setup(_args) -> int:
    from coach.analysis import views
    from coach.features.exercises import read_exercise_list
    from coach.strength.setup import lifts_csv, propose

    settings = load_settings()
    folder = settings.strength_dir
    rules_path = folder / RULES_FILE
    if not rules_path.exists():
        raise ConfigError(f"No {RULES_FILE} in {folder}: the setup reads its [template].")
    # Only the template is needed: the tables can still be empty at this point.
    parsed, problems = parse_rules_toml(rules_path.read_text(encoding="utf-8"))
    template = [p for p in problems if "[template]" in p]
    if parsed is None or template or not parsed["slots"]:
        raise ConfigError(
            "The rules file's [template] has problems or no slots; `coach strength check` "
            "lists them."
        )
    tables = views.load_tables(settings.processed_dir, files={"mf_sets": "mf_sets.parquet"})
    regions, _issues = read_exercise_list(settings.exercise_regions_path)
    week = SimpleNamespace(slots=parsed["slots"])
    lifts, notes = propose(week, tables.get("mf_sets"), regions, _now().date())
    target = folder / LIFTS_FILE
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if len([line for line in existing.splitlines() if line.strip()]) > 1:
        target = folder / LIFTS_PROPOSED
    target.write_text(lifts_csv(lifts), encoding="utf-8")
    estimates = sum(1 for lift in lifts if lift.estimate_kg is not None)
    say(
        f"Proposed {len(lifts)} lifts ({estimates} with a starting estimate) in {target}. "
        "Open it to confirm or edit: lift, tier, session, step, region and estimate."
    )
    for note in notes:
        say(f"  {note}")
    if target.name == LIFTS_PROPOSED:
        say(f"{LIFTS_FILE} already has lifts, so it was left as it is.")
    return 0


def _check_in(tables, day: date):
    from coach.recommend.referee import check_in_for

    found = check_in_for(tables, day)
    return found.answers if found else None


def pc_dose(block: dict, s, tables, day: date):
    """The dose of a session on `day` as the PC sees it: the synced check-in, if any."""
    answers = _check_in(tables, day)
    return session_dose(
        block["dose"],
        block["days"],
        block["cutoffs"],
        day,
        answers,
        s,
        block["poor_steps"],
        block["poor_part"],
        block["recent"],
    )


def _plan_text(block: dict, s, tables, today: date) -> str:
    lines = []
    for session in block["sessions"]:
        due = date.fromisoformat(session["due"])
        day = max(due, today)
        dose = pc_dose(block, s, tables, day)
        rung = None if dose.none else dose.rung
        parts = dose.parts if not dose.none else [dose.text or ""]
        lines.append(card_text(block, session["session"], day, rung, parts, dose.info))
        lines.append("-" * 60)
    return "\n".join(lines)


def cmd_plan(args) -> int:
    from coach.strength.service import make
    from coach.strength.store import StrengthStore

    settings = load_settings()
    tables = _tables(settings)
    now = _now()
    config = settings.strength
    dry = args.dry_run or config.mode != "live"
    if dry:
        made = make(settings, tables, now, dry_run=True)
    else:
        with StrengthStore(settings.strength_db_path) as store:
            made = make(settings, tables, now, store=store)
            if made.stored:
                store.backup_to(settings.backup_dir / settings.strength_db_path.name)
    if made.block is None:
        say("The planner is off:")
        for problem in made.problems:
            say(f"  {problem}")
        return 1
    say(_plan_text(made.block, config.settings, tables, now.date()))
    for problem in made.problems:
        say(problem)
    if dry:
        why = "--dry-run" if args.dry_run else f"[strength] mode is {config.mode}"
        say(f"Nothing stored ({why}).")
    else:
        say("Stored as a new plan." if made.stored else "The same plan as the last stored one.")
    return 0


def cmd_card(args) -> int:
    from coach.strength.service import make

    settings = load_settings()
    tables = _tables(settings)
    now = _now()
    made = make(settings, tables, now, dry_run=True)
    if made.block is None:
        say("The planner is off: `coach strength check` lists why.")
        return 1
    block = made.block
    key = args.session or block["next"]
    if key not in [s["session"] for s in block["sessions"]]:
        raise ConfigError(f"No session {key!r} in the rotation.")
    day = args.date or now.date()
    dose = pc_dose(block, settings.strength.settings, tables, day)
    rung = None if dose.none else dose.rung
    parts = dose.parts if not dose.none else [dose.text or ""]
    say(card_text(block, key, day, rung, parts, dose.info))
    path = args.html or settings.db_dir / CARD_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(card_html(block, key, day, rung, parts, dose.info), encoding="utf-8")
    say(f"\nThe page for printing: {path}")
    return 0


def cmd_replay(args) -> int:
    from coach.strength.reports import replay_text
    from coach.strength.store import StrengthStore

    settings = load_settings()
    changes = dict(parse_set(text) for text in args.set or [])
    with_changes(settings.strength.settings, changes)
    if not settings.strength_db_path.exists():
        say("No stored strength plans yet: plans are stored once `[strength] mode = live`.")
        return 0
    with StrengthStore(settings.strength_db_path) as store:
        say(replay_text(store, changes, args.sessions))
    return 0


def cmd_review(args) -> int:
    from coach.strength.micro import micro_review_lines
    from coach.strength.reports import review_text
    from coach.strength.service import history
    from coach.strength.store import StrengthStore

    settings = load_settings()
    now = _now()
    end = args.to_date or now.date() - timedelta(days=1)
    sessions, _invalid = history(settings.journal_db_path, now)
    start = args.from_date or (date.fromisoformat(sessions[0].date) if sessions else end)
    if start > end:
        say(f"Nothing to review: the period would start {start} and end {end}.")
        return 0
    tables = _tables(settings)
    check = check_folder(settings.strength_dir)
    tier3 = check.rules.tiers[3].letter if check.rules else None
    s = settings.strength.settings
    micro = micro_review_lines(tables.get("micro_sessions"), tables.get("session_load"), start, end)
    with StrengthStore(settings.strength_db_path) as store:
        say(
            review_text(
                sessions,
                tables.get("journal_morning"),
                start,
                end,
                tier3,
                s.poor_lifts,
                store,
                micro,
            )
        )
        store.add_review(now.isoformat(timespec="seconds"), start, end)
        store.backup_to(settings.backup_dir / settings.strength_db_path.name)
    say(f"\nRecorded as a review of {start} .. {end}.")
    return 0


def cmd_note(args) -> int:
    from coach.strength.store import StrengthStore

    settings = load_settings()
    text = " ".join(args.text).strip()
    if not text:
        raise ConfigError(
            'Write a short note, e.g. `coach strength note "cap_beyond_goal 1 to 0"`.'
        )
    check = check_folder(settings.strength_dir)
    with StrengthStore(settings.strength_db_path) as store:
        store.add_note(
            _now().isoformat(timespec="seconds"),
            text[:500],
            settings.strength.settings.as_dict(),
            check.rules.sha256 if check.rules else None,
        )
        store.backup_to(settings.backup_dir / settings.strength_db_path.name)
    say("Noted, with today's date, the current strength settings and the rules file's version.")
    return 0


COMMANDS = {
    "init": cmd_init,
    "check": cmd_check,
    "setup": cmd_setup,
    "plan": cmd_plan,
    "card": cmd_card,
    "replay": cmd_replay,
    "review": cmd_review,
    "note": cmd_note,
}


def add_parser(sub, date_type, positive_int) -> None:
    from pathlib import Path

    strength = sub.add_parser(
        "strength", help="the strength planner: rules file, lifts, plans, card, replay, review"
    ).add_subparsers(dest="strength_command", required=True)
    strength.add_parser("init", help="write empty table templates into the strength folder")
    check = strength.add_parser("check", help="check the rules file, tables and lifts")
    check.add_argument("--show", action="store_true", help="print each table as typed")
    strength.add_parser("setup", help="propose lifts.csv from your MacroFactor history")
    plan = strength.add_parser("plan", help="print the next occurrence of each session")
    plan.add_argument("--dry-run", action="store_true", help="store nothing")
    card = strength.add_parser("card", help="the card for a session, and a page for printing")
    card.add_argument("--session", default=None, help="the session (default: the next)")
    card.add_argument("--date", type=date_type, default=None, help="YYYY-MM-DD (default today)")
    card.add_argument("--html", type=Path, default=None, help="where to write the page")
    replay = strength.add_parser("replay", help="recompute stored plans with other settings")
    replay.add_argument("--set", action="append", metavar="NAME=VALUE", help="a setting to try")
    replay.add_argument("--sessions", type=positive_int, default=12, help="sessions back (12)")
    review = strength.add_parser("review", help="describe a period of strength sessions")
    review.add_argument("--from", dest="from_date", type=date_type, default=None)
    review.add_argument("--to", dest="to_date", type=date_type, default=None)
    note = strength.add_parser("note", help="record why a rules file, table or setting changed")
    note.add_argument("text", nargs="+")


_ASCII = str.maketrans({"−": "-", "–": "-", "→": "->", "…": "...", "×": "x", "·": "-", "≤": "<="})


def say(text: str = "") -> None:
    """Print `text` as stdout can show it: UTF-8 as written, anything else as plain ASCII (piped
    Windows output, as cli._printable)."""
    try:
        utf8 = codecs.lookup(getattr(sys.stdout, "encoding", None) or "utf-8").name == "utf-8"
    except LookupError:
        utf8 = False
    if not utf8:
        text = text.translate(_ASCII).encode("ascii", errors="replace").decode("ascii")
    print(text)
