import json
import math
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
ZONE_DATA_PATH = ROOT / "public" / "data" / "dashboard.json"
IST = timezone(timedelta(hours=5, minutes=30))


def load_zone_names() -> dict[str, str]:
    if not ZONE_DATA_PATH.exists():
        return {}
    payload = json.loads(ZONE_DATA_PATH.read_text(encoding="utf-8"))
    return {zone["id"]: zone["name"] for zone in payload.get("zones", [])}


ZONE_NAMES = load_zone_names()


def parse_event_time(value: str | None) -> datetime:
    if not value:
        return datetime.now(IST)
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=IST) if parsed.tzinfo is None else parsed


def window_start(value: datetime) -> datetime:
    value = value.astimezone(IST).replace(second=0, microsecond=0)
    return value.replace(minute=value.minute - value.minute % 5)


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def event_is_active(event: dict[str, Any]) -> bool:
    value = event.get("event_flag")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() not in {"", "0", "false", "none", "no", "nan"}


def normalize_context(event: dict[str, Any]) -> dict[str, Any]:
    active = event_is_active(event)
    return {
        "weather": event.get("weather") or "Clear",
        "rain_intensity": safe_float(event.get("rain_intensity")),
        "event_flag": active,
        "event_type": event.get("event_type") if active else "None",
        "event_phase": event.get("event_phase") if active else "None",
        "event_intensity": safe_float(event.get("event_intensity")) if active else 0,
    }


def feature_row(
    zone_id: str,
    timestamp: datetime,
    count: float,
    history: deque[float],
    context: dict[str, Any],
) -> dict[str, Any]:
    values = list(history)
    completed = values + [count]
    lag = lambda intervals: values[-intervals] if len(values) >= intervals else 0.0
    recent = completed[-3:]
    half_hour = completed[-6:]
    hour = completed[-12:]
    hour_number = timestamp.hour
    day_number = timestamp.weekday()
    return {
        "Hour": hour_number,
        "Day_Of_Week": day_number,
        "Is_Weekend": int(day_number >= 5),
        "Hour_Sin": math.sin(2 * math.pi * hour_number / 24),
        "Hour_Cos": math.cos(2 * math.pi * hour_number / 24),
        "DayOfWeek_Sin": math.sin(2 * math.pi * day_number / 7),
        "DayOfWeek_Cos": math.cos(2 * math.pi * day_number / 7),
        "Demand_Last_5min": count,
        "Demand_Lag_5min": lag(1),
        "Demand_Lag_10min": lag(2),
        "Demand_Lag_15min": lag(3),
        "Demand_Lag_30min": lag(6),
        "Demand_Lag_60min": lag(12),
        "Rolling_Mean_15min": sum(recent) / len(recent),
        "Rolling_Mean_30min": sum(half_hour) / len(half_hour),
        "Rolling_Mean_60min": sum(hour) / len(hour),
        "Zone_ID": zone_id,
        "Rain_Intensity": safe_float(context.get("rain_intensity")),
        "Event_Active": int(bool(context.get("event_flag"))),
        "Event_Impact": int(bool(context.get("event_flag"))),
        "Event_Intensity": int(safe_float(context.get("event_intensity"))),
        "Weather_Condition": context.get("weather") or "Clear",
        "Event_Type": context.get("event_type") or "None",
        "Event_Phase": context.get("event_phase") or "None",
    }
