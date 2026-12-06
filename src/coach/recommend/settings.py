"""The referee's settings (M9 scope item 11, D64): every number the rules use.

Defaults live here; the optional ``[referee]`` table in config.toml overrides them, e.g.::

    [referee]
    enabled = true            # `coach update` makes and publishes the cards
    race_date = 2027-06-05
    steps_taper = 2

Every card stores the settings it was made with (`as_dict`), so periods with different settings
stay separable, and `coach referee replay --set name=value` tries another value on past cards
before it is changed here. The amounts are judgement; `coach referee evaluate` (M12) checks
them against the user's next-day answers, and changes nothing by itself (D64).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import date
from typing import Any

# How many days before a card's date its facts keep, day by day. The windows below must fit.
FACT_DAYS = 56


class RefereeSettingsError(ValueError):
    """An invalid [referee] table or `--set` value."""


@dataclass(frozen=True)
class RefereeSettings:
    # The race (placeholder until read from Garmin Connect, user 2026-11-06). None: no race.
    race_date: str | None = "2027-06-05"
    # The two generic workouts the user creates once in Garmin Connect (scope item 5).
    easy_workout: str = "Easy (HR cap)"
    hills_workout: str = "Hills (HR cap)"

    # Strength: steps from Garmin's phase (race week means none), D59.
    steps_base: int = 0
    steps_build: int = 1
    steps_peak: int = 1
    steps_taper: int = 2
    taper_days: int = 14  # the taper starts this many days before the race, whatever was recorded
    race_week_days: int = 7  # the race day and the days before it

    # Strength: causes that add steps.
    steps_running_up: int = 1
    running_up_ratio: float = 1.2  # the 7 days before ≥ this × the weekly average before them
    running_up_min: float = 50.0  # ... and at least this much more load (about 30 min running)
    running_up_weeks: int = 3  # the weeks the 7 days are compared with
    steps_watch: int = 1
    watch_sustained_days: int = 5  # HRV or resting-HR trend sustained on ≥ this of 7 days
    watch_strong_days: int = 2  # ... or the autonomic family strong on ≥ this of 7 days
    steps_check_ins: int = 1
    check_ins_past: int = 3  # check-ins past a cut-off in the 7 days before: a hard stretch
    steps_answer: int = 1  # per answer of today's check-in past its cut-off
    steps_illness: int = 1  # illness above the neck today
    steps_injury: int = 2  # an injury that limits strength training today ("several", user)

    # Running (D58).
    easy_answers: int = 2  # answers past their cut-offs that make running easy only
    run_step: float = 0.10  # the single-run heads-up: more than this above the longest
    run_days: int = 30  # ... of this many days

    # Climbing (D60).
    climb_step_m: float = 100.0  # the target: the weeks' average plus this
    climb_peak_m: float = 2500.0  # never above this a week (the race climbs 2,500 m in a day)
    climb_weeks: int = 4  # the full weeks averaged
    climb_min_weeks: int = 3  # of which at least this many need enough watch days
    climb_far_share: float = 0.5  # far behind: at least this share of the target still to climb
    climb_far_weekday: int = 3  # ... from this weekday on (Monday 0, so Thursday)

    # Reviews (D64): due this many weeks after the first card, and at each phase change.
    review_weeks: tuple[int, ...] = field(default=(4, 12))

    def race_day(self) -> date | None:
        return date.fromisoformat(self.race_date) if self.race_date else None

    def as_dict(self) -> dict:
        """JSON-friendly, stored with every card."""
        values = dataclasses.asdict(self)
        values["review_weeks"] = list(self.review_weeks)
        return values

    @classmethod
    def from_dict(cls, values: dict) -> RefereeSettings:
        """From a stored card's settings: unknown names (from another rules version) are left
        out and missing ones take today's defaults."""
        known = {f.name for f in dataclasses.fields(cls)}
        return settings_from({k: v for k, v in values.items() if k in known})


_FIELDS = {f.name: f for f in dataclasses.fields(RefereeSettings)}
_DEFAULTS = RefereeSettings()
# Upper bounds that keep every window inside the stored facts (FACT_DAYS).
_LIMITS: dict[str, tuple[float, float]] = {
    "taper_days": (1, 120),
    "race_week_days": (1, 14),
    "running_up_ratio": (1.0, 10.0),
    "running_up_min": (0.0, 10_000.0),
    "running_up_weeks": (1, 7),
    "watch_sustained_days": (1, 7),
    "watch_strong_days": (1, 7),
    "check_ins_past": (1, 7),
    "easy_answers": (1, 5),
    "run_step": (0.0, 1.0),
    "run_days": (1, FACT_DAYS - 7),
    "climb_step_m": (0.0, 2_500.0),
    "climb_peak_m": (1.0, 20_000.0),
    "climb_weeks": (1, 7),
    "climb_min_weeks": (1, 7),
    "climb_far_share": (0.0, 1.0),
    "climb_far_weekday": (0, 6),
}
_STEPS = {name for name in _FIELDS if name.startswith("steps_")}


def _coerce(name: str, value: Any) -> Any:
    default = getattr(_DEFAULTS, name)
    if name == "race_date":
        if value is None or value is False or value == "":
            return None
        if isinstance(value, date):
            return value.isoformat()
        try:
            return date.fromisoformat(str(value)).isoformat()
        except ValueError:
            raise RefereeSettingsError("race_date must be a date (YYYY-MM-DD) or empty") from None
    if name == "review_weeks":
        weeks = value if isinstance(value, list | tuple) else [value]
        if not weeks or not all(isinstance(w, int) and not isinstance(w, bool) for w in weeks):
            raise RefereeSettingsError("review_weeks must be a list of whole numbers of weeks")
        if any(w < 1 or w > 520 for w in weeks):
            raise RefereeSettingsError("review_weeks must be from 1 to 520")
        return tuple(sorted(set(weeks)))
    if isinstance(default, str):
        if not isinstance(value, str) or not value.strip() or len(value) > 60:
            raise RefereeSettingsError(f"{name} must be a text of 1 to 60 characters")
        return value.strip()
    if isinstance(default, int):
        if isinstance(value, bool) or not isinstance(value, int):
            raise RefereeSettingsError(f"{name} must be a whole number")
        low, high = _LIMITS.get(name, (0, 10) if name in _STEPS else (0, 1000))
    else:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise RefereeSettingsError(f"{name} must be a number")
        value = float(value)
        low, high = _LIMITS[name]
    if not low <= value <= high:
        raise RefereeSettingsError(f"{name} must be from {low:g} to {high:g}")
    return value


def settings_from(values: dict | None) -> RefereeSettings:
    """Settings from a dict of names (config.toml or a stored card); unknown names are errors."""
    values = dict(values or {})
    unknown = sorted(set(values) - set(_FIELDS))
    if unknown:
        raise RefereeSettingsError(f"unknown referee settings: {', '.join(unknown)}")
    settings = RefereeSettings(**{name: _coerce(name, v) for name, v in values.items()})
    if settings.climb_min_weeks > settings.climb_weeks:
        raise RefereeSettingsError("climb_min_weeks must not be above climb_weeks")
    if 7 * settings.running_up_weeks + 7 > FACT_DAYS:
        raise RefereeSettingsError("running_up_weeks is too long for the stored facts")
    return settings


def parse_set(text: str) -> tuple[str, Any]:
    """`name=value` from `coach referee replay --set`; the value takes the setting's type."""
    name, sep, raw = text.partition("=")
    name, raw = name.strip(), raw.strip()
    if not sep or name not in _FIELDS:
        raise RefereeSettingsError(
            f"--set needs name=value with a referee setting name, e.g. steps_taper=1 (got {text!r})"
        )
    default = getattr(_DEFAULTS, name)
    if name == "race_date" or isinstance(default, str):
        return name, raw
    if name == "review_weeks":
        try:
            return name, [int(part) for part in raw.split(",") if part.strip()]
        except ValueError:
            raise RefereeSettingsError("review_weeks takes whole numbers, e.g. 4,12") from None
    try:
        return name, int(raw) if isinstance(default, int) else float(raw)
    except ValueError:
        raise RefereeSettingsError(f"{name} takes a number (got {raw!r})") from None


def with_changes(settings: RefereeSettings, changes: dict) -> RefereeSettings:
    """These settings with some values replaced, checked like the config file."""
    return settings_from({**settings.as_dict(), **changes})


@dataclass(frozen=True)
class RefereeConfig:
    """The [referee] table: `enabled` lets `coach update` make and publish cards (off until the
    Worker that accepts them is deployed); the rest are the rule settings."""

    enabled: bool = False
    settings: RefereeSettings = field(default_factory=RefereeSettings)


def referee_config_from(values: dict | None) -> RefereeConfig:
    if values is None:
        return RefereeConfig()
    if not isinstance(values, dict):
        raise RefereeSettingsError("[referee] must be a table")
    values = dict(values)
    enabled = values.pop("enabled", False)
    if not isinstance(enabled, bool):
        raise RefereeSettingsError("[referee] enabled must be true or false")
    return RefereeConfig(enabled, settings_from(values))
