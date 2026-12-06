"""Flatten decoded FIT activity files into table rows.

Field names and units follow the SDK's FIT profile. Scale and offset are applied by the
decoder, and fields holding FIT's "invalid" value are left out, so they become None here.
Position (latitude/longitude) is deliberately not extracted: it stays in the raw file only.
"""

from __future__ import annotations

from typing import Any

from garmin_fit_sdk import Profile

from coach.ingest.fit_files.decode import FitActivity

FILE_COLUMNS = {
    "fit_sha256": "string",
    "origin": "string",  # "api" (downloaded) or "local" (imported)
    "activity_id": "Int64",
    "serial_number": "Int64",
    "time_created_utc": "datetime64[us, UTC]",
    "manufacturer": "string",
    "product": "string",
    "sport": "string",
    "sub_sport": "string",
    "start_utc": "datetime64[us, UTC]",
    "records": "Int64",
    "laps": "Int64",
    "sets": "Int64",
    "decode_errors": "Int64",
}
RECORD_COLUMNS = {
    "activity_id": "Int64",
    "fit_sha256": "string",
    "time_utc": "datetime64[us, UTC]",
    "heart_rate_bpm": "Int64",
    "speed_m_s": "float64",
    "cadence_rpm": "Int64",
    "power_w": "Int64",
    "altitude_m": "float64",
    "distance_m": "float64",
    "temperature_c": "Int64",
}
LAP_COLUMNS = {
    "activity_id": "Int64",
    "fit_sha256": "string",
    "lap_index": "Int64",
    "start_utc": "datetime64[us, UTC]",
    "end_utc": "datetime64[us, UTC]",
    "elapsed_s": "float64",
    "timer_s": "float64",
    "distance_m": "float64",
    "avg_hr_bpm": "Int64",
    "max_hr_bpm": "Int64",
    "avg_speed_m_s": "float64",
    "max_speed_m_s": "float64",
    "ascent_m": "Int64",
    "descent_m": "Int64",
    "avg_power_w": "Int64",
    "avg_cadence_rpm": "Int64",
    "calories_kcal": "Int64",
}
SET_COLUMNS = {
    "activity_id": "Int64",
    "fit_sha256": "string",
    "set_index": "Int64",
    "start_utc": "datetime64[us, UTC]",
    "duration_s": "float64",
    "set_type": "string",  # "active" or "rest"
    "repetitions": "Int64",
    "weight_kg": "float64",
    "exercise_category": "string",
    "exercise_name": "string",
    "exercise_subtype_code": "Int64",
}


def _first(value: Any) -> Any:
    """Array fields (e.g. set categories) decode to a list, or a scalar when one-element."""
    if isinstance(value, list | tuple):
        return next((v for v in value if v is not None), None)
    return value


def _either(message: dict, enhanced: str, plain: str) -> Any:
    value = message.get(enhanced)
    return value if value is not None else message.get(plain)


def _exercise_name(category: Any, subtype: Any) -> str | None:
    """Name from the profile's `<category>_exercise_name` type, e.g. barbell_bench_press."""
    if not isinstance(category, str) or not isinstance(subtype, int):
        return None
    names = Profile["types"].get(f"{category}_exercise_name", {})
    return names.get(subtype)


def file_row(activity: FitActivity, origin: str, activity_id: int | None) -> dict:
    product = activity.file_id.get("garmin_product") or activity.file_id.get("product")
    session = activity.sessions[0] if activity.sessions else {}
    return {
        "fit_sha256": activity.sha256,
        "origin": origin,
        "activity_id": activity_id,
        "serial_number": activity.file_id.get("serial_number"),
        "time_created_utc": activity.file_id.get("time_created"),
        "manufacturer": _str(activity.file_id.get("manufacturer")),
        "product": _str(product),
        "sport": _str(session.get("sport")),
        "sub_sport": _str(session.get("sub_sport")),
        "start_utc": activity.start_utc,
        "records": len(activity.records),
        "laps": len(activity.laps),
        "sets": len(activity.sets),
        "decode_errors": activity.errors,
    }


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def record_rows(activity: FitActivity, activity_id: int | None) -> list[dict]:
    rows = []
    for m in activity.records:
        if m.get("timestamp") is None:
            continue
        rows.append(
            {
                "activity_id": activity_id,
                "fit_sha256": activity.sha256,
                "time_utc": m["timestamp"],
                "heart_rate_bpm": m.get("heart_rate"),
                "speed_m_s": _either(m, "enhanced_speed", "speed"),
                "cadence_rpm": m.get("cadence"),
                "power_w": m.get("power"),
                "altitude_m": _either(m, "enhanced_altitude", "altitude"),
                "distance_m": m.get("distance"),
                "temperature_c": m.get("temperature"),
            }
        )
    return rows


def lap_rows(activity: FitActivity, activity_id: int | None) -> list[dict]:
    rows = []
    for position, m in enumerate(activity.laps):
        rows.append(
            {
                "activity_id": activity_id,
                "fit_sha256": activity.sha256,
                "lap_index": m.get("message_index", position),
                "start_utc": m.get("start_time"),
                "end_utc": m.get("timestamp"),
                "elapsed_s": m.get("total_elapsed_time"),
                "timer_s": m.get("total_timer_time"),
                "distance_m": m.get("total_distance"),
                "avg_hr_bpm": m.get("avg_heart_rate"),
                "max_hr_bpm": m.get("max_heart_rate"),
                "avg_speed_m_s": _either(m, "enhanced_avg_speed", "avg_speed"),
                "max_speed_m_s": _either(m, "enhanced_max_speed", "max_speed"),
                "ascent_m": m.get("total_ascent"),
                "descent_m": m.get("total_descent"),
                "avg_power_w": m.get("avg_power"),
                "avg_cadence_rpm": m.get("avg_cadence"),
                "calories_kcal": m.get("total_calories"),
            }
        )
    return rows


def set_rows(activity: FitActivity, activity_id: int | None) -> list[dict]:
    rows = []
    for position, m in enumerate(activity.sets):
        category, subtype = _first(m.get("category")), _first(m.get("category_subtype"))
        rows.append(
            {
                "activity_id": activity_id,
                "fit_sha256": activity.sha256,
                "set_index": m.get("message_index", position),
                "start_utc": m.get("start_time"),
                "duration_s": m.get("duration"),
                "set_type": _str(m.get("set_type")),
                "repetitions": m.get("repetitions"),
                "weight_kg": m.get("weight"),
                "exercise_category": _str(category),
                "exercise_name": _exercise_name(category, subtype),
                "exercise_subtype_code": subtype if isinstance(subtype, int) else None,
            }
        )
    return rows
