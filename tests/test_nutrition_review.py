"""M10: the food-and-recovery review, version 1 (docs/preregistration/m10.md, sections 6-7).

Tiny synthetic tables with hand-computed groups. Nothing here is real data.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from coach.analysis import nutrition_review as review
from coach.analysis.deviations import FOOTER
from coach.config import REPO_ROOT, Settings
from coach.pipeline import nutrition_review_report
from coach.transform.macrofactor import EXPORT_CHANGES_COLUMNS
from tests.dashboard_data import typed, write_processed
from tests.test_nutrition_features import START, nutrition
from tests.test_recovery import CAUSAL

WEEKS = 20
DAYS = 7 * WEEKS
HRV, RHR = review.HRV, review.RHR


def day(n: int) -> pd.Timestamp:
    return START + pd.Timedelta(days=n)


def weekday(n: int) -> int:
    return day(n).weekday()  # 0 = Monday; START is a Monday


def baseline(scores: dict[str, dict[pd.Timestamp, float]], era="fenix") -> pd.DataFrame:
    rows = [
        {
            "date": date,
            "metric": metric,
            "device_era": era(date) if callable(era) else era,
            "partial": False,
            "value": 50.0,
            "score": score,
        }
        for metric, by_date in scores.items()
        for date, score in by_date.items()
    ]
    return pd.DataFrame(rows)


def one_export() -> pd.DataFrame:
    return typed([{"export_ts": pd.Timestamp("2026-08-01 20:00")}], EXPORT_CHANGES_COLUMNS)


def run(daily, scores, load=None, changes=None, **period) -> review.Review:
    return review.food_recovery_review(
        daily, scores, load, one_export() if changes is None else changes, 42, **period
    )


def comparison(result: review.Review, k: int) -> review.Comparison:
    return next(c for s in result.sections for c in s.comparisons if c.k == k)


# --- E1: the gaps ------------------------------------------------------------------------------


def e1_daily() -> pd.DataFrame:
    """20 weeks. Unlogged: Fridays and Saturdays of weeks 0-9, Tuesdays of weeks 0-18. One
    partial Wednesday. The last day (a Sunday) is logged."""
    days = []
    for n in range(DAYS):
        week, wd = divmod(n, 7)
        if (wd in (4, 5) and week < 10) or (wd == 1 and week < 19):
            days.append({"log_status": "missing"})
        elif n == 2:
            days.append({"log_status": "partial", "calories_kcal": 900.0})
        else:
            days.append({})
    return nutrition(*days)


def after(daily: pd.DataFrame, unlogged: float, logged: float) -> dict:
    """A score on each night after a food date: one value after unlogged days, another after the
    rest (partial too: it must be left out, not counted)."""
    status = daily.set_index("date")["log_status"]
    return {
        date + pd.Timedelta(days=1): unlogged if value == "missing" else logged
        for date, value in status.items()
    }


def test_e1_groups_and_kinds_with_constant_groups_give_a_range_equal_to_the_difference():
    daily = e1_daily()
    scores = baseline({HRV: after(daily, 1.0, 0.0), RHR: after(daily, 0.2, 0.0)})
    result = run(daily, scores)
    weekend, other = comparison(result, 1), comparison(result, 2)
    assert weekend.counts == (20, 20), "Fri and Sat food days: Sat and Sun nights"
    assert other.counts == (19, 80), "the partial Wednesday is in neither group"
    for c in (weekend, other):
        assert c.medians == (1.0, 0.0) and c.difference == 1.0
        assert (c.low, c.high) == (1.0, 1.0), "every resample gives the same difference"
        assert c.verdict == review.DIFFERENCE and c.dropped == 0
    rhr = comparison(result, 3)
    assert rhr.difference == 0.2 and rhr.verdict == review.NO_CLEAR, "below 0.5"
    assert comparison(result, 1).units == 20, "weeks of the outcome dates"


def test_dates_after_the_last_logged_day_are_not_unlogged():
    daily = pd.concat(
        [
            e1_daily(),
            nutrition(*[{"log_status": "missing"}] * 3).assign(
                date=lambda f: f["date"] + pd.Timedelta(days=DAYS)
            ),
        ],
        ignore_index=True,
    )
    scores = baseline({HRV: after(daily, 1.0, 0.0)})
    assert comparison(run(daily, scores), 2).counts == (19, 80)


def test_a_group_under_10_reads_too_few_and_shows_only_its_counts():
    days = [{"log_status": "missing"} if n in range(0, 63, 7) else {} for n in range(70)]
    daily = nutrition(*days)  # 9 unlogged Mondays: Tuesday nights
    c = comparison(run(daily, baseline({HRV: after(daily, 1.0, 0.0)})), 2)
    assert c.counts[0] == 9 and c.verdict == review.TOO_FEW
    assert c.medians == (None, None) and c.difference is None and c.low is None
    days[63] = {"log_status": "missing"}
    daily = nutrition(*days)
    c = comparison(run(daily, baseline({HRV: after(daily, 1.0, 0.0)})), 2)
    assert c.counts[0] == 10 and c.verdict == review.DIFFERENCE


def reference_range(k: int, units, groups, values) -> tuple[float, float, int]:
    """Section 6.6, written out literally and separately from the code under test."""
    keys = sorted(set(units))
    members = {key: ([], []) for key in keys}
    for unit, group, value in zip(units, groups, values, strict=True):
        if group in (0, 1):
            members[unit][group].append(value)
    rng = np.random.default_rng(20261107 + k)
    kept, dropped = [], 0
    for _ in range(2000):
        a, b = [], []
        for index in rng.integers(0, len(keys), size=len(keys)):
            a += members[keys[index]][0]
            b += members[keys[index]][1]
        if not a or not b:
            dropped += 1
            continue
        kept.append(np.median(a) - np.median(b))
    low, high = np.percentile(kept, [5, 95])
    return low, high, dropped


def test_the_range_resamples_whole_weeks_with_the_notes_seed_and_reproduces_exactly():
    daily = e1_daily()
    rng = np.random.default_rng(3)
    scores = {d + pd.Timedelta(days=1): float(rng.normal(0.4, 1.0)) for d in daily["date"]}
    status = daily.set_index("date")["log_status"]
    for d, s in status.items():  # nights after unlogged days a little worse
        if s == "missing":
            scores[d + pd.Timedelta(days=1)] += 0.6
    table = baseline({HRV: scores})
    first, second = run(daily, table), run(daily, table)
    assert first == second, "the same data always gives the same output"
    c = comparison(first, 2)
    obs = [
        (pd.Timestamp(d + pd.Timedelta(days=1)), 0 if s == "missing" else 1)
        for d, s in status.items()
        if s != "partial" and (d + pd.Timedelta(days=1)).weekday() < 5
    ]
    units = [review.monday_of(o) for o, _ in obs]
    low, high, dropped = reference_range(2, units, [g for _, g in obs], [scores[o] for o, _ in obs])
    assert (c.low, c.high) == (review.round_half_away(low), review.round_half_away(high))
    assert c.dropped == dropped == 0
    a = [scores[o] for o, g in obs if g == 0]
    b = [scores[o] for o, g in obs if g == 1]
    assert c.medians == (review.round_half_away(np.median(a)), review.round_half_away(np.median(b)))
    assert c.difference == review.round_half_away(np.median(a) - np.median(b))


def test_more_than_100_dropped_resamples_read_too_few():
    obs = pd.DataFrame(
        {
            "group": [0] * 10 + [1] * 10,
            "value": [1.0] * 10 + [0.0] * 10,
            "unit": [0] * 10 + list(range(10)),  # group 0 in one week of 10
        }
    )
    c = review._compare(1, "E1", HRV, "other", obs, review.MIN_GROUP)
    assert c.dropped > 100 and c.verdict == review.TOO_FEW and c.low is None


# --- what counts, and rounding (6.7) -------------------------------------------------------------


@pytest.mark.parametrize(
    ("difference", "low", "high", "verdict"),
    [
        (0.5, 0.1, 0.9, review.DIFFERENCE),  # exactly 0.5, range just clear of 0
        (-0.5, -0.9, -0.1, review.DIFFERENCE),
        (0.5, 0.0, 0.9, review.NO_CLEAR),  # the range touches 0
        (0.5, -0.1, 0.9, review.NO_CLEAR),
        (0.4, 0.1, 0.9, review.NO_CLEAR),  # too small
        (None, None, None, review.TOO_FEW),
    ],
)
def test_what_counts_as_a_difference(difference, low, high, verdict):
    assert review._verdict(difference, low, high) == verdict


@pytest.mark.parametrize(
    ("value", "rounded"),
    [(0.25, 0.3), (-0.25, -0.3), (0.15, 0.2), (0.449, 0.4), (0.05, 0.1), (-0.04, 0.0), (2.0, 2.0)],
)
def test_rounding_is_half_away_from_zero_and_never_minus_zero(value, rounded):
    result = review.round_half_away(value)
    assert result == rounded and f"{result:.1f}" == f"{rounded:.1f}"
    assert review.round_half_away(None) is None and review.round_half_away(np.nan) is None


@pytest.mark.parametrize(("gap", "verdict"), [(0.46, review.DIFFERENCE), (0.44, review.NO_CLEAR)])
def test_the_rule_reads_the_rounded_values(gap, verdict):
    obs = pd.DataFrame(
        {"group": [0] * 10 + [1] * 10, "value": [gap] * 10 + [0.0] * 10, "unit": list(range(20))}
    )
    assert review._compare(2, "E1", HRV, "other", obs, review.MIN_GROUP).verdict == verdict


# --- E2: alcohol ---------------------------------------------------------------------------------


def e2_daily() -> pd.DataFrame:
    """20 weeks, all logged. Alcohol on every Friday and on the Mondays of weeks 0-11. Quick-added
    calories on the Fridays of weeks 0-9 and the Sundays of weeks 0-3."""
    days = []
    for n in range(DAYS):
        week, wd = divmod(n, 7)
        values = {}
        if wd == 4 or (wd == 0 and week < 12):
            values["alcohol_g"] = 30.0
        if (wd == 4 and week < 10) or (wd == 6 and week < 4):
            values["macros_complete"] = False
        days.append(values)
    return nutrition(*days)


def test_e2_compares_alcohol_with_none_logged_and_states_the_quick_added_shares():
    daily = e2_daily()
    alcohol = daily.set_index("date")["alcohol_g"]
    scores = {d + pd.Timedelta(days=1): (2.0 if g > 0 else 0.5) for d, g in alcohol.items()}
    result = run(daily, baseline({HRV: scores, RHR: scores}))
    weekend, other = comparison(result, 5), comparison(result, 6)
    assert weekend.counts == (20, 20), "Friday food: Saturday nights; Saturday food: Sundays"
    assert other.counts == (12, 88)
    assert weekend.difference == other.difference == 1.5 and weekend.verdict == review.DIFFERENCE
    (line,) = next(s for s in result.sections if s.question == "E2").lines
    # 10 of 32 alcohol days (31.25 %) and 4 of 108 other days (3.7 %) had quick-added calories.
    assert line == (
        "On 31 % of the alcohol days some calories were quick-added, against 4 % of the other "
        "days: the alcohol cannot be separated from the rest of those days."
    )


def test_tables_built_before_m10_make_e2_say_to_rebuild():
    daily = e2_daily().drop(columns="alcohol_g")
    result = run(daily, baseline({HRV: after(daily, 0.0, 0.0)}))
    section = next(s for s in result.sections if s.question == "E2")
    assert [c.verdict for c in section.comparisons] == [review.NOT_BUILT] * 4
    assert "run `coach rebuild`" in section.lines[0]
    assert "run `coach rebuild`" in review.render_review(result)


# --- E3: weeks by intake against the estimate ----------------------------------------------------


def rank(w: int) -> int:
    """Week w's place by intake, 0-23, spread over time (7·w mod 24), so that each third has
    weeks in every block of 4: otherwise most resamples would miss a third and be dropped."""
    return (7 * w) % 24


def e3_tables():
    """25 weeks of food, week w eating 10·rank(w) kcal a day below the estimate. Each following
    week's scores: 1.0 after the 8 weeks furthest below, 0.0 after the 8 furthest above, 0.5
    between. Load 10 TRIMP a day; the week after food week 23 has only 5 observed days."""
    days = [{"expenditure_kcal": 2000.0 + 10 * rank(n // 7)} for n in range(7 * 25)]
    daily = nutrition(*days)
    scores = {}
    for w in range(24):
        value = 1.0 if rank(w) >= 16 else 0.0 if rank(w) <= 7 else 0.5
        for n in range(7):
            scores[day(7 * (w + 1) + n)] = value
    dates = [day(n) for n in range(7 * 26)]
    load = pd.DataFrame(
        {"date": dates, "observed": [True] * len(dates), "total_trimp": [10.0] * len(dates)}
    )
    load.loc[(load["date"] >= day(7 * 24)) & (load["date"] < day(7 * 24 + 2)), "observed"] = False
    return daily, baseline({HRV: scores}), load


def test_e3_thirds_figures_medians_and_load():
    daily, scores, load = e3_tables()
    c = comparison(run(daily, scores, load), 9)
    # Food week 24 has no outcome week with scores: 24 pairs, 8 per third.
    assert [t.pairs for t in c.thirds] == [8, 8, 8] and c.counts == (8, 8)
    below, middle, above = c.thirds
    assert (below.lowest, below.highest) == (-230, -160)
    assert (middle.lowest, middle.highest) == (-150, -80)
    assert (above.lowest, above.highest) == (-70, 0)
    assert (below.median, middle.median, above.median) == (1.0, 0.5, 0.0)
    assert c.difference == 1.0 and (c.low, c.high) == (1.0, 1.0)
    assert c.verdict == review.DIFFERENCE
    assert below.load == 70 and above.load == 70, "food week 23's outcome week: 5 observed days"
    assert c.units == 6 and c.dropped == 0, "24 weeks in blocks of 4, each with both thirds"
    assert comparison(run(daily, scores, load), 10).verdict == review.TOO_FEW, "no resting HR"


def test_e3_breaks_ties_by_week_and_needs_8_pairs_in_the_outer_thirds():
    daily, scores, load = e3_tables()
    daily["expenditure_kcal"] = 2000.0  # every figure 0: the order is by week
    weeks = review.energy_balance_weeks(daily)
    pairs = review._pairs(weeks[weeks["average"].notna()], review._scores(scores, HRV), load)
    by_third = pairs.groupby("third")["start"].apply(list)
    assert by_third[0] == [day(7 * w) for w in range(8)], "weeks 0-7 first"
    assert by_third[2] == [day(7 * w) for w in range(16, 24)]
    assert list(pairs["unit"]) == [w // 4 for w in range(24)]
    short = run(daily, scores, load, end=day(7 * 20))  # Mondays up to week 20: 21 pairs
    assert comparison(short, 9).counts == (7, 7) and comparison(short, 9).verdict == review.TOO_FEW
    assert [t.pairs for t in comparison(short, 9).thirds] == [7, 7, 7]
    assert comparison(short, 9).thirds[0].median is None, "too few: counts only"


def test_the_period_applies_to_food_dates_and_food_week_mondays():
    daily, scores, load = e3_tables()
    result = run(daily, scores, load, start=day(7), end=day(7 * 23))
    assert sum(t.pairs for t in comparison(result, 9).thirds) == 23, "Mondays of weeks 1-23"
    assert result.header[0] == f"Food and recovery, 9 Mar 2026 .. {day(7 * 23).day} Aug 2026"
    daily = e1_daily()
    sunday = run(daily, baseline({HRV: after(daily, 1.0, 0.0)}), end=day(13))
    assert sum(comparison(sunday, 2).counts) == 9, "2 weeks of Sun-Thu food, outcome Monday incl."


# --- header, footer and every comparison printed (6.8, 7) ----------------------------------------


def test_the_header_states_coverage_the_export_the_watches_and_the_version():
    daily = e1_daily()
    switch = day(40)
    scores = after(daily, 1.0, 0.0)
    table = pd.concat(
        [
            baseline({HRV: {d: s for d, s in scores.items() if d >= switch}}),
            baseline({RHR: scores}, era=lambda d: "instinct" if d < switch else "fenix"),
        ]
    )
    header = run(daily, table).header
    assert header[1] == (
        "Food log: 100 of 140 days usable; macros complete on 100 % of the days with macros logged."
    )
    assert header[2] == (
        "Export of 1 Aug 2026, the only one: changes to past days cannot be checked yet."
    )
    assert header[3] == "HRV from 11 Apr 2026; resting HR from Instinct and Fenix."
    assert header[4] == f"note version {review.REVIEW_VERSION}" == "note version 1"


def test_the_export_line_with_two_exports_and_without_the_table():
    changes = typed(
        [
            {
                "export_ts": pd.Timestamp("2026-11-13 20:00"),
                "previous_export_ts": pd.Timestamp("2026-10-30 22:16"),
                "days_compared": 1363,
                "kcal_changed": 4,
                "status_changed": 2,
                "estimate_changed": 120,
                "logged_later_1_2": 3,
                "logged_later_3_7": 1,
                "logged_later_8_plus": 0,
            }
        ],
        EXPORT_CHANGES_COLUMNS,
    )
    assert review.export_text(changes) == (
        "Export of 13 Nov 2026 against the one of 30 Oct 2026: of 1363 days in both, intake "
        "changed on 4, status on 2 and MacroFactor's estimate on 120. Logged later, by their age "
        "at the previous export: 3 days at 1-2 days old, 1 at 3-7 and 0 at 8 or more."
    )
    assert "run `coach rebuild`" in review.export_text(None)


def test_the_footer_in_the_notes_order_ends_with_m7s():
    assert review.footer(42) == [
        "Scores are wobbles from your usual of the 42 days before; + = worse.",
        "A difference counts at 0.5 or more, with a range that leaves out 0; of 10 comparisons, "
        "about 1 can look like one by chance alone.",
        "Changes slower than about 6 weeks become the new usual and cannot show here.",
        "MacroFactor's estimate comes from your logged food and weight: it is not independent of "
        "what you ate.",
        FOOTER,
    ]


def test_all_10_comparisons_are_printed_whatever_they_show():
    daily = e1_daily()
    result = run(daily, baseline({HRV: after(daily, 1.0, 0.0)}))
    found = [c.k for s in result.sections for c in s.comparisons]
    assert found == list(range(1, 11))
    assert [s.title for s in result.sections] == list(review.TITLES.values())
    text = review.render_review(result)
    for s in result.sections:
        assert s.title in text
        assert len(review.section_table(s)) >= len(s.comparisons)
    assert text.count(review.TOO_FEW) >= 4, "no resting HR scores: every one of them too few"
    assert text.endswith(FOOTER)


def test_every_text_passes_the_causal_wording_test():
    daily = e2_daily()
    alcohol = daily.set_index("date")["alcohol_g"]
    scores = {d + pd.Timedelta(days=1): float(g > 0) for d, g in alcohol.items()}
    texts = [review.render_review(run(daily, baseline({HRV: scores, RHR: scores})))]
    texts += [review.NOT_IMPORTED, review.NO_ALCOHOL_COLUMN, review.export_text(None)]
    for result in (run(daily, baseline({HRV: scores})),):
        texts += [review.section_table(s).to_string() for s in result.sections]
    for text in texts:
        assert CAUSAL.search(text.replace(FOOTER, "")) is None, CAUSAL.search(text)


def test_without_a_food_log_the_review_says_so():
    for empty in (None, nutrition()):
        result = run(empty, None)
        assert not result.imported and review.render_review(result) == review.NOT_IMPORTED
        assert "coach import-macrofactor" in review.NOT_IMPORTED


def test_without_recovery_scores_or_load_every_comparison_is_too_few():
    result = run(e1_daily(), None, None)
    assert {c.verdict for s in result.sections for c in s.comparisons} == {review.TOO_FEW}
    assert "HRV from (no scores); resting HR from (no scores)." in result.header


# --- the command reads, never writes --------------------------------------------------------------


def test_the_review_leaves_processed_unchanged_and_prints_the_version(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", db_dir=tmp_path / "local")
    write_processed(settings, pd.Timestamp("2026-11-04"), referee=False)
    before = {p: p.read_bytes() for p in settings.processed_dir.rglob("*") if p.is_file()}
    text = nutrition_review_report(settings)
    after_run = {p: p.read_bytes() for p in settings.processed_dir.rglob("*") if p.is_file()}
    assert before == after_run
    assert "note version 1" in text and text.endswith(FOOTER)
    assert all(title in text for title in review.TITLES.values())


def test_the_review_version_is_the_notes():
    note = (REPO_ROOT / "docs" / "preregistration" / "m10.md").read_text(encoding="utf-8")
    assert f"REVIEW_VERSION = {review.REVIEW_VERSION}" in note
    for title in review.TITLES.values():
        assert title in note
    # The fixed texts as the note writes them (their filled-in forms are tested above).
    for template in (
        "Scores are wobbles from your usual of the {baseline_days} days before; + = worse.",
        "A difference counts at 0.5 or more, with a range that leaves out 0; of {n} comparisons, "
        "about {n ÷ 10, rounded} can look like one by chance alone.",
        "Changes slower than about {baseline_days ÷ 7, rounded} weeks become the new usual and "
        "cannot show here.",
        "MacroFactor's estimate comes from your logged food and weight: it is not independent of "
        "what you ate.",
        "On {a} % of the alcohol days some calories were quick-added, against {b} % of the other "
        "days: the alcohol cannot be separated from the rest of those days.",
        "Export of {date}, the only one: changes to past days cannot be checked yet.",
        "HRV from {first date with an HRV score}; resting HR from {the device eras present}.",
    ):
        assert template in note, template
