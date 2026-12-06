"""M9: the referee's rules and card on hand-made facts (acceptance 1, 2 and 6). Nothing here is
real: every history is made up, and every expected number is worked out by hand in a comment."""

from __future__ import annotations

import random
import re
from datetime import date, timedelta

import pytest

from coach.recommend import card, rules, texts
from coach.recommend.card import OUTCOMES, make_plan, resolve
from coach.recommend.settings import FACT_DAYS, RefereeSettings
from tests.test_recovery import CAUSAL

DAY = date(2026, 11, 17)  # a Tuesday
S = RefereeSettings(race_date=None)
PERSON_STATE = re.compile(r"\b(tired\w*|fatigued|recovered|unrecovered|exhausted)\b", re.I)

DEFAULTS = {
    "observed": True,
    "run_load": 0.0,
    "run_s": 0.0,
    "longest_s": 0.0,
    "longest_m": 0.0,
    "climb_m": 0.0,
    "hrv_sustained": False,
    "rhr_sustained": False,
    "autonomic": "none",
    "check_in": None,
    "illness": None,
    "injury_running": None,
}


def span(first: int, last: int, value) -> dict:
    """Days `first`..`last` before the card's date (1 = the day before) set to `value`."""
    return {back: value for back in range(first, last + 1)}


def facts_for(day: date = DAY, phase: dict | None = None, **series) -> dict:
    days: dict = {"first": (day - timedelta(days=FACT_DAYS)).isoformat()}
    for name, default in DEFAULTS.items():
        values = [default] * FACT_DAYS
        for back, value in series.pop(name, {}).items():
            values[FACT_DAYS - back] = value
        days[name] = values
    facts = {
        "date": day.isoformat(),
        "made_at": f"{day - timedelta(days=1)}T20:00:00+01:00",
        "days": days,
        "phase": phase,
        "workouts_last_date": None,
        "changed_last_7": [None] * 7,
        "first_card": None,
        "last_review": None,
        "last_phase_change": None,
    }
    facts.update(series)
    return facts


def planner_facts(**changes) -> dict:
    """Made-up facts of the strength planner (rules version 3, M15 D106), switched on 2 Nov."""
    found = {
        "switch_date": "2026-11-02",
        "plan": "made-up-plan",
        "session": "B",
        "poor_steps": 0,
        "poor_part": None,
        "session_dates": [],
        "rung_starts": [1, 2, 3, 4],
        "max_sessions_7d": 3,
        "min_rest_days": 1,
        "review_weeks": [4, 12],
        "last_review": None,
    }
    found.update(changes)
    return found


def answers(**changes) -> dict:
    """A check-in with every answer inside its cut-off (the anchors' "normal")."""
    found = {
        "recovery": 5,
        "sleep_quality": 3,
        "fatigue": 3,
        "soreness": 3,
        "stress": 3,
        "yesterday_training": "about_right",
        "illness": "none",
        "injury_running": "none",
        "injury_strength": "none",
    }
    found.update(changes)
    return found


def shown(facts: dict, check_in: dict | None, settings: RefereeSettings = S) -> dict:
    return resolve(make_plan(facts, settings), check_in)


# --- running (scope item 2) -------------------------------------------------------------------


@pytest.mark.parametrize(
    "check_in, outcome, words",
    [
        (answers(illness="below_neck_or_fever"), "no_training", "No training today, and the rest"),
        (answers(injury_running="prevents"), "no_running", "No running today"),
        (answers(illness="above_neck"), "easy_illness", "Easy only, if you train"),
        (answers(injury_running="limits"), "easy_injury", "Easy runs only"),
        (answers(fatigue=4, stress=5), "easy_answers", "your check-in: fatigue 4, life stress 5"),
        (
            answers(recovery=3),
            "one_answer",
            "Garmin's suggestion as is. Noted from your check-in: recovery 3",
        ),
        (answers(injury_running="niggle"), "as_is", "Garmin's suggestion as is"),
        (answers(), "as_is", "nothing in your check-in changes it"),
        (None, "no_check_in", "cannot see illness or injury"),
    ],
)
def test_running_line_for_each_row_of_the_table(check_in, outcome, words):
    found = shown(facts_for(), check_in)["running"]
    assert found["outcome"] == outcome
    assert words in found["text"]


def test_easy_lines_name_the_generic_workout_and_the_long_run_only_when_ill():
    illness = shown(facts_for(), answers(illness="above_neck"))["running"]["text"]
    injury = shown(facts_for(), answers(injury_running="limits"))["running"]["text"]
    assert 'run "Easy (HR cap)" for at most the same time' in illness and "long run" in illness
    assert 'run "Easy (HR cap)" for the same time' in injury and "long run" not in injury
    other = RefereeSettings(race_date=None, easy_workout="Z2 only")
    assert (
        '"Z2 only"'
        in shown(facts_for(), answers(injury_running="limits"), other)["running"]["text"]
    )


def test_most_restrictive_running_answer_wins():
    both = answers(illness="above_neck", injury_running="prevents", fatigue=5, soreness=5)
    assert shown(facts_for(), both)["running"]["outcome"] == "no_running"
    fever = answers(illness="below_neck_or_fever", injury_running="prevents")
    assert shown(facts_for(), fever)["running"]["outcome"] == "no_training"


def test_illness_below_the_neck_keeps_the_rest_of_that_week_easy():
    # Card on Thu 19 Nov; fever logged on Mon 16 Nov (3 days before).
    thursday = date(2026, 11, 19)
    facts = facts_for(thursday, illness={3: "below_neck_or_fever", 2: "none", 1: "none"})
    found = shown(facts, answers())["running"]
    assert found["outcome"] == "easy_week" and "Mon 16 Nov" in found["text"]
    assert shown(facts, None)["running"]["outcome"] == "easy_week"  # without a check-in too
    # The next Monday starts a new week.
    monday = date(2026, 11, 23)
    later = facts_for(monday, illness={7: "below_neck_or_fever"})
    assert shown(later, answers())["running"]["outcome"] == "as_is"


def test_two_answers_count_scales_only_not_illness_or_injury():
    one = answers(fatigue=4, injury_strength="limits")
    assert shown(facts_for(), one)["running"]["outcome"] == "one_answer"


@pytest.mark.parametrize("vs_card", ["as_said", "more", "less", "not_seen"])
@pytest.mark.parametrize(
    "check_in",
    [
        answers(),
        answers(fatigue=4, stress=5),
        answers(illness="above_neck", injury_strength="limits"),
    ],
)
def test_no_rule_reads_the_compared_with_the_card_answer(check_in, vs_card):
    """M12 (D81): "compared with the card" is read by no rule. The card, and the answers kept
    with it, are the same with or without it."""
    with_it = {**check_in, "yesterday_vs_card": vs_card}
    assert card.check_in_answers(with_it) == card.check_in_answers(check_in)
    assert shown(facts_for(), with_it) == shown(facts_for(), check_in)


@pytest.mark.parametrize(
    "scale, at, short",
    [
        ("recovery", 3, 4),
        ("sleep_quality", 2, 3),
        ("fatigue", 4, 3),
        ("soreness", 4, 3),
        ("stress", 4, 3),
    ],
)
def test_each_cut_off_at_the_anchor_and_one_short(scale, at, short):
    assert shown(facts_for(), answers(**{scale: at}))["running"]["outcome"] == "one_answer"
    assert shown(facts_for(), answers(**{scale: short}))["running"]["outcome"] == "as_is"
    assert shown(facts_for(), answers(**{scale: at}))["strength"]["steps"] == 1
    assert shown(facts_for(), answers(**{scale: short}))["strength"]["steps"] == 0


def test_heads_up_at_exactly_ten_percent_and_never_an_override():
    # Longest run in 30 days: 35 min, 5.5 km → limit 38.5 min (2310 s), 6.05 km.
    facts = facts_for(longest_s={12: 2100.0, 40: 3600.0}, longest_m={12: 5500.0})
    assert rules.heads_up_limits(facts, S) == pytest.approx((2310.0, 6050.0))
    text = shown(facts, answers())["running"]["heads_up"]
    assert "longer than 38 min or 6.0 km" in text and "(35 min, 5.5 km)" in text
    assert "more than 10 %" in text  # the 60-min run 40 days back is outside the 30 days
    plain = shown(facts_for(), answers())
    with_heads_up = shown(facts, answers())
    assert {**with_heads_up["running"], "heads_up": None} == {**plain["running"], "heads_up": None}
    assert "no run in the last 30 days" in plain["running"]["heads_up"]


# --- strength (scope item 3) ------------------------------------------------------------------


@pytest.mark.parametrize(
    "phase, steps", [(None, 0), ("base", 0), ("build", 1), ("peak", 1), ("taper", 2)]
)
def test_phase_sets_the_baseline(phase, steps):
    recorded = {"phase": phase, "since": "2026-11-01"} if phase else None
    found = shown(facts_for(phase=recorded), answers())["strength"]
    assert found["steps"] == steps
    assert found["parts"][0].startswith("Garmin's phase: ")
    assert found["parts"][0].endswith(f": {steps}")
    where = "recorded 1 Nov" if phase else "nothing recorded yet"
    assert where in found["parts"][0]


@pytest.mark.parametrize(
    "days_before_race, phase",
    [(15, "build"), (14, "taper"), (7, "taper"), (6, "race_week"), (0, "race_week"), (-1, "base")],
)
def test_taper_and_race_week_from_the_race_date(days_before_race, phase):
    race = date(2027, 6, 5)
    day = race - timedelta(days=days_before_race)
    settings = RefereeSettings(race_date="2027-06-05")
    recorded = {"phase": "build", "since": "2027-01-04"}
    assert rules.phase(facts_for(day, phase=recorded), settings).name == phase


def test_race_week_means_no_strength_whatever_the_check_in():
    settings = RefereeSettings(race_date="2026-11-20")
    found = shown(facts_for(), answers(fatigue=5), settings)["strength"]
    assert found["none"] and found["steps"] is None and found["leg_rule"] is None
    assert found["text"] == "No strength training: race week (race on Fri 20 Nov 2026)."


def running(load_7: float, average: float) -> dict:
    """Facts with `load_7` spread over the 7 days before and `average` a week in the 3 before."""
    return facts_for(
        run_load={**span(1, 7, load_7 / 7), **span(8, 28, average / 7)},
        run_s={**span(1, 7, 600.0), **span(8, 28, 400.0)},
    )


@pytest.mark.parametrize(
    "load_7, average, fires",
    [
        (300.0, 250.0, True),  # exactly 1.2 × 250, and exactly 50 more
        (299.0, 250.0, False),  # 1.196 ×
        (120.0, 100.0, False),  # 1.2 × but only 20 more
        (50.0, 0.0, True),  # from nothing: exactly 50 more
        (49.0, 0.0, False),
    ],
)
def test_running_workload_trigger_at_its_boundaries(load_7, average, fires):
    cause = rules.running_up(running(load_7, average), S)
    assert (cause.status == "fires") is fires
    found = shown(running(load_7, average), answers())["strength"]
    assert found["steps"] == (1 if fires else 0)
    if fires:
        assert any(p.startswith(f"running up: load {load_7:.0f} (1h10)") for p in found["parts"])


def test_running_workload_needs_enough_watch_days():
    facts = running(400.0, 100.0)
    facts["days"]["observed"][-2] = None  # 6 of 7 still enough
    assert rules.running_up(facts, S).status == "fires"
    facts["days"]["observed"][-3] = False
    assert rules.running_up(facts, S).status == "unknown"
    assert texts.NO_RUNNING_LOAD in shown(facts, answers())["info"]


@pytest.mark.parametrize(
    "series, fires",
    [
        ({"hrv_sustained": span(1, 5, True)}, True),
        ({"hrv_sustained": span(1, 4, True)}, False),
        ({"rhr_sustained": span(3, 7, True)}, True),
        ({"hrv_sustained": span(1, 3, True), "rhr_sustained": span(4, 5, True)}, False),
        ({"autonomic": span(1, 2, "strong")}, True),
        ({"autonomic": {1: "strong", 2: "notable"}}, False),
    ],
)
def test_watch_signals_at_their_thresholds(series, fires):
    found = shown(facts_for(**series), answers())["strength"]
    assert found["steps"] == (1 if fires else 0)


def test_watch_without_any_trend_is_said():
    facts = facts_for(
        hrv_sustained=span(1, 7, None), rhr_sustained=span(1, 7, None), autonomic=span(1, 7, None)
    )
    assert rules.watch(facts, S).status == "unknown"
    assert texts.NO_WATCH in shown(facts, answers())["info"]


@pytest.mark.parametrize("past_days, fires", [(3, True), (2, False)])
def test_hard_stretch_of_check_ins(past_days, fires):
    check_ins = {**span(1, 7, 0), **span(1, past_days, 2)}
    found = shown(facts_for(check_in=check_ins), answers())["strength"]
    assert found["steps"] == (1 if fires else 0)


def test_each_answer_today_adds_a_step_and_injury_adds_two():
    found = shown(facts_for(), answers(fatigue=4, soreness=5, illness="above_neck"))["strength"]
    assert found["steps"] == 3
    assert "your check-in: fatigue 4, soreness 5, illness above the neck: 3" in found["parts"]
    limited = shown(facts_for(), answers(injury_strength="limits"))["strength"]
    assert limited["steps"] == 2
    assert "your check-in: an injury limits strength training: 2" in limited["parts"]


@pytest.mark.parametrize(
    "check_in, words",
    [
        (answers(illness="below_neck_or_fever"), "illness below the neck or fever"),
        (answers(injury_strength="prevents"), "an injury prevents strength training"),
    ],
)
def test_rules_that_mean_no_strength(check_in, words):
    found = shown(facts_for(phase={"phase": "build", "since": "2026-11-01"}), check_in)["strength"]
    assert found["none"] and words in found["text"] and found["parts"] == []


def test_steps_add_up_to_the_one_set_floor():
    # build 1 + running up 1 + watch 1 + stretch 1 + four answers 4 + injury 2 = 10 steps.
    facts = running(400.0, 100.0)
    facts["phase"] = {"phase": "build", "since": "2026-11-01"}
    facts["days"]["hrv_sustained"][-7:] = [True] * 7
    facts["days"]["check_in"][-7:] = [1] * 7
    check_in = answers(recovery=2, sleep_quality=1, fatigue=5, soreness=5, injury_strength="limits")
    found = shown(facts, check_in)["strength"]
    assert found["steps"] == 10
    assert found["text"].startswith(
        "10 sets fewer per exercise than MacroFactor plans (at least 1 set)"
    )
    assert "none to failure: stop 1–2 reps short" in found["text"]
    assert len(found["parts"]) == 6


def test_zero_and_one_step_texts():
    assert shown(facts_for(), answers())["strength"]["text"] == "As MacroFactor plans."
    one = shown(facts_for(), answers(fatigue=4))["strength"]["text"]
    assert one.startswith("1 set fewer per exercise") and "none to failure" in one


def test_leg_rule_text_on_every_card_with_strength():
    found = shown(facts_for(), answers())["strength"]
    assert found["leg_rule"] == (
        "Leg exercises: 1 set if Garmin shows a long or hard run tomorrow, or you ran one "
        "yesterday."
    )


def test_a_phase_from_before_the_race_ends_with_it():
    settings = RefereeSettings(race_date="2026-11-10")
    recorded = {"phase": "taper", "since": "2026-10-20"}
    assert rules.phase(facts_for(phase=recorded), settings).name == "base"
    after = {"phase": "build", "since": "2026-11-15"}
    assert rules.phase(facts_for(phase=after), settings).name == "build"


# --- climbing (scope item 4) ------------------------------------------------------------------


def climbing(**series) -> dict:
    """Four full weeks of 70, 140, 210 and 280 m before the card's week: average 175 m."""
    weekly = {}
    for week, total in enumerate((70.0, 140.0, 210.0, 280.0)):
        first = 1 + DAY.weekday() + 7 * week  # Sunday of that week, counted back from the card
        weekly |= {first: total}
    climbs = {**weekly, **series.pop("climb_m", {})}
    return facts_for(climb_m=climbs, **series)


def test_climb_target_is_the_average_plus_a_step():
    found = rules.climb(climbing(climb_m={1: 120.0}), S)
    assert found.weeks == [70.0, 140.0, 210.0, 280.0]
    assert found.average == 175.0 and found.target == 275.0 and found.so_far == 120.0
    plan = make_plan(climbing(climb_m={1: 120.0}), S)
    assert '"Hills (HR cap)"' in plan["climbing"]["text"]
    assert (
        "This week 120 m of 275 m (target: your 175 m average + 100 m)." in plan["climbing"]["text"]
    )


def test_climb_target_reached_suggests_nothing():
    text = make_plan(climbing(climb_m={1: 300.0}), S)["climbing"]["text"]
    assert "the 275 m target is reached" in text and "Hills" not in text


def test_climb_target_ceiling():
    settings = RefereeSettings(race_date=None, climb_peak_m=200.0)
    found = rules.climb(climbing(), settings)
    assert found.target == 200.0
    assert "target capped at 200 m a week" in make_plan(climbing(), settings)["climbing"]["text"]


@pytest.mark.parametrize(
    "series, held",
    [
        ({"illness": {5: "above_neck"}}, "illness in the last 7 days"),
        ({"injury_running": {6: "limits", 2: "none"}}, None),
        ({"injury_running": {3: "limits"}}, "an injury limits running"),
        ({"injury_running": {1: "prevents"}}, "an injury prevents running"),
    ],
)
def test_climb_target_holds_after_illness_and_under_a_running_injury(series, held):
    found = rules.climb(climbing(**series), S)
    assert found.held == held
    assert found.target == (175.0 if held else 275.0)


def test_climb_far_behind_mentions_a_weekend_hike_from_thursday():
    thursday = DAY + timedelta(days=2)
    weekly = {4 + 7 * w: v for w, v in enumerate((200.0, 200.0, 200.0, 200.0))}  # avg 200
    far = make_plan(facts_for(thursday, climb_m={**weekly, 1: 100.0}), S)["climbing"]["text"]
    assert "weekend hike" in far  # 300 target, 200 to go ≥ half
    near = make_plan(facts_for(thursday, climb_m={**weekly, 1: 160.0}), S)["climbing"]["text"]
    assert "weekend hike" not in near  # 140 to go < 150
    tuesday = make_plan(climbing(), S)["climbing"]["text"]
    assert "weekend hike" not in tuesday


def test_climb_without_enough_watch_weeks():
    # Tuesday: the full weeks before are days 2–8, 9–15, 16–22 and 23–29 back. Two of them
    # with two unobserved days leave 2 of 4 weeks, fewer than the 3 needed.
    facts = climbing(observed={**span(2, 3, False), **span(9, 10, False)})
    found = rules.climb(facts, S)
    assert found.target is None
    assert "No climb target yet" in make_plan(facts, S)["climbing"]["text"]


def test_no_hill_suggestion_when_running_is_easy_or_off():
    facts = climbing(climb_m={1: 50.0})
    for check_in in (answers(injury_running="limits"), answers(fatigue=5, stress=5)):
        text = shown(facts, check_in)["climbing"]
        assert text.startswith("No hill suggestion today") and "50 m of 275 m" in text
    assert shown(facts, answers())["climbing"].startswith("If Garmin suggests a base or long run")


# --- the card as a whole ----------------------------------------------------------------------


def test_missing_check_in_watch_race_and_workouts_are_said():
    facts = facts_for(
        hrv_sustained=span(1, 7, None), rhr_sustained=span(1, 7, None), autonomic=span(1, 7, None)
    )
    found = shown(facts, None)
    assert found["check_in"] is False
    assert found["running"]["outcome"] == "no_check_in"
    assert found["strength"]["steps"] == 0  # by phase only
    for line in (texts.NO_WATCH, texts.NO_RACE, texts.NO_WORKOUTS):
        assert line in found["info"]


def test_workout_export_age_and_override_counter():
    facts = facts_for(
        workouts_last_date="2026-11-08", changed_last_7=[None, True, False, True, None, None, False]
    )
    info = shown(facts, answers())["info"]
    assert "MacroFactor workouts exported up to 8 Nov (9 days before this card)" in info[-2]
    assert (
        info[-1]
        == "The app changed Garmin's or MacroFactor's plan on 2 of the last 4 days with a card."
    )


@pytest.mark.parametrize(
    "extra, due",
    [
        ({"first_card": "2026-10-20"}, "4 weeks of cards"),
        ({"first_card": "2026-10-20", "last_review": "2026-11-17"}, None),
        ({"first_card": "2026-08-20", "last_review": "2026-10-01"}, "12 weeks of cards"),
        ({"first_card": "2026-11-10", "last_phase_change": "2026-11-15"}, "Garmin's phase changed"),
        # A phase recorded with the first card, or before any: nothing to review yet.
        ({"first_card": "2026-11-15", "last_phase_change": "2026-11-15"}, None),
        ({"last_phase_change": "2026-11-15"}, None),
        (
            {
                "first_card": "2026-11-10",
                "last_phase_change": "2026-11-15",
                "last_review": "2026-11-16",
            },
            None,
        ),
        ({"first_card": "2026-11-01"}, None),
    ],
)
def test_review_due(extra, due):
    assert rules.review_due(facts_for(**extra), S) == due


def test_plan_is_a_pure_function_of_facts_and_settings():
    facts = climbing(run_load=span(1, 3, 20.0), check_in=span(1, 3, 2))  # a hard stretch
    assert make_plan(facts, S) == make_plan(facts, S)
    lighter = RefereeSettings(race_date=None, steps_check_ins=0)
    # Running up (60 load from nothing) and the stretch: 2; without the stretch's step: 1.
    assert make_plan(facts, S)["strength"]["base"] == 2
    assert make_plan(facts, lighter)["strength"]["base"] == 1


# --- acceptance 2: the principle, over many random made-up histories ---------------------------


def random_facts(rng: random.Random) -> dict:
    day = DAY + timedelta(days=rng.randrange(7))
    series = {}
    for name, choices in (
        ("observed", (True, True, True, False, None)),
        ("run_load", (0.0, 0.0, 30.0, 80.0, None)),
        ("climb_m", (0.0, 50.0, 300.0)),
        ("hrv_sustained", (True, False, None)),
        ("rhr_sustained", (True, False, None)),
        ("autonomic", ("none", "notable", "strong", None)),
        ("check_in", (None, 0, 1, 3)),
        ("illness", (None, "none", "none", "above_neck", "below_neck_or_fever")),
        ("injury_running", (None, "none", "limits", "prevents")),
        ("longest_s", (0.0, 1800.0, 3600.0)),
    ):
        series[name] = {back: rng.choice(choices) for back in range(1, FACT_DAYS + 1)}
    phase = rng.choice(
        [None, {"phase": rng.choice(["base", "build", "peak", "taper"]), "since": "2026-10-01"}]
    )
    return facts_for(day, phase=phase, **series)


def random_answers(rng: random.Random) -> dict | None:
    if rng.random() < 0.15:
        return None
    return answers(
        recovery=rng.randrange(11),
        sleep_quality=rng.randrange(1, 6),
        fatigue=rng.randrange(1, 6),
        soreness=rng.randrange(1, 6),
        stress=rng.randrange(1, 6),
        illness=rng.choice(["none", "none", "above_neck", "below_neck_or_fever"]),
        injury_running=rng.choice(["none", "niggle", "limits", "prevents"]),
        injury_strength=rng.choice(["none", "niggle", "limits", "prevents"]),
    )


def test_principle_over_random_histories():
    rng = random.Random(9)
    for _ in range(400):
        facts = random_facts(rng)
        if rng.random() < 0.5:  # rules version 3: the strength planner's session (M15, D106)
            day = date.fromisoformat(facts["date"])
            done = {(day - timedelta(days=rng.randint(1, 8))).isoformat() for _ in range(3)}
            facts["strength"] = planner_facts(
                poor_steps=rng.choice([0, 1]),
                poor_part="made-up: two poor sessions: 1",
                session_dates=sorted(rng.sample(sorted(done), rng.randint(0, len(done)))),
            )
        settings = RefereeSettings(race_date=rng.choice([None, "2026-11-20", "2027-06-05"]))
        plan = make_plan(facts, settings)
        check_in = random_answers(rng)
        found = resolve(plan, check_in)
        outcome = found["running"]["outcome"]
        # The running line changes Garmin's suggestion only with a check-in answer behind it.
        if outcome in card.CHANGED_RUNNING:
            behind = check_in is not None and (
                check_in["illness"] != "none"
                or check_in["injury_running"] in ("limits", "prevents")
                or len(rules.scales_past(check_in, plan["cutoffs"])) >= settings.easy_answers
            )
            assert behind or rules.week_easy_day(facts) is not None
        else:
            assert found["running"]["text"].startswith("Garmin's suggestion as is")
        # The heads-up never changes a line.
        other = {**plan, "running": {**plan["running"], "heads_up": "Heads-up: x."}}
        assert {**resolve(other, check_in), "running": None} == {**found, "running": None}
        assert resolve(other, check_in)["running"]["outcome"] == outcome
        # No strength level goes above "as MacroFactor plans".
        strength = found["strength"]
        assert strength["none"] or strength["steps"] >= 0
        assert "more" not in strength["text"].lower()
        # Wording (acceptance 6).
        for text in card_texts(found):
            assert CAUSAL.search(text) is None, text
            assert PERSON_STATE.search(text) is None, text
        if "strength" in facts:
            assert plan["rules_version"] == 3 and found["footer"] == list(texts.FOOTER_PLANNER)
            assert strength["rung"] is None if strength["none"] else 0 <= strength["rung"] <= 4
            assert not any("MacroFactor" in text for text in card_texts(found))
        else:
            assert plan["rules_version"] == 2 and found["footer"] == list(texts.FOOTER)


def card_texts(found: dict) -> list[str]:
    strength = found["strength"]
    return [
        found["running"]["text"],
        found["running"]["heads_up"] or "",
        found["climbing"],
        strength["text"],
        *strength["parts"],
        strength["leg_rule"] or "",
        *found["info"],
        *found["footer"],
    ]


def test_every_prepared_line_names_its_fact():
    # A fever on Monday, the card on Tuesday: the "rest of this week easy" line is prepared too.
    plan = make_plan(facts_for(illness={1: "below_neck_or_fever"}), S)
    lines = {line["outcome"]: line["text"] for line in plan["running"]["lines"]}
    assert list(lines) == list(OUTCOMES)
    named = {
        "no_training": "your check-in: illness below the neck",
        "no_running": "your check-in: an injury prevents running",
        "easy_illness": "your check-in: illness above the neck",
        "easy_injury": "your check-in: an injury limits running",
        "easy_week": "illness below the neck or fever on Mon 16 Nov",
        "easy_answers": "your check-in: {answers}",
        "no_check_in": "No check-in for this day",
        "one_answer": "Noted from your check-in: {answers}",
        "as_is": "nothing in your check-in changes it",
    }
    for outcome, words in named.items():
        assert words in lines[outcome], outcome
    assert "easy_week" not in {
        line["outcome"] for line in make_plan(facts_for(), S)["running"]["lines"]
    }


def test_footer_says_judgement_and_not_medical_advice():
    assert "judgement" in texts.FOOTER[0] and "coach referee evaluate" in texts.FOOTER[0]
    assert texts.FOOTER[1].startswith("Not medical advice")


def test_footer_first_line_is_m12_notes_word_for_word():
    """M12's note, section 12 (question 3, (a)): a pointer to `coach referee evaluate`."""
    from coach.config import REPO_ROOT

    note = (REPO_ROOT / "docs" / "preregistration" / "m12.md").read_text(encoding="utf-8")
    assert f'its first line becomes "{texts.FOOTER[0]}";' in note
    # From rules version 3 (note version 3): the strength plan instead of MacroFactor.
    assert (
        f'from rules version 3 it names the strength plan instead: "{texts.FOOTER_PLANNER[0]}";'
        in note
    )
    assert texts.FOOTER_PLANNER[1] == texts.FOOTER[1]
