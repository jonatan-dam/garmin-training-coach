# Data dictionary

Processed tables live in `TrainingData\processed\` and are rebuilt from the raw store by `coach rebuild`. Source field names refer to the pinned spec (`docs/garmin/personal-api-openapi.json`); MacroFactor names are the export's sheet and column headers.

## Conventions

- **Missing is null, never 0.** A metric Garmin did not report is null. Rules that turn reported values into null: a daily summary with `includesWellnessData = false` is all-null; a sleep record with `sleepTimeSeconds` 0 or absent is treated as no sleep record.
- **Dates:** `calendar_date` is Garmin's calendar date (the user's local date). A night's sleep (and overnight HRV) is assigned to the **wake-up date**: verified on 35 real nights, 2026-10-28.
- **Timestamps:** `*_utc` columns are timezone-aware UTC. `start_local` is naive local time; `utc_offset_min` = local − UTC in minutes.
- **Units:** SI or as named in the column suffix: `_s` seconds, `_m` metres, `_m_s` metres per second, `_bpm` beats per minute, `_brpm` breaths per minute, `_rpm` revolutions (cycles) per minute, `_w` watts, `_c` degrees Celsius, `_kg` kilograms, `_kcal` kilocalories, `_pct` percent, `_min` minutes. `_raw` = stored as delivered; meaning or scale not yet verified.
- **No location:** latitude/longitude are never extracted into processed tables (D22). The raw FIT files keep them.
- **Snapshots:** if a date or activity was fetched more than once, the most recently fetched value is used; older snapshots stay in the raw store. MacroFactor: the export with the newest export time (from its file name) is used for each table, whatever the import order; `export_ts` on each row names it (D30).
- **MacroFactor dates (D31):** `date` is the local calendar date as MacroFactor logs it (the phone's date). Day D's intake belongs before the sleep Garmin assigns to D+1 and the morning check-in on D+1. A prediction made on the morning of P may use nutrition up to day P−1, never day P. Single days carry little weight: use nutrition as trends (rolling windows), not day by day.
- **Garmin scores** (stress, Body Battery, HRV status, training load) are Garmin's proprietary estimates: inputs, not ground truth.

## daily_wellness

One row per calendar date that was requested from Garmin. A requested date with no data is an all-null row; a date never requested has no row, so "not fetched" and "no data" stay distinguishable.

| Column | Type | Source (endpoint → field) | Notes |
|---|---|---|---|
| `calendar_date` | date | `calendarDate` | |
| `rhr_bpm` | int | daily summaries → `heartRate.restingValue` | spec: falls back to absolute minimum if no resting value |
| `hr_min_bpm`, `hr_max_bpm` | int | `heartRate.minValue`, `.maxValue` | 2-minute averages where available |
| `stress_avg`, `stress_max` | int | `stress.avgLevel`, `.maxLevel` | Garmin stress, 0–100 |
| `body_battery_min`, `_max`, `_charged`, `_drained` | int | `bodyBattery.minValue`, `.maxValue`, `.chargedValue`, `.drainedValue` | 5–100 scale |
| `intensity_moderate_min`, `intensity_vigorous_min` | int | `intensityMinutes.moderate`, `.vigorous` | minutes |
| `steps` | int | `movement.steps.value` | |
| `calories_total_kcal`, `_active_kcal`, `_resting_kcal` | int | `calories.burnedTotal`, `.burnedActive`, `.burnedResting` | Garmin estimates |
| `respiration_avg_brpm` | int | `respiration.avgValue` | |
| `spo2_avg_pct` | int | `pulseOx.avgValue` | Pulse Ox sensor disabled on the watch to save battery: expected empty |
| `sleep_s` | int | sleep → `sleepTimeSeconds` | excludes naps |
| `nap_s` | int | `napTimeSeconds` | |
| `sleep_deep_s`, `_light_s`, `_rem_s`, `_awake_s` | int | `deepSleepSeconds`, `lightSleepSeconds`, `remSleepSeconds`, `awakeSleepSeconds` | |
| `sleep_awake_count` | int | `awakeCount` | |
| `sleep_start_utc`, `sleep_end_utc` | timestamp UTC | `sleepStartTimestampGMT`, `sleepEndTimestampGMT` | spec types these as date-time but says "in ms"; both forms accepted |
| `sleep_avg_hr_bpm` | float | `avgHeartRate` | |
| `sleep_avg_stress` | float | `avgSleepStress` | |
| `sleep_avg_respiration_brpm` | float | `averageRespirationValue` | |
| `sleep_window_confirmed` | bool | `sleepWindowConfirmed` | |
| `hrv_last_night_avg` | int | HRV → `lastNightAvg` | unit not stated in the spec |
| `hrv_last_night_5min_high` | int | `lastNight5MinHigh` | |
| `hrv_weekly_avg` | int | `weeklyAvg` | 7-day average |
| `hrv_status` | string | `status` | Garmin label |
| `hrv_baseline_low_upper`, `_balanced_low`, `_balanced_upper` | int | `baseline.lowUpper`, `.balancedLow`, `.balancedUpper` | Garmin's personal baseline bands |

## activities

One row per `activityId`, from the activity search endpoint, plus fields from the activity details endpoint (`GET /activity-service/activity/{activityId}`, `ActivitySummaryDTO`) where details were fetched.

| Column | Type | Source field | Notes |
|---|---|---|---|
| `activity_id` | int | `activityId` | |
| `activity_type` | string | `activityType.typeKey` | e.g. running, cycling |
| `start_utc` | timestamp UTC | `startTimeGMT` | |
| `start_local` | timestamp (naive) | `startTimeLocal` | |
| `utc_offset_min` | int | derived | `startTimeLocal − startTimeGMT` |
| `end_utc` | timestamp UTC | `endTimeGMT` | |
| `duration_s`, `moving_duration_s` | float | `duration`, `movingDuration` | seconds |
| `distance_m` | float | `distance` | metres |
| `elevation_gain_m` | float | `elevationGain` | metres |
| `avg_hr_bpm`, `max_hr_bpm` | float | `averageHR`, `maxHR` | |
| `garmin_training_load` | float | `activityTrainingLoad` | Garmin estimate |
| `calories_kcal` | float | `calories` | Garmin estimate |
| `has_details` | bool | derived | details fetched for this activity; false = all detail columns below are null |
| `self_eval_rpe_raw` | int | `summaryDTO.directWorkoutRpe` | watch self-evaluation "effort" as delivered: 10 × RPE (10..100) |
| `self_eval_feel_raw` | int | `summaryDTO.directWorkoutFeel` | watch self-evaluation "feel" as delivered: 0, 25, 50, 75, 100 |
| `watch_rpe` | int | derived | RPE 1–10 = raw ÷ 10. Null if not entered or off the scale (flagged `unexpected_code`) |
| `watch_feel` | int | derived | 1 very weak, 2 weak, 3 normal, 4 strong, 5 very strong = raw ÷ 25 + 1. Raw 0 is a real answer ("very weak"), not missing. Null if not entered or off the scale |
| `perceived_effort_raw` | int | `summaryDTO.perceivedWorkoutEffort` | **meaning and scale unverified**; not set on any activity so far |
| `aerobic_training_effect`, `anaerobic_training_effect` | float | `summaryDTO.trainingEffect`, `anaerobicTrainingEffect` | Garmin estimates |
| `strength_total_sets`, `strength_active_sets` | int | `summaryDTO.totalSets`, `activeSets` | strength activities |
| `manual_activity` | bool | `metadataDTO.manualActivity` | manually entered: no FIT file expected |
| `parent_activity_id` | int | `parentId` | multisport parent, if any |

## fit_files

One row per distinct FIT activity recording. Sources: the API's original-file download (`GET /download-service/files/activity/{activityId}`, a zip) and local files imported with `coach import-fit` (`.fit`, or a `.zip` holding `.fit` files). Decoded with Garmin's official FIT SDK (`garmin-fit-sdk`); field units follow its FIT profile.

- **Same recording, two copies:** recognised by the FIT `file_id` (device `serial_number` + `time_created`), or the FIT file's SHA-256 when those are absent. The API copy is kept; the local copy adds no rows.
- **Linking:** API downloads carry their activity id. A local file is linked to the activity whose `start_utc` is within 60 s of the FIT start (earliest session `start_time`, else first record, else `time_created`); otherwise `activity_id` is null and the validation report flags it.
- Non-activity FIT files (e.g. monitoring files from the watch's other folders) are rejected at import.

| Column | Type | Notes |
|---|---|---|
| `fit_sha256` | string | SHA-256 of the FIT file itself (not its zip) |
| `origin` | string | `api` or `local` |
| `activity_id` | int | null if not linked |
| `serial_number`, `time_created_utc` | int, timestamp UTC | from `file_id` |
| `manufacturer`, `product` | string | from `file_id` (`garmin_product` name where known) |
| `sport`, `sub_sport` | string | first `session` message |
| `start_utc` | timestamp UTC | FIT start, as used for linking |
| `records`, `laps`, `sets` | int | message counts |
| `decode_errors` | int | > 0: file truncated or corrupt; the decodable part is still used |

## activity_records

Per-sample time series from FIT `record` messages (usually one per second; "smart recording" devices record less often). Linked by `activity_id` and `fit_sha256`.

| Column | Type | FIT field | Notes |
|---|---|---|---|
| `time_utc` | timestamp UTC | `timestamp` | |
| `heart_rate_bpm` | int | `heart_rate` | |
| `speed_m_s` | float | `enhanced_speed`, else `speed` | |
| `cadence_rpm` | int | `cadence` | FIT unit rpm. For running this is strides (one foot) per minute: steps/min = 2 × `cadence_rpm` (verified 2026-10-30: FIT mean 74.5 vs. Garmin `averageRunCadence` 149.5 steps/min) |
| `power_w` | int | `power` | |
| `altitude_m` | float | `enhanced_altitude`, else `altitude` | |
| `distance_m` | float | `distance` | cumulative |
| `temperature_c` | int | `temperature` | device temperature |

## activity_laps

One row per FIT `lap` message: `lap_index` (`message_index`), `start_utc`, `end_utc`, `elapsed_s`, `timer_s` (excludes pauses), `distance_m`, `avg_hr_bpm`, `max_hr_bpm`, `avg_speed_m_s`, `max_speed_m_s`, `ascent_m`, `descent_m`, `avg_power_w`, `avg_cadence_rpm`, `calories_kcal`.

## strength_sets

One row per FIT `set` message (strength activities). An activity without `set` messages has no rows.

**Not a strength-volume source for this athlete (D25):** sets, reps and weights are not tracked on the watch, so each strength activity holds a single whole-session `active` set without reps, weight or exercise (verified on 11 sessions, 2026-10-30; Garmin's `activeSets` = 1 agrees). Strength volume comes from MacroFactor Workouts (M5). The table is kept for completeness.

| Column | Type | FIT field | Notes |
|---|---|---|---|
| `set_index` | int | `message_index` | |
| `start_utc` | timestamp UTC | `start_time` | |
| `duration_s` | float | `duration` | |
| `set_type` | string | `set_type` | `active` or `rest` |
| `repetitions` | int | `repetitions` | null if not recorded, never 0 for missing |
| `weight_kg` | float | `weight` | kilograms (FIT unit) regardless of the watch's display unit; null if not recorded |
| `exercise_category` | string | `category` (first entry) | e.g. `bench_press` |
| `exercise_name` | string | `category_subtype` | name from the SDK profile type `<category>_exercise_name`, e.g. `barbell_bench_press`; null if unknown |
| `exercise_subtype_code` | int | `category_subtype` (first entry) | raw code |

## daily_nutrition

From the MacroFactor food log (`.xlsx`): sheets Calories & Macros, Micronutrients (`Alcohol (g)` only), Partial Logging, Fasting, Expenditure. One row per date from the first to the last logged day of the latest export, **including unlogged dates**. Other sheets stay in the raw file only (other micronutrients, D9), apart from the sheets named under `mf_muscle_sets` and the exercise list (D10 as amended by D50).

| Column | Type | Source | Notes |
|---|---|---|---|
| `date` | date | `Date` | |
| `calories_kcal` | float | `Calories (kcal)` | null on `missing` days; 0 on fasting days |
| `protein_g`, `carbs_g`, `fat_g` | float | `Protein (g)`, `Carbs (g)`, `Fat (g)` | null on `missing` days and when `macros_logged` is false; a blank cell is null, a logged 0 stays 0 |
| `alcohol_g` | float | Micronutrients, `Alcohol (g)` | M10 (D66). On a day that is not `missing`, a blank cell is 0: the export leaves a day without logged alcohol blank. Null on `missing` days, and on every day when the export has no `Alcohol (g)` column (another unit is reported at import, never converted). Validation flags more than 200 g on a day (`implausible`) |
| `log_status` | string | see rule below | `complete` / `partial` / `fasting` / `missing` (D15) |
| `macros_logged` | bool | | false when kcal > 0 but every macro is 0 (calories logged without macros); null on `missing` days |
| `kcal_unexplained` | float | | kcal − (4·protein + 4·carbs + 9·fat + 7·alcohol), signed; alcohol 0 if absent. Positive = calories the macros don't explain (quick-added calories) |
| `macros_complete` | bool | | false when `kcal_unexplained` > 10 % of kcal or `macros_logged` is false: the macros are then **a lower bound**, the calories still stand. Null when undefined (missing day, blank macro cell) |
| `fasting` | bool | Fasting sheet | null when the date is not in the sheet |
| `expenditure_kcal` | float | Expenditure sheet, `Expenditure` | MacroFactor's estimated TDEE, in kcal: its own model, which uses logged food and weight, so it is not independent of intake. **Display only, never a model feature** (D51). The sheet runs past the last logged day; those dates have no row here. Past values can shift between exports |
| `export_ts` | timestamp (naive local) | file name | export the row came from |

**Completeness rule (D15), first match wins:** Fasting = Yes → `fasting` (a real zero intake; blank values become 0). Date absent from Calories & Macros, or an all-zero row without Fasting = Yes → `missing` (intake null). Partial Logging = Yes → `partial`. Otherwise `complete`. Flag sheets hold `dd/mm/yyyy` text and `Yes`/`No`; other values are reported, not guessed.

## Nutrition and weight features (M10): nutrition_features / weight_features

Built by `coach rebuild` (not by `coach journal sync`). The rules are fixed in `docs/preregistration/m10.md`, version 1 (D65): constants in `features/nutrition.py` and `features/weight.py`, not settings. A change is a new version of that note. Every value uses only the window ending on its own date (trailing, day D included). Below a window's minimum a value is null, never 0.

**`nutrition_features`** (D66), one row per date of `daily_nutrition`. *Usable* = `complete` or `fasting` (a fasting day is a real 0); *macro day* = a usable day with `macros_logged` true.

| Column | Type | Notes |
|---|---|---|
| `date` | date | |
| `days_logged_7`, `days_logged_28` | int | usable days in the window |
| `kcal_7d`, `kcal_28d` | float | mean `calories_kcal` over usable days; at least 5 of 7, 20 of 28 |
| `kcal_7d_vs_28d` | float | `kcal_7d` − `kcal_28d`; null if either is |
| `protein_28d`, `carbs_28d`, `fat_28d` | float | mean over macro days, at least 20. **A lower bound**: quick-added calories carry no macros |
| `macros_complete_share_28d` | float | share of macro days with `macros_complete` true, over those with a known value; at least 20 |
| `alcohol_day` | bool | `alcohol_g` > 0 on a usable day; false at 0; null on a day that is not usable |
| `export_ts` | timestamp | as in `daily_nutrition` |

They equal the Nutrition page's lines on every date (a test checks it). **M11's nutrition set** (D68): `kcal_28d`, `kcal_7d_vs_28d`, `protein_28d`, and `days_logged_7` as the missingness indicator. A prediction made on the morning of P reads the row dated **P−2** (some days are logged later), through `nutrition_row_for_morning`; a missing row comes back all null. Alcohol is not in the set. `expenditure_kcal` is in no feature table (D14, D51).

**`weight_features`** (D67), a body measure, not nutrition (D13): one row per date from the first weigh-in in `daily_body_weight` to the last. Read one day back (P−1) by `weight_row_for_morning`.

| Column | Type | Notes |
|---|---|---|
| `date` | date | |
| `weigh_ins_7` | int | weigh-ins in the 7-day window |
| `weight_7d` | float | mean weigh-in, at least 3 in 7 days; equals the dashboard's 7-day mean |
| `weight_change_28d` | float | kg: `weight_7d` on D − `weight_7d` on D−28; null if either is |

## nutrition_export_changes (M10, D70)

One row for the newest food-log export: what changed against the export before it, by export time. Built by `coach rebuild`; empty without a food log. With a single export only `export_ts` is set: past days cannot be checked yet. Shown in `coach summary` and the review's header.

| Column | Type | Notes |
|---|---|---|
| `export_ts`, `previous_export_ts` | timestamp | the newest export and the one before it |
| `days_compared` | int | dates in both exports' `daily_nutrition` |
| `kcal_changed` | int | `calories_kcal` differs (two nulls are equal) |
| `status_changed` | int | `log_status` differs |
| `estimate_changed` | int | `expenditure_kcal` differs by more than 0.5 kcal, or has a value on one side only |
| `logged_later_1_2`, `logged_later_3_7`, `logged_later_8_plus` | int | dates before the previous export's date, from its first row on, that were not usable there (missing, partial, or after its last row) and are usable now, by their age then (its date minus the day, in days) |

## The food-and-recovery review (M10, D69)

`coach nutrition review [--from DATE] [--to DATE]`, and the same tables at the end of the dashboard's Nutrition page, from one function (`analysis/nutrition_review.py`, `REVIEW_VERSION = 1`). Read-only: it reads `daily_nutrition`, `recovery_baseline`, `daily_load` and `nutrition_export_changes` and the `[recovery]` setting `baseline_days`, writes nothing and feeds no model. Every rule is in `docs/preregistration/m10.md`, section 6. In short:

- Outcomes are M7's scores (+ = worse): HRV on the night after food day D (dated D+1), resting HR on day D+1. Weekend = an outcome on a Saturday or Sunday, as M7's `weekend_night`.
- **E1:** unlogged days against usable days (partial days and dates after the last logged day left out). **E2:** usable days with alcohol logged against none. **E3:** food weeks by the dashboard's weekly figure (intake − MacroFactor's estimate, ≥ 5 days), split into thirds; the next week's median score (≥ 5 scores), furthest below against furthest above, with the median weekly TRIMP (≥ 6 observed days) beside each third.
- **Range:** 2,000 resamples of whole weeks (E1, E2) or runs of 4 weeks (E3), seed 20261107 + k; the 5th to 95th percentile. "A difference in this data" needs |difference| ≥ 0.5 and a range that leaves out 0; "too few" under 10 nights or days a group, under 8 weeks in an outer third, or with more than 100 resamples dropped. All 10 comparisons are printed.
- Observational: it shows what was seen together in this data, never what food does.

## The model comparison (M11, D72–D78)

`coach model compare [--target rating|hrv]`, in the terminal only. Read-only: it reads `journal_morning`, `recovery_baseline`, `daily_load`, `daily_flags`, `nutrition_features` and `weight_features` (and whether `daily_nutrition` exists, to tell "no food log" from "tables built before M10"), writes nothing and feeds nothing into the referee, the phone or Today. Every rule is in `docs/preregistration/m11.md`, version 1 (`MODEL_NOTE_VERSION` in `models/inputs.py`); constants, not settings. Nothing is stored: the input rows below are built in memory on each run.

**Targets** (D73): **T1**, the morning rating `journal_morning.recovery` on P (0–10, as given), predicted on the morning of P before the check-in; one row per check-in with a rating. **T2**, M7's HRV score (`recovery_baseline.score` of `hrv_last_night_avg`, + = worse) on P, predicted on the evening of P−1; one row per scored night. A measurement, not the truth about recovery.

**Inputs, version 1** (D74), each as known at its target's prediction time (`models/inputs.py`, `input_frame`). Booleans as 1 / 0; missing stays missing until the model's fill step.

| # | Input | T1 reads | T2 reads | From |
|---|---|---|---|---|
| 1, 2 | `hrv_score`, `hrv_trend_score` | night of P | night of P−1 | `recovery_baseline` (`score`, `trend_score`) |
| 3 | `sleep_score` | night of P | night of P−1 | `recovery_baseline` (`sleep_s`) |
| 4, 5 | `rhr_score`, `stress_score` | P−1 | P−1 | `recovery_baseline` (whole-day values) |
| 6–8 | `trimp_1d`, `trimp_7d`, `trimp_28d` | P−1 | P−1 | `daily_load.total_trimp`, `_7d`, `_28d` |
| 9 | `strength_sessions_7d` | P−7 .. P−1 | the same | sum of `daily_load.strength_sessions`, nulls skipped; null unless `days_covered_7` on P−1 ≥ 6 |
| 10 | `weekend` | P | P | 1 on a Saturday or Sunday |
| 11, 12 | `weight_7d`, `weight_change_28d` | P−1 | P−1 | `weight_row_for_morning` |
| 13 | `rating_prev` | P−1 | not used | `journal_morning.recovery` |
| 14 | `illness_prev` | P−1 | not used | `daily_flags.illness`: 1 unless `none`, null when unknown |
| 15–18 | `kcal_28d`, `kcal_7d_vs_28d`, `protein_28d`, `days_logged_7` | P−2 | P−2 | `nutrition_row_for_morning`; the model with food only |

*Food covered*: P−2 has a row in `nutrition_features` (dates after its last day are not covered). A covered date in a stretch without logging has `days_logged_7` = 0 and null trends.

**Models** (D75, `models/ridge.py`, `models/references.py`): `usual` (T1: the median rating of P−28 .. P−1 with at least 14 check-ins, else of all earlier ones; T2: 0) and `yesterday` (T1: P−1's rating, else the latest of P−7 .. P−2, else `usual`; T2: the score on P−1, else 0). The model without food: scikit-learn's median fill, standard scaling and ridge regression with α = 10, fitted on the training rows only; T1's predictions held within 0–10. The model with food: the same plus inputs 15–18.

**Walk-forward and report** (D76–D78, `evaluate/walk_forward.py`, `evaluate/compare.py`): test weeks run Monday to Sunday, from the first Monday with 28 target rows before it, finished weeks only; before each, both models are fitted on all earlier rows. Windows: T1; T2 history (Mondays up to 2 Nov 2026, a lead only); T2 forward (from 9 Nov 2026). Comparisons: 1 without food against `usual`, 2 against `yesterday`, 3 with food against without on covered rows, 4 the same on rows with the three food trends. Each is read on fixed stretches of 12 of its weeks: mean absolute error, less error = 1 − the ratio, a 90 % range from 2,000 resamples of whole weeks (seed 20261107 + 1000 w + 10 s + k), and a verdict on finished stretches with at least 40 rows ("better in this data" at 10 % less error with the range above 0). A stretch under 40 rows, finished or not, shows only its counts (W4). Food is kept after two "better" stretches in a row on T1's comparison 4. The weights are the ridge coefficients of both models fitted up to the last finished test week, in target units per training standard deviation of each input.

## body_weight / daily_body_weight

`body_weight`: one row per weigh-in from both sources. `daily_body_weight`: one row per date with a weigh-in: MacroFactor's if it has one that day, else Garmin's earliest of the day (D13). Weight Trend is not imported.

| Column | Type | Source | Notes |
|---|---|---|---|
| `date` | date | MacroFactor `Date`; Garmin `calendarDate` | local calendar date |
| `measured_utc` | timestamp UTC | Garmin `timestampGMT` | `body_weight` only; null for MacroFactor (the export has no time of day) |
| `weight_kg` | float | `Weight (kg)`; Garmin `weight` | Garmin sends **grams** although the spec says kilograms (verified 2026-10-31 against MacroFactor on 47 shared dates); converted ÷ 1,000 |
| `body_fat_pct` | float | `Fat Percent`; Garmin `bodyFat` | percent (MacroFactor values are 1–60, not fractions); sparse. Garmin `bodyFat` never set so far, unit unverified |
| `source` | string | | `macrofactor` / `garmin` |
| `export_ts` | timestamp (naive local) | file name | `body_weight` only; null for Garmin |

Garmin weigh-ins come from `GET /weight-service/weight/all/{startDate}/{endDate}` in 28-day chunks (`coach fetch`, `coach backfill`). For each date the newest fetch covering it wins, so a weigh-in deleted in Garmin Connect disappears once its date is fetched again.

## mf_workouts / mf_sets

From the MacroFactor workout log (`.csv`, one row per set). `mf_sets` has one row per CSV row; rows are **never de-duplicated** (identical rows are repeated identical sets). A workout is a contiguous run of rows with the same date, name and duration; `workout_index` numbers the workouts of a date in file order (so far at most one per date). Volume (weight × reps; how warm-ups, sides and bodyweight count) is defined in M6, not here.

`mf_workouts`:

| Column | Type | Source | Notes |
|---|---|---|---|
| `date`, `workout_index` | date, int | `Date` | key |
| `workout_name` | string | `Workout` | |
| `duration_s` | float | `Workout Duration` | seconds (confirmed plausible by the user) |
| `exercises` | int | | distinct `Exercise` values |
| `sets` | int | | rows, all set types |
| `sets_standard`, `sets_warm_up`, `sets_failure`, `sets_mini`, `sets_myo` | int | `Set Type` | rows per set type, one-side sets included |
| `export_ts` | timestamp (naive local) | file name | |

`mf_sets`:

| Column | Type | Source | Notes |
|---|---|---|---|
| `date`, `workout_index`, `set_index` | date, int, int | | `set_index` = row order within the workout (0-based); the export has no set numbers, and exercises interleave (supersets) |
| `exercise` | string | `Exercise` | without the tag below, so tagged and untagged rows of a lift are one exercise |
| `group_tag` | string | end of `Exercise` | superset or circuit tag MacroFactor writes in the name (`Squat ∈ SS1` → `SS1`, `C1`); null if none |
| `set_type` | string | `Set Type` without `(L)`/`(R)` | `standard` / `warm_up` / `failure` / `mini` / `myo`; null for an unknown type (reported) |
| `side` | string | `(L)` / `(R)` suffix | null for two-sided sets |
| `weight_kg` | float | `Weight (kg)` | **total load, base weight included**; 0 stays 0 (bodyweight or band); blank is null (e.g. cardio rows) |
| `reps` | float | `Reps` | |
| `rir` | float | `RIR` | reps in reserve; blank is null, 0 stays 0 |
| `duration_s` | float | `Duration` | cardio rows |
| `distance_m` | float | `Distance short (m)`, else `Distance long (km)` × 1,000 | |
| `base_weight_kg` | float | `Exercise Base Weight (kg)` | bar or machine weight, informational only |
| `export_ts` | timestamp (naive local) | file name | |

The FIT `strength_sets` table is unchanged. The other xlsx strength sheets (daily aggregates, estimated RMs) stay raw only.

## mf_muscle_sets

From the food log's `Muscle Groups - Sets` sheet (columns `<muscle> (sets)`), long: one row per date and muscle with sets; a blank cell has no row. For the dashboard's weekly table (D50).

| Column | Type | Notes |
|---|---|---|
| `date`, `muscle` | date, string | key; MacroFactor's 22 muscle names |
| `sets` | float | MacroFactor's counting: a set counts 1 for a primary muscle, 0.5 for a secondary one, so fractions are real |
| `export_ts` | timestamp (naive local) | |

## exercise_regions.csv (a file you edit, not a table)

`TrainingData\exercise_regions.csv`, created and refreshed by `coach exercises` (D50). One row per lift. A row with `reviewed` = yes is never overwritten; other rows are refreshed from the latest exports. After editing, run `coach rebuild`. Without the file, tonnage stays as logged and the split below is null. Excel's `;` separators and decimal commas are accepted.

| Column | Values | Notes |
|---|---|---|
| `exercise` | text | the lift, as in `mf_sets.exercise` |
| `region` | `lower` / `upper` / `other` / blank | blank counts as unmapped. Core lifts, and lifts with primary muscles in both regions, are `other` |
| `calisthenics` | `yes` / `no` | first guess: by name, or every working set at weight 0. Only these lifts count body weight |
| `body_weight_share` | number / blank | share of body weight MacroFactor credits the lift with (0.9 = 90 %). Blank: no body weight added, even on a calisthenics lift |
| `reviewed` | `yes` / `no` | set it to yes on what you have checked |
| `basis` | `custom` / `muscles` / `name` / blank | where the suggested region came from; `name` and blank are the ones to check |

**How the suggestions are made:**
- `Muscle Groups - Volume` equals each lift's `Exercises - Total Volume` × 1 for its primary muscles and × 0.5 for its secondary ones. Least squares recovers those shares. A lift whose shares the data cannot determine (always done together with another, or not close to 0, 0.5 or 1) is left to the name rules rather than guessed.
- `Custom Exercises` states its lifts' primary muscles and body-weight contribution outright, and takes priority.
- Muscles to regions: lower = quads, glutes, hamstrings, calves, abductors, adductors, tibialis. Upper = chest, upper back, lats, biceps, triceps, front, side and rear delts, upper traps, forearms, neck, serratus. Core (`other`) = lower back, abs, obliques.
- `body_weight_share` = the median over the lift's dates of (MacroFactor volume − weight × reps) ÷ (body weight × reps).

MacroFactor's own kilograms are not used as tonnage: they include body weight on many lifts and count a lift once per muscle, so they come to several times the tonnage and the parts would not add up.

## validation_report

One row per issue: `table`, `check` (`missing`, `implausible`, `missing_field`, `duplicate`, `overlap`, `no_fit_file`, `fit_without_activity`, `decode_error`, `outside_activity_window`, and the MacroFactor/weight checks below), `key` (date, activity id, or FIT SHA-256), `column`, `value`, `detail`. Checks flag rows for review and never change data. Ranges: resting HR 25–120 bpm; max HR ≤ 230; sleep 1 s–16 h; HRV ≥ 1; steps, distance, duration, and elevation ≥ 0. Duplicates: same activity type starting within 60 s.

FIT checks: `no_fit_file` = details fetched but no FIT file (manual activities excepted); `fit_without_activity` = FIT file not linked; `decode_error` = truncated/corrupt file; per activity, the count of `activity_records` outside the activity's start..end ± 60 s, and of records with HR > 230 bpm, negative distance, or speed > 40 m/s (GPS spike).

MacroFactor and weight checks (M5). While parsing: `unreadable_date` (row skipped), `duplicate_date` (last row used), `unexpected_value` (a flag other than Yes/No), `unreadable_number`, `unknown_set_type` (CSV issues are keyed `line <n>` of the file). After building: `after_export` (dated after the export); `implausible` calories outside 500–8,000 kcal on a `complete` day, or `expenditure_kcal` outside 1,000–7,000 kcal; `macros_exceed_kcal` (macros imply > 10 % more kcal than logged); `short_workout` (< 10 min); `several_workouts` on one date (D32 matching ambiguous); `implausible` set weight outside 0–400 kg, reps 0–100, RIR 0–10 (key `date/workout_index/set_index`); `implausible` body weight outside 30–200 kg; `weight_jump` (> 3 kg from the previous weigh-in of the same source within 2 days); `sources_disagree` (MacroFactor and Garmin's earliest weigh-in differ by > 1 kg on a date). The share of days with `macros_complete` is shown per year in `coach summary`, not reported as issues (a logging pattern, not an error).

## coverage

One row per calendar year, built from the processed tables (rebuilt with them).

| Column | Type | Meaning |
|---|---|---|
| `year` | int | calendar year: `calendar_date` for days, `start_local` for activities, FIT `start_utc` for devices |
| `days_requested` | int | dates covered by a successful wellness request (rows of `daily_wellness`) |
| `days_daily_summary` / `days_sleep` / `days_hrv` | int | dates with at least one non-null column from that source |
| `activities` | int | activities in the list |
| `with_details` / `with_fit` / `with_watch_rpe` | int | of those: details fetched, a linked FIT file, watch self-evaluation RPE present |
| `devices` | string | FIT `file_id` product (`garmin_product` name, else the number), with file counts, most first, as `<product> (<files>), ...`; null if no FIT files |

## journal_morning / journal_sessions

Built from `journal.sqlite` (filled by `coach journal sync`). Questions, scales, and option codes: `src/coach/journal/questions.json`, which a test keeps identical to `docs/journal.md`.

| Column | Type | Notes |
|---|---|---|
| `entry_id` | string | UUID generated on the phone |
| `entry_date` | date | date the entry is for: chosen with the app's date picker (defaults to the phone's local date) |
| `entries_for_date` | int | morning only: entries submitted for this date; the most recently submitted one is the row kept |
| `submitted_at_utc` | timestamp UTC | phone clock at submission |
| `submitted_local` | timestamp (naive) | `submitted_at_utc + utc_offset_min` |
| `utc_offset_min` | int | phone local time − UTC, in minutes, at submission |
| `source` | string | `app` (phone journal); `forms` reserved but unused (D21) |
| `questions_version` | int | `version` in `questions.json` when the entry was made |
| one column per question | int (scales) / string (choice codes, text) | e.g. `recovery`, `illness` = `none` / `above_neck` / `below_neck_or_fever`. Unanswered optional fields are null, and so is a question added after the entry's version (`yesterday_training`, version 2: `too_light` / `about_right` / `too_much` / `no_training`; `yesterday_vs_card`, version 3: `as_said` / `more` / `less` / `not_seen`) |

Deleted entries are kept as tombstones in `journal.sqlite` and on the app, and left out of these tables. Sessions are matched to Garmin activities in M6 (see `session_load`).

## Recovery (M7): recovery_baseline / daily_recovery

Built at the end of `coach rebuild` and `coach journal sync`. They compare each value with the person's own recent normal; they are not a diagnosis and do not say what kind of tiredness is involved or what caused it. Settings: the optional `[recovery]` table in `config.toml` (`baseline_days` 42, `baseline_min_values` 21, `notable` 1.5, `large` 2, `sustained` 1). Changing them only needs `coach rebuild`.

**Baseline (D38):** median and spread (MAD × 1.4826) of the `baseline_days` calendar days ending on D−1, with at least `baseline_min_values` values, otherwise null. Only values from the same device era count: the era of a date is the device of the newest FIT file on or before it (before the first file: the first device). The spread cannot go below the metric's minimum. No weekday or season adjustment.

**Score:** `(value − median) / spread`, signed so that **+ always means worse than usual**. **Trend:** the 7-day median (≥ 5 values) against the baseline as it stood before those 7 days.

| Metric | Worse when | Minimum spread | `known_by` | Level |
|---|---|---|---|---|
| `hrv_last_night_avg` | low | 3 | `morning` | yes |
| `rhr_bpm` | high | 1.5 bpm | `end_of_day` | yes |
| `sleep_s` | low | 1,200 s | `morning` | yes |
| `stress_avg` | high | 3 | `end_of_day` | yes |
| `body_battery_max` | low | 5 | `end_of_day` | no: score only |

**Availability (D41):** a prediction on the morning of P may use `morning` values up to P and `end_of_day` values up to P−1. So `autonomic_level` and `stress_level` for date P must not be used that morning; read `recovery_baseline` by `known_by` instead. A daily-summary value whose newest fetch came before UTC midnight at the end of its date is partial: `partial` is true, the value is shown, and it gets no score and stays out of later baselines. Exact or cautious at UTC offsets ≥ 0.

### recovery_baseline

One row per date and metric.

| Column | Type | Notes |
|---|---|---|
| `date`, `metric` | date, string | key |
| `device_era` | string | null if there are no FIT files |
| `known_by` | string | see above |
| `partial` | bool | see above |
| `value` | float | the metric's value |
| `baseline_median`, `baseline_spread`, `baseline_n` | float, float, int | spread after the minimum; `baseline_n` = values in the window |
| `score`, `level` | float, string | `none` / `notable` (≥ 1.5) / `large` (≥ 2). Null score = null level, never `none` |
| `trend_7d`, `trend_score`, `sustained` | float, float, bool | `sustained`: `trend_score` ≥ 1 |

### daily_recovery

One row per date.

| Column | Type | Notes |
|---|---|---|
| `date`, `device_era` | date, string | |
| `autonomic_level` | string | HRV + resting HR as one family: `notable` if either is ≥ 1.5, `strong` if both are. With one missing it follows the other and cannot be `strong`. Null if both are missing |
| `sleep_level`, `stress_level` | string | the metric's level |
| `subjective_level` | string | morning check-in (D43), fixed cut-offs and no baseline: `notable` if recovery ≤ 3, sleep quality ≤ 2, fatigue ≥ 4, soreness ≥ 4, life stress ≥ 4 or any illness; else `none`. Null without an entry |
| `subjective_reasons` | string | which answers crossed a cut-off |
| `hard_day_before` | bool | total TRIMP on D−1 above the 80th percentile of the 60 days before D−1 (≥ 30 values) |
| `load_rising` | bool | `trimp_7_28_ratio` on D−1 > 1.3 |
| `short_sleep` | bool | sleep score on D ≥ `notable` |
| `weekend_night` | bool | wake-up date is Saturday or Sunday |
| `illness`, `injury` | bool | from `daily_flags` on D: any illness; `limits` or `prevents` for running or strength. Null when unknown, never "healthy" |
| `journal_{recovery,sleep_quality,fatigue,soreness,stress}` | float | the check-in's answers |
| `journal_*_vs_usual` | float | difference from the median of the previous 28 days (≥ 14 entries). No score: on a 1–5 scale the spread is often 0 |
| `saw_garmin_first` | string | from the check-in; for later comparisons with Garmin's scores |

**Context is what was present, not a cause (D42).** `coach recovery [--days N]` shows each context next to its rate on other days in the same device era. These rates use the whole history, so they are report text only and must never be model features. Illness and injury are shown as present on that day, without rates, because they are known for only part of the history. `coach summary` shows coverage and level rates per metric and era, family rates, and our HRV level against Garmin's `hrv_status`. Validation checks (table `recovery`): `device_switch` (baselines restart), `partial_day`.

## Training load (M6): session_load / daily_load / daily_flags

Built at the end of `coach rebuild` from the processed tables, the journal (`journal.sqlite`, if any) and the optional `TrainingData\injury_periods.csv`. `coach journal sync` rebuilds just these three tables. Settings: the optional `[load]` table in `config.toml` (`hr_max`, default 200; `hr_rest_fallback`, default 60; `[load.sport_groups]` maps a Garmin activity type to a group). Changing them only needs `coach rebuild`.

**Sport groups:** `run` (running, treadmill_running), `trail_run` (trail_running), `ride` (cycling, indoor_cycling, e_bike_fitness), `strength` (strength_training), `cardio` (indoor_cardio, indoor_rowing, stair_climbing), `climb` (indoor_climbing, bouldering), `walk_hike` (walking, hiking), `other` (everything else). An activity type not in the list counts as `other` and is reported as `unknown_activity_type`. `run_all` = `run` + `trail_run` (shared leg loading), stored next to each group's own values.

**TRIMP (Banister, D35):** per FIT record, heart-rate reserve `HRr = (HR − HR_rest) / (HR_max − HR_rest)`, clipped to 0..1; TRIMP = Σ minutes × HRr × 0.64 · e^(1.92 · HRr). Each record's HR holds until the next record (time deltas, not sample counts). A gap > 60 s between records is not counted. `hr_coverage` = seconds with HR ÷ counted seconds; TRIMP and zones are null below 80 %. `HR_rest` = median `rhr_bpm` of the 30 days before the session date (D−30 … D−1), needing ≥ 7 values; otherwise `hr_rest_fallback`. HR above `HR_max` is clipped at HRr 1 and counted in `hr_above_max_s`. **Zones** are % of HR reserve: z1 < 60, z2 60–70, z3 70–80, z4 80–90, z5 ≥ 90 (an edge belongs to the upper zone).

### session_load

One row per training session: every Garmin activity, plus every MacroFactor workout with no Garmin strength activity that date, and from the strength planner's switch every session of the app's log with no Garmin strength activity at its time (D103, D109), office micro-sessions included.

| Column | Type | Notes |
|---|---|---|
| `session_id` | string | `garmin:<activity_id>`, `mf:<date>:<workout_index>` or `log:<entry_id>` |
| `date` | date | local date (`start_local`; MacroFactor's or the log's date for their own sessions) |
| `start_utc`, `start_local` | timestamp | null for MacroFactor-only sessions; a log-only session has `start_utc` = its first tap (null for a card logged afterwards) and no `start_local` |
| `activity_id` | int | null for MacroFactor-only and log-only sessions |
| `sport_group`, `activity_type` | string | see above |
| `device_era` | string | `instinct` / `fenix` (another product: `other`) from the FIT `product`; null without a FIT file |
| `duration_s`, `moving_duration_s`, `distance_m`, `elevation_gain_m` | float | from the activity; MacroFactor-only: the workout duration; log-only: first tap to last set |
| `hr_rest_bpm`, `hr_rest_source` | float, string | `trailing_median` / `fallback` |
| `hr_coverage`, `trimp`, `time_in_zone_1_s` … `_5_s` | float | see TRIMP above |
| `hr_above_max_s`, `record_max_hr_bpm` | float, int | from the records |
| `srpe`, `srpe_source` | int, string | session RPE 0–10: the matched journal entry (`journal`), else watch RPE (`watch`), else null |
| `srpe_load` | float | `srpe` × `duration_s` / 60 (Foster); null without RPE, never imputed |
| `journal_entry_id` | string | the matched journal session entry |
| `garmin_training_load` | float | Garmin's load (Fenix era only); kept for comparison, not ground truth |
| `strength_match` | string | strength sessions (D32): `matched` / `mf_only` / `garmin_only` / `ambiguous`; `log_only` for a log session no activity matched (D109) |
| `mf_matched` | bool | strength sessions: true if matched to a MacroFactor workout |
| `strength_source` | string | where the session's sets come from: `macrofactor`, or `log` (the app's, from the switch, D103); null without sets |
| `log_entry_id` | string | the session's `strength` journal entry, when its sets come from the log |
| `micro_session` | bool | an office micro-session (D109), from the app's log, with or without a watch activity at its time |
| `load_estimate` | float | a micro-session's estimated load: its minutes × `[load] micro_load_per_min` (0.35 by default, judgement). Never written into `trimp` |
| `mf_working_sets`, `mf_tonnage_kg`, `mf_bodyweight_sets` | float | the sets' volume (D33, D50), from `strength_source`: the names stay `mf_` for MacroFactor's volume before the switch; null without a matched workout or log session |
| `mf_tonnage_logged_kg` | float | always weight × reps as logged |
| `mf_tonnage_lower_kg`, `_upper_kg`, `_other_kg`, `_unmapped_kg` | float | `mf_tonnage_kg` split by the exercise list; they always add up to it. Null without the list |

**Journal matching:** a journal session entry matches a session on the same date and sport (`run` / `trail_run` → `run_all`, `ride` → `ride`, `strength` → `strength`, `hike` → `walk_hike`, `other` → `other`, `climb` or `cardio`). With one entry and one session it matches directly. With several, each entry matches the session that starts nearest to a time in its notes (`7:05`, `17.30`), within 2 h, one to one. Other entries are reported as `unmatched_journal_session`, never dropped.

**Strength volume (D33, D50):** working sets are standard, failure, mini and myo sets (warm-ups excluded). A one-side (L/R) row counts half a set; tonnage = Σ `weight_kg` × `reps`, both sides counted. Weight 0 counts as a set (also in `mf_bodyweight_sets`) with no tonnage. Rows without reps (cardio) are excluded. A lift marked calisthenics in the exercise list, with a share, instead counts (`weight_kg` + `body_weight_share` × body weight) × `reps`, using `daily_body_weight`'s most recent weigh-in within 14 days; with none it stays as logged and is reported. An exercise missing from the list starts from generic rules on its name. **The app's log** (from the switch, D103) follows the same rules: every logged set is a working set (warm-ups are not logged set by set), one set covers both sides, a set with no added load (`kg` null or 0) counts in `mf_bodyweight_sets`, and the exercise list applies by the lift's name.

**Strength matching (D32), per date:** one MacroFactor workout and one Garmin strength activity → `matched` (Garmin start, HR load and duration; MacroFactor volume). Workouts but no Garmin strength → each workout is an `mf_only` session (no HR load). Garmin strength but no workout → `garmin_only` (no volume); reported only between the first and last MacroFactor workout dates. Several of either → `ambiguous`, reported. The Garmin sessions get no volume; each workout becomes its own session with volume but null duration, so time is not counted twice.

**From the strength planner's switch** (the date recorded in `strength.sqlite`, D106): on each date with a session in the app's log, the log replaces MacroFactor's workouts (D103), and its sessions match by time, not date (D109 amends D32), so a second session on one date is not "several workouts". A Garmin strength activity starting from 15 minutes before a session's first tap (its start, else its first set) to 15 minutes after its last set is that session's candidate. One candidate that no other session claims → `matched` (Garmin's time and HR load, the log's volume). None → `log_only`: its own session with the log's volume and duration and no HR load, never reported. Several, or one claimed by two sessions → `ambiguous` (`ambiguous_strength_time`): the log sessions keep their volume with null duration, the Garmin sessions get none. A session logged on the card afterwards has no times and follows the date rule among the activities no timed session took. An activity left over is `garmin_only`, reported. MacroFactor's export stays the source before the switch and on dates without a log session; a Garmin strength activity after the switch with neither is reported up to the log's last date. A logged session with no sets has no rows in `strength_log.parquet`, so no session here. Without a recorded switch the log is not read.

**Office micro-sessions (D109),** from the same switch date: each `strength` entry of type `micro` is a session (`micro_session` true, sport group `strength`). Its minutes come from `micro_sessions.parquet` (below) and its `load_estimate` = minutes × `micro_load_per_min`. Before the main sessions are matched, each micro-session claims the one Garmin strength activity starting from 15 minutes before its first tap (the countdown's start, else the save) to 15 minutes after its save, if no other micro-session claims it. That activity is then the micro-session (`matched`, its TRIMP measured), counted once and never `garmin_only`. Otherwise the micro-session is `log:<entry_id>` with `strength_match` = `log_only`, its minutes as duration and no HR load. A micro-session is never `ambiguous`, never reported as missing or unmatched, and never matched to a journal session entry's RPE. Its added and moved sets count in the volume columns (D33's rules); practice sets do not.

### daily_load

One row per date from the first session to the last processed date. `watch_day` = the daily summary has data (the watch was worn); `observed` = watch day or a session that day (D34).

| Column | Notes |
|---|---|
| `{group}_sessions`, `_duration_s`, `_trimp`, `_srpe_load` | for `total`, each group and `run_all` |
| `{run,trail_run,run_all}_distance_m`, `_elevation_gain_m` | |
| `strength_working_sets`, `strength_tonnage_kg`, `strength_tonnage_logged_kg` | the sessions' set volume: MacroFactor's, or the log's from the switch |
| `strength_tonnage_lower_kg`, `_upper_kg`, `_other_kg`, `_unmapped_kg` | the split; null on every date without the exercise list, 0 on a rest day with it |
| `run_all_longest_s` | longest `run_all` session that day |
| `sessions_without_trimp` | sessions that day with null TRIMP |
| `micro_sessions`, `micro_load_estimate` | office micro-sessions that day (D109), and the estimated load of those without a matched watch activity (a matched one's TRIMP counts in `strength_trimp` and `total_trimp` instead). Known from the app's log on every date, so never null |
| `days_covered_7`, `days_covered_28` | observed days in the trailing window |
| `{total,group}_trimp_7d`, `_28d`; `run_all_distance_m_7d/_28d`, `run_all_elevation_gain_m_7d/_28d`, `strength_working_sets_7d/_28d`, `run_all_longest_s_7d/_28d` | trailing sums (longest: max) |
| `{group}_trimp_share_7d` | group's share of `total_trimp_7d` (null if that is 0) |
| `trimp_7_28_ratio` | `total_trimp_7d` ÷ (`total_trimp_28d` ÷ 4). Describes how fast load changes; not an injury-risk predictor |

Null rules:
- **Unobserved date:** every daily value is null (unknown).
- **Observed date without sessions:** loads are 0 (rest).
- **`trimp`:** sum over sessions with TRIMP. Null if the group has sessions that day but none has TRIMP.
- **`srpe_load`:** null if any of the group's sessions that day lacks RPE.
- **Strength volume:** null if a strength session that day has no set volume (e.g. Garmin-only).
- **Micro-sessions (D109)** never count in `{group}_sessions` or `sessions_without_trimp`, never make a date observed, and never count toward D104's caps or the running workload. Their added and moved sets count in the strength volume.

Rolling windows are trailing and include day D (a prediction on the morning of P uses rows up to P−1, D31). A window value is null unless ≥ 6 of 7 (or ≥ 24 of 28) days are observed. Strength-volume windows are also null if any observed day in them has unknown volume. Inside a window, null daily values count as missing, not as 0.

### daily_flags

One row per date (the `daily_load` range, extended to journal and period dates): `injury_running`, `injury_strength` (journal codes `none` / `niggle` / `limits` / `prevents`), `illness` (`none` / `above_neck` / `below_neck_or_fever`), `flag_source` (`journal` / `periods` / null). The latest morning check-in of a date wins over periods. `injury_periods.csv` has the columns `start`, `end` (YYYY-MM-DD, end inclusive, blank = ongoing), `affects` (`running` / `strength` / `both`), `level` (`limits` / `prevents`), `note`. Overlapping periods: the more severe level wins. No entry = null (unknown), never "healthy". The file is optional and empty for now (D36), so drops in load before the journal are unexplained. Do not read them as chosen rest.

### Load checks in validation_report

`unknown_activity_type` (table `activities_load`, key = type, value = count); `hr_above_max`; `max_hr_195` (a session max ≥ 195 bpm: a real max or an optical-sensor spike?); `no_trimp` (value = HR coverage); `garmin_only_strength`; `ambiguous_strength_date`; `ambiguous_strength_time` (log sessions and activities whose times do not pair one to one, D109); `unmatched_journal_session` (table `journal_sessions`); `invalid_row` / `missing_column` (tables `injury_periods` and `exercise_regions`, key = line number); `unreviewed_exercise` (table `exercise_regions`: a lift not in the list, or placed only by its name and not reviewed; from the switch the log's lifts too); `no_body_weight` (a calisthenics lift on a date with no weigh-in within 14 days). `coach summary` shows load coverage per year and era, sessions per group and year, D32 counts and the rank (Spearman) correlation of TRIMP vs Garmin load per group in the Fenix era.

## Dashboard display calculations (M8)

`coach dashboard` reads the tables above and writes nothing. These figures exist only on screen, in `analysis/views.py`, and are not features: nothing here may feed a model (D49).

**Weeks** run Monday to Sunday on local dates. A week's status is `full` with ≥ 6 of 7 observed days (D34), otherwise `no_data`: a pale column, every figure unknown rather than 0. The week still running is `so_far`: faded, with figures up to today, and the coverage rule waits until it ends.

| Figure | How |
|---|---|
| Weekly load | Σ `total_trimp`; by group from `{group}_trimp`. The chart folds to Running (run, trail_run), Strength, Cardio, Walk & hike, Ride, Other (other, climb); the table keeps all 8 |
| Time ran | `duration_s` of road, trail and treadmill runs |
| Time on feet | time ran + hiking + walking |
| Distance, climb | `run_all`; treadmill runs have no climb, and the page says how many there were |
| Longest run | the week's maximum `run_all_longest_s` |
| Zones | running sessions only; sessions without TRIMP add nothing |
| Working sets, tonnage | known values from `session_load`, shown beside the count of strength sessions without set data. With none known in a week, the figure is unknown. C6's stricter columns stay as they are for models |
| 7-day load, 28-day weekly average | `total_trimp_7d` and `total_trimp_28d` ÷ 4. Describes how fast load changes, with no risk zones |

**Today:** the 7-day figures end yesterday, or on the last date with data; a 28-day average is that window's total ÷ 4. Each needs its coverage rule (≥ 6 of 7, ≥ 24 of 28). Sets and tonnage averages read "at least" when a session in the window has no set data. HRV and sleep come from the last night; resting HR and stress from yesterday; today's values are text, "day not finished". Old data names its date and age. Wording: at or past `notable` it names the direction and level; at or below −`notable`, "better than usual"; otherwise "within your usual range".

**Check-in first (D48):** while today's check-in is not synced, today's watch values (HRV, sleep, resting HR, stress, Body Battery, Garmin's HRV status, levels, context) are hidden on every page until "Show anyway". The Today page also holds back yesterday's whole-day values meanwhile. Training totals stay visible.

**Nutrition (D31, D49, D51):** no single-day figures.

| Figure | How |
|---|---|
| Calories | trailing mean over `complete` and `fasting` days (a fasting day is a real 0): 7-day with ≥ 5 days, 28-day with ≥ 20 |
| Protein, carbs, fat | 28-day mean with ≥ 20 days, over `complete` and `fasting` days with macros logged. A lower bound, labelled "at least", with the share of those days whose macros are complete |
| Above or below the estimate | intake − `expenditure_kcal`, averaged per week over `complete` and `fasting` days having both figures; a week needs ≥ 5 |
| Days logged | `complete` and `fasting` days per week |
| Weight | weigh-ins as dots, 7-day trailing mean with ≥ 3 weigh-ins |

**Food and recovery, week by week (M10, D71):** stacked weekly panels on one shared week axis, each with its own single y-axis, at the end of the Nutrition page; values in their own units, not scores. One row per Monday-to-Sunday week from the earliest week with food, HRV, resting HR or a check-in to the last finished week. A week's value needs 5 days with a value, else it is blank, never 0.

| Figure | How |
|---|---|
| Intake against the estimate | the weekly figure of the bars above (`energy_balance_weeks`) |
| Days with alcohol logged | usable days with `alcohol_g` > 0, in weeks with ≥ 5 usable days |
| HRV, resting HR | weekly median of `recovery_baseline`'s `value`, days not finished left out; a line where the watch changed on resting HR |
| Morning recovery rating | weekly median of `journal_morning`'s `recovery` |

No scatter plots, fitted lines, correlation figures or second y-axes. Nothing here reaches Today, the phone or the referee's card.

**Sets per muscle:** weekly sums for the 12 weeks up to the export's last date. A week with sets for other muscles shows a real 0; a week with no row at all is blank.

## Phone snapshot (M8b, D52)

What `coach publish` and `coach update` send to the journal Worker: one JSON object per user, replacing the last, in D1 table `snapshots` (`user_email`, `body`, `received_at_utc`). Built by `phone/snapshot.py` from the same `analysis/views.py` functions as the PC's Today page, so every number and caution is the PC's (D54). Dates are absolute; the phone words them relative to its own date. Raw numbers are rounded to 2 decimals for the trip; the texts beside them are unchanged. Typically about 22 KB.

| Key | Holds |
|---|---|
| `schema` | format version, 1 |
| `today` | the PC's date when it was made |
| `published_at`, `garmin_fetched_at` | when it was made, and when Garmin last answered a daily-summary request; ISO 8601 with UTC offset |
| `problems` | fixed texts about what failed in the run that made it (fetch, journal sync, rebuild) |
| `sources` | `Garmin` and `Workouts` only: last date and the command that updates it. No food or weight dates |
| `night` | the newest night with HRV or sleep: date, both metrics, Garmin's HRV status |
| `whole_day` | the newest finished day with resting HR or stress: date, both metrics |
| `unfinished` | today's resting HR, stress and Body Battery so far, "day not finished" |
| `context` | what was present on a flagged night or day, with rates (D42), from the same function as `coach recovery` |
| `window` | the 7 days up to yesterday (or the last date with data) against the 28-day weekly average: the Today page's items |
| `sessions` | today's and yesterday's sessions (sport, duration, distance, climb, TRIMP, session RPE), with that day's load, time on feet and a note when strength has no set data |
| `days` | the last 14 days with data, newest first: per metric value, usual, score, level, 7-day trend and whether it is sustained; and the family levels |
| `footer` | D42's footer |
| `cards` | only with `[referee] enabled = true` (M9, D63): the referee's card plans for today and tomorrow, below. An empty list when they could not be made (and `problems` says so) |
| `strength` | only with `[strength] mode` practice or live (M15, D102): the plan's reference and mode, the letters' labels, every session's next occurrence (`sessions`, with indexes into `lifts`), each lift's prescription (`lifts`: weight, RM target and letter, the follow-ups for each letter as `branches`, warm-up as [kg, reps] pairs, rest, tier 3's range and sets, the re-entry variant, reasons), the dose (`dose`: M9's strength block's constant keys; `days`: today's and tomorrow's steps and reasons from the PC, then Garmin's phase alone for the next days; `cutoffs`), what the engine reads (`context`: stops, changes between sets, rungs, caps, the kinds' labels and the table for missed RMs), the latest sessions it planned from (`recent`, `seen`, `log_until`), the poor-session step, `problems` and the fixed `texts`. Bodyweight lifts carry the added load only; no body weight. With office micro-sessions on (D109): `micro` (the weekdays, the micro start, the item limits, the practice share and sets, the moved sets per micro-session, the timing model's `timing`, the week, the micro-sessions it planned from and the fixed `texts`) and `micro_items` (each candidate: `item`, `kind`, `lift`, `session`, `region`, when `last` done, and per kind the weight, reps and range, the weekly and owed sets, the sets, the minutes, or a practice weight's base and its warm-up as [kg, reps] pairs) |

Each metric carries `metric`, `label`, `value`, `text`, `usual`, `usual_text`, `score`, `level`, `partial`, `wording`. Never in it: the API key or tokens, raw files, GPS, journal notes or pain location, food, body weight, or a check-in answer. `encode` refuses any key outside its allowlist (the test lists every key), a non-finite number, and the limits it shares with the Worker: 64 KiB, depth 6, 100 items per list, 500 characters per text.

**A card plan** (`recommend/card.py`, `make_plan`): everything on the day's card that does not depend on that day's check-in, and the lines prepared for every outcome. The phone resolves it with its own check-in (`journal_app/public/referee.js`, the same logic as Python's `resolve`; a shared fixture keeps them equal). About 3.5 KB each.

| Key | Holds |
|---|---|
| `date`, `made_at`, `rules_version` | the card's date, when the PC made it (ISO 8601 with offset), the rules' version |
| `cutoffs` | D43's cut-offs per scale: `answer`, `label`, `low` (at or below is past) or `high` (at or above is past) |
| `running` | `heads_up` (the single-run limit, information only), `week_easy` (illness below the neck earlier this week), `easy_answers` (answers past their cut-offs that make running easy only), and `lines`: one `{outcome, text}` per running outcome |
| `climbing` | `text` (the hill suggestion or the target reached) and `quiet` (when running is easy only or off) |
| `strength` | `none` (a no-strength text from the PC, e.g. race week, or null), `base` (steps before the check-in), `parts` (the facts behind them), `answer` / `illness` / `injury` (steps per answer past its cut-off, for illness above the neck, for an injury limiting strength), `illness_label`, `injury_part`, `check_in_part`, `levels` (texts for 0, 1 and more steps), `none_lines`, `leg_rule`; from rules version 3 (D106) also `planner`: the planner's next `session`, its own step (`poor_steps`, `poor_part`), the steps where each rung starts (`rung_starts`), `floor_part` (the floor's reason, or null) and `lines` (the text for each rung); from rules version 4 (D109), on micro-session weekdays, also `planner.micro`: the micro-session's line for each rung |
| `info` | what the app could not see, the MacroFactor export's age (before version 3), how often the app changed anything in the last 7 days, a due review of the referee or (version 3) of the strength plans |
| `footer` | the referee's footer: the amounts are judgement; not medical advice |

## activity_workouts (M9)

The workout done during each activity, from `activity/{activityId}/workouts` (ActivityWorkoutDTO in the pinned spec), fetched once per activity since M3 and kept raw until M9. One row per workout; an activity with no workout has no row. Rebuilt by `coach rebuild`.

| Column | Type | Meaning |
|---|---|---|
| `activity_id` | Int64 | the activity |
| `workout_index` | Int64 | `index`, or the position in the response when absent |
| `workout_name` | string | `workoutName`: e.g. "Easy (HR cap)" when the referee's generic workout was run in place of Garmin's, which counts as a swap |
| `sport` | string | `sport` as Garmin sends it (`RUNNING`, ...) |
| `workout_phrase` | string | `workoutPhrase`, Garmin's "identifier for the adaptive coaching message", as sent; no rule reads it, and its values are not checked yet |

The planned steps stay in the raw store.

## The referee's record (M9, D62): referee.sqlite and referee.parquet

`referee.sqlite` in the local database folder, backed up to OneDrive's `backup` folder with the journal. Append-only: triggers refuse any change or deletion. Made by `coach today`, `coach phase`, `coach referee review` and `note`, and by `coach update` with `[referee] enabled = true`; `coach rebuild` only reads it.

| Table | One row per |
|---|---|
| `cards` | card made: `card_date`, `made_at`, `rules_version`, and as JSON the `settings`, the `facts` and the `plan`. A card identical to the latest for its date (same rules, settings and facts) is not stored again |
| `shown` | time a card was shown with a check-in, or by `coach today`: `place` (`cli`, or `phone`, reconstructed from the synced check-in), the check-in's entry id and the referee's answers only (never notes or pain location), and the card as resolved |
| `published` | card sent to the phone, with when |
| `phases` | Garmin phase recorded with `coach phase`: phase, the date it starts, when it was recorded |
| `notes` | `coach referee note`: when, the text, the settings then |
| `reviews` | `coach referee review`: when, and the period reviewed |

**Facts** (`recommend/facts.py`): kept day by day for the 56 days before the card's date, so a replay can recompute the card with other windows or thresholds. Per day: `observed` (D34), `run_load` (run and trail-run TRIMP), `run_s`, `longest_s` and `longest_m` (the longest run), `climb_m` (runs and hikes), `hrv_sustained` and `rhr_sustained` (M7's sustained trend), `autonomic` (M7's family level), `check_in` (answers past a cut-off, null without a check-in), `illness`, `injury_running` (journal or `injury_periods.csv`). Unobserved days are null, never 0. Plus Garmin's phase as recorded by then, the last MacroFactor workout date, whether each of the 7 days before had a card that changed anything, and the dates of the first card, the last review and the last phase change. A card uses data dated before its date, check-ins submitted by the time it is made, and phases recorded by then.

**`referee.parquet`**: one row per card date, the card that counts for it: the first one shown with that day's check-in, otherwise the last made by the end of the day, resolved without a check-in. Columns: `date`, `card_id`, `made_at`, `rules_version`, `check_in`, `shown_on` (`phone` / `cli` / null), `published`, `phase`, `base_steps`, `causes` (those that added steps: `phase`, `running_up`, `watch`, `check_ins`, `check_in`, `injury`), `running_outcome`, `running_changed`, `strength_none`, `strength_steps`, `strength_rung` (rules version 3: the planner's rung; null on none and before version 3), `changed` (the card changed what Garmin or MacroFactor says; from version 3, Garmin's plan or the planned strength session), `hill_suggestion`, `climb_so_far_m`, `climb_target_m`, `yesterday_training` (the new check-in question), and as JSON `plan`, `resolved` and `latest_plan` (the newest card made for the date, which the PC's Today page shows).

## The evaluation record (M12, D84): evaluation.sqlite

`evaluation.sqlite` in the local database folder, backed up to OneDrive's `backup` folder after each write. Append-only: triggers refuse any change or deletion. Written only by `coach referee evaluate` and `coach model compare`; `coach update` neither reads nor writes it. It keeps what must not move once shown (`docs/preregistration/m12.md`, section 10; `m11.md` version 2, section 10).

| Table | One row per |
|---|---|
| `eval_from` | the first `EVAL_FROM` found: the stretches' first Monday, `first_answer` (the earliest submission date of a questions version 3 check-in), the note version and when it was stored. Later runs use the first row, so a later edit of an entry cannot move the stretches |
| `referee_stretches` | finished stretch of `coach referee evaluate`, stored the first time shown: `note_version`, `stretch`, `first_day`, `last_day`, `figures` (JSON: the counts of the note's section 7 and the two readings: counted, days, share, range and reading) and `stored_at`. Unique per note version and stretch |
| `model_stretches` | finished stretch of `coach model compare`: `note_version`, `target`, `window_no`, `comparison`, `stretch`, `first_week`, `last_week`, `figures` (JSON: rows, weeks, both errors, less error, range, dropped resamples and verdict) and `stored_at`. Unique per note version, target, window, comparison and stretch |

Never stored: single days, the checks from data, the illness and injury counts, and unfinished stretches.

**The rows of `coach referee evaluate`** (computed on every run, not stored; `evaluate/referee.py`): one per card date with a card of record, from `EVAL_FROM` to yesterday. Columns: the running line in four classes (`no training`, `no running`, `easy only`, `as is`), the strength line (`none`, or the steps), the heads-up's limits by time and distance, `hill_suggestion`, `climb_target_m`, `check_in` (shown with that day's check-in), the runs, strength sessions and other sessions recorded that day (`session_load`; a `walking` session under 60 minutes counts as no session), `day_held` (run, strength and other; run and strength; run and other; strength and other; run only; strength only; other only; nothing recorded or short walks only), `watch_day` (`daily_load.observed`), and the next-day answers `felt` and `vs_card`: `yesterday_training` and `yesterday_vs_card` of the next day's check-in when it was submitted on its own date, otherwise null (missing or late). The checks from data add whether a run used the card's easy or hills workout (`activity_workouts`), session RPE, a run past the heads-up, and a set to failure in that day's MacroFactor workout. The terminal-only count of new illness or injury answers also uses the strength sessions with high TRIMP: above the 80th percentile of the strength sessions' TRIMP dated in the 60 days before, with at least 10 of them (note version 2).

## The strength planner (M15): the `strength` entry, strength_log.parquet and strength.sqlite

**The rules file and tables** (`TrainingData\strength\`, never in the repository, D98): `rules.toml` holds the method's decision tables and values, each entry with a `rule` naming its source or the app's judgement; `tables\*.csv` hold per-RM values typed in by you (`tier_bands`, `follow_up_sets`, `follow_up_reps`, `grades`, and optionally `warm_ups`); `lifts.csv` holds your lifts: `lift`, `tier` (1–3), `session` (from the rules file's template), `order`, `increment_kg`, `region` (lower, upper, other), `bodyweight` (yes: weights are added load only), `rm_reps` (tier 1 and 2), `range_from` and `range_to` (tier 3), `estimate_kg` and `estimate_note` (a starting estimate until a rated RM replaces it; empty: the first session finds the RM), `warm_up` (a ladder name, optional) and `sets` (tier 3, optional: the lift's own set count, from 1 to the top of the rules file's `[tiers.3] sets`, for a short lift such as core or calves; empty, or a file without the column: the rules file's count). `coach strength check` checks them all. A session holds at most one tier-1, one tier-2 and three tier-3 lifts (D104); `max_tier1`, `max_tier2` and `max_tier3` under `[strength]` in `config.toml` change that.

**The `strength` journal entry** (D103): one lifting session, synced like every entry. Its answers: `format` (1), `plan` (the published plan's reference), `session` (A, B, …), `mode` (`live` or `card`), `rung` (0–4), `steps` (the dose's steps), `parts` (the dose's reasons, as shown), `leg` (the answer to the leg question), `started_at`, and `lifts`: per lift `lift`, `tier`, `rung` (its own: the floor after a yes to the leg question, one more step after a heavy warm-up), `target` (the RM's letter or tier 3's), `kg`, `reps` (the RM's target), `range`, `goal`, `cap`, `warm_up` (`usual`, `heavy`, `none`), `ended` (`done`, `pain`, `skipped`, `session_end`) and `sets`: per set `kind` (`rm`, `follow`, `range`, `extra`), `kg`, `reps`, `letter` (`easy`, `middle`, `hard`), `rest_s` (timed by the phone since the previous entry), `at` (UTC) and the taps that were made: `form`, `left4`, `draining`, `slipping`, `too_hard`, and `past` (harder than the rung allowed). No body weight is ever in it. Checked by `coach.strength.log.validate_answers` and the Worker's `strength_entry.js`.

**`strength_log.parquet`** (`coach rebuild`, D103): one row per set. Columns: `entry_id`, `date`, `submitted_at_utc`, `started_at_utc` (the session's first tap, `started_at`; null on a card), `session`, `mode`, `plan`, `session_rung`, `leg`, `lift`, `tier`, `lift_rung`, `target`, `planned_kg`, `planned_reps`, `goal`, `cap`, `warm_up`, `ended`, `set_index`, `kind`, `kg`, `reps`, `letter`, `rest_s`, `at_utc`, `counted` (a follow-up within the cap: true; an extra set: false; an RM or range set: null) and the taps. Sets past a cap never count toward progress (D101). From the switch date it is the strength-set source for M6 and M8 on the dates it has, with MacroFactor's export before it and on dates it lacks (`session_load` above).

**Office micro-sessions (D109).** `lifts.csv`'s optional `micro` column takes `move` on a tier-3 lift: its weekly sets leave the main session for micro-sessions. `micro.csv`, beside it, lists the other items: `item`, `kind` (`add`: an item on top, with `region`, `range_from`, `range_to`, `increment_kg`, `start_kg` and optionally `sets`, 2 by default; `practice`: barbell practice of a tier-1 or tier-2 lift named in `lift`; `mobility`: with `region` and `minutes`, offered only on flagged days), at most 20 items and 4 practice items. `coach strength check` checks both. The entry is a `strength` entry with `type` = `micro`: `format`, `plan`, `mode`, `rung`, `steps`, `parts`, `leg`, `started_at` (the countdown's start), and `items`: per item `item`, `kind` (`add`, `move`, `practice`, `mobility`), `region`, `lift`, `kg`, `reps`, `goal`, `range`, `warm_ups`, `minutes`, `speed` (`fast`, `usual`, `slow`: the bar-speed tap after a practice), `ended` (`done`, `harder`, `time`, `skipped`) and `sets` (`kg`, `reps`, `letter`). `strength_log.parquet` holds its sets with `entry_type` = `micro` and `item_kind` (a main session's rows have `entry_type` = `main`), and `speed`. Micro-sessions never feed the main lifts' grades or progression.

**`micro_sessions.parquet`** (`coach rebuild`, D109): one row per micro-session. Columns: `entry_id`, `date`, `first_utc` (the countdown's start, else the save), `last_utc` (the save), `minutes` (from the taps, at most the budget, else the timing model on the sets logged), `minutes_source` (`log` or `model`), `rung`, `mobility_only`, the items by kind (`items`, `practice_items`, `add_items`, `move_items`, `mobility_items`), `working_sets` (added and moved sets), `practice_sets`, `harder_items` and the bar-speed taps (`speed_fast`, `speed_usual`, `speed_slow`).

**`strength.sqlite`** (D105): in the local database folder, backed up to OneDrive's `backup` folder. Append-only: triggers refuse any change or deletion. Plans are stored only with `[strength] mode = live`.

| Table | One row per |
|---|---|
| `rules_versions` | version of the rules file and tables first used by a plan: SHA-256, version, its date, when kept, and a copy of every file |
| `plans` | plan made: `made_at`, `as_of`, `planner_version`, the rules file's SHA-256 and version, and as JSON the `settings`, the `inputs` (your lifts and the sessions logged by then) and the `plan` (every session's next occurrence). A plan identical to the latest is not stored again |
| `published` | plan sent to the phone, with when |
| `notes` | `coach strength note`: when, the text, the settings and the rules file's SHA-256 then. A changed rules file, table or setting makes no new plan until a note follows it |
| `reviews` | `coach strength review`: when, and the period |
| `switches` | the day `live` was first seen (D106), and the micro start: the first stored plan with micro-sessions on (mode `micro`, D109) |

## update_log.jsonl (local, not synced)

`%LOCALAPPDATA%\coach\update_log.jsonl`: one line per `coach update` run, the newest 500 to 1,000 kept. Each holds `trigger` (`hand` or `schedule`), `started_at`, `finished_at` and `steps`: `name` (`network`, `fetch`, `journal`, `rebuild`, `referee`, `publish`, or `start` when another run held the lock), `status` (`ok`, `failed`, `skipped`), `seconds` and `detail`. A detail is counts, card dates, or the message of one of the project's own errors; any other error is logged by its type alone, so no health value or secret is written.
