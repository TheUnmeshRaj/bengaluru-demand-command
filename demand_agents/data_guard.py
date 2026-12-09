from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

from demand_features import parse_event_time


def event_timestamp(event: object) -> datetime | None:
    if not isinstance(event, Mapping):
        return None
    value = event.get("event_time")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return parse_event_time(value)
    except ValueError:
        return None


def validate_events(
    events: Iterable[object],
    window_end: datetime,
    zones: Mapping[str, str],
    seen_ids: Mapping[str, None],
) -> tuple[list[tuple[datetime, Mapping]], list[dict]]:
    start = window_end - timedelta(minutes=5)
    accepted = []
    rejected = []
    current_ids = set()
    for index, event in enumerate(events):
        if not isinstance(event, Mapping):
            rejected.append({"index": index, "reason": "invalid_record"})
            continue
        ride_id = event.get("ride_id")
        zone_id = event.get("pickup_zone_id")
        reason = None
        timestamp = event_timestamp(event)
        if timestamp is None:
            reason = "invalid_timestamp"
        elif not start <= timestamp < window_end:
            reason = "outside_window"
        elif not isinstance(zone_id, str) or zone_id not in zones:
            reason = "unknown_zone"
        elif not isinstance(ride_id, str) or not ride_id.strip():
            reason = "missing_ride_id"
        elif ride_id in seen_ids or ride_id in current_ids:
            reason = "duplicate_ride"

        if reason:
            rejected.append({"index": index, "reason": reason, "event": event})
        else:
            current_ids.add(ride_id)
            accepted.append((timestamp, event))
    return accepted, rejected
