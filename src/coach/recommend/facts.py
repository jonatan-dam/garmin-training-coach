"""Everything the referee's rules read, gathered through one function as of the card's date and
the time it is made (M9 build notes, acceptance 3).

A card for date D uses data dated D−1 or earlier (the check-in of D itself is applied later, by
`card.resolve`), journal entries submitted by the time it is made, and phase records recorded by
then. So data added later never changes a card already made.

The facts are kept day by day for FACT_DAYS days, not as totals, so `coach referee replay` can
recompute a past card with other settings (other windows or thresholds) from what it stored.
Missing stays missing: an unobserved day is None, never 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

import pandas as pd

from coach.analysis.views import Tables
from coach.features.recovery import JOURNAL_SCALES
from coach.recommend.rules import check_in_past_count
from coach.recommend.settings import FACT_DAYS

ON_FOOT = ("run", "trail_run", "walk_hike")
RUNNING = ("run", "trail_run")
DAY_SERIES = (
    "observed",
    "run_load",
    "run_s",
    "longest_s",
    "longest_m",
    "climb_m",
    "hrv_sustained",
    "rhr_sustained",
    "autonomic",
    "check_in",
    "illness",
    "injury_running",
)


@dataclass
class RecordView:
    """What the referee's own record says as of a card: phases, past cards, reviews."""

    phases: list[dict] = field(default_factory=list)  # {phase, effective_date, recorded_at}
    changed_by_date: dict[str, bool | None] = field(default_factory=dict)  # card of record
    first_card: str | None = None
    last_review: str | None = None


def _plain(value):
    if value is None or value is pd.NA:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if hasattr(value, "item"):  # numpy scalars
        value = value.item()
    if isinstance(value, float):
        return round(value, 1)
    return value


def _series(frame: pd.DataFrame | None, column: str, dates: pd.DatetimeIndex) -> list:
    if frame is None or column not in frame:
        return [None] * len(dates)
    values = frame[column].reindex(dates)
    return [_plain(v) for v in values.astype("object")]


def _by_date(frame: pd.DataFrame | None, column: str = "date") -> pd.DataFrame | None:
    if frame is None:
        return None
    return frame.drop_duplicates(column, keep="last").set_index(column)


def _sessions(tables: Tables, dates: pd.DatetimeIndex, observed: list) -> dict[str, list]:
    sessions = tables.get("session_load")
    out = {name: [None] * len(dates) for name in ("longest_s", "longest_m", "climb_m")}
    known = [o is True for o in observed]
    if sessions is not None:
        part = sessions[(sessions["date"] >= dates[0]) & (sessions["date"] <= dates[-1])]
        runs = part[part["sport_group"].isin(RUNNING)].groupby("date")
        feet = part[part["sport_group"].isin(ON_FOOT)].groupby("date")
        longest_s = runs["duration_s"].max().reindex(dates)
        longest_m = runs["distance_m"].max().reindex(dates)
        climb = feet["elevation_gain_m"].sum(min_count=0).reindex(dates)
        for i, day_known in enumerate(known):
            if not day_known:
                continue
            out["longest_s"][i] = _plain(longest_s.iloc[i]) or 0.0
            out["longest_m"][i] = _plain(longest_m.iloc[i]) or 0.0
            out["climb_m"][i] = _plain(climb.iloc[i]) or 0.0
    else:
        for name in out:
            out[name] = [0.0 if k else None for k in known]
    return out


def _check_ins(tables: Tables, dates: pd.DatetimeIndex, made_at: datetime) -> dict[str, list]:
    morning = tables.get("journal_morning")
    out = {name: [None] * len(dates) for name in ("check_in", "illness")}
    if morning is None:
        return out
    submitted = pd.to_datetime(morning["submitted_at_utc"], utc=True)
    known = morning[submitted <= pd.Timestamp(made_at).tz_convert("UTC")]
    rows = _by_date(known, "entry_date")
    for i, day in enumerate(dates):
        if rows is None or day not in rows.index:
            continue
        row = rows.loc[day]
        answers = {key: _plain(row.get(key)) for key in (*JOURNAL_SCALES, "illness")}
        out["check_in"][i] = check_in_past_count(answers)
        out["illness"][i] = answers["illness"]
    return out


def _phase(record: RecordView, card_date: date, made_at: datetime) -> dict | None:
    made = pd.Timestamp(made_at)
    found = [
        p
        for p in record.phases
        if p["effective_date"] <= card_date.isoformat() and pd.Timestamp(p["recorded_at"]) <= made
    ]
    if not found:
        return None
    latest = max(found, key=lambda p: (p["effective_date"], p["recorded_at"]))
    return {"phase": latest["phase"], "since": latest["effective_date"]}


def _last_phase_change(record: RecordView, made_at: datetime) -> str | None:
    made = pd.Timestamp(made_at)
    recorded = [p["recorded_at"] for p in record.phases if pd.Timestamp(p["recorded_at"]) <= made]
    return pd.Timestamp(max(recorded)).date().isoformat() if recorded else None


def gather_facts(
    tables: Tables,
    card_date: date,
    made_at: datetime,
    record: RecordView | None = None,
    strength: dict | None = None,
) -> dict:
    """The facts for the card of `card_date`, made at `made_at` (an aware local time).
    `strength`: the strength planner's facts (`strength.service.card_facts`), from its switch
    date on; with them the card is made under rules version 3 (D106)."""
    record = record or RecordView()
    day = pd.Timestamp(card_date)
    dates = pd.date_range(end=day - pd.Timedelta(days=1), periods=FACT_DAYS, freq="D")
    load = _by_date(tables.get("daily_load"))
    observed = _series(load, "observed", dates)
    days: dict[str, object] = {"first": dates[0].date().isoformat()}
    days["observed"] = observed
    days["run_load"] = _series(load, "run_all_trimp", dates)
    days["run_s"] = _series(load, "run_all_duration_s", dates)
    days |= _sessions(tables, dates, observed)

    baseline = tables.get("recovery_baseline")
    for metric, name in (("hrv_last_night_avg", "hrv_sustained"), ("rhr_bpm", "rhr_sustained")):
        part = baseline[baseline["metric"] == metric] if baseline is not None else None
        days[name] = _series(_by_date(part), "sustained", dates)
    days["autonomic"] = _series(_by_date(tables.get("daily_recovery")), "autonomic_level", dates)
    days |= _check_ins(tables, dates, made_at)
    days["injury_running"] = _series(_by_date(tables.get("daily_flags")), "injury_running", dates)

    workouts = tables.get("mf_workouts")
    last_workout = None
    if workouts is not None:
        before = workouts.loc[workouts["date"] < day, "date"]
        last_workout = before.max().date().isoformat() if len(before) else None

    changed = [
        record.changed_by_date.get((day - pd.Timedelta(days=back)).date().isoformat())
        for back in range(7, 0, -1)
    ]
    facts = {
        "date": card_date.isoformat(),
        "made_at": made_at.isoformat(timespec="seconds"),
        "days": days,
        "phase": _phase(record, card_date, made_at),
        "workouts_last_date": last_workout,
        "changed_last_7": changed,
        "first_card": record.first_card,
        "last_review": record.last_review,
        "last_phase_change": _last_phase_change(record, made_at),
    }
    if strength and strength["switch_date"] <= card_date.isoformat():
        facts["strength"] = strength
    return facts
