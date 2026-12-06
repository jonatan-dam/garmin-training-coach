"""The rules file and the tables (M15 scope 1, D98): their schema, loading, checking and templates.

Everything the method decides is read from the strength folder in the data folder, never from
the repository:

- ``rules.toml``: the decision tables and values (tiers, follow-up kinds by tier and letter, stops,
  rest, grades and next steps, phases, the warm-up's shape, the setup template and the card's
  texts). Each entry carries a ``rule`` naming where it comes from, or that it is the app's
  judgement. It has a version and a date.
- ``tables/*.csv``: per-RM values typed in by the user, with plain column headers
  (`coach strength init` writes empty templates).
- ``lifts.csv``: the user's lifts (`coach strength setup` proposes it).

`check_folder` checks every row and says which parts can run. Without a valid set the planner
stays off and the referee's own strength rules stay live. The engine below knows only generic
mechanisms; a made-up rules file in the tests exercises it.
"""

from __future__ import annotations

import csv
import hashlib
import io
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

LETTERS = ("easy", "middle", "hard")
ACTIONS = ("hold", "heavier", "lighter", "more_reps", "fewer_reps", "more_follow_ups", "by_phase")
PHASES = ("accumulating", "intensifying")
ADJUSTMENTS = ("longer_rest", "fewer_reps", "lighter")
REGIONS = ("lower", "upper", "other")
MAX_RM = 30  # no RM target above this many reps
MAX_SETS = 20

RULES_FILE = "rules.toml"
TABLES_DIR = "tables"
LIFTS_FILE = "lifts.csv"
LIFTS_PROPOSED = "lifts.proposed.csv"


# --- letters ----------------------------------------------------------------------------------


def letter_index(letter: str) -> int:
    return LETTERS.index(letter)


def harder_than(a: str, b: str) -> bool:
    """Whether letter `a` is harder than letter `b`."""
    return letter_index(a) > letter_index(b)


def max_letter(a: str, b: str) -> str:
    return a if letter_index(a) >= letter_index(b) else b


def min_letter(a: str, b: str) -> str:
    return a if letter_index(a) <= letter_index(b) else b


def one_harder(letter: str) -> str:
    return LETTERS[min(letter_index(letter) + 1, len(LETTERS) - 1)]


# --- the tables' templates --------------------------------------------------------------------


@dataclass(frozen=True)
class TableSpec:
    name: str
    filename: str
    columns: tuple[str, ...]
    required: bool
    about: str  # what the table holds, in generic words


TABLES = {
    "tier_bands": TableSpec(
        "tier_bands",
        "tier_bands.csv",
        ("rm_from", "rm_to", "tiers"),
        True,
        "which tiers each band of RM reps belongs to (rm_to empty: and up; tiers: 1, 2, 3 or "
        "two of them, as `1 2`)",
    ),
    "follow_up_sets": TableSpec(
        "follow_up_sets",
        "follow_up_sets.csv",
        ("rm", "follow_up", "sets", "sets_limit"),
        True,
        "per RM and follow-up kind: the goal in sets and the most the table allows (rm `11+`: "
        "that number and up)",
    ),
    "follow_up_reps": TableSpec(
        "follow_up_reps",
        "follow_up_reps.csv",
        ("rm", "follow_up", "reps_per_set", "sets", "extended_limit"),
        True,
        "per RM, for the kinds sized by a table: reps per set, sets and the extended limit",
    ),
    "grades": TableSpec(
        "grades",
        "grades.csv",
        ("tier", "rm", "done_from", "done_to", "grade"),
        True,
        "per tier and RM: the grade for a number of follow-ups done (done_to empty: and up)",
    ),
    "warm_ups": TableSpec(
        "warm_ups",
        "warm_ups.csv",
        ("ladder", "step", "percent", "reps"),
        False,
        "warm-up ladders: per step, the percent of the RM's weight and the reps (optional: "
        "without it the rules file's plain ladder is used)",
    ),
}
LIFT_COLUMNS = (
    "lift",
    "tier",
    "session",
    "order",
    "increment_kg",
    "region",
    "bodyweight",
    "rm_reps",
    "range_from",
    "range_to",
    "estimate_kg",
    "estimate_note",
    "warm_up",
    "sets",
    "micro",
)
# Columns a lifts.csv may leave out (files written before they existed stay valid).
OPTIONAL_LIFT_COLUMNS = ("sets", "micro")
# D109: `micro` = move takes a tier-3 lift out of its main session; its weekly sets are done in
# office micro-sessions instead.
MICRO_MOVE = "move"


def template_text(columns: tuple[str, ...]) -> str:
    return ",".join(columns) + "\n"


def write_templates(folder: Path) -> list[Path]:
    """`coach strength init`: empty tables (headers only) and an empty lifts file, never over an
    existing file. Returns the files written."""
    written = []
    tables = folder / TABLES_DIR
    tables.mkdir(parents=True, exist_ok=True)
    targets = [(tables / spec.filename, spec.columns) for spec in TABLES.values()]
    targets.append((folder / LIFTS_FILE, LIFT_COLUMNS))
    for path, columns in targets:
        if path.exists():
            continue
        path.write_text(template_text(columns), encoding="utf-8")
        written.append(path)
    return written


# --- the rule set -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Kind:
    name: str
    label: str
    reps: int | None  # fixed reps per set
    from_table: bool  # reps per set from follow_up_reps.csv
    range: bool  # as many reps as possible within the lift's range (tier 3)
    stop_from: str  # "target" or "actual": the RM letter a follow-up stop refers to
    rule: str
    # A kind sized by the tables may read another kind's rows (its sets, and its reps per set
    # plus `reps_offset`), e.g. the same sets with one rep fewer per set.
    table_kind: str = ""
    reps_offset: int = 0

    @property
    def table(self) -> str:
        return self.table_kind or self.name


@dataclass(frozen=True)
class Tier:
    number: int
    rm_rest_s: tuple[int, int] | None
    rest_s: tuple[int, int]
    warm_up: bool
    rule: str
    # tier 3 only
    letter: str | None = None
    sets: tuple[int, int] | None = None
    ranges: tuple[tuple[int, int], ...] = ()
    total_margin: int | None = None


@dataclass(frozen=True)
class Decision:
    tier: int
    rm_from: int
    rm_to: int | None  # None: and up
    letter: str | None  # None: any letter
    kind: str
    rule: str

    def covers(self, tier: int, rm: int, letter: str) -> bool:
        in_band = self.rm_from <= rm and (self.rm_to is None or rm <= self.rm_to)
        return self.tier == tier and in_band and self.letter in (None, letter)


@dataclass(frozen=True)
class Band:
    rm_from: int
    rm_to: int | None
    tiers: frozenset[int]


@dataclass(frozen=True)
class SetsRow:
    rm: int
    open_end: bool
    kind: str
    sets: int
    limit: int


@dataclass(frozen=True)
class RepsRow:
    rm: int
    open_end: bool
    kind: str
    reps: int
    sets: int
    limit: int


@dataclass(frozen=True)
class GradeRow:
    tier: int
    rm: int
    open_end: bool
    done_from: int
    done_to: int | None
    grade: str


@dataclass(frozen=True)
class GradeStep:
    grade: str
    tier1: str | None
    tier2: str | None
    stalling: str | None
    rule: str

    def action(self, tier: int) -> str | None:
        return self.tier1 if tier == 1 else self.tier2


@dataclass(frozen=True)
class Phases:
    start: str
    min_weeks: int
    lowest_good: str
    accumulating_step: str
    accumulating_then: str
    switch_reps: int  # the RM target's change when accumulating ends (negative: fewer)
    switch_load: int  # ... and the load step in increments
    intensifying_step: str
    ends_after: int  # sessions in a row at the lowest good grade that end intensifying
    effort_cut: int  # reps off the target for "effort too high"
    rule: str


@dataclass(frozen=True)
class RmRules:
    letter: str  # the RM's target letter outside the cases below
    first_sessions: int  # rated sessions at the easy letter for a new lift
    far_easier_load: int  # increments next time after the easy letter with 4 or more left
    harder_in_a_row: int  # "effort too high": harder than planned this many times in a row
    missed_lighter_after: int  # misses in a row at one weight before one increment lighter
    rule: str


@dataclass(frozen=True)
class Slot:
    session: str
    tier: int
    names: tuple[str, ...]  # patterns matched against exercise names (setup only)
    reps: int | None
    range: tuple[int, int] | None
    sets: int | None = None  # tier 3: the lift's own set count, else the rules file's


@dataclass(frozen=True)
class RuleSet:
    version: int
    date: str
    title: str
    letters: dict[str, str]
    letter_texts: dict[str, str]
    kinds: dict[str, Kind]
    tiers: dict[int, Tier]
    decisions: tuple[Decision, ...]
    stops_lowest: str
    rest_bounds_extra: bool
    stops_rule: str
    adjust_order: tuple[str, ...]
    longer_rest_s: int
    adjust_rule: str
    harder_rest_top: bool
    harder_shift_letter: bool
    harder_cap_at_goal: bool
    harder_rule: str
    grade_steps: dict[str, GradeStep]
    phases: Phases
    rm: RmRules
    range_heavier_all_top: bool
    range_rule: str
    warm_up_floor_kg: float
    plain_ladder: tuple[tuple[float, int], ...]
    warm_up_rule: str
    sessions: tuple[str, ...]
    slots: tuple[Slot, ...]
    template_rule: str
    card_title: str
    card_rules: tuple[str, ...]
    bands: tuple[Band, ...]
    sets_rows: tuple[SetsRow, ...]
    reps_rows: tuple[RepsRow, ...]
    grades: tuple[GradeRow, ...]
    ladders: dict[str, tuple[tuple[float, int], ...]]
    sha256: str
    files: dict[str, str] = field(default_factory=dict)

    # --- lookups ----------------------------------------------------------------------------

    def tiers_for(self, rm: int) -> frozenset[int]:
        for band in self.bands:
            if band.rm_from <= rm and (band.rm_to is None or rm <= band.rm_to):
                return band.tiers
        return frozenset()

    def kind_for(self, tier: int, rm: int, letter: str) -> Kind | None:
        """The follow-up kind after an RM of `rm` reps rated `letter`, in a `tier` slot: the
        first matching row of the decision table."""
        for decision in self.decisions:
            if decision.covers(tier, rm, letter):
                return self.kinds.get(decision.kind)
        return None

    def sets_for(self, rm: int, kind: str) -> SetsRow | None:
        """The follow_up_sets.csv row for a kind's name, read through its `table_kind`."""
        found = self.kinds.get(kind)
        return _by_rm(self.sets_rows, rm, found.table if found else kind)

    def reps_row(self, rm: int, kind: str) -> RepsRow | None:
        return _by_rm(self.reps_rows, rm, kind)

    def reps_for(self, rm: int, kind: Kind) -> int | None:
        """Reps per follow-up set after an RM of `rm` reps."""
        if kind.reps is not None:
            return kind.reps
        if kind.from_table:
            row = self.reps_row(rm, kind.table)
            return max(1, row.reps + kind.reps_offset) if row else None
        return None

    def grade_for(self, tier: int, rm: int, done: int) -> str | None:
        rows = [g for g in self.grades if g.tier == tier]
        exact = [g for g in rows if g.rm == rm]
        if not exact:
            below = [g for g in rows if g.open_end and g.rm <= rm]
            exact = [g for g in below if g.rm == max(r.rm for r in below)] if below else []
        for row in exact:
            if row.done_from <= done and (row.done_to is None or done <= row.done_to):
                return row.grade
        return None

    def ladder(self, name: str | None) -> tuple[tuple[float, int], ...]:
        if name and name in self.ladders:
            return self.ladders[name]
        return self.plain_ladder

    def label(self, letter: str) -> str:
        return self.letters.get(letter, letter)


def _by_rm(rows, rm: int, kind: str):
    same = [r for r in rows if r.kind == kind]
    for row in same:
        if row.rm == rm:
            return row
    open_rows = [r for r in same if r.open_end and r.rm <= rm]
    return max(open_rows, key=lambda r: r.rm) if open_rows else None


# --- reading rules.toml -----------------------------------------------------------------------


class _Problems:
    def __init__(self):
        self.items: list[str] = []

    def add(self, text: str) -> None:
        self.items.append(text)


def _take(table: dict, where: str, problems: _Problems, spec: dict[str, tuple]) -> dict:
    """Known keys from `table` by `spec` {key: (types, required)}; unknown keys are problems."""
    out = {}
    if not isinstance(table, dict):
        problems.add(f"{where}: expected a table")
        return out
    for key in sorted(set(table) - set(spec)):
        problems.add(f"{where}: unknown key `{key}`")
    for key, (types, required) in spec.items():
        if key not in table:
            if required:
                problems.add(f"{where}: `{key}` is missing")
            continue
        value = table[key]
        if not _is(value, types):
            problems.add(f"{where}: `{key}` has the wrong type")
            continue
        out[key] = value
    return out


def _is(value, types) -> bool:
    if isinstance(value, bool):
        return bool in types
    if int in types and isinstance(value, int):
        return True
    if float in types and isinstance(value, int | float):
        return True
    return any(t not in (int, float, bool) and isinstance(value, t) for t in types)


def _pair(value, where: str, problems: _Problems, low: int = 0, high: int = 3600):
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(isinstance(v, int) and not isinstance(v, bool) for v in value)
    ):
        problems.add(f"{where}: expected two whole numbers, as [from, to]")
        return None
    a, b = value
    if not low <= a <= b <= high:
        problems.add(f"{where}: expected {low} ≤ from ≤ to ≤ {high}")
        return None
    return (a, b)


def _letter(value, where: str, problems: _Problems, allow_any: bool = False) -> str | None:
    if allow_any and value == "any":
        return None
    if value not in LETTERS:
        options = ", ".join(LETTERS) + (", any" if allow_any else "")
        problems.add(f"{where}: expected one of {options}")
        return None
    return value


def _action(value, where: str, problems: _Problems) -> str | None:
    if value is None:
        return None
    if value not in ACTIONS:
        problems.add(f"{where}: expected one of {', '.join(ACTIONS)}")
        return None
    return value


S, N, F, B, L, D = (str,), (int,), (int, float), (bool,), (list,), (date, str)
RULE = (S, False)


def _parse_kinds(raw: dict, problems: _Problems) -> dict[str, Kind]:
    kinds = {}
    if not isinstance(raw, dict) or not raw:
        problems.add("rules.toml [kinds]: at least one follow-up kind is needed")
        return kinds
    for name, table in raw.items():
        where = f"rules.toml [kinds.{name}]"
        spec = {
            "label": (S, True),
            "reps": (N, False),
            "from_table": (B, False),
            "range": (B, False),
            "stop_from": (S, False),
            "table_kind": (S, False),
            "reps_offset": (N, False),
            "rule": RULE,
        }
        got = _take(table, where, problems, spec)
        if ("table_kind" in got or "reps_offset" in got) and not got.get("from_table"):
            problems.add(f"{where}: `table_kind` and `reps_offset` go with `from_table = true`")
        if not -10 <= got.get("reps_offset", 0) <= 10:
            problems.add(f"{where}: `reps_offset` must be from -10 to 10")
        ways = [got.get("reps") is not None, bool(got.get("from_table")), bool(got.get("range"))]
        if sum(ways) != 1:
            problems.add(
                f"{where}: give exactly one of `reps`, `from_table = true`, `range = true`"
            )
        reps = got.get("reps")
        if reps is not None and not 1 <= reps <= MAX_RM:
            problems.add(f"{where}: `reps` must be from 1 to {MAX_RM}")
        stop_from = got.get("stop_from", "actual")
        if stop_from not in ("target", "actual"):
            problems.add(f"{where}: `stop_from` must be target or actual")
        kinds[name] = Kind(
            name,
            got.get("label", name),
            reps,
            bool(got.get("from_table")),
            bool(got.get("range")),
            stop_from,
            got.get("rule", ""),
            got.get("table_kind", ""),
            got.get("reps_offset", 0),
        )
    for name, kind in kinds.items():
        base = kinds.get(kind.table_kind) if kind.table_kind else None
        if kind.table_kind and (base is None or not base.from_table or base.table_kind):
            problems.add(
                f"rules.toml [kinds.{name}]: `table_kind` must name a kind sized by the tables "
                "that reads its own rows"
            )
    return kinds


def _parse_tiers(raw: dict, problems: _Problems) -> dict[int, Tier]:
    tiers = {}
    for number in (1, 2, 3):
        where = f"rules.toml [tiers.{number}]"
        table = raw.get(str(number)) if isinstance(raw, dict) else None
        if table is None:
            problems.add(f"{where} is missing")
            continue
        spec = {"rm_rest_s": (L, number < 3), "rest_s": (L, True), "warm_up": (B, True)}
        spec["rule"] = RULE
        if number == 3:
            spec |= {
                "letter": (S, True),
                "sets": (L, True),
                "ranges": (L, True),
                "total_margin": (N, True),
            }
        got = _take(table, where, problems, spec)
        rm_rest = (
            _pair(got["rm_rest_s"], f"{where} rm_rest_s", problems) if "rm_rest_s" in got else None
        )
        rest = _pair(got.get("rest_s"), f"{where} rest_s", problems) if "rest_s" in got else None
        tier = Tier(number, rm_rest, rest or (0, 0), bool(got.get("warm_up")), got.get("rule", ""))
        if number == 3:
            letter = (
                _letter(got.get("letter"), f"{where} letter", problems) if "letter" in got else None
            )
            sets = (
                _pair(got.get("sets"), f"{where} sets", problems, 1, MAX_SETS)
                if "sets" in got
                else None
            )
            ranges = []
            for i, value in enumerate(got.get("ranges") or []):
                pair = _pair(value, f"{where} ranges[{i + 1}]", problems, 1, 100)
                if pair and pair[0] < pair[1]:
                    ranges.append(pair)
                elif pair:
                    problems.add(f"{where} ranges[{i + 1}]: from must be below to")
            margin = got.get("total_margin")
            if margin is not None and not 0 <= margin <= 100:
                problems.add(f"{where} total_margin: must be from 0 to 100")
            tier = Tier(
                3,
                None,
                rest or (0, 0),
                tier.warm_up,
                tier.rule,
                letter,
                sets,
                tuple(ranges),
                margin,
            )
        tiers[number] = tier
    if isinstance(raw, dict):
        for key in sorted(set(raw) - {"1", "2", "3"}):
            problems.add(f"rules.toml [tiers]: unknown tier `{key}`")
    return tiers


def _parse_decisions(raw, kinds: dict[str, Kind], problems: _Problems) -> tuple[Decision, ...]:
    out = []
    if not isinstance(raw, list) or not raw:
        problems.add("rules.toml [[follow_ups]]: the decision table has no rows")
        return ()
    for i, table in enumerate(raw, start=1):
        where = f"rules.toml [[follow_ups]] row {i}"
        spec = {"tier": (N, True), "rm": (L, True), "letter": (S, True), "kind": (S, True)}
        spec["rule"] = RULE
        got = _take(table, where, problems, spec)
        if len(got) < 4:
            continue
        if got["tier"] not in (1, 2):
            problems.add(f"{where}: tier must be 1 or 2 (tier 3 runs range sets)")
            continue
        band = got["rm"]
        ok = (
            isinstance(band, list)
            and len(band) == 2
            and isinstance(band[0], int)
            and (band[1] == "up" or isinstance(band[1], int))
        )
        if (
            not ok
            or not 1 <= band[0] <= MAX_RM
            or (band[1] != "up" and not band[0] <= band[1] <= MAX_RM)
        ):
            problems.add(f'{where}: rm must be [from, to] or [from, "up"], within 1 to {MAX_RM}')
            continue
        letter = got["letter"]
        if letter != "any" and letter not in LETTERS:
            problems.add(f"{where}: letter must be one of {', '.join(LETTERS)} or any")
            continue
        if got["kind"] not in kinds:
            problems.add(f"{where}: kind `{got['kind']}` is not in [kinds]")
            continue
        if kinds[got["kind"]].range:
            problems.add(f"{where}: kind `{got['kind']}` is a range kind, for tier 3 only")
            continue
        out.append(
            Decision(
                got["tier"],
                band[0],
                None if band[1] == "up" else band[1],
                None if letter == "any" else letter,
                got["kind"],
                got.get("rule", ""),
            )
        )
    return tuple(out)


def _parse_grade_steps(raw, problems: _Problems) -> dict[str, GradeStep]:
    out = {}
    if not isinstance(raw, dict) or not raw:
        problems.add("rules.toml [grade_steps]: no grades")
        return out
    for grade, table in raw.items():
        where = f"rules.toml [grade_steps.{grade}]"
        spec = {"tier1": (S, False), "tier2": (S, False), "stalling": (S, False), "rule": RULE}
        got = _take(table, where, problems, spec)
        tier1 = _action(got.get("tier1"), f"{where} tier1", problems)
        tier2 = _action(got.get("tier2"), f"{where} tier2", problems)
        stalling = _action(got.get("stalling"), f"{where} stalling", problems)
        if tier1 is None and tier2 is None:
            problems.add(f"{where}: give tier1, tier2 or both")
        out[grade] = GradeStep(grade, tier1, tier2, stalling, got.get("rule", ""))
    return out


def _parse_phases(raw, problems: _Problems) -> Phases | None:
    where = "rules.toml [phases]"
    if not isinstance(raw, dict):
        problems.add(f"{where} is missing")
        return None
    top = {k: v for k, v in raw.items() if k not in PHASES}
    spec = {"start": (S, True), "min_weeks": (N, True), "lowest_good": (S, True), "rule": RULE}
    got = _take(top, where, problems, spec)
    acc = _take(
        raw.get("accumulating", {}),
        f"{where}.accumulating",
        problems,
        {
            "step": (S, True),
            "then": (S, True),
            "switch_reps": (N, True),
            "switch_load": (N, True),
        },
    )
    inten = _take(
        raw.get("intensifying", {}),
        f"{where}.intensifying",
        problems,
        {"step": (S, True), "ends_after": (N, True), "effort_cut": (N, True)},
    )
    if got.get("start") not in PHASES:
        problems.add(f"{where} start: expected one of {', '.join(PHASES)}")
    for name, value in (
        ("accumulating.step", acc.get("step")),
        ("accumulating.then", acc.get("then")),
        ("intensifying.step", inten.get("step")),
    ):
        if value is not None and (value not in ACTIONS or value == "by_phase"):
            problems.add(f"{where}.{name}: expected an action other than by_phase")
    for name, value, low, high in (
        ("min_weeks", got.get("min_weeks"), 0, 52),
        ("accumulating.switch_reps", acc.get("switch_reps"), -10, 10),
        ("accumulating.switch_load", acc.get("switch_load"), 0, 10),
        ("intensifying.ends_after", inten.get("ends_after"), 1, 20),
        ("intensifying.effort_cut", inten.get("effort_cut"), 0, 10),
    ):
        if value is not None and not low <= value <= high:
            problems.add(f"{where}.{name}: must be from {low} to {high}")
    if not {"start", "min_weeks", "lowest_good"} <= set(got) or len(acc) < 4 or len(inten) < 3:
        return None
    return Phases(
        got["start"],
        got["min_weeks"],
        got["lowest_good"],
        acc["step"],
        acc["then"],
        acc["switch_reps"],
        acc["switch_load"],
        inten["step"],
        inten["ends_after"],
        inten["effort_cut"],
        got.get("rule", ""),
    )


def _parse_rm(raw, problems: _Problems) -> RmRules | None:
    where = "rules.toml [rm]"
    spec = {
        "letter": (S, True),
        "first_sessions": (N, True),
        "far_easier_load": (N, True),
        "harder_in_a_row": (N, True),
        "missed_lighter_after": (N, True),
        "rule": RULE,
    }
    got = _take(raw if isinstance(raw, dict) else {}, where, problems, spec)
    letter = _letter(got.get("letter"), f"{where} letter", problems) if "letter" in got else None
    for name, low, high in (
        ("first_sessions", 0, 10),
        ("far_easier_load", 1, 10),
        ("harder_in_a_row", 1, 10),
        ("missed_lighter_after", 1, 10),
    ):
        if name in got and not low <= got[name] <= high:
            problems.add(f"{where} {name}: must be from {low} to {high}")
    needed = {"first_sessions", "far_easier_load", "harder_in_a_row", "missed_lighter_after"}
    if letter is None or not needed <= set(got):
        return None
    return RmRules(
        letter,
        got["first_sessions"],
        got["far_easier_load"],
        got["harder_in_a_row"],
        got["missed_lighter_after"],
        got.get("rule", ""),
    )


def _parse_template(raw, problems: _Problems) -> tuple[tuple[str, ...], tuple[Slot, ...], str]:
    where = "rules.toml [template]"
    if not isinstance(raw, dict):
        problems.add(f"{where} is missing")
        return (), (), ""
    top = {k: v for k, v in raw.items() if k != "slots"}
    got = _take(top, where, problems, {"sessions": (L, True), "rule": RULE})
    sessions = tuple(got.get("sessions") or ())
    if not sessions or not all(isinstance(s, str) and s.strip() for s in sessions):
        problems.add(f'{where} sessions: expected session names, as ["A", "B", "C"]')
        sessions = ()
    if len(set(sessions)) != len(sessions):
        problems.add(f"{where} sessions: names must differ")
    slots = []
    for i, table in enumerate(raw.get("slots") or [], start=1):
        w = f"{where} slots row {i}"
        spec = {
            "session": (S, True),
            "tier": (N, True),
            "names": (L, False),
            "reps": (N, False),
            "range": (L, False),
            "sets": (N, False),
        }
        found = _take(table, w, problems, spec)
        if found.get("session") not in sessions:
            problems.add(f"{w}: session must be one of the template's sessions")
            continue
        if found.get("tier") not in (1, 2, 3):
            problems.add(f"{w}: tier must be 1, 2 or 3")
            continue
        names = tuple(n for n in found.get("names") or () if isinstance(n, str))
        rng = _pair(found["range"], f"{w} range", problems, 1, 100) if "range" in found else None
        reps = found.get("reps")
        if found["tier"] < 3 and (reps is None or not 1 <= reps <= MAX_RM):
            problems.add(f"{w}: a tier-1 or tier-2 slot needs reps from 1 to {MAX_RM}")
            continue
        if found["tier"] == 3 and rng is None:
            problems.add(f"{w}: a tier-3 slot needs a range, as [from, to]")
            continue
        sets = found.get("sets")
        if sets is not None and (found["tier"] != 3 or not 1 <= sets <= MAX_SETS):
            problems.add(f"{w}: sets is for tier-3 slots only, from 1 to {MAX_SETS}")
            continue
        slots.append(Slot(found["session"], found["tier"], names, reps, rng, sets))
    return sessions, tuple(slots), got.get("rule", "")


def parse_rules_toml(text: str) -> tuple[dict | None, list[str]]:
    """The parsed sections of rules.toml, or None, and the problems found."""
    problems = _Problems()
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return None, [f"rules.toml is not valid TOML: {error}"]
    known = {
        "rules",
        "letters",
        "kinds",
        "tiers",
        "follow_ups",
        "stops",
        "adjust",
        "harder",
        "grade_steps",
        "phases",
        "rm",
        "range_sets",
        "warm_up",
        "template",
        "card",
    }
    for key in sorted(set(raw) - known):
        problems.add(f"rules.toml: unknown section `{key}`")
    head = _take(
        raw.get("rules", {}),
        "rules.toml [rules]",
        problems,
        {"version": (N, True), "date": (D, True), "title": (S, True), "note": (S, False)},
    )
    letter_spec = {name: (S, True) for name in LETTERS}
    letter_spec |= {f"{name}_text": (S, True) for name in LETTERS}
    letters = _take(raw.get("letters", {}), "rules.toml [letters]", problems, letter_spec)
    kinds = _parse_kinds(raw.get("kinds"), problems)
    tiers = _parse_tiers(raw.get("tiers", {}), problems)
    decisions = _parse_decisions(raw.get("follow_ups"), kinds, problems)
    stops = _take(
        raw.get("stops", {}),
        "rules.toml [stops]",
        problems,
        {"lowest": (S, True), "rest_bounds_extra": (B, True), "rule": RULE},
    )
    if "lowest" in stops:
        _letter(stops["lowest"], "rules.toml [stops] lowest", problems)
    adjust = _take(
        raw.get("adjust", {}),
        "rules.toml [adjust]",
        problems,
        {"order": (L, True), "longer_rest_s": (N, True), "rule": RULE},
    )
    order = tuple(adjust.get("order") or ())
    if any(item not in ADJUSTMENTS for item in order) or len(set(order)) != len(order):
        problems.add(f"rules.toml [adjust] order: each of {', '.join(ADJUSTMENTS)} at most once")
    harder = _take(
        raw.get("harder", {}),
        "rules.toml [harder]",
        problems,
        {"rest_top": (B, True), "shift_letter": (B, True), "cap_at_goal": (B, True), "rule": RULE},
    )
    grade_steps = _parse_grade_steps(raw.get("grade_steps"), problems)
    phases = _parse_phases(raw.get("phases"), problems)
    if phases is not None and phases.lowest_good not in grade_steps:
        problems.add("rules.toml [phases] lowest_good: not a grade in [grade_steps]")
    rm = _parse_rm(raw.get("rm"), problems)
    range_sets = _take(
        raw.get("range_sets", {}),
        "rules.toml [range_sets]",
        problems,
        {"heavier_when_all_top": (B, True), "rule": RULE},
    )
    warm = _take(
        raw.get("warm_up", {}),
        "rules.toml [warm_up]",
        problems,
        {"floor_kg": (F, True), "plain_percent": (L, True), "plain_reps": (L, True), "rule": RULE},
    )
    ladder = _ladder(warm.get("plain_percent"), warm.get("plain_reps"), problems)
    sessions, slots, template_rule = _parse_template(raw.get("template"), problems)
    card = _take(
        raw.get("card", {}), "rules.toml [card]", problems, {"title": (S, True), "rules": (L, True)}
    )
    card_rules = tuple(card.get("rules") or ())
    if not all(isinstance(line, str) and 0 < len(line) <= 400 for line in card_rules):
        problems.add("rules.toml [card] rules: each line must be text of 1 to 400 characters")
    parsed = {
        "head": head,
        "letters": letters,
        "kinds": kinds,
        "tiers": tiers,
        "decisions": decisions,
        "stops": stops,
        "adjust": adjust,
        "harder": harder,
        "grade_steps": grade_steps,
        "phases": phases,
        "rm": rm,
        "range_sets": range_sets,
        "warm": warm,
        "ladder": ladder,
        "sessions": sessions,
        "slots": slots,
        "template_rule": template_rule,
        "card": card,
        "card_rules": card_rules,
    }
    return parsed, problems.items


def _ladder(percents, reps, problems: _Problems) -> tuple[tuple[float, int], ...]:
    where = "rules.toml [warm_up]"
    if percents is None or reps is None:
        return ()
    if len(percents) != len(reps) or not percents:
        problems.add(f"{where}: plain_percent and plain_reps need the same, non-zero length")
        return ()
    out = []
    for p, r in zip(percents, reps, strict=True):
        if not isinstance(p, int | float) or isinstance(p, bool) or not 0 < p < 100:
            problems.add(f"{where} plain_percent: each must be above 0 and below 100")
            return ()
        if not isinstance(r, int) or isinstance(r, bool) or not 1 <= r <= MAX_RM:
            problems.add(f"{where} plain_reps: each must be a whole number from 1 to {MAX_RM}")
            return ()
        out.append((float(p), r))
    if any(b[0] <= a[0] for a, b in zip(out, out[1:], strict=False)):
        problems.add(f"{where} plain_percent: must rise step by step")
        return ()
    return tuple(out)


# --- reading the tables -----------------------------------------------------------------------


def _rows(text: str, spec: TableSpec, problems: _Problems) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = tuple(h.strip() for h in (reader.fieldnames or ()))
    where = f"tables/{spec.filename}"
    missing = [c for c in spec.columns if c not in header]
    unknown = [c for c in header if c and c not in spec.columns]
    if missing:
        problems.add(f"{where}: missing columns {', '.join(missing)}")
        return []
    if unknown:
        problems.add(f"{where}: unknown columns {', '.join(unknown)}")
    rows = []
    for number, row in enumerate(reader, start=2):
        values = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        if not any(values.values()):
            continue
        values["_line"] = number
        rows.append(values)
    return rows


def _int(value: str, where: str, problems: _Problems, low: int, high: int) -> int | None:
    try:
        number = int(value)
    except ValueError:
        problems.add(f"{where}: `{value}` is not a whole number")
        return None
    if not low <= number <= high:
        problems.add(f"{where}: {number} is outside {low} to {high}")
        return None
    return number


def _rm(value: str, where: str, problems: _Problems) -> tuple[int, bool] | None:
    text = value.strip()
    open_end = text.endswith("+")
    number = _int(text.rstrip("+").strip(), where, problems, 1, MAX_RM)
    return None if number is None else (number, open_end)


def _parse_bands(rows: list[dict], problems: _Problems) -> tuple[Band, ...]:
    bands = []
    for row in rows:
        where = f"tables/tier_bands.csv line {row['_line']}"
        start = _int(row["rm_from"], f"{where} rm_from", problems, 1, MAX_RM)
        end = None
        if row["rm_to"]:
            end = _int(row["rm_to"], f"{where} rm_to", problems, 1, MAX_RM)
            if end is None:
                continue
        parts = row["tiers"].replace("/", " ").replace(",", " ").split()
        tiers = set()
        for part in parts:
            if part not in ("1", "2", "3"):
                problems.add(f"{where} tiers: `{row['tiers']}` should be tiers 1 to 3")
                tiers = set()
                break
            tiers.add(int(part))
        if start is None or not tiers:
            if not tiers and parts == []:
                problems.add(f"{where} tiers: empty")
            continue
        if end is not None and end < start:
            problems.add(f"{where}: rm_to is below rm_from")
            continue
        bands.append(Band(start, end, frozenset(tiers)))
    bands.sort(key=lambda b: b.rm_from)
    if not bands:
        problems.add("tables/tier_bands.csv: no rows")
        return ()
    expected = 1
    for band in bands:
        if band.rm_from < expected:
            problems.add(f"tables/tier_bands.csv: the band from {band.rm_from} overlaps another")
        elif band.rm_from > expected:
            problems.add(
                f"tables/tier_bands.csv: no band covers RM {expected} to {band.rm_from - 1}"
            )
        if band.rm_to is None:
            if band is not bands[-1]:
                problems.add("tables/tier_bands.csv: only the last band can be open-ended")
            expected = MAX_RM + 1
        else:
            expected = band.rm_to + 1
    if bands[-1].rm_to is not None:
        problems.add("tables/tier_bands.csv: the last band needs an empty rm_to (and up)")
    return tuple(bands)


def _check_rm_rows(rows, name: str, problems: _Problems) -> None:
    """Per kind: no RM twice, and an open-ended row only last."""
    by_kind: dict[str, list] = {}
    for row in rows:
        by_kind.setdefault(row.kind, []).append(row)
    for kind, same in by_kind.items():
        seen = {}
        for row in sorted(same, key=lambda r: r.rm):
            if row.rm in seen:
                problems.add(f"tables/{name}: {kind} has RM {row.rm} twice")
            seen[row.rm] = row
        opens = [r for r in same if r.open_end]
        if len(opens) > 1:
            problems.add(f"tables/{name}: {kind} has more than one open-ended (`+`) row")
        if opens and any(r.rm > opens[0].rm for r in same):
            problems.add(f"tables/{name}: {kind} has rows above its open-ended row (overlap)")


def _parse_sets(rows, kinds, problems) -> tuple[SetsRow, ...]:
    out = []
    for row in rows:
        where = f"tables/follow_up_sets.csv line {row['_line']}"
        rm = _rm(row["rm"], f"{where} rm", problems)
        kind = row["follow_up"]
        sets = _int(row["sets"], f"{where} sets", problems, 0, MAX_SETS)
        limit = _int(row["sets_limit"], f"{where} sets_limit", problems, 0, MAX_SETS)
        if kind not in kinds:
            problems.add(f"{where}: follow_up `{kind}` is not a kind in rules.toml")
            continue
        if None in (rm, sets, limit):
            continue
        if limit < sets:
            problems.add(f"{where}: sets_limit {limit} is below its goal of {sets} sets")
            continue
        out.append(SetsRow(rm[0], rm[1], kind, sets, limit))
    _check_rm_rows(out, "follow_up_sets.csv", problems)
    return tuple(out)


def _parse_reps(rows, kinds, problems) -> tuple[RepsRow, ...]:
    out = []
    for row in rows:
        where = f"tables/follow_up_reps.csv line {row['_line']}"
        rm = _rm(row["rm"], f"{where} rm", problems)
        kind = row["follow_up"]
        reps = _int(row["reps_per_set"], f"{where} reps_per_set", problems, 1, MAX_RM)
        sets = _int(row["sets"], f"{where} sets", problems, 0, MAX_SETS)
        limit = _int(row["extended_limit"], f"{where} extended_limit", problems, 0, MAX_SETS)
        if kind not in kinds or not kinds[kind].from_table:
            problems.add(f"{where}: follow_up `{kind}` is not a kind sized by this table")
            continue
        if None in (rm, reps, sets, limit):
            continue
        if limit < sets:
            problems.add(f"{where}: extended_limit {limit} is below its goal of {sets} sets")
            continue
        if reps > rm[0]:
            problems.add(f"{where}: {reps} reps per set is more than the RM's {rm[0]}")
            continue
        out.append(RepsRow(rm[0], rm[1], kind, reps, sets, limit))
    _check_rm_rows(out, "follow_up_reps.csv", problems)
    return tuple(out)


def _parse_grades(rows, problems) -> tuple[GradeRow, ...]:
    out = []
    for row in rows:
        where = f"tables/grades.csv line {row['_line']}"
        tier = _int(row["tier"], f"{where} tier", problems, 1, 2)
        rm = _rm(row["rm"], f"{where} rm", problems)
        done_from = _int(row["done_from"], f"{where} done_from", problems, 0, MAX_SETS)
        done_to = None
        if row["done_to"]:
            done_to = _int(row["done_to"], f"{where} done_to", problems, 0, MAX_SETS)
            if done_to is None:
                continue
        grade = row["grade"]
        if not grade:
            problems.add(f"{where}: grade is empty")
            continue
        if None in (tier, rm, done_from):
            continue
        if done_to is not None and done_to < done_from:
            problems.add(f"{where}: done_to is below done_from")
            continue
        out.append(GradeRow(tier, rm[0], rm[1], done_from, done_to, grade))
    groups: dict[tuple[int, int], list[GradeRow]] = {}
    for row in out:
        groups.setdefault((row.tier, row.rm), []).append(row)
    for (tier, rm), same in sorted(groups.items()):
        same.sort(key=lambda r: r.done_from)
        expected = same[0].done_from
        for row in same:
            if row.done_from < expected:
                problems.add(f"tables/grades.csv: tier {tier}, RM {rm}: done counts overlap")
            elif row.done_from > expected:
                problems.add(
                    f"tables/grades.csv: tier {tier}, RM {rm}: no grade for {expected} to "
                    f"{row.done_from - 1} done"
                )
            expected = MAX_SETS + 1 if row.done_to is None else row.done_to + 1
            if row.done_to is None and row is not same[-1]:
                problems.add(f"tables/grades.csv: tier {tier}, RM {rm}: an open row must be last")
    return tuple(out)


def _parse_ladders(rows, problems) -> dict[str, tuple[tuple[float, int], ...]]:
    ladders: dict[str, list] = {}
    for row in rows:
        where = f"tables/warm_ups.csv line {row['_line']}"
        step = _int(row["step"], f"{where} step", problems, 1, 20)
        reps = _int(row["reps"], f"{where} reps", problems, 1, MAX_RM)
        try:
            percent = float(row["percent"])
        except ValueError:
            problems.add(f"{where} percent: `{row['percent']}` is not a number")
            continue
        if not 0 < percent < 100:
            problems.add(f"{where} percent: must be above 0 and below 100")
            continue
        if not row["ladder"] or None in (step, reps):
            if not row["ladder"]:
                problems.add(f"{where}: ladder is empty")
            continue
        ladders.setdefault(row["ladder"], []).append((step, percent, reps))
    out = {}
    for name, steps in ladders.items():
        steps.sort()
        numbers = [s[0] for s in steps]
        if numbers != list(range(1, len(steps) + 1)):
            problems.add(f"tables/warm_ups.csv: ladder `{name}` needs steps 1, 2, 3, … once each")
            continue
        if any(b[1] <= a[1] for a, b in zip(steps, steps[1:], strict=False)):
            problems.add(f"tables/warm_ups.csv: ladder `{name}`: percent must rise step by step")
            continue
        out[name] = tuple((p, r) for _, p, r in steps)
    return out


# --- the whole folder -------------------------------------------------------------------------


@dataclass
class RulesCheck:
    rules: RuleSet | None
    problems: list[str]
    notes: list[str]
    parts: list[tuple[str, str]]  # (part of the method, status) for `coach strength check`
    files: dict[str, str]

    @property
    def ok(self) -> bool:
        return self.rules is not None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def folder_files(folder: Path) -> dict[str, str]:
    """The rules file and every table as text, by path relative to the folder."""
    files = {}
    text = _read(folder / RULES_FILE)
    if text is not None:
        files[RULES_FILE] = text
    for spec in TABLES.values():
        text = _read(folder / TABLES_DIR / spec.filename)
        if text is not None:
            files[f"{TABLES_DIR}/{spec.filename}"] = text
    return files


def files_sha256(files: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + files[name].replace("\r\n", "\n").encode() + b"\0")
    return digest.hexdigest()


def check_folder(folder: Path) -> RulesCheck:
    return check_files(folder_files(folder))


def check_files(files: dict[str, str]) -> RulesCheck:
    """Check a rules file and its tables (as texts) and build the rule set if they are valid."""
    problems = _Problems()
    notes: list[str] = []
    if RULES_FILE not in files:
        return RulesCheck(
            None, [f"no {RULES_FILE} in the strength folder"], [], _parts(None, {}), files
        )
    parsed, found = parse_rules_toml(files[RULES_FILE])
    for item in found:
        problems.add(item)
    if parsed is None:
        return RulesCheck(None, problems.items, notes, _parts(None, {}), files)
    tables: dict[str, list[dict]] = {}
    for name, spec in TABLES.items():
        path = f"{TABLES_DIR}/{spec.filename}"
        if path not in files:
            if spec.required:
                problems.add(f"tables/{spec.filename} is missing (`coach strength init` makes it)")
            continue
        rows = _rows(files[path], spec, problems)
        if spec.required and not rows:
            problems.add(f"tables/{spec.filename} has no rows yet")
        tables[name] = rows
    kinds = parsed["kinds"]
    bands = _parse_bands(tables.get("tier_bands", []), problems) if tables.get("tier_bands") else ()
    sets_rows = _parse_sets(tables.get("follow_up_sets", []), kinds, problems)
    reps_rows = _parse_reps(tables.get("follow_up_reps", []), kinds, problems)
    grades = _parse_grades(tables.get("grades", []), problems)
    ladders = _parse_ladders(tables.get("warm_ups", []), problems) if "warm_ups" in tables else {}
    if "warm_ups" not in tables:
        notes.append("tables/warm_ups.csv is absent: warm-ups use the rules file's plain ladder.")
    for grade in sorted({g.grade for g in grades} - set(parsed["grade_steps"])):
        problems.add(
            f"tables/grades.csv: grade `{grade}` has no [grade_steps.{grade}] in rules.toml"
        )
    for a, b in _disagreements(sets_rows, reps_rows):
        notes.append(
            f"follow_up_sets.csv and follow_up_reps.csv differ for {a}: the planner uses "
            f"follow_up_sets.csv ({b})."
        )
    if bands and parsed["decisions"]:
        _check_coverage(parsed, bands, sets_rows, reps_rows, grades, problems)
    if problems.items:
        return RulesCheck(None, problems.items, notes, _parts(None, tables), files)
    head = parsed["head"]
    rules = RuleSet(
        version=head["version"],
        date=str(head["date"]),
        title=head["title"],
        letters={name: parsed["letters"][name] for name in LETTERS},
        letter_texts={name: parsed["letters"][f"{name}_text"] for name in LETTERS},
        kinds=kinds,
        tiers=parsed["tiers"],
        decisions=parsed["decisions"],
        stops_lowest=parsed["stops"]["lowest"],
        rest_bounds_extra=parsed["stops"]["rest_bounds_extra"],
        stops_rule=parsed["stops"].get("rule", ""),
        adjust_order=tuple(parsed["adjust"]["order"]),
        longer_rest_s=parsed["adjust"]["longer_rest_s"],
        adjust_rule=parsed["adjust"].get("rule", ""),
        harder_rest_top=parsed["harder"]["rest_top"],
        harder_shift_letter=parsed["harder"]["shift_letter"],
        harder_cap_at_goal=parsed["harder"]["cap_at_goal"],
        harder_rule=parsed["harder"].get("rule", ""),
        grade_steps=parsed["grade_steps"],
        phases=parsed["phases"],
        rm=parsed["rm"],
        range_heavier_all_top=parsed["range_sets"]["heavier_when_all_top"],
        range_rule=parsed["range_sets"].get("rule", ""),
        warm_up_floor_kg=float(parsed["warm"]["floor_kg"]),
        plain_ladder=parsed["ladder"],
        warm_up_rule=parsed["warm"].get("rule", ""),
        sessions=parsed["sessions"],
        slots=parsed["slots"],
        template_rule=parsed["template_rule"],
        card_title=parsed["card"]["title"],
        card_rules=parsed["card_rules"],
        bands=bands,
        sets_rows=sets_rows,
        reps_rows=reps_rows,
        grades=grades,
        ladders=ladders,
        sha256=files_sha256(files),
        files=dict(files),
    )
    return RulesCheck(rules, [], notes, _parts(rules, tables), files)


def _disagreements(sets_rows, reps_rows):
    for row in reps_rows:
        match = next((s for s in sets_rows if s.kind == row.kind and s.rm == row.rm), None)
        if match and (match.sets, match.limit) != (row.sets, row.limit):
            yield (
                f"{row.kind} at RM {row.rm}",
                f"{match.sets} sets, at most {match.limit}",
            )


def _check_coverage(parsed, bands, sets_rows, reps_rows, grades, problems: _Problems) -> None:
    """Every tier-1 and tier-2 RM the bands allow needs a follow-up kind for each letter, and
    that kind needs its sets (and reps per set, if sized by a table) at that RM."""
    kinds = parsed["kinds"]
    decisions = parsed["decisions"]
    for tier in (1, 2):
        rms = sorted(
            {
                rm
                for band in bands
                if tier in band.tiers
                for rm in range(band.rm_from, (band.rm_to or band.rm_from) + 1)
            }
        )
        for rm in rms:
            for letter in LETTERS:
                decision = next((d for d in decisions if d.covers(tier, rm, letter)), None)
                if decision is None:
                    problems.add(
                        f"rules.toml [[follow_ups]]: no kind for tier {tier} at RM {rm}, "
                        f"letter {letter}"
                    )
                    continue
                kind = kinds[decision.kind]
                if _by_rm(sets_rows, rm, kind.table) is None:
                    problems.add(f"tables/follow_up_sets.csv: no row for {kind.name} at RM {rm}")
                if kind.from_table and _by_rm(reps_rows, rm, kind.table) is None:
                    problems.add(f"tables/follow_up_reps.csv: no row for {kind.name} at RM {rm}")


def _parts(rules: RuleSet | None, tables: dict) -> list[tuple[str, str]]:
    """Which parts of the method can run, for `coach strength check`."""
    if rules is None:
        return [("The planner", "off: fix the problems above first")]
    warm = "your table" if rules.ladders else "the rules file's plain ladder (judgement)"
    return [
        ("Tiers by RM (tier_bands.csv)", "can run"),
        ("Follow-ups after the RM: kinds, sizes, stops and caps", "can run"),
        ("Grades and next steps (grades.csv, [grade_steps])", "can run"),
        ("Phases, accumulating and intensifying ([phases])", "can run"),
        ("Tier-3 range sets ([tiers.3], [range_sets])", "can run"),
        ("Warm-ups", warm),
        ("The planner", "on"),
    ]


def show_tables(folder: Path) -> str:
    """`coach strength check --show`: every table as typed, laid out for comparing with the
    page, with nothing reinterpreted."""
    lines = []
    for spec in TABLES.values():
        text = _read(folder / TABLES_DIR / spec.filename)
        lines.append(f"tables/{spec.filename}: {spec.about}")
        if text is None:
            lines.append("  (absent)")
            lines.append("")
            continue
        rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
        rows = [r for r in rows if any(cell.strip() for cell in r)]
        if len(rows) <= 1:
            lines.append("  (no rows yet)")
            lines.append("")
            continue
        widths = [
            max(len(r[i].strip()) if i < len(r) else 0 for r in rows) for i in range(len(rows[0]))
        ]
        for row in rows:
            cells = [
                (row[i].strip() if i < len(row) else "").ljust(widths[i])
                for i in range(len(widths))
            ]
            lines.append("  " + "  ".join(cells).rstrip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# --- lifts.csv --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Lift:
    lift: str
    tier: int
    session: str
    order: int
    increment_kg: float
    region: str
    bodyweight: bool
    rm_reps: int | None
    range_from: int | None
    range_to: int | None
    estimate_kg: float | None
    estimate_note: str
    warm_up: str | None
    sets: int | None = None  # tier 3 only: its own set count; None: the rules file's
    micro: str | None = None  # "move": done in micro-sessions instead of its session (D109)

    @property
    def lower(self) -> bool:
        return self.region == "lower"

    @property
    def moved(self) -> bool:
        return self.micro == MICRO_MOVE

    def as_dict(self) -> dict:
        return {
            "lift": self.lift,
            "tier": self.tier,
            "session": self.session,
            "order": self.order,
            "increment_kg": self.increment_kg,
            "region": self.region,
            "bodyweight": self.bodyweight,
            "rm_reps": self.rm_reps,
            "range_from": self.range_from,
            "range_to": self.range_to,
            "estimate_kg": self.estimate_kg,
            "estimate_note": self.estimate_note,
            "warm_up": self.warm_up,
            "sets": self.sets,
            # Only when set, so plans made before D109 keep their inputs.
            **({"micro": self.micro} if self.micro else {}),
        }

    @classmethod
    def from_dict(cls, values: dict) -> Lift:
        return cls(**{name: values.get(name) for name in LIFT_COLUMNS})


@dataclass
class LiftsCheck:
    lifts: list[Lift]
    problems: list[str]
    text: str | None = None

    @property
    def ok(self) -> bool:
        return bool(self.lifts) and not self.problems


def _yes(value: str) -> bool | None:
    text = value.strip().lower()
    if text in ("yes", "y", "true", "1"):
        return True
    if text in ("no", "n", "false", "0", ""):
        return False
    return None


def _number(value: str, where: str, problems: list[str], low: float, high: float):
    try:
        number = float(value)
    except ValueError:
        problems.append(f"{where}: `{value}` is not a number")
        return None
    if not low <= number <= high:
        problems.append(f"{where}: {number:g} is outside {low:g} to {high:g}")
        return None
    return number


def parse_lifts(text: str | None, rules: RuleSet, limits: dict[int, int]) -> LiftsCheck:
    """lifts.csv against the rules (sessions, tier bands, ladders) and the per-session limits."""
    if text is None:
        return LiftsCheck([], [f"no {LIFTS_FILE} yet (`coach strength setup` proposes one)"])
    problems: list[str] = []
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    header = [h.strip() for h in (reader.fieldnames or [])]
    missing = [c for c in LIFT_COLUMNS if c not in header and c not in OPTIONAL_LIFT_COLUMNS]
    if missing:
        return LiftsCheck([], [f"{LIFTS_FILE}: missing columns {', '.join(missing)}"], text)
    unknown = [c for c in header if c and c not in LIFT_COLUMNS]
    if unknown:
        problems.append(f"{LIFTS_FILE}: unknown columns {', '.join(unknown)}")
    lifts: list[Lift] = []
    for number, raw in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        where = f"{LIFTS_FILE} line {number}"
        name = row["lift"]
        if not name or len(name) > 60:
            problems.append(f"{where}: lift must be a name of 1 to 60 characters")
            continue
        tier = row["tier"]
        if tier not in ("1", "2", "3"):
            problems.append(f"{where}: tier must be 1, 2 or 3")
            continue
        tier = int(tier)
        if row["session"] not in rules.sessions:
            problems.append(f"{where}: session must be one of {', '.join(rules.sessions)}")
            continue
        order = row["order"] or str(len(lifts) + 1)
        try:
            order_n = int(order)
        except ValueError:
            problems.append(f"{where}: order `{order}` is not a whole number")
            continue
        increment = _number(row["increment_kg"], f"{where} increment_kg", problems, 0.25, 50)
        if row["region"] not in REGIONS:
            problems.append(f"{where}: region must be one of {', '.join(REGIONS)}")
            continue
        bodyweight = _yes(row["bodyweight"])
        if bodyweight is None:
            problems.append(f"{where}: bodyweight must be yes or no")
            continue
        rm_reps = range_from = range_to = None
        if tier < 3:
            try:
                rm_reps = int(row["rm_reps"])
            except ValueError:
                problems.append(f"{where}: a tier-{tier} lift needs rm_reps")
                continue
            if tier not in rules.tiers_for(rm_reps):
                problems.append(f"{where}: an RM of {rm_reps} is not in a tier-{tier} band")
                continue
        else:
            try:
                range_from, range_to = int(row["range_from"]), int(row["range_to"])
            except ValueError:
                problems.append(f"{where}: a tier-3 lift needs range_from and range_to")
                continue
            if not 1 <= range_from < range_to <= 100:
                problems.append(f"{where}: the range must rise, within 1 to 100")
                continue
        sets = None
        if row.get("sets"):
            top = rules.tiers[3].sets[1] if rules.tiers[3].sets else MAX_SETS
            if tier != 3:
                problems.append(f"{where}: sets is for tier-3 lifts only")
                continue
            try:
                sets = int(row["sets"])
            except ValueError:
                problems.append(f"{where}: sets `{row['sets']}` is not a whole number")
                continue
            if not 1 <= sets <= top:
                problems.append(f"{where}: sets must be from 1 to {top} (the top of [tiers.3])")
                continue
        estimate = None
        if row["estimate_kg"]:
            estimate = _number(row["estimate_kg"], f"{where} estimate_kg", problems, 0, 1000)
            if estimate is None:
                continue
        ladder = row["warm_up"] or None
        if ladder and ladder not in rules.ladders:
            problems.append(f"{where}: warm_up ladder `{ladder}` is not in tables/warm_ups.csv")
            continue
        micro = row.get("micro", "").lower() or None
        if micro is not None and micro != MICRO_MOVE:
            problems.append(f"{where}: micro must be `{MICRO_MOVE}` or empty")
            continue
        if micro and tier != 3:
            problems.append(f"{where}: only a tier-3 lift can move to micro-sessions")
            continue
        if increment is None:
            continue
        lifts.append(
            Lift(
                name,
                tier,
                row["session"],
                order_n,
                increment,
                row["region"],
                bodyweight,
                rm_reps,
                range_from,
                range_to,
                estimate,
                row["estimate_note"][:120],
                ladder,
                sets,
                micro,
            )
        )
    names = [lift.lift for lift in lifts]
    for name in sorted({n for n in names if names.count(n) > 1}):
        problems.append(
            f"{LIFTS_FILE}: `{name}` is listed twice (each lift belongs to one session)"
        )
    for session in rules.sessions:
        here = [lift for lift in lifts if lift.session == session]
        for tier, limit in limits.items():
            count = sum(1 for lift in here if lift.tier == tier)
            if count > limit:
                problems.append(
                    f"{LIFTS_FILE}: session {session} has {count} tier-{tier} lifts; the cap is "
                    f"{limit} (D104)"
                )
    if not lifts and not problems:
        problems.append(f"{LIFTS_FILE} has no lifts yet")
    lifts.sort(key=lambda lift: (rules.sessions.index(lift.session), lift.order, lift.tier))
    return LiftsCheck(lifts, problems, text)


def read_lifts(folder: Path, rules: RuleSet, limits: dict[int, int]) -> LiftsCheck:
    return parse_lifts(_read(folder / LIFTS_FILE), rules, limits)


# --- the micro list (D109) --------------------------------------------------------------------

MICRO_FILE = "micro.csv"
MICRO_COLUMNS = (
    "item",
    "kind",
    "lift",
    "region",
    "range_from",
    "range_to",
    "increment_kg",
    "start_kg",
    "sets",
    "minutes",
)
MICRO_KINDS = ("add", "practice", "mobility")
MICRO_ADD_SETS = 2  # an add item's sets per micro-session when `sets` is empty
MICRO_MAX_SETS = 6
MICRO_MAX_MINUTES = 10
# The phone's snapshot carries one entry per item and per practice weight (D109): these keep it
# well inside its list limit (phone/snapshot.py MAX_ITEMS).
MICRO_MAX_ITEMS = 20
MICRO_MAX_PRACTICE = 4


@dataclass(frozen=True)
class MicroItem:
    """A row of micro.csv: an `add` item on top of the main sessions (its range, step and
    starting weight), a barbell `practice` of a tier-1 or tier-2 lift, or a `mobility` item
    with its minutes (D109)."""

    item: str
    kind: str
    lift: str | None
    region: str
    range_from: int | None = None
    range_to: int | None = None
    increment_kg: float | None = None
    start_kg: float | None = None
    sets: int | None = None
    minutes: int | None = None

    @property
    def lower(self) -> bool:
        return self.region == "lower"

    def as_dict(self) -> dict:
        return {name: getattr(self, name) for name in MICRO_COLUMNS}

    @classmethod
    def from_dict(cls, values: dict) -> MicroItem:
        return cls(**{name: values.get(name) for name in MICRO_COLUMNS})


@dataclass
class MicroCheck:
    items: list[MicroItem]
    problems: list[str]
    text: str | None = None


def parse_micro(text: str | None, lifts: list[Lift]) -> MicroCheck:
    """micro.csv against lifts.csv. No file is no micro items (moved lifts still are)."""
    if text is None:
        return MicroCheck([], [])
    problems: list[str] = []
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = [h.strip() for h in (reader.fieldnames or [])]
    missing = [c for c in ("item", "kind") if c not in header]
    if missing:
        return MicroCheck([], [f"{MICRO_FILE}: missing columns {', '.join(missing)}"], text)
    unknown = [c for c in header if c and c not in MICRO_COLUMNS]
    if unknown:
        problems.append(f"{MICRO_FILE}: unknown columns {', '.join(unknown)}")
    by_name = {lift.lift: lift for lift in lifts}
    items: list[MicroItem] = []
    for number, raw in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        row = {name: row.get(name, "") for name in MICRO_COLUMNS}
        if not any(row.values()):
            continue
        where = f"{MICRO_FILE} line {number}"
        name, kind = row["item"], row["kind"].lower()
        if not name or len(name) > 60:
            problems.append(f"{where}: item must be a name of 1 to 60 characters")
            continue
        if kind not in MICRO_KINDS:
            problems.append(f"{where}: kind must be one of {', '.join(MICRO_KINDS)}")
            continue
        found = _micro_row(row, kind, name, where, by_name, problems)
        if found is not None:
            items.append(found)
    names = [item.item for item in items]
    for name in sorted({n for n in names if names.count(n) > 1}):
        problems.append(f"{MICRO_FILE}: `{name}` is listed twice")
    if len(items) > MICRO_MAX_ITEMS:
        problems.append(f"{MICRO_FILE}: at most {MICRO_MAX_ITEMS} items")
    if sum(item.kind == "practice" for item in items) > MICRO_MAX_PRACTICE:
        problems.append(f"{MICRO_FILE}: at most {MICRO_MAX_PRACTICE} practice items")
    return MicroCheck(items, problems, text)


def _micro_row(row, kind, name, where, by_name, problems) -> MicroItem | None:
    region = row["region"]
    if region and region not in REGIONS:
        problems.append(f"{where}: region must be one of {', '.join(REGIONS)}")
        return None
    if kind == "practice":
        lift = by_name.get(row["lift"])
        if lift is None or lift.tier == 3 or lift.bodyweight:
            problems.append(
                f"{where}: a practice item names a tier-1 or tier-2 barbell lift of {LIFTS_FILE}"
            )
            return None
        return MicroItem(name, kind, lift.lift, region or lift.region)
    if row["lift"]:
        problems.append(f"{where}: lift is for practice items only")
        return None
    if not region:
        problems.append(f"{where}: needs a region")
        return None
    if kind == "mobility":
        minutes = _micro_int(row["minutes"], f"{where} minutes", problems, 1, MICRO_MAX_MINUTES)
        return None if minutes is None else MicroItem(name, kind, None, region, minutes=minutes)
    if name in by_name:
        problems.append(f"{where}: an add item is not a lift of {LIFTS_FILE} (move that instead)")
        return None
    try:
        low, high = int(row["range_from"]), int(row["range_to"])
    except ValueError:
        problems.append(f"{where}: an add item needs range_from and range_to")
        return None
    if not 1 <= low < high <= 100:
        problems.append(f"{where}: the range must rise, within 1 to 100")
        return None
    step = _number(row["increment_kg"], f"{where} increment_kg", problems, 0.25, 50)
    start = _number(row["start_kg"], f"{where} start_kg", problems, 0, 1000)
    sets = MICRO_ADD_SETS
    if row["sets"]:
        sets = _micro_int(row["sets"], f"{where} sets", problems, 1, MICRO_MAX_SETS)
    if step is None or start is None or sets is None:
        return None
    return MicroItem(name, kind, None, region, low, high, step, start, sets)


def _micro_int(value: str, where: str, problems: list[str], low: int, high: int) -> int | None:
    try:
        number = int(value)
    except ValueError:
        problems.append(f"{where}: `{value}` is not a whole number")
        return None
    if not low <= number <= high:
        problems.append(f"{where}: {number} is outside {low} to {high}")
        return None
    return number


def read_micro(folder: Path, lifts: list[Lift]) -> MicroCheck:
    return parse_micro(_read(folder / MICRO_FILE), lifts)
