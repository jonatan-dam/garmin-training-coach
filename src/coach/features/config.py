"""Training-load settings (M6): sport groups, HR max and the resting-HR fallback.

Defaults live here; the optional ``[load]`` table in config.toml overrides them, e.g.::

    [load]
    hr_max = 200
    hr_rest_fallback = 60
    [load.sport_groups]
    rock_climbing = "climb"

Changing a value only needs `coach rebuild` (everything here is derived data).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

# Base groups, in output column order. Every activity type maps to exactly one.
GROUPS = ("run", "trail_run", "ride", "strength", "cardio", "climb", "walk_hike", "other")
# Derived group: run + trail_run (shared leg loading), stored alongside each group's values.
RUN_ALL = "run_all"
RUN_ALL_MEMBERS = ("run", "trail_run")

# Garmin `activityType.typeKey` values seen in the user's data (2026-11-01) → group.
# Not listed here → "other", and reported as an unknown type by validation and `coach summary`.
DEFAULT_SPORT_GROUPS = MappingProxyType(
    {
        "running": "run",
        "treadmill_running": "run",
        "trail_running": "trail_run",
        "cycling": "ride",
        "indoor_cycling": "ride",
        "e_bike_fitness": "ride",
        "strength_training": "strength",
        # Instinct era: indoor_cardio was the catch-all for erg row, assault bike, HIIT.
        "indoor_cardio": "cardio",
        "indoor_rowing": "cardio",
        "stair_climbing": "cardio",
        "indoor_climbing": "climb",
        "bouldering": "climb",
        "walking": "walk_hike",
        "hiking": "walk_hike",
        "yoga": "other",
        "rugby": "other",
        "other": "other",
        "fishing_v2": "other",
        "paddling_v2": "other",
        "paddelball": "other",
        "stand_up_paddleboarding_v2": "other",
        "skating_ws": "other",
    }
)

# Garmin activity type of a strength session (the MacroFactor matching of D32).
STRENGTH_TYPE = "strength_training"

# D33: the MacroFactor set types that count as working sets (warm-ups excluded).
WORKING_SET_TYPES = ("standard", "failure", "mini", "myo")

# D50: MacroFactor's 22 muscles by body region, in display order. Core goes to `other`.
MUSCLES_BY_REGION = MappingProxyType(
    {
        "lower": (
            "Quads",
            "Glutes",
            "Hamstrings",
            "Calves",
            "Abductors",
            "Adductors",
            "Tibialis",
        ),
        "upper": (
            "Chest",
            "Upper Back",
            "Lats",
            "Biceps",
            "Triceps",
            "Front Delts",
            "Side Delts",
            "Rear Delts",
            "Upper Traps",
            "Forearms",
            "Neck",
            "Serratus",
        ),
        "core": ("Lower Back", "Abs", "Obliques"),
    }
)


class LoadConfigError(ValueError):
    """Raised for an invalid [load] table."""


@dataclass(frozen=True)
class LoadConfig:
    hr_max: float = 200.0  # D35: Garmin's auto-detected max (user, 2026-10-31)
    hr_rest_fallback: float = 60.0  # when < HR_REST_MIN_DAYS resting-HR values in the window
    sport_groups: MappingProxyType = field(default_factory=lambda: DEFAULT_SPORT_GROUPS)
    # D109: an office micro-session without a watch activity: its minutes times this, as an
    # estimate (Banister's TRIMP per minute at about 30 % of the heart-rate reserve; judgement).
    micro_load_per_min: float = 0.35

    def group_of(self, activity_type: Any) -> str:
        if not isinstance(activity_type, str):
            return "other"
        return self.sport_groups.get(activity_type, "other")

    def is_known(self, activity_type: Any) -> bool:
        return isinstance(activity_type, str) and activity_type in self.sport_groups


def load_config_from(values: dict | None) -> LoadConfig:
    """LoadConfig from the [load] table of config.toml (None or {} = defaults)."""
    values = dict(values or {})
    unknown = set(values) - {"hr_max", "hr_rest_fallback", "sport_groups", "micro_load_per_min"}
    if unknown:
        raise LoadConfigError(f"unknown [load] keys: {', '.join(sorted(unknown))}")
    overrides = values.pop("sport_groups", {}) or {}
    bad = {t: g for t, g in overrides.items() if g not in GROUPS}
    if bad:
        raise LoadConfigError(
            f"[load.sport_groups] maps to unknown groups {bad}; groups are {', '.join(GROUPS)}"
        )
    groups = MappingProxyType(dict(DEFAULT_SPORT_GROUPS) | dict(overrides))
    config = LoadConfig(sport_groups=groups, **{k: float(v) for k, v in values.items()})
    if not 0 < config.hr_rest_fallback < config.hr_max:
        raise LoadConfigError("[load] needs 0 < hr_rest_fallback < hr_max")
    if not 0 <= config.micro_load_per_min <= 5:
        raise LoadConfigError("[load] needs micro_load_per_min from 0 to 5")
    return config


@dataclass(frozen=True)
class RecoveryConfig:
    """Recovery baselines and levels (M7, D38, D40): the optional [recovery] table."""

    baseline_days: int = 42
    baseline_min_values: int = 21
    notable: float = 1.5
    large: float = 2.0
    sustained: float = 1.0


def recovery_config_from(values: dict | None) -> RecoveryConfig:
    """RecoveryConfig from the [recovery] table of config.toml (None or {} = defaults)."""
    values = dict(values or {})
    allowed = {"baseline_days", "baseline_min_values", "notable", "large", "sustained"}
    unknown = set(values) - allowed
    if unknown:
        raise LoadConfigError(f"unknown [recovery] keys: {', '.join(sorted(unknown))}")
    config = RecoveryConfig(
        **{k: int(v) if k.startswith("baseline") else float(v) for k, v in values.items()}
    )
    if not 1 <= config.baseline_min_values <= config.baseline_days:
        raise LoadConfigError("[recovery] needs 1 <= baseline_min_values <= baseline_days")
    if not 0 < config.notable <= config.large or config.sustained <= 0:
        raise LoadConfigError("[recovery] needs 0 < notable <= large and sustained > 0")
    return config


def device_era(product: Any) -> str | None:
    """`instinct` / `fenix` from the FIT `file_id` product; another product → `other`."""
    if not isinstance(product, str):
        return None
    lowered = product.lower()
    for era in ("instinct", "fenix"):
        if era in lowered:
            return era
    return "other"
