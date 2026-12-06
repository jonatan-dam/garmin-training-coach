"""Parse Personal API responses into flat records. Field names follow the pinned spec.

Missing data stays missing: absent fields become None, never 0. Column meanings and units
are documented in docs/data_dictionary.md.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

# Column → pandas dtype. Order here is the column order of the output tables.
DAILY_SUMMARY_COLUMNS = {
    "rhr_bpm": "Int64",
    "hr_min_bpm": "Int64",
    "hr_max_bpm": "Int64",
    "stress_avg": "Int64",
    "stress_max": "Int64",
    "body_battery_min": "Int64",
    "body_battery_max": "Int64",
    "body_battery_charged": "Int64",
    "body_battery_drained": "Int64",
    "intensity_moderate_min": "Int64",
    "intensity_vigorous_min": "Int64",
    "steps": "Int64",
    "calories_total_kcal": "Int64",
    "calories_active_kcal": "Int64",
    "calories_resting_kcal": "Int64",
    "respiration_avg_brpm": "Int64",
    "spo2_avg_pct": "Int64",
}
SLEEP_COLUMNS = {
    "sleep_s": "Int64",
    "nap_s": "Int64",
    "sleep_deep_s": "Int64",
    "sleep_light_s": "Int64",
    "sleep_rem_s": "Int64",
    "sleep_awake_s": "Int64",
    "sleep_awake_count": "Int64",
    "sleep_start_utc": "datetime64[us, UTC]",
    "sleep_end_utc": "datetime64[us, UTC]",
    "sleep_avg_hr_bpm": "float64",
    "sleep_avg_stress": "float64",
    "sleep_avg_respiration_brpm": "float64",
    "sleep_window_confirmed": "boolean",
}
HRV_COLUMNS = {
    "hrv_last_night_avg": "Int64",
    "hrv_last_night_5min_high": "Int64",
    "hrv_weekly_avg": "Int64",
    "hrv_status": "string",
    "hrv_baseline_low_upper": "Int64",
    "hrv_baseline_balanced_low": "Int64",
    "hrv_baseline_balanced_upper": "Int64",
}
ACTIVITY_COLUMNS = {
    "activity_id": "Int64",
    "activity_type": "string",
    "start_utc": "datetime64[us, UTC]",
    "start_local": "datetime64[us]",
    "utc_offset_min": "Int64",
    "end_utc": "datetime64[us, UTC]",
    "duration_s": "float64",
    "moving_duration_s": "float64",
    "distance_m": "float64",
    "elevation_gain_m": "float64",
    "avg_hr_bpm": "float64",
    "max_hr_bpm": "float64",
    "garmin_training_load": "float64",
    "calories_kcal": "float64",
}


def _get(obj: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _positive_or_none(value: Any) -> Any:
    """Treat 0 as missing for metrics where a real value cannot be 0 (e.g. sleep time)."""
    return value if isinstance(value, int | float) and value > 0 else None


def parse_timestamp_utc(value: Any) -> datetime | None:
    """Spec types sleep window timestamps as date-time strings but describes them "in ms";
    accept either epoch milliseconds or an ISO-8601 string (unqualified = UTC)."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_daily_summaries(payload: Any) -> list[dict]:
    """ApiDocumentListUserDailySummaryV2DTO → one record per calendarDate."""
    records = []
    for item in _get(payload, "data") or []:
        calendar_date = item.get("calendarDate")
        if not calendar_date:
            continue
        record: dict[str, Any] = {"calendar_date": calendar_date}
        if item.get("includesWellnessData") is False:
            # A summary row without wellness data carries no measurements; keep it missing.
            records.append(record | dict.fromkeys(DAILY_SUMMARY_COLUMNS))
            continue
        record |= {
            "rhr_bpm": _get(item, "heartRate", "restingValue"),
            "hr_min_bpm": _get(item, "heartRate", "minValue"),
            "hr_max_bpm": _get(item, "heartRate", "maxValue"),
            "stress_avg": _get(item, "stress", "avgLevel"),
            "stress_max": _get(item, "stress", "maxLevel"),
            "body_battery_min": _get(item, "bodyBattery", "minValue"),
            "body_battery_max": _get(item, "bodyBattery", "maxValue"),
            "body_battery_charged": _get(item, "bodyBattery", "chargedValue"),
            "body_battery_drained": _get(item, "bodyBattery", "drainedValue"),
            "intensity_moderate_min": _get(item, "intensityMinutes", "moderate"),
            "intensity_vigorous_min": _get(item, "intensityMinutes", "vigorous"),
            "steps": _get(item, "movement", "steps", "value"),
            "calories_total_kcal": _get(item, "calories", "burnedTotal"),
            "calories_active_kcal": _get(item, "calories", "burnedActive"),
            "calories_resting_kcal": _get(item, "calories", "burnedResting"),
            "respiration_avg_brpm": _get(item, "respiration", "avgValue"),
            "spo2_avg_pct": _get(item, "pulseOx", "avgValue"),
        }
        records.append(record)
    return records


def parse_sleep(payload: Any) -> list[dict]:
    """List of DailySleepDTO → one record per calendarDate with measured sleep."""
    records = []
    for item in payload if isinstance(payload, list) else []:
        calendar_date = item.get("calendarDate")
        sleep_s = _positive_or_none(item.get("sleepTimeSeconds"))
        if not calendar_date or sleep_s is None:
            continue
        records.append(
            {
                "calendar_date": calendar_date,
                "sleep_s": sleep_s,
                "nap_s": item.get("napTimeSeconds"),
                "sleep_deep_s": item.get("deepSleepSeconds"),
                "sleep_light_s": item.get("lightSleepSeconds"),
                "sleep_rem_s": item.get("remSleepSeconds"),
                "sleep_awake_s": item.get("awakeSleepSeconds"),
                "sleep_awake_count": item.get("awakeCount"),
                "sleep_start_utc": parse_timestamp_utc(item.get("sleepStartTimestampGMT")),
                "sleep_end_utc": parse_timestamp_utc(item.get("sleepEndTimestampGMT")),
                "sleep_avg_hr_bpm": item.get("avgHeartRate"),
                "sleep_avg_stress": item.get("avgSleepStress"),
                "sleep_avg_respiration_brpm": item.get("averageRespirationValue"),
                "sleep_window_confirmed": item.get("sleepWindowConfirmed"),
            }
        )
    return records


def parse_hrv(payload: Any) -> list[dict]:
    """HrvDailySummaryDTO → one record per calendarDate."""
    records = []
    for item in _get(payload, "hrvSummaries") or []:
        calendar_date = item.get("calendarDate")
        if not calendar_date:
            continue
        records.append(
            {
                "calendar_date": calendar_date,
                "hrv_last_night_avg": item.get("lastNightAvg"),
                "hrv_last_night_5min_high": item.get("lastNight5MinHigh"),
                "hrv_weekly_avg": item.get("weeklyAvg"),
                "hrv_status": item.get("status"),
                "hrv_baseline_low_upper": _get(item, "baseline", "lowUpper"),
                "hrv_baseline_balanced_low": _get(item, "baseline", "balancedLow"),
                "hrv_baseline_balanced_upper": _get(item, "baseline", "balancedUpper"),
            }
        )
    return records


def _parse_garmin_datetime(value: Any) -> datetime | None:
    """Activity times are 'yyyy-MM-dd HH:mm:ss' without an offset suffix."""
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def parse_activities(payload: Any) -> list[dict]:
    """List of SummarizedActivityDTO → one record per activityId."""
    records = []
    for item in payload if isinstance(payload, list) else []:
        activity_id = item.get("activityId")
        if activity_id is None:
            continue
        start_gmt = _parse_garmin_datetime(item.get("startTimeGMT"))
        start_local = _parse_garmin_datetime(item.get("startTimeLocal"))
        end_gmt = _parse_garmin_datetime(item.get("endTimeGMT"))
        start_utc = start_gmt.replace(tzinfo=UTC) if start_gmt else None
        offset = None
        if start_gmt and start_local:
            offset = round((start_local - start_gmt).total_seconds() / 60)
        records.append(
            {
                "activity_id": activity_id,
                "activity_type": _get(item, "activityType", "typeKey"),
                "start_utc": start_utc,
                "start_local": start_local,
                "utc_offset_min": offset,
                "end_utc": end_gmt.replace(tzinfo=UTC) if end_gmt else None,
                "duration_s": item.get("duration"),
                "moving_duration_s": item.get("movingDuration"),
                "distance_m": item.get("distance"),
                "elevation_gain_m": item.get("elevationGain"),
                "avg_hr_bpm": item.get("averageHR"),
                "max_hr_bpm": item.get("maxHR"),
                "garmin_training_load": item.get("activityTrainingLoad"),
                "calories_kcal": item.get("calories"),
            }
        )
    return records


# From the activity details endpoint (ActivitySummaryDTO). The spec does not document the
# self-evaluation scales; raw values are kept, plus conversions verified on real data
# (2026-10-30, see docs/data_dictionary.md). perceivedWorkoutEffort stays raw (never seen set).
ACTIVITY_DETAIL_COLUMNS = {
    "has_details": "boolean",
    "self_eval_rpe_raw": "Int64",
    "self_eval_feel_raw": "Int64",
    "watch_rpe": "Int64",
    "watch_feel": "Int64",
    "perceived_effort_raw": "Int64",
    "aerobic_training_effect": "float64",
    "anaerobic_training_effect": "float64",
    "strength_total_sets": "Int64",
    "strength_active_sets": "Int64",
    "manual_activity": "boolean",
    "parent_activity_id": "Int64",
}


# Watch RPE 1-10 is stored as 10x; feel's five levels (very weak .. very strong) as 0..100 in
# steps of 25. Values off these grids are left unconverted (and flagged by validation).
RPE_RAW_STEP, FEEL_RAW_STEP = 10, 25


def watch_rpe(raw: Any) -> int | None:
    """RPE 1-10 from `directWorkoutRpe` (10..100)."""
    if isinstance(raw, int) and 10 <= raw <= 100 and raw % RPE_RAW_STEP == 0:
        return raw // RPE_RAW_STEP
    return None


def watch_feel(raw: Any) -> int | None:
    """Feel 1 (very weak) .. 5 (very strong) from `directWorkoutFeel` (0..100)."""
    if isinstance(raw, int) and 0 <= raw <= 100 and raw % FEEL_RAW_STEP == 0:
        return raw // FEEL_RAW_STEP + 1
    return None


def parse_activity_details(payload: Any) -> list[dict]:
    """ActivitySummaryDTO → one record (a list, like the other parsers)."""
    activity_id = _get(payload, "activityId")
    if activity_id is None:
        return []
    summary = _get(payload, "summaryDTO") or {}
    return [
        {
            "activity_id": activity_id,
            "has_details": True,
            "self_eval_rpe_raw": summary.get("directWorkoutRpe"),
            "self_eval_feel_raw": summary.get("directWorkoutFeel"),
            "watch_rpe": watch_rpe(summary.get("directWorkoutRpe")),
            "watch_feel": watch_feel(summary.get("directWorkoutFeel")),
            "perceived_effort_raw": summary.get("perceivedWorkoutEffort"),
            "aerobic_training_effect": summary.get("trainingEffect"),
            "anaerobic_training_effect": summary.get("anaerobicTrainingEffect"),
            "strength_total_sets": summary.get("totalSets"),
            "strength_active_sets": summary.get("activeSets"),
            "manual_activity": _get(payload, "metadataDTO", "manualActivity"),
            "parent_activity_id": payload.get("parentId"),
        }
    ]


WEIGHT_COLUMNS = {
    "calendar_date": "string",
    "measured_utc": "datetime64[us, UTC]",
    "weight_kg": "float64",
    "body_fat_pct": "float64",
}


def parse_weight(payload: Any) -> list[dict]:
    """List of DateWeightDTO → one record per weigh-in.

    The spec documents `weight` in kilograms, but the real API returns grams: verified
    2026-10-31 on 66 weigh-ins (all ~10^4; ÷ 1000 agrees with MacroFactor on the 47 shared
    dates, median difference 0.5 kg). `bodyFat` was never set, so its unit is unverified."""
    records = []
    for item in payload if isinstance(payload, list) else []:
        calendar_date = item.get("calendarDate")
        weight = _positive_or_none(item.get("weight"))
        if not calendar_date or weight is None:
            continue
        records.append(
            {
                "calendar_date": calendar_date,
                "measured_utc": parse_timestamp_utc(item.get("timestampGMT")),
                "weight_kg": weight / 1000,  # grams in practice (see docstring)
                "body_fat_pct": _positive_or_none(item.get("bodyFat")),
            }
        )
    return records


# The workouts done during an activity (`activity/{activityId}/workouts`, ActivityWorkoutDTO),
# for M9: the name tells whether the referee's generic workout ("Easy (HR cap)") was run in
# place of Garmin's. The planned steps stay in the raw store. `workout_phrase` is kept as Garmin
# sends it ("identifier for the adaptive coaching message"); no rule reads it.
ACTIVITY_WORKOUT_COLUMNS = {
    "activity_id": "Int64",
    "workout_index": "Int64",
    "workout_name": "string",
    "sport": "string",
    "workout_phrase": "string",
}


def parse_activity_workouts(payload: Any, activity_id: int) -> list[dict]:
    """List of ActivityWorkoutDTO → one record per workout. The response carries no activity
    id, so it comes from the request. An empty list (or body) means no workout was followed."""
    records = []
    for number, item in enumerate(payload if isinstance(payload, list) else []):
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        records.append(
            {
                "activity_id": activity_id,
                "workout_index": index if isinstance(index, int) else number,
                "workout_name": item.get("workoutName"),
                "sport": item.get("sport"),
                "workout_phrase": item.get("workoutPhrase"),
            }
        )
    return records
