"""The strength planner's settings (M15 scope 12): the app's own judgement, every number a setting.

Defaults live here; the optional ``[strength]`` table in config.toml overrides them, e.g.::

    [strength]
    mode = "practice"          # off (the default), practice or live
    session_mode = "card"      # the Strength tab's default for a session: live or card
    max_sessions_7d = 3

These are the app's caps and pace (D104), the rungs (D100), re-entry (J9) and the two added
causes (J2). The method's own values come from the rules file in the data folder (D98). Every
plan stores the settings it was made with, so periods with different settings stay separable,
and `coach strength replay --set name=value` tries another value on stored plans first (D105).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import date
from typing import Any

MODES = ("off", "practice", "live")
SESSION_MODES = ("live", "card")
RUNGS = 4  # rung 4 is the floor; "none" is no strength at all


class StrengthSettingsError(ValueError):
    """An invalid [strength] table or `--set` value."""


@dataclass(frozen=True)
class StrengthSettings:
    # D100: the steps at which each rung starts. Non-decreasing; rung 3 at 2 steps gives M9's
    # sharper drop.
    rung_1_steps: int = 1
    rung_2_steps: int = 2
    rung_3_steps: int = 3
    rung_4_steps: int = 4

    # D104: caps. Follow-ups at most this many beyond their goal (never above the rules file's
    # limit); tier-3 lifts at the low end of their set range.
    cap_beyond_goal: int = 1
    tier3_low_end: bool = True
    # ... and per session at most this many lifts of each tier.
    max_tier1: int = 1
    max_tier2: int = 1
    max_tier3: int = 3

    # D104 and J3: sessions. At most this many in 7 days, with this many rest days between;
    # a session started earlier is at the floor.
    max_sessions_7d: int = 3
    min_rest_days: int = 1

    # D104: pace per lift. A load increase at most once in this many days; more reps at most
    # every this many sessions of the lift; an RM aimed at the hard letter at most once in this
    # many days (and never with steps).
    load_every_days: int = 7
    reps_every_sessions: int = 2
    hard_every_days: int = 7

    # J9: re-entry. A lift not trained for this many days: this many sessions at the easy
    # letter with no load increase; from the second number of days also one increment lighter.
    reentry_days: int = 14
    reentry_lighter_days: int = 28
    reentry_sessions: int = 2

    # J2: the two added causes, each on or off, and their steps.
    heavy_warm_up: bool = True
    heavy_warm_up_steps: int = 1
    poor_sessions: bool = True
    poor_sessions_steps: int = 1
    poor_lifts: int = 2  # J13: a poor session has this many lifts harder than planned, or more
    poor_in_a_row: int = 2  # ... and this many poor sessions in a row add the step
    stall_sessions: int = 3  # J13: a stall is no progress in this many of the lift's sessions

    # The phone with the PC off: Garmin's phase steps are sent for this many days ahead.
    phase_days: int = 14

    # D105: reviews due this many weeks after the switch, and at each Garmin phase change.
    review_weeks: tuple[int, ...] = field(default=(4, 12))

    # D109: office micro-sessions. Offered on these ISO weekdays (1 Monday .. 7 Sunday; none:
    # no micro-sessions), each at most this many seconds, warm-up, sets and rests included.
    micro_days: tuple[int, ...] = field(default=(1, 2, 3, 4, 5))
    micro_budget_s: int = 600
    # One item per micro-session for this many weeks from the first day they are offered, then
    # at most this many.
    micro_start_weeks: int = 3
    micro_items: int = 2
    # Barbell practice: this share (%) of the lift's latest weight logged at the easy letter,
    # in this many sets of this many reps. A moved lift does at most this many of its weekly
    # sets in one micro-session.
    micro_share_pct: int = 70
    micro_practice_sets: int = 3
    micro_practice_reps: int = 2
    micro_moved_sets: int = 2
    # The timing model (judgement): seconds per rep, to set up a set, between easy sets, per
    # warm-up set and to change plates after it, and between items.
    micro_rep_s: int = 3
    micro_setup_s: int = 20
    micro_rest_s: int = 45
    micro_warm_up_s: int = 30
    micro_change_s: int = 30
    micro_between_s: int = 30

    def rung_starts(self) -> tuple[int, int, int, int]:
        return (self.rung_1_steps, self.rung_2_steps, self.rung_3_steps, self.rung_4_steps)

    def rung_for(self, steps: int) -> int:
        """The rung (0 to 4) for a number of steps."""
        return sum(1 for start in self.rung_starts() if steps >= start)

    def tier_limits(self) -> dict[int, int]:
        return {1: self.max_tier1, 2: self.max_tier2, 3: self.max_tier3}

    def as_dict(self) -> dict:
        """JSON-friendly, stored with every plan."""
        values = dataclasses.asdict(self)
        values["review_weeks"] = list(self.review_weeks)
        values["micro_days"] = list(self.micro_days)
        return values

    @classmethod
    def from_dict(cls, values: dict) -> StrengthSettings:
        """From a stored plan's settings: unknown names (from another planner version) are left
        out and missing ones take today's defaults."""
        known = {f.name for f in dataclasses.fields(cls)}
        return settings_from({k: v for k, v in values.items() if k in known})


_FIELDS = {f.name: f for f in dataclasses.fields(StrengthSettings)}
_DEFAULTS = StrengthSettings()
_LIMITS: dict[str, tuple[int, int]] = {
    "rung_1_steps": (1, 20),
    "rung_2_steps": (1, 20),
    "rung_3_steps": (1, 20),
    "rung_4_steps": (1, 20),
    "cap_beyond_goal": (0, 10),
    "max_tier1": (0, 5),
    "max_tier2": (0, 5),
    "max_tier3": (0, 10),
    "max_sessions_7d": (1, 7),
    "min_rest_days": (0, 6),
    "load_every_days": (0, 60),
    "reps_every_sessions": (1, 10),
    "hard_every_days": (1, 60),
    "reentry_days": (2, 120),
    "reentry_lighter_days": (2, 365),
    "reentry_sessions": (0, 10),
    "heavy_warm_up_steps": (0, 4),
    "poor_sessions_steps": (0, 4),
    "poor_lifts": (1, 10),
    "poor_in_a_row": (1, 10),
    "stall_sessions": (2, 20),
    "phase_days": (2, 28),
    "micro_budget_s": (120, 600),  # ten minutes, never more (D109, the user's rule)
    "micro_start_weeks": (0, 26),
    "micro_items": (1, 2),
    "micro_share_pct": (30, 90),
    "micro_practice_sets": (1, 6),
    "micro_practice_reps": (1, 5),
    "micro_moved_sets": (1, 6),
    "micro_rep_s": (1, 10),
    "micro_setup_s": (0, 120),
    "micro_rest_s": (0, 300),
    "micro_warm_up_s": (0, 120),
    "micro_change_s": (0, 120),
    "micro_between_s": (0, 300),
}


def _coerce(name: str, value: Any) -> Any:
    default = getattr(_DEFAULTS, name)
    if name == "review_weeks":
        weeks = value if isinstance(value, list | tuple) else [value]
        if not weeks or not all(isinstance(w, int) and not isinstance(w, bool) for w in weeks):
            raise StrengthSettingsError("review_weeks must be a list of whole numbers of weeks")
        if any(w < 1 or w > 520 for w in weeks):
            raise StrengthSettingsError("review_weeks must be from 1 to 520")
        return tuple(sorted(set(weeks)))
    if name == "micro_days":
        days = value if isinstance(value, list | tuple) else [value]
        if not all(isinstance(d, int) and not isinstance(d, bool) and 1 <= d <= 7 for d in days):
            raise StrengthSettingsError("micro_days must be a list of weekdays from 1 to 7")
        return tuple(sorted(set(days)))
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise StrengthSettingsError(f"{name} must be true or false")
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise StrengthSettingsError(f"{name} must be a whole number")
    low, high = _LIMITS[name]
    if not low <= value <= high:
        raise StrengthSettingsError(f"{name} must be from {low} to {high}")
    return value


def settings_from(values: dict | None) -> StrengthSettings:
    """Settings from a dict of names (config.toml or a stored plan); unknown names are errors."""
    values = dict(values or {})
    unknown = sorted(set(values) - set(_FIELDS))
    if unknown:
        raise StrengthSettingsError(f"unknown strength settings: {', '.join(unknown)}")
    settings = StrengthSettings(**{name: _coerce(name, v) for name, v in values.items()})
    starts = settings.rung_starts()
    if any(later < earlier for earlier, later in zip(starts, starts[1:], strict=False)):
        raise StrengthSettingsError("rung_1_steps .. rung_4_steps must not decrease")
    if settings.reentry_lighter_days < settings.reentry_days:
        raise StrengthSettingsError("reentry_lighter_days must not be below reentry_days")
    return settings


def parse_set(text: str) -> tuple[str, Any]:
    """`name=value` from `coach strength replay --set`; the value takes the setting's type."""
    name, sep, raw = text.partition("=")
    name, raw = name.strip(), raw.strip()
    if not sep or name not in _FIELDS:
        raise StrengthSettingsError(
            "--set needs name=value with a strength setting name, e.g. cap_beyond_goal=0 "
            f"(got {text!r})"
        )
    default = getattr(_DEFAULTS, name)
    if name in ("review_weeks", "micro_days"):
        try:
            return name, [int(part) for part in raw.split(",") if part.strip()]
        except ValueError:
            raise StrengthSettingsError(f"{name} takes whole numbers, e.g. 4,12") from None
    if isinstance(default, bool):
        if raw.lower() not in ("true", "false"):
            raise StrengthSettingsError(f"{name} takes true or false (got {raw!r})")
        return name, raw.lower() == "true"
    try:
        return name, int(raw)
    except ValueError:
        raise StrengthSettingsError(f"{name} takes a whole number (got {raw!r})") from None


def with_changes(settings: StrengthSettings, changes: dict) -> StrengthSettings:
    """These settings with some values replaced, checked like the config file."""
    return settings_from({**settings.as_dict(), **changes})


@dataclass(frozen=True)
class StrengthConfig:
    """The [strength] table. `mode`: off (no plans), practice (plans published for practice
    only, nothing stored) or live (the switch, D106). `switch_date`: the day `live` was first
    set, recorded by the app; set here only to correct it. `session_mode`: the Strength tab's
    default for a session (live or the card), changeable per session. `folder`: where the rules
    file, tables and lifts are (default: the data folder's `strength`)."""

    mode: str = "off"
    switch_date: str | None = None
    session_mode: str = "live"
    folder: str | None = None
    settings: StrengthSettings = field(default_factory=StrengthSettings)

    @property
    def on(self) -> bool:
        return self.mode != "off"


_CONFIG_KEYS = ("mode", "switch_date", "session_mode", "folder")


def strength_config_from(values: dict | None) -> StrengthConfig:
    if values is None:
        return StrengthConfig()
    if not isinstance(values, dict):
        raise StrengthSettingsError("[strength] must be a table")
    values = dict(values)
    mode = values.pop("mode", "off")
    if mode not in MODES:
        raise StrengthSettingsError(f"[strength] mode must be one of {', '.join(MODES)}")
    session_mode = values.pop("session_mode", "live")
    if session_mode not in SESSION_MODES:
        raise StrengthSettingsError("[strength] session_mode must be live or card")
    switch = values.pop("switch_date", None)
    if switch is not None:
        try:
            switch = switch if isinstance(switch, date) else date.fromisoformat(str(switch))
            switch = switch.isoformat()
        except ValueError:
            raise StrengthSettingsError("[strength] switch_date must be a date") from None
    folder = values.pop("folder", None)
    if folder is not None and (not isinstance(folder, str) or not folder.strip()):
        raise StrengthSettingsError("[strength] folder must be a path")
    return StrengthConfig(mode, switch, session_mode, folder, settings_from(values))
