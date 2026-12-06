"""M11's comparisons and report (docs/preregistration/m11.md, sections 8-10), on made-up data.

Hand-computed fixtures (acceptance 6), same rows (3), results and reruns (4), missing data (5),
the made-up athletes (7) and the wording (8). The athletes check the machinery; they tune nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from coach.analysis.deviations import FOOTER
from coach.analysis.views import Tables
from coach.evaluate import compare as mc
from coach.evaluate.walk_forward import T1_WINDOW, T2_FORWARD, T2_HISTORY, walk_forward
from coach.models.inputs import HRV_SCORE, RATING
from tests import model_data as md
from tests.test_recovery import CAUSAL

NOTE = Path(__file__).resolve().parents[1] / "docs" / "preregistration" / "m11.md"
MONDAYS = pd.date_range("2026-01-05", periods=40, freq="7D")


def _part(first, second, weeks=None) -> pd.DataFrame:
    """Rows with absolute errors; `weeks` gives each row's week index (default one per row)."""
    first, second = np.asarray(first, dtype="float64"), np.asarray(second, dtype="float64")
    index = np.arange(len(first)) if weeks is None else np.asarray(weeks)
    return pd.DataFrame(
        {"date": MONDAYS[index], "week": MONDAYS[index], "first": first, "second": second}
    )


def _even(rows: int, weeks: int, first, second) -> pd.DataFrame:
    """`rows` rows spread over `weeks` weeks in turn."""
    return _part(first, second, np.arange(rows) % weeks)


# --- errors, less error and the range (acceptance 6) ----------------------------------------------


def test_error_and_less_error_by_hand():
    """Predicted 6, 5, 7 against 5, 5, 4: misses 1, 0, 3, an error of 1.33. Against misses 2, 1,
    2 (1.67): 1 - 1.33 / 1.67 = 20 % less error. Repeated 14 times: 42 rows, past the 40 that
    figures need."""
    part = _part(np.tile([1, 0, 3], 14), np.tile([2, 1, 2], 14), np.tile([0, 1, 2], 14))
    found = mc.stretch(1, 1, part, list(MONDAYS[:3]), mc.SO_FAR)
    assert found.errors == (1.33, 1.67)
    assert found.less == 20.0
    assert found.verdict == mc.SO_FAR and found.rows == 42 and found.weeks == 3


@pytest.mark.parametrize("status", [mc.SO_FAR, mc.INCOMPLETE])
def test_an_unfinished_stretch_shows_figures_only_from_40_rows(status):
    """W4, as the user chose (2026-11-07): under 40 rows every stretch shows only its counts."""
    weeks = list(MONDAYS[:3])
    small = mc.stretch(3, 1, _even(39, 3, np.ones(39), np.full(39, 2.0)), weeks, status)
    assert small.verdict == status and small.errors == (None, None)
    assert small.less is None and small.low is None and small.high is None
    assert " ".join(mc._stretch_line(small).split()) == f"weeks 1-12 3 39 {status}"
    enough = mc.stretch(3, 1, _even(40, 3, np.ones(40), np.full(40, 2.0)), weeks, status)
    assert enough.verdict == status and enough.errors == (1.0, 2.0) and enough.less == 50.0
    assert (enough.low, enough.high) == (50.0, 50.0)


def test_a_constant_ratio_gives_a_range_equal_to_it():
    second = np.random.default_rng(4).uniform(0.5, 2.0, 48)
    found = mc.stretch(9, 1, _even(48, 12, 0.8 * second, second), list(MONDAYS[:12]), mc.FINISHED)
    assert (found.less, found.low, found.high) == (20.0, 20.0, 20.0)
    assert found.verdict == mc.BETTER and found.dropped == 0


def test_the_range_resamples_whole_weeks_with_the_notes_seed():
    """Recomputed independently: row by row, with the seed 20261107 + 1000 w + 10 s + k."""
    rng = np.random.default_rng(8)
    weeks = np.repeat(np.arange(24), 4)
    first, second = rng.uniform(0, 2, 96), rng.uniform(0, 2, 96)
    found = mc.stretches(T1_WINDOW, 3, _part(first, second, weeks))
    assert [s.status for s in found] == [mc.FINISHED, mc.FINISHED]
    s2 = found[1]
    in_s2 = weeks >= 12
    f, g, w = first[in_s2], second[in_s2], weeks[in_s2] - 12
    draw = np.random.default_rng(20261107 + 1000 * 1 + 10 * 2 + 3)
    kept = []
    for _ in range(2000):
        picks = draw.integers(0, 12, size=12)
        rows = np.concatenate([np.flatnonzero(w == p) for p in picks])
        kept.append(1 - f[rows].sum() / g[rows].sum())
    low, high = np.percentile(kept, (5, 95))
    assert (s2.low, s2.high) == (mc.round_half_away(100 * low), mc.round_half_away(100 * high))
    assert mc.stretches(T1_WINDOW, 3, _part(first, second, weeks)) == found  # fixed seeds


@pytest.mark.parametrize(
    "less, low, high, expected",
    [
        (10.0, 0.1, 20.0, mc.BETTER),
        (9.9, 0.1, 20.0, mc.NO_CLEAR),
        (10.0, 0.0, 20.0, mc.NO_CLEAR),  # the low end must be above 0.0 %
        (-10.0, -20.0, -0.1, mc.WORSE),
        (-10.0, -20.0, 0.0, mc.NO_CLEAR),
        (-9.9, -20.0, -0.1, mc.NO_CLEAR),
        (None, None, None, mc.TOO_FEW),
    ],
)
def test_the_10_percent_bar(less, low, high, expected):
    assert mc.verdict(less, low, high) == expected


@pytest.mark.parametrize("gain, expected", [(0.0996, mc.BETTER), (0.0994, mc.NO_CLEAR)])
def test_verdicts_use_the_rounded_values(gain, expected):
    """9.96 % shows as 10.0 % and counts; 9.94 % shows as 9.9 % and does not."""
    second = np.random.default_rng(2).uniform(0.5, 2.0, 48)
    part = _even(48, 12, (1 - gain) * second, second)
    found = mc.stretch(5, 1, part, list(MONDAYS[:12]), mc.FINISHED)
    assert found.verdict == expected


def test_39_rows_are_too_few_and_40_rows_get_a_verdict():
    for rows, verdict in ((39, "too few (39 rows)"), (40, mc.BETTER)):
        second = np.ones(rows)
        found = mc.stretch(3, 1, _even(rows, 12, 0.8 * second, second), list(MONDAYS[:12]),
                           mc.FINISHED)  # fmt: skip
        assert found.verdict == verdict
    small = mc.stretch(3, 1, _even(39, 12, np.ones(39), np.ones(39)), list(MONDAYS[:12]),
                       mc.FINISHED)  # fmt: skip
    assert small.errors == (None, None) and small.less is None  # only its counts


def test_more_than_100_dropped_resamples_read_too_few():
    """Only one of 12 weeks has any second-side error: about (11/12)^12 = 35 % of the resamples
    draw none of it and are dropped."""
    weeks = np.repeat(np.arange(12), 4)
    second = np.where(weeks == 0, 1.0, 0.0)
    found = mc.stretch(4, 1, _part(np.ones(48), second, weeks), list(MONDAYS[:12]), mc.FINISHED)
    assert found.dropped > 100 and found.verdict == mc.TOO_FEW and found.low is None


def test_a_second_side_without_error_reads_too_few():
    found = mc.stretch(4, 1, _even(48, 12, np.ones(48), np.zeros(48)), list(MONDAYS[:12]),
                       mc.FINISHED)  # fmt: skip
    assert found.verdict == mc.TOO_FEW and found.less is None


def test_stretches_are_fixed_12_week_blocks_of_the_comparisons_weeks():
    weeks = np.r_[np.arange(10), np.arange(11, 26)]  # week 10 has no row of this comparison
    part = _part(np.ones(25), np.full(25, 2.0), weeks)
    found = mc.stretches(T1_WINDOW, 1, part)
    assert [(s.weeks, s.status) for s in found] == [
        (12, mc.FINISHED),
        (12, mc.FINISHED),
        (1, mc.SO_FAR),
    ]
    assert found[0].last_week == MONDAYS[12]  # the 12th week with a row, past the empty one
    closed = mc.stretches(T2_HISTORY, 1, part)
    assert closed[-1].status == mc.INCOMPLETE and closed[-1].verdict == mc.INCOMPLETE
    assert found[0].verdict == "too few (12 rows)"


def _comparison(verdicts) -> mc.ComparisonResult:
    stretches = tuple(
        mc.Stretch(i, MONDAYS[0], MONDAYS[0], 12, 50, status, verdict)
        for i, (status, verdict) in enumerate(verdicts, start=1)
    )
    return mc.ComparisonResult(4, "food set", 200, 36, stretches)


@pytest.mark.parametrize(
    "verdicts, line",
    [
        ([(mc.FINISHED, mc.BETTER)] * 2, "Food: kept, stretches 1 and 2 read better in this data."),
        (
            [(mc.FINISHED, v) for v in (mc.BETTER, mc.NO_CLEAR, mc.BETTER, mc.BETTER)],
            "Food: kept, stretches 3 and 4 read better in this data.",
        ),
        ([(mc.FINISHED, mc.BETTER), (mc.FINISHED, mc.NO_CLEAR)], "Food: not kept so far."),
        ([(mc.FINISHED, mc.BETTER), (mc.SO_FAR, mc.SO_FAR)], "Food: not kept so far."),
    ],
)
def test_food_is_kept_after_two_better_stretches_in_a_row(verdicts, line):
    window = mc.WindowResult(T1_WINDOW, tuple(MONDAYS[:3]), 200, (_comparison(verdicts),))
    assert mc.food_line((window,)) == line


def test_weights_are_ordered_by_size_ties_in_the_notes_order():
    ordered = mc._ordered({"a": 0.1, "b": -0.3, "c": 0.304, "d": 0.004})
    assert ordered == (("b", -0.3), ("c", 0.3), ("a", 0.1), ("d", 0.0))


# --- the fixed texts are the note's ---------------------------------------------------------------


def test_the_fixed_texts_are_the_notes_word_for_word():
    note = NOTE.read_text(encoding="utf-8")
    quoted = re.findall(r'^\d\. "(.+)"$', note, flags=re.MULTILINE)
    assert tuple(quoted) == mc.FOOTER_LINES[:6]
    assert mc.FOOTER_LINES[6] == FOOTER
    for text in (mc.NOT_IMPORTED, mc.NOT_BUILT, mc.NOT_COVERED, mc.BETTER, mc.WORSE, mc.NO_CLEAR):
        assert f'"{text}' in note, text
    assert '"too few: {n} check-ins; 28 are needed before the first test week"' in note
    assert '"Food: kept, stretches {s} and {s+1} read better in this data."' in note
    assert '"Food: not kept so far."' in note


# --- made-up athletes (acceptance 3, 4, 7) --------------------------------------------------------

TODAY = md.day("2026-10-26")  # a Monday: the athlete's last week (to 25 Oct) is finished


@pytest.fixture(scope="module")
def signal() -> Tables:
    """The rating built from last night's HRV and sleep, the day before's TRIMP and noise; food
    carries nothing."""
    return md.athlete(seed=3, days=450, start="2025-08-04")


@pytest.fixture(scope="module")
def signal_report(signal) -> mc.Report:
    return mc.model_report(signal, TODAY)


def _comparisons(report: mc.Report, code: str):
    target = next(t for t in report.targets if t.target.code == code)
    return {(w.window.w, c.k): c for w in target.windows for c in w.comparisons}


def test_the_model_beats_both_references_when_the_target_comes_from_its_inputs(signal_report):
    comparisons = _comparisons(signal_report, "T1")
    for k in (1, 2):
        finished = [s for s in comparisons[(1, k)].stretches if s.status == mc.FINISHED]
        assert len(finished) >= 4
        assert all(s.verdict == mc.BETTER for s in finished), [s.verdict for s in finished]


def test_food_that_carries_nothing_reads_no_clear_difference(signal_report):
    comparisons = _comparisons(signal_report, "T1")
    finished = [s for s in comparisons[(1, 4)].stretches if s.status == mc.FINISHED]
    assert len(finished) >= 4
    assert all(s.verdict == mc.NO_CLEAR for s in finished), [s.verdict for s in finished]
    assert signal_report.targets[0].food_line == "Food: not kept so far."


def test_food_that_carries_the_rating_is_kept():
    """A positive control: the rating also follows the 28-day kcal two days back."""
    report = mc.model_report(md.athlete(seed=3, days=450, food_weight=1.5), TODAY)
    assert report.targets[0].food_line.startswith("Food: kept, stretches 1 and 2")


def _food_gaps(tables: Tables) -> Tables:
    """Food ends on 1 Aug 2026, and the 28-day kcal is missing through January 2026."""
    frames = dict(tables.frames)
    food = frames["nutrition_features"].copy()
    food = food[food["date"] <= md.day("2026-08-01")].reset_index(drop=True)
    january = (food["date"] >= md.day("2026-01-01")) & (food["date"] <= md.day("2026-01-31"))
    food.loc[january.to_numpy(), "kcal_28d"] = np.nan
    frames["nutrition_features"] = food
    return Tables(frames=frames)


def test_both_sides_are_scored_on_the_same_rows(signal):
    """Acceptance 3: 1 and 2 on every test row, 3 on rows whose food is covered, 4 on those
    with the three food trends; both sides on every one of them."""
    tables = _food_gaps(signal)
    sizes = []
    for target in (RATING, HRV_SCORE):
        result = walk_forward(target, tables, TODAY)
        for window in (T1_WINDOW,) if target is RATING else (T2_HISTORY, T2_FORWARD):
            predictions = mc.window_predictions(window, result)
            expected = {
                "all": set(predictions["date"]),
                "covered": set(predictions.loc[predictions["food_covered"], "date"]),
                "full": set(predictions.loc[predictions["food_full"], "date"]),
            }
            for spec in mc.COMPARISONS:
                rows = mc.comparison_rows(predictions, spec)
                assert set(rows["date"]) == expected[spec.rows]
                assert len(rows) == len(expected[spec.rows])
                assert np.isfinite(rows[["first", "second"]].to_numpy()).all()
            sizes.append(tuple(len(expected[k]) for k in ("all", "covered", "full")))
    t1 = sizes[0]
    assert t1[0] > t1[1] > t1[2] > 0  # the gaps leave each comparison fewer rows


def test_the_same_data_gives_byte_identical_output(signal):
    first = mc.render_report(mc.model_report(signal, TODAY))
    again = mc.render_report(mc.model_report(md.athlete(seed=3, days=450), TODAY))
    assert first.encode("utf-8") == again.encode("utf-8")


def _until(tables: Tables, last: pd.Timestamp) -> Tables:
    frames = {}
    for name, frame in tables.frames.items():
        column = "entry_date" if name == "journal_morning" else "date"
        frames[name] = frame[(frame[column] <= last).to_numpy()].reset_index(drop=True)
    return Tables(frames=frames)


def test_a_later_week_leaves_every_finished_stretch_unchanged(signal):
    sunday = md.day("2026-03-29")
    earlier = mc.model_report(_until(signal, sunday), sunday + pd.Timedelta(days=1))
    later = mc.model_report(_until(signal, sunday + pd.Timedelta(days=7)),
                            sunday + pd.Timedelta(days=8))  # fmt: skip
    before, after = _comparisons(earlier, "T1"), _comparisons(later, "T1")
    finished = 0
    for key, comparison in before.items():
        for s in comparison.stretches:
            if s.status == mc.FINISHED:
                assert after[key].stretches[s.s - 1] == s
                finished += 1
    assert finished >= 4


# --- missing data (acceptance 5) ------------------------------------------------------------------


def _without(tables: Tables, *names) -> Tables:
    return Tables(frames={k: v for k, v in tables.frames.items() if k not in names})


def _messages(report: mc.Report, code: str, k: int) -> set[str | None]:
    return {c.message for (w, kk), c in _comparisons(report, code).items() if kk == k}


def test_without_a_food_log_the_food_comparisons_are_skipped(signal):
    frames = dict(_without(signal, "daily_nutrition").frames)
    frames["nutrition_features"] = frames["nutrition_features"].iloc[0:0]
    report = mc.model_report(Tables(frames=frames), TODAY)
    for code in ("T1", "T2"):
        assert _messages(report, code, 3) == _messages(report, code, 4) == {mc.NOT_IMPORTED}
    assert _messages(report, "T1", 1) == {None}  # the model without food still runs
    assert report.targets[0].weights.with_food is None
    text = mc.render_report(report)
    assert "Food: the food log is not imported." in text
    assert f"with food:    {mc.NOT_IMPORTED}" in text


def test_tables_built_before_m10_say_to_rebuild(signal):
    report = mc.model_report(_without(signal, "nutrition_features", "weight_features"), TODAY)
    assert _messages(report, "T1", 3) == _messages(report, "T1", 4) == {mc.NOT_BUILT}
    assert "run `coach rebuild` to build the food features" in mc.render_report(report)


def test_without_check_ins_t1_reads_too_few_and_t2_runs(signal):
    report = mc.model_report(_without(signal, "journal_morning"), TODAY)
    t1, t2 = report.targets
    assert t1.message == "too few: 0 check-ins; 28 are needed before the first test week"
    assert t1.windows == () and t1.weights is None
    assert t2.message is None and t2.windows[0].rows > 300
    text = mc.render_report(report)
    assert "Check-ins: none yet." in text and "Weights: too few" in text


def test_food_ending_before_the_test_weeks_reads_not_covered(signal):
    frames = dict(signal.frames)
    food = frames["nutrition_features"]
    # The first test week starts on Mon 1 Sep 2025; P-2 of its first day is 30 Aug.
    frames["nutrition_features"] = food[food["date"] < md.day("2025-08-30")]
    report = mc.model_report(Tables(frames=frames), TODAY)
    assert _messages(report, "T1", 3) == {mc.NOT_COVERED}
    assert _messages(report, "T1", 4) == {mc.NOT_COVERED}


def test_too_few_scored_nights_and_no_finished_week_yet():
    short = md.athlete(seed=1, days=20, start="2026-10-01")
    report = mc.model_report(short, md.day("2026-10-21"))
    assert report.targets[1].message == (
        "too few: 20 scored nights; 28 are needed before the first test week"
    )
    tables = md.athlete(seed=1, days=30, start="2026-10-01")  # 28th row: Wed 28 Oct
    report = mc.model_report(tables, md.day("2026-11-07"))
    assert report.targets[0].message == (
        "no finished test week yet: the first is the week of Mon 2 Nov 2026"
    )


# --- the report's text (acceptance 8) -------------------------------------------------------------


def test_every_run_prints_the_fixed_texts_and_no_causal_wording(signal, signal_report):
    states = [
        signal_report,
        mc.model_report(_without(signal, "journal_morning"), TODAY),
        mc.model_report(_without(signal, "nutrition_features", "weight_features"), TODAY),
        mc.model_report(md.tables(), TODAY),
        mc.model_report(signal, TODAY, ("hrv",)),
    ]
    for report in states:
        text = mc.render_report(report)
        for line in mc.FOOTER_LINES:
            assert line in text
        assert CAUSAL.search(text.replace(FOOTER, "")) is None, CAUSAL.search(text)
        assert "note version 2" in text.splitlines()[0]  # version 2: stored stretches (M12)


# --- version 2: finished stretches as first stored (M12, D84; acceptance 5) -----------------------

STORED_AT = "2026-10-26T08:00:00+01:00"


def _finished(report: mc.Report) -> list[mc.Stretch]:
    return [
        s
        for t in report.targets
        for w in t.windows
        for c in w.comparisons
        for s in c.stretches
        if s.status == mc.FINISHED
    ]


def test_finished_stretches_are_stored_once_and_shown_the_same(signal, tmp_path):
    from coach.evaluate.frozen import EvaluationStore

    with EvaluationStore(tmp_path / "e.sqlite") as store:
        first = mc.model_report(signal, TODAY, store=store, now=STORED_AT)
        stored = store.counts()["model_stretches"]
        again = mc.model_report(signal, TODAY, store=store, now="2026-10-27T08:00:00+01:00")
        assert store.counts()["model_stretches"] == stored  # nothing stored twice
    finished = _finished(first)
    assert stored == len(finished) >= 8
    assert all(s.stored == md.day("2026-10-26").date() for s in finished)
    assert all(s.recomputed is None for s in _finished(again))
    assert mc.render_report(again) == mc.render_report(first)  # the same text, stored date too
    plain = mc.render_report(mc.model_report(signal, TODAY))  # no record: nothing stored
    assert mc.render_report(first).replace("; stored Mon 26 Oct 2026", "") == plain
    assert [mc.stretch_figures(s) for s in finished] == [
        mc.stretch_figures(s) for s in _finished(mc.model_report(signal, TODAY))
    ]


def test_changed_data_show_the_recomputed_line_and_leave_the_stored_figures(signal, tmp_path):
    from coach.evaluate.frozen import EvaluationStore

    frames = dict(signal.frames)
    journal = frames["journal_morning"].copy()
    early = journal["entry_date"] < md.day("2025-12-01")  # a check-in entered later, say
    journal.loc[early.to_numpy(), "recovery"] = 10 - journal.loc[early.to_numpy(), "recovery"]
    frames["journal_morning"] = journal
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        first = mc.model_report(signal, TODAY, store=store, now=STORED_AT)
        later = mc.model_report(Tables(frames=frames), TODAY, store=store, now=STORED_AT)
    before, after = _comparisons(first, "T1"), _comparisons(later, "T1")
    moved = 0
    for key, comparison in before.items():
        for s in comparison.stretches:
            if s.status != mc.FINISHED:
                continue
            shown = after[key].stretches[s.s - 1]
            assert mc.stretch_figures(shown) == mc.stretch_figures(s)  # as first stored
            moved += shown.recomputed is not None
    assert moved >= 1
    assert "recomputed on today's data:" in mc.render_report(later)


def test_the_food_rule_reads_the_stored_verdicts(signal, tmp_path):
    """Section 9, version 2: "kept" comes from the stored verdicts, whatever today's say."""
    from coach.evaluate.frozen import EvaluationStore
    from coach.evaluate.walk_forward import T1_WINDOW

    report = mc.model_report(signal, TODAY)
    four = _comparisons(report, "T1")[(T1_WINDOW.w, 4)]
    with EvaluationStore(tmp_path / "e.sqlite") as store:
        for s in four.stretches[:2]:
            assert s.status == mc.FINISHED and s.verdict == mc.NO_CLEAR
            figures = mc.stretch_figures(s) | {"less": 12.0, "low": 1.0, "verdict": mc.BETTER}
            store.add_model_stretch(
                2, "rating", T1_WINDOW.w, 4, s.s, s.first_week.date(), s.last_week.date(),
                figures, STORED_AT,
            )  # fmt: skip
        frozen = mc.model_report(signal, TODAY, store=store, now=STORED_AT)
    assert frozen.targets[0].food_line == "Food: kept, stretches 1 and 2 read better in this data."
    shown = _comparisons(frozen, "T1")[(T1_WINDOW.w, 4)].stretches[0]
    assert shown.verdict == mc.BETTER and shown.recomputed.verdict == mc.NO_CLEAR


def test_the_report_shows_every_window_comparison_and_stretch(signal_report):
    text = mc.render_report(signal_report)
    assert "T1 (test): test weeks Mon " in text
    assert "T2 history (a lead, not a test): test weeks " in text
    assert "T2 forward (test), from Mon 9 Nov 2026: no finished test week yet" in text
    for spec in mc.COMPARISONS:
        assert text.count(f"{spec.k}  {spec.label}") == 2  # T1 and T2 history
    t1 = signal_report.targets[0]
    stretch_lines = sum(len(c.stretches) for w in t1.windows for c in w.comparisons)
    assert stretch_lines >= 16 and text.count("weeks 1-12") >= 8
    assert "Weights, rating points per one standard deviation of each input" in text
    assert "HRV score, last night" in text and "HRV score, the night before" in text
    assert "Check-ins: 450 from Mon 4 Aug 2025; Garmin's scores seen first on 0." in text
