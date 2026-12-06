"""Settings loaded from a TOML file kept outside the repository.

The config file holds paths only, never personal data or secrets. Default location is
``%APPDATA%\\coach\\config.toml``; the ``COACH_CONFIG`` environment variable overrides it.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from coach.features.config import (
    LoadConfig,
    LoadConfigError,
    RecoveryConfig,
    load_config_from,
    recovery_config_from,
)
from coach.recommend.settings import RefereeConfig, referee_config_from
from coach.strength.settings import StrengthConfig, strength_config_from

# src/coach/config/__init__.py -> repository root
REPO_ROOT = Path(__file__).resolve().parents[3]


class ConfigError(Exception):
    """Raised when the config file is missing or invalid."""


@dataclass(frozen=True)
class ScheduleConfig:
    """`coach schedule` (M8b, D56): `coach update` a little after sign-in, then every interval
    while signed in. Waking and fixed clock times come with M8c."""

    interval_minutes: int = 60
    delay_minutes: int = 2


SCHEDULE_LIMITS = {"interval_minutes": (15, 1440), "delay_minutes": (0, 60)}


def schedule_config_from(values) -> ScheduleConfig:
    """The optional [schedule] table; unknown or out-of-range settings are errors."""
    if values is None:
        return ScheduleConfig()
    if not isinstance(values, dict):
        raise ValueError("[schedule] must be a table")
    unknown = sorted(set(values) - set(SCHEDULE_LIMITS))
    if unknown:
        raise ValueError(f"[schedule] has unknown settings: {', '.join(unknown)}")
    for name, (low, high) in SCHEDULE_LIMITS.items():
        value = values.get(name, getattr(ScheduleConfig, name))
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"[schedule] {name} must be a whole number from {low} to {high}")
    return ScheduleConfig(**values)


def default_config_path() -> Path:
    override = os.environ.get("COACH_CONFIG")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "coach" / "config.toml"


def default_values() -> dict[str, str]:
    """Defaults from roadmap D1/D7: data in OneDrive, live databases in LOCALAPPDATA."""
    home = Path.home()
    local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
    return {
        "data_dir": str(home / "OneDrive" / "Documents" / "TrainingData"),
        "db_dir": str(Path(local) / "coach"),
    }


def _inside_repo(path: Path) -> bool:
    resolved = path.resolve()
    if resolved.is_relative_to(REPO_ROOT):
        return True
    return any((parent / ".git").exists() for parent in (resolved, *resolved.parents))


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    db_dir: Path
    # Phone journal Worker, e.g. https://coach-journal.<subdomain>.workers.dev
    journal_url: str | None = None
    # Training-load settings (M6): the optional [load] table.
    load: LoadConfig = field(default_factory=LoadConfig)
    # Recovery baselines and levels (M7): the optional [recovery] table.
    recovery: RecoveryConfig = field(default_factory=RecoveryConfig)
    # When `coach update` runs by itself (M8b): the optional [schedule] table.
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    # The referee's rule settings, and whether `coach update` makes cards (M9): [referee].
    referee: RefereeConfig = field(default_factory=RefereeConfig)
    # The strength planner (M15): off, practice or live, and its settings: [strength].
    strength: StrengthConfig = field(default_factory=StrengthConfig)

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def inbox_dir(self) -> Path:
        return self.data_dir / "inbox"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backup"

    @property
    def injury_periods_path(self) -> Path:
        """Optional user-maintained injury periods (D36)."""
        return self.data_dir / "injury_periods.csv"

    @property
    def exercise_regions_path(self) -> Path:
        """The exercise list (D50): created by `coach exercises`, corrected by the user."""
        return self.data_dir / "exercise_regions.csv"

    @property
    def catalog_path(self) -> Path:
        return self.db_dir / "catalog.sqlite"

    @property
    def fit_cache_dir(self) -> Path:
        """Decoded FIT files (rebuildable; local disk, not synced)."""
        return self.db_dir / "fit_cache"

    @property
    def journal_db_path(self) -> Path:
        return self.db_dir / "journal.sqlite"

    @property
    def referee_db_path(self) -> Path:
        """The referee's record (M9, D62): every card as shown, append-only."""
        return self.db_dir / "referee.sqlite"

    @property
    def strength_db_path(self) -> Path:
        """The strength planner's record (M15, D105): every plan as made, append-only."""
        return self.db_dir / "strength.sqlite"

    @property
    def strength_dir(self) -> Path:
        """The rules file, the tables and the lifts (M15, D98): never in the repository."""
        return Path(self.strength.folder) if self.strength.folder else self.data_dir / "strength"

    @property
    def evaluation_db_path(self) -> Path:
        """The evaluation record (M12, D84): finished stretches as first shown, append-only."""
        return self.db_dir / "evaluation.sqlite"

    @property
    def update_log_path(self) -> Path:
        """One line per `coach update` run: steps, counts and times, never health values."""
        return self.db_dir / "update_log.jsonl"

    def validate(self) -> None:
        for name, path in (("data_dir", self.data_dir), ("db_dir", self.db_dir)):
            if _inside_repo(path):
                raise ConfigError(
                    f"{name} ({path}) is inside a git repository; personal data must live "
                    "outside the code repository."
                )
        if self.journal_url is not None and not self.journal_url.startswith("https://"):
            raise ConfigError(f"journal_url must start with https:// (got {self.journal_url!r}).")


def load_settings(path: Path | None = None) -> Settings:
    path = path or default_config_path()
    if not path.exists():
        raise ConfigError(f"No config file at {path}. Run `coach init` first.")
    with path.open("rb") as f:
        values = tomllib.load(f)
    try:
        settings = Settings(
            data_dir=Path(values["data_dir"]),
            db_dir=Path(values["db_dir"]),
            journal_url=values.get("journal_url"),
            load=load_config_from(values.get("load")),
            recovery=recovery_config_from(values.get("recovery")),
            schedule=schedule_config_from(values.get("schedule")),
            referee=referee_config_from(values.get("referee")),
            strength=strength_config_from(values.get("strength")),
        )
    except KeyError as missing:
        raise ConfigError(f"Config file {path} is missing {missing}.") from None
    except (LoadConfigError, TypeError, ValueError) as problem:
        raise ConfigError(f"Config file {path}: {problem}") from None
    settings.validate()
    return settings


def write_default_config(path: Path | None = None) -> Path:
    """Write a config file with default paths, unless one already exists."""
    path = path or default_config_path()
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key} = '{value}'" for key, value in default_values().items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
