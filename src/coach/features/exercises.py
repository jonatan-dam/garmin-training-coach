"""The exercise list behind tonnage by body region (D50): `exercise_regions.csv`.

One row per lift: its body region, whether it counts as calisthenics, and the share of body
weight MacroFactor credits it with. `coach exercises` fills the list from what the food-log
export already holds, and the user corrects it; a row marked reviewed is never overwritten.

Where the suggestions come from:

- MacroFactor's `Muscle Groups - Volume` is each lift's volume × 1 for its primary muscles and
  × 0.5 for its secondary ones, so least squares against `Exercises - Total Volume` recovers
  those shares. Lifts that were always done together cannot be told apart this way and come out
  as fractions: those count as unclear rather than being guessed.
- A lift's primary muscles decide its region.
- `Custom Exercises` states its lifts' muscles and body-weight contribution outright.
- Anything else starts from generic rules on the name, and is reported until reviewed.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd

from coach.features.config import MUSCLES_BY_REGION, WORKING_SET_TYPES
from coach.storage.parquet_io import replace_with_retry
from coach.validate.checks import _issue

FILENAME = "exercise_regions.csv"
REGIONS = ("lower", "upper", "other")
UNMAPPED = "unmapped"
FILE_COLUMNS = ["exercise", "region", "calisthenics", "body_weight_share", "reviewed", "basis"]
REQUIRED_COLUMNS = FILE_COLUMNS[:5]
COLUMNS = {
    "exercise": "string",
    "region": "string",  # lower / upper / other; null: not placed, counts as unmapped
    "calisthenics": "boolean",
    "body_weight_share": "float64",  # null: no body weight is added, even on a calisthenics lift
    "reviewed": "boolean",
    "basis": "string",  # custom / muscles / name / null: where the suggested region came from
}
BODY_WEIGHT_MAX_AGE = pd.Timedelta(days=14)
# Least squares on exact shares comes back within this of 0, 0.5 or 1; anything else is unclear.
SHARE_TOLERANCE = 0.05
MIN_BODY_WEIGHT_SHARE = 0.005
_VOLUME_SUFFIX = " (kg)"
_REGION_OF_MUSCLE = {
    muscle: "other" if region == "core" else region
    for region, muscles in MUSCLES_BY_REGION.items()
    for muscle in muscles
}

# First match wins, so `leg raise` is core and `leg press` is lower before `press` makes it upper.
_NAME_RULES = (
    (
        "other",
        r"crunch|plank|sit[- ]?ups?|\babs?\b|oblique|(leg|knee) raise|back extension|"
        r"hyperextension|wood ?chop|pallof|dead ?bug|russian twist|side bend|toes[- ]to[- ]bar|"
        r"l[- ]sit|hollow",
    ),
    (
        "lower",
        r"squat|lunge|\bleg\b|deadlift|\brdl\b|romanian|hip thrust|glute|calf|calves|"
        r"step[- ]?ups?|abduct|adduct|hamstring|\bquads?\b|\bhack\b|sissy|nordic|good morning|"
        r"tibialis",
    ),
    (
        "upper",
        r"bench|press|\brows?\b|pull|chin[- ]?ups?|\bdips?\b|curl|extension|raises?\b|"
        r"\bfl(y|ye|ies)\b|\bpec|\blats?\b|delt|shoulder|shrug|tricep|bicep|push[- ]?ups?|"
        r"pushdown|skull|wrist|muscle[- ]?ups?|neck|handstand",
    ),
)
_CALISTHENICS_NAME = re.compile(
    r"pull[- ]?ups?|chin[- ]?ups?|push[- ]?ups?|\bdips?\b|muscle[- ]?ups?|inverted row|bodyweight|"
    r"body weight|pistol|handstand|hanging|l[- ]sit|sit[- ]?ups?|\bplank",
    re.IGNORECASE,
)


def region_from_name(name) -> str | None:
    """A first guess from generic rules on the name; None if none applies."""
    if not isinstance(name, str):
        return None
    for region, pattern in _NAME_RULES:
        if re.search(pattern, name, re.IGNORECASE):
            return region
    return None


def body_weight_on(dates: pd.Series, daily_weight: pd.DataFrame | None) -> pd.Series:
    """Per date, the most recent weigh-in within 14 days before it; else null."""
    out = pd.Series(np.nan, index=dates.index, dtype="float64")
    if daily_weight is None or daily_weight.empty or dates.empty:
        return out
    weights = daily_weight[["date", "weight_kg"]].dropna().sort_values("date")
    if weights.empty:
        return out
    days = pd.DataFrame({"date": sorted(dates.dropna().unique())}).astype(
        {"date": "datetime64[us]"}
    )
    found = pd.merge_asof(
        days,
        weights.astype({"date": "datetime64[us]"}),
        on="date",
        direction="backward",
        tolerance=BODY_WEIGHT_MAX_AGE,
    )
    return (
        dates.astype("datetime64[us]").map(found.set_index("date")["weight_kg"]).astype("float64")
    )


def _numeric_by_date(sheet: pd.DataFrame | None) -> pd.DataFrame:
    """A volume sheet by date, columns named without ` (kg)`; blank cells become 0 (nothing that
    day)."""
    if sheet is None or "Date" not in sheet or sheet.empty:
        return pd.DataFrame(index=pd.DatetimeIndex([], name="date"))
    dates = pd.to_datetime(sheet["Date"], errors="coerce")
    body = sheet[dates.notna()].drop(columns="Date")
    body = body.apply(pd.to_numeric, errors="coerce").astype("float64").fillna(0.0)
    body.columns = [str(c).removesuffix(_VOLUME_SUFFIX) for c in body.columns]
    body.index = pd.DatetimeIndex(dates[dates.notna()], name="date")
    return body[~body.index.duplicated(keep="last")].sort_index()


def muscle_shares(volume_sheet: pd.DataFrame | None, muscle_sheet: pd.DataFrame | None):
    """Exercise × muscle table of each lift's recovered share, for lifts that have any volume."""
    volume = _numeric_by_date(volume_sheet)
    muscles = _numeric_by_date(muscle_sheet)
    volume = volume.loc[:, (volume > 0).any()] if len(volume) else volume
    if volume.empty or muscles.empty:
        return pd.DataFrame()
    aligned = muscles.reindex(volume.index).fillna(0.0)
    matrix = volume.to_numpy()
    solution, *_ = np.linalg.lstsq(matrix, aligned.to_numpy(), rcond=None)
    # A lift in the matrix's null space can trade volume with another lift without changing the
    # fit: its shares are not determined by the data, whatever numbers came back.
    _, singular, right = np.linalg.svd(matrix, full_matrices=True)
    rank = int((singular > singular.max() * max(matrix.shape) * np.finfo(float).eps).sum())
    solution[(np.abs(right[rank:]) > 1e-8).any(axis=0)] = np.nan
    return pd.DataFrame(solution, index=volume.columns, columns=aligned.columns)


def primary_muscles(shares: pd.Series) -> list[str] | None:
    """The muscles at share 1; None if the shares are undetermined or not close to 0, 0.5 or 1."""
    if shares.isna().any():
        return None
    rounded = (shares * 2).round() / 2
    clear = (shares - rounded).abs().max() < SHARE_TOLERANCE and rounded.between(0, 1).all()
    return list(shares.index[rounded == 1]) if clear else None


def region_from_muscles(muscles: list[str]) -> str | None:
    """One region if all the primary muscles lie in it; muscles in several regions: `other`."""
    regions = {_REGION_OF_MUSCLE.get(m) for m in muscles}
    if not regions or None in regions:
        return None
    return regions.pop() if len(regions) == 1 else "other"


def _custom_exercises(sheet: pd.DataFrame | None) -> tuple[dict[str, str], dict[str, float]]:
    """Name → region and name → body-weight share, from what the export states outright."""
    regions: dict[str, str] = {}
    shares: dict[str, float] = {}
    if sheet is None or "Name" not in sheet:
        return regions, shares
    for row in sheet.to_dict("records"):
        name = row.get("Name")
        if not isinstance(name, str):
            continue
        primary = row.get("Primary Muscle Groups")
        if isinstance(primary, str) and primary.strip():
            found = region_from_muscles([m.strip() for m in primary.split(",")])
            if found:
                regions[name.strip()] = found
        contribution = row.get("Body Weight Contribution")
        if isinstance(contribution, int | float) and contribution > 0:  # percent, 0–100
            shares[name.strip()] = float(contribution) / 100
    return regions, shares


def _working(sets: pd.DataFrame) -> pd.DataFrame:
    return sets[sets["set_type"].isin(WORKING_SET_TYPES) & sets["reps"].notna()].copy()


def body_weight_shares(
    sets: pd.DataFrame, volume_sheet: pd.DataFrame | None, daily_weight: pd.DataFrame | None
) -> pd.Series:
    """Exercise → the steady share of body weight in MacroFactor's volume on top of weight × reps.

    MacroFactor volume = (logged weight + share × body weight) × reps, so
    share = (volume − logged tonnage) / (body weight × reps); the median over the lift's dates."""
    volume = _numeric_by_date(volume_sheet)
    if volume.empty or sets.empty:
        return pd.Series(dtype="float64")
    work = _working(sets)
    work["logged"] = work["weight_kg"].fillna(0.0) * work["reps"]
    daily = work.groupby(["date", "exercise"], as_index=False).agg(
        logged=("logged", "sum"), reps=("reps", "sum")
    )
    daily["body_weight"] = body_weight_on(daily["date"], daily_weight)
    credited = volume.rename_axis(columns="exercise").stack().rename("volume").reset_index()
    credited = credited[credited["volume"] > 0].astype({"date": "datetime64[us]"})
    both = daily.astype({"date": "datetime64[us]"}).merge(credited, on=["date", "exercise"])
    both["share"] = (both["volume"] - both["logged"]) / (both["body_weight"] * both["reps"])
    median = both.groupby("exercise")["share"].median()
    return median[median >= MIN_BODY_WEIGHT_SHARE].round(3)


def suggest(
    sets: pd.DataFrame,
    volume_sheet: pd.DataFrame | None,
    muscle_sheet: pd.DataFrame | None,
    custom_sheet: pd.DataFrame | None,
    daily_weight: pd.DataFrame | None,
) -> pd.DataFrame:
    """A suggested row for every exercise in `sets`, none of them reviewed."""
    names = sorted(sets["exercise"].dropna().unique())
    shares = muscle_shares(volume_sheet, muscle_sheet)
    custom_regions, custom_shares = _custom_exercises(custom_sheet)
    recovered = body_weight_shares(sets, volume_sheet, daily_weight)
    working = _working(sets)
    no_weight = working["weight_kg"].fillna(0.0).eq(0.0).groupby(working["exercise"]).all()

    rows = []
    for name in names:
        region, basis = custom_regions.get(name), "custom"
        if region is None and name in shares.index:
            primary = primary_muscles(shares.loc[name])
            region, basis = (region_from_muscles(primary) if primary else None), "muscles"
        if region is None:
            region, basis = region_from_name(name), "name"
        share = custom_shares.get(name, recovered.get(name))
        rows.append(
            {
                "exercise": name,
                "region": region,
                "calisthenics": bool(no_weight.get(name, False))
                or bool(_CALISTHENICS_NAME.search(name)),
                "body_weight_share": share,
                "reviewed": False,
                "basis": basis if region else None,
            }
        )
    return pd.DataFrame(rows, columns=FILE_COLUMNS).astype(COLUMNS)


def merge_reviewed(suggested: pd.DataFrame, existing: pd.DataFrame | None) -> pd.DataFrame:
    """New suggestions, except that reviewed rows stay exactly as they are."""
    if existing is None or existing.empty:
        return suggested.sort_values("exercise", ignore_index=True)
    kept = existing[existing["reviewed"].fillna(False).astype(bool)]
    # A row no longer in the export stays too: it may come back, and it costs nothing.
    gone = existing[~existing["exercise"].isin(suggested["exercise"])]
    rest = suggested[~suggested["exercise"].isin(kept["exercise"])]
    frames = [f for f in (kept, gone[~gone["exercise"].isin(kept["exercise"])], rest) if len(f)]
    out = pd.concat(frames, ignore_index=True)
    return out[FILE_COLUMNS].astype(COLUMNS).sort_values("exercise", ignore_index=True)


def write_exercise_list(table: pd.DataFrame, path: Path) -> None:
    """A plain CSV that opens in Excel: BOM for non-ASCII names, yes/no for flags."""
    out = pd.DataFrame(
        {
            "exercise": table["exercise"],
            "region": table["region"].fillna(""),
            "calisthenics": table["calisthenics"].fillna(False).map({True: "yes", False: "no"}),
            "body_weight_share": table["body_weight_share"].map(
                lambda v: "" if pd.isna(v) else f"{v:g}"
            ),
            "reviewed": table["reviewed"].fillna(False).map({True: "yes", False: "no"}),
            "basis": table["basis"].fillna(""),
        }
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    out.to_csv(tmp, index=False, encoding="utf-8-sig", lineterminator="\n")
    replace_with_retry(tmp, path)


def _flag(value: str) -> bool | None:
    return {"yes": True, "no": False, "": False}.get(value.strip().lower())


def read_exercise_list(path: Path) -> tuple[pd.DataFrame | None, list[dict]]:
    """The list and an issue per unusable cell. None if there is no usable file.

    Excel writes `;` and decimal commas on some Windows regions, so both are accepted."""
    if not path.exists():
        return None, []
    first = path.read_text(encoding="utf-8-sig").partition("\n")[0]
    separator = ";" if first.count(";") > first.count(",") else ","
    raw = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig", sep=separator)
    raw.columns = [str(c).strip() for c in raw.columns]
    missing = [c for c in REQUIRED_COLUMNS if c not in raw]
    if missing:
        detail = f"expected columns {', '.join(REQUIRED_COLUMNS)}; file ignored"
        return None, [
            _issue("exercise_regions", "missing_column", FILENAME, ",".join(missing), "", detail)
        ]
    issues: list[dict] = []
    rows: dict[str, dict] = {}
    for number, row in enumerate(raw.to_dict("records"), start=2):  # line 1 = header
        name = row["exercise"].strip()
        if not name:
            continue
        region = row["region"].strip().lower()
        if region and region not in REGIONS:
            detail = f"region must be {', '.join(REGIONS)} or blank"
            issues.append(
                _issue("exercise_regions", "invalid_row", number, "region", region, detail)
            )
            region = ""
        calisthenics, reviewed = _flag(row["calisthenics"]), _flag(row["reviewed"])
        if calisthenics is None or reviewed is None:
            detail = "calisthenics and reviewed must be yes or no"
            issues.append(_issue("exercise_regions", "invalid_row", number, "", "", detail))
        text = row["body_weight_share"].strip().replace(",", ".")
        share = pd.to_numeric(text, errors="coerce") if text else float("nan")
        if text and (pd.isna(share) or share < 0):
            detail = "body_weight_share must be a number, 0 or above"
            issues.append(_issue("exercise_regions", "invalid_row", number, "", text, detail))
            share = float("nan")
        if name in rows:
            detail = "exercise listed twice; the last row is used"
            issues.append(
                _issue("exercise_regions", "invalid_row", number, "exercise", name, detail)
            )
        rows[name] = {
            "exercise": name,
            "region": region or None,
            "calisthenics": bool(calisthenics),
            "body_weight_share": share,
            "reviewed": bool(reviewed),
            "basis": row.get("basis", "").strip() or None,
        }
    table = pd.DataFrame(list(rows.values()), columns=FILE_COLUMNS).astype(COLUMNS)
    return table, issues


def add_tonnage(
    working: pd.DataFrame, exercises: pd.DataFrame, daily_weight: pd.DataFrame | None
) -> pd.DataFrame:
    """Working sets with `region` and `tonnage` per D50.

    A lift marked calisthenics with a share counts (logged weight + share × body weight) × reps,
    the body weight being the most recent within 14 days; without one it stays as logged. Every
    other lift stays as logged. An exercise not in the list starts from the name rules."""
    table = exercises.drop_duplicates("exercise", keep="last").set_index("exercise")
    names = working["exercise"]
    region = names.map(table["region"]).astype("object")
    unseen = ~names.isin(table.index)
    region[unseen] = names[unseen].map(region_from_name)
    calisthenics = names.map(table["calisthenics"]).astype("boolean").fillna(False).astype(bool)
    share = names.map(table["body_weight_share"]).astype("float64")
    body_weight = body_weight_on(working["date"], daily_weight)
    extra = (share * body_weight * working["reps"].astype("float64")).where(calisthenics)
    return working.assign(
        region=region.where(region.isin(REGIONS), UNMAPPED),
        tonnage=working["logged"] + extra.fillna(0.0),
    )


def exercise_issues(
    sets: pd.DataFrame, exercises: pd.DataFrame | None, daily_weight: pd.DataFrame | None
) -> list[dict]:
    """Lifts that still need a look, and calisthenics sets with no recent weigh-in."""
    if exercises is None or sets.empty:
        return []
    table = exercises.drop_duplicates("exercise", keep="last").set_index("exercise")
    work = _working(sets)
    issues = []
    for name in sorted(work["exercise"].dropna().unique()):
        if name not in table.index:
            guess = region_from_name(name) or UNMAPPED
            detail = f"not in {FILENAME}: counted as {guess} from its name; run `coach exercises`"
        else:
            row = table.loc[name]
            if row["reviewed"] or (pd.notna(row["basis"]) and row["basis"] != "name"):
                continue
            guess = UNMAPPED if pd.isna(row["region"]) else row["region"]
            detail = (
                f"counted as {guess}, not read from MacroFactor's muscles; check it in the list"
            )
        issues.append(_issue("exercise_regions", "unreviewed_exercise", name, "region", "", detail))
    counted = work["exercise"].map(table["calisthenics"]).astype("boolean").fillna(False)
    shared = work["exercise"].map(table["body_weight_share"]).astype("float64").notna()
    part = work[counted.astype(bool) & shared]
    lacking = part[body_weight_on(part["date"], daily_weight).isna()]
    for day, name in sorted(set(zip(lacking["date"], lacking["exercise"], strict=True))):
        issues.append(
            _issue(
                "exercise_regions",
                "no_body_weight",
                f"{day.date()}/{name}",
                "body_weight_share",
                "",
                "no weigh-in within 14 days: this lift stays as logged that day",
            )
        )
    return issues
