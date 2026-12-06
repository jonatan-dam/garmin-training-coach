"""M15 scope 2: `coach strength setup` searches the whole history, fills the slots that name a
lift before the open ones, and estimates from the last day a lift was done. Made-up data only."""

from __future__ import annotations

import math
from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd

from coach.strength.rules_file import Slot
from coach.strength.setup import _step, candidates, epley_weight, estimate, propose
from coach.transform.macrofactor import SET_COLUMNS

TODAY = date(2026, 11, 28)


def sets_of(*rows) -> pd.DataFrame:
    """Rows of (day, exercise, kg, reps, rir) as MacroFactor working sets."""
    out = []
    for i, (day, exercise, kg, reps, rir) in enumerate(rows):
        out.append(
            {
                "date": pd.Timestamp(day),
                "workout_index": 0,
                "set_index": i,
                "exercise": exercise,
                "group_tag": None,
                "set_type": "standard",
                "side": None,
                "weight_kg": kg,
                "reps": reps,
                "rir": rir,
                "duration_s": None,
                "distance_m": None,
                "base_weight_kg": None,
                "export_ts": pd.Timestamp("2026-11-28"),
            }
        )
    return pd.DataFrame(out).astype(SET_COLUMNS)


def weeks_ago(n: int, days: int = 0) -> str:
    return (TODAY - timedelta(weeks=n, days=days)).isoformat()


def week(*slots: Slot) -> SimpleNamespace:
    return SimpleNamespace(slots=slots)


def named(session: str, tier: int, *names: str, reps: int = 5) -> Slot:
    return Slot(session, tier, tuple(names), reps, None)


def open_slot(session: str, low: int = 10, high: int = 12) -> Slot:
    return Slot(session, 3, (), None, (low, high))


def test_a_lift_from_months_ago_still_fills_its_slot():
    """The deadlift slot used to stay empty when the lift was older than the last 12 weeks."""
    sets = sets_of(
        (weeks_ago(30), "Made-up Hinge", 140.0, 5, 2),
        (weeks_ago(29), "Made-up Hinge", 142.5, 5, 2),
        (weeks_ago(1), "Made-up Press", 60.0, 8, 2),
    )
    lifts, notes = propose(week(named("A", 1, "hinge")), sets, None, TODAY)
    assert notes == []
    assert [(x.lift, x.tier, x.session) for x in lifts] == [("Made-up Hinge", 1, "A")]
    # Not done in the last 12 weeks: no estimate, and the note says when it was last done.
    assert lifts[0].estimate_kg is None
    assert lifts[0].estimate_note.startswith(f"last done {weeks_ago(29)}")


def test_lifts_done_lately_come_before_older_ones_with_more_days():
    sets = sets_of(
        *[(weeks_ago(40, d), "Old Squat", 100.0, 5, 2) for d in range(10)],
        (weeks_ago(2), "New Squat", 90.0, 5, 2),
        (weeks_ago(1), "New Squat", 92.5, 5, 2),
    )
    found = candidates(sets, TODAY)
    assert list(found["exercise"]) == ["New Squat", "Old Squat"]
    assert list(found["recent_days"]) == [2, 0] and list(found["days"]) == [2, 10]
    lifts, _ = propose(week(named("A", 1, "squat")), sets, None, TODAY)
    assert lifts[0].lift == "New Squat"


def test_named_slots_are_filled_before_open_ones():
    """An open tier-3 slot listed first must not take the lift a later named slot needs."""
    sets = sets_of(
        *[(weeks_ago(1, d), "Made-up Hinge", 120.0, 5, 2) for d in range(4)],
        *[(weeks_ago(1, d), "Made-up Curl", 15.0, 12, 2) for d in range(2)],
    )
    slots = week(open_slot("A"), named("B", 1, "hinge"))
    lifts, notes = propose(slots, sets, None, TODAY)
    assert notes == []
    # The rows keep the template's order; the open slot gets the next lift in the ranking.
    assert [(x.lift, x.session, x.tier, x.order) for x in lifts] == [
        ("Made-up Curl", "A", 3, 1),
        ("Made-up Hinge", "B", 1, 1),
    ]


def test_the_higher_of_the_rated_set_and_the_last_day_counts():
    """An unrated last day counted as done to the limit alone gave warm-up weights (user,
    2026-11-30): the last rated set in the last 12 weeks is read too, and the higher wins."""
    rated = (weeks_ago(3), "Made-up Curl", 26.0, 10, 3)
    unrated = [
        (weeks_ago(1), "Made-up Curl", 24.0, 9, None),
        (weeks_ago(1), "Made-up Curl", 24.0, 11, None),
    ]
    weight, note = estimate(sets_of(rated, *unrated), "Made-up Curl", 12, 2.0, TODAY)
    assert weight == math.floor(epley_weight(26.0, 13, 14) / 2.0) * 2.0 == 24.0  # rated: higher
    assert note == f"estimate from {weeks_ago(3)}: 26 kg x 10, 3 in reserve"
    lighter = (weeks_ago(3), "Made-up Curl", 20.0, 10, 3)
    weight, note = estimate(sets_of(lighter, *unrated), "Made-up Curl", 12, 2.0, TODAY)
    assert weight == math.floor(epley_weight(24.0, 11, 14) / 2.0) * 2.0 == 22.0  # the floor: higher
    assert (
        note == f"estimate from {weeks_ago(1)}: 24 kg x 11, counted as done to the limit (a floor)"
    )


def test_with_no_rated_set_the_last_day_counts_as_to_the_limit():
    sets = sets_of(
        (weeks_ago(14), "Made-up Curl", 30.0, 10, 3),  # rated, but older than 12 weeks
        (weeks_ago(1), "Made-up Curl", 24.0, 9, None),
        (weeks_ago(1), "Made-up Curl", 24.0, 11, None),  # the day's best set
        (weeks_ago(1), "Made-up Curl", 22.0, 11, None),
    )
    weight, note = estimate(sets, "Made-up Curl", 12, 2.0, TODAY)
    assert weight == math.floor(epley_weight(24.0, 11, 14) / 2.0) * 2.0 == 22.0
    assert (
        note == f"estimate from {weeks_ago(1)}: 24 kg x 11, counted as done to the limit (a floor)"
    )


def test_a_rated_last_day_uses_its_last_rated_set():
    sets = sets_of(
        (weeks_ago(1), "Made-up Press", 100.0, 5, 2),
        (weeks_ago(1), "Made-up Press", 102.5, 4, None),
        (weeks_ago(1), "Made-up Press", 97.5, 6, 1),  # the last set with reps in reserve
    )
    weight, note = estimate(sets, "Made-up Press", 5, 2.5, TODAY)
    assert weight == math.floor(epley_weight(97.5, 7, 7) / 2.5) * 2.5 == 97.5
    assert note == f"estimate from {weeks_ago(1)}: 97.5 kg x 6, 1 in reserve"


def test_a_template_slot_can_give_a_tier_3_lift_its_own_sets():
    sets = sets_of((weeks_ago(1), "Made-up Calf Raise", 80.0, 12, 2))
    lifts, _ = propose(week(Slot("A", 3, ("calf",), None, (10, 12), 2)), sets, None, TODAY)
    assert lifts[0].sets == 2
    lifts, _ = propose(week(open_slot("A")), sets, None, TODAY)
    assert lifts[0].sets is None  # the rules file's count


def test_bodyweight_lifts_and_sets_without_weight_get_no_estimate():
    sets = sets_of(
        (weeks_ago(1), "Made-up Pull-Up", 10.0, 6, 2),
        (weeks_ago(1), "Made-up Plank", 0.0, 1, 2),
    )
    assert estimate(sets, "Made-up Pull-Up", 6, 2.5, TODAY, bodyweight=True) == (
        None,
        "a bodyweight lift: the first session finds the added load",
    )
    assert estimate(sets, "Made-up Plank", 6, 2.5, TODAY) == (
        None,
        "no MacroFactor set with a weight",
    )
    regions = pd.DataFrame(
        {"exercise": ["Made-up Pull-Up"], "region": ["upper"], "calisthenics": [True]}
    )
    lifts, _ = propose(week(named("A", 2, "pull", reps=8)), sets, regions, TODAY)
    assert lifts[0].bodyweight is True and lifts[0].estimate_kg is None


def test_the_step_is_the_smallest_gap_seen_twice():
    # A barbell row with few weights: 2.5 kg, not the 5 kg gaps around it.
    assert _step(pd.Series([55.0, 60.0, 62.5, 65.0, 70.0])) == 2.5
    # Dumbbells in 2 kg steps with one odd weight and a bodyweight set: still 2.
    assert _step(pd.Series([0.0, 5.0, 6.0, 10.0, 12.0, 14.0, 16.0, 18.0])) == 2.0
    # No gap repeats: the smallest one.
    assert _step(pd.Series([10.0, 12.0])) == 2.0
    # A stack in 10 lb steps logged in whole kilograms: 4, for you to check by hand.
    assert _step(pd.Series([23.0, 27.0, 32.0, 36.0, 41.0, 46.0, 50.0, 55.0, 59.0])) == 4.0
    assert _step(pd.Series([60.0])) == 2.5  # one weight: the default


def test_warm_up_weights_do_not_set_the_step():
    sets = sets_of(
        *[(weeks_ago(1, d), "Made-up Press", kg, 5, 2) for d, kg in enumerate((60.0, 62.5, 65.0))]
    )
    warm = sets.iloc[:1].assign(set_type="warm_up", weight_kg=41.0, set_index=99)
    lifts, _ = propose(
        week(named("A", 1, "press")), pd.concat([sets, warm], ignore_index=True), None, TODAY
    )
    assert lifts[0].increment_kg == 2.5
