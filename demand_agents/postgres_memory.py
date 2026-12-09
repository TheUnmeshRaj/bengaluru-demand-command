from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from demand_features import parse_event_time


class PostgresMemory:
    def __init__(self, dsn: str, zones: dict[str, str]):
        self.dsn = dsn
        self.zones = zones
        self.initialize()

    def initialize(self) -> None:
        with psycopg.connect(self.dsn) as connection:
            statements = (
                "CREATE SCHEMA IF NOT EXISTS rides",
                "CREATE SCHEMA IF NOT EXISTS features",
                "CREATE SCHEMA IF NOT EXISTS predictions",
                "CREATE SCHEMA IF NOT EXISTS metrics",
                "CREATE SCHEMA IF NOT EXISTS ops",
                """
                CREATE TABLE IF NOT EXISTS rides.events_clean (
                    ride_id TEXT PRIMARY KEY,
                    event_time TIMESTAMPTZ NOT NULL,
                    window_start TIMESTAMPTZ NOT NULL,
                    zone_id TEXT NOT NULL,
                    payload JSONB NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS rides.events_quarantine (
                    quarantine_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                    cycle_id TIMESTAMPTZ NOT NULL,
                    event_index INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    payload JSONB NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS features.zone_window (
                    window_start TIMESTAMPTZ NOT NULL,
                    zone_id TEXT NOT NULL,
                    observed_count INTEGER NOT NULL,
                    payload JSONB NOT NULL,
                    PRIMARY KEY (window_start, zone_id)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS predictions.zone_forecast (
                    cycle_id TIMESTAMPTZ NOT NULL,
                    zone_id TEXT NOT NULL,
                    predicted_demand DOUBLE PRECISION NOT NULL,
                    model TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    published BOOLEAN NOT NULL DEFAULT FALSE,
                    PRIMARY KEY (cycle_id, zone_id)
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS zone_forecast_outbox_idx
                    ON predictions.zone_forecast (cycle_id)
                    WHERE published = FALSE
                """,
                """
                CREATE TABLE IF NOT EXISTS metrics.forecast_error (
                    cycle_id TIMESTAMPTZ PRIMARY KEY,
                    forecast_origin TIMESTAMPTZ NOT NULL,
                    model TEXT NOT NULL,
                    mae DOUBLE PRECISION NOT NULL,
                    rmse DOUBLE PRECISION NOT NULL,
                    payload JSONB NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS ops.briefs (
                    cycle_id TIMESTAMPTZ PRIMARY KEY,
                    brief TEXT NOT NULL,
                    route JSONB NOT NULL,
                    advisories JSONB NOT NULL,
                    escalations JSONB NOT NULL,
                    payload JSONB NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS ops.agent_state (
                    state_key TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                );
                """,
            )
            for statement in statements:
                connection.execute(statement)

    def load(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        with psycopg.connect(self.dsn) as connection:
            memory_row = connection.execute(
                "SELECT payload FROM ops.agent_state WHERE state_key = 'coordinator'"
            ).fetchone()
            cycle_row = connection.execute(
                "SELECT payload FROM ops.briefs ORDER BY cycle_id DESC LIMIT 1"
            ).fetchone()
            payload = memory_row[0] if memory_row else {}
            return (
                payload.get("coordinator", {}),
                payload.get("runtime", {}),
                cycle_row[0] if cycle_row else None,
            )

    def save_cycle(
        self,
        cycle: dict[str, Any],
        coordinator_state: dict[str, Any],
        runtime_state: dict[str, Any],
    ) -> bool:
        cycle_time = datetime.fromisoformat(cycle["cycle_id"])
        window_start = datetime.fromisoformat(cycle["observed_from"])
        stored_cycle = {
            key: value
            for key, value in cycle.items()
            if key not in {"accepted_events", "features"}
        }
        stored_cycle["rejected"] = [
            {"index": item["index"], "reason": item["reason"]}
            for item in cycle["rejected"]
        ]
        with psycopg.connect(self.dsn) as connection:
            inserted = connection.execute(
                """
                INSERT INTO ops.briefs
                    (cycle_id, brief, route, advisories, escalations, payload)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (cycle_id) DO NOTHING
                RETURNING cycle_id
                """,
                (
                    cycle_time,
                    cycle["brief"],
                    Jsonb(cycle["route"]),
                    Jsonb(cycle["advisories"]),
                    Jsonb(cycle["escalations"]),
                    Jsonb(stored_cycle),
                ),
            ).fetchone()
            if not inserted:
                return False

            for event in cycle["accepted_events"]:
                connection.execute(
                    """
                    INSERT INTO rides.events_clean
                        (ride_id, event_time, window_start, zone_id, payload)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (ride_id) DO NOTHING
                    """,
                    (
                        event["ride_id"],
                        parse_event_time(event["event_time"]),
                        window_start,
                        event["pickup_zone_id"],
                        Jsonb(event),
                    ),
                )

            for rejected in cycle["rejected"]:
                connection.execute(
                    """
                    INSERT INTO rides.events_quarantine
                        (cycle_id, event_index, reason, payload)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        cycle_time,
                        rejected["index"],
                        rejected["reason"],
                        Jsonb(rejected.get("event")),
                    ),
                )

            for row in cycle["features"]:
                zone_id = row["Zone_ID"]
                connection.execute(
                    """
                    INSERT INTO features.zone_window
                        (window_start, zone_id, observed_count, payload)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (window_start, zone_id) DO NOTHING
                    """,
                    (
                        window_start,
                        zone_id,
                        cycle["observed_counts"][zone_id],
                        Jsonb(row),
                    ),
                )

            for zone_id, forecast in cycle["forecasts"].items():
                context = cycle["zone_context"][zone_id]
                event = {
                    "schema_version": 1,
                    "prediction_time": cycle["cycle_id"],
                    "prediction_horizon_minutes": 15,
                    "zone_id": zone_id,
                    "zone": self.zones[zone_id],
                    "predicted_demand": forecast,
                    "demand_last_5min": cycle["observed_counts"][zone_id],
                    "model": cycle["forecast_model"],
                    "context": context,
                }
                connection.execute(
                    """
                    INSERT INTO predictions.zone_forecast
                        (cycle_id, zone_id, predicted_demand, model, payload)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (cycle_id, zone_id) DO NOTHING
                    """,
                    (
                        cycle_time,
                        zone_id,
                        forecast,
                        cycle["forecast_model"],
                        Jsonb(event),
                    ),
                )

            evaluation = cycle["evaluation"]
            if evaluation:
                connection.execute(
                    """
                    INSERT INTO metrics.forecast_error
                        (cycle_id, forecast_origin, model, mae, rmse, payload)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (cycle_id) DO NOTHING
                    """,
                    (
                        cycle_time,
                        datetime.fromisoformat(evaluation["forecast_origin"]),
                        evaluation["model"],
                        evaluation["mae"],
                        evaluation["rmse"],
                        Jsonb(evaluation),
                    ),
                )

            connection.execute(
                """
                INSERT INTO ops.agent_state (state_key, payload)
                VALUES ('coordinator', %s)
                ON CONFLICT (state_key) DO UPDATE
                SET payload = EXCLUDED.payload, updated_at = now()
                """,
                (Jsonb({
                    "coordinator": coordinator_state,
                    "runtime": runtime_state,
                }),),
            )
        return True

    def save_quarantine(
        self,
        cycle_id: datetime,
        event_index: int,
        reason: str,
        payload: Any,
    ) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO rides.events_quarantine
                    (cycle_id, event_index, reason, payload)
                VALUES (%s, %s, %s, %s)
                """,
                (cycle_id, event_index, reason, Jsonb(payload)),
            )

    def pending_cycles(self) -> list[dict[str, Any]]:
        with psycopg.connect(self.dsn) as connection:
            rows = connection.execute(
                """
                SELECT b.payload
                FROM ops.briefs b
                WHERE EXISTS (
                    SELECT 1 FROM predictions.zone_forecast p
                    WHERE p.cycle_id = b.cycle_id AND p.published = FALSE
                )
                ORDER BY b.cycle_id
                """
            ).fetchall()
            return [row[0] for row in rows]

    def mark_published(self, cycle_id: str) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                UPDATE predictions.zone_forecast
                SET published = TRUE
                WHERE cycle_id = %s
                """,
                (datetime.fromisoformat(cycle_id),),
            )

    def save_runtime(self, coordinator_state: dict[str, Any], runtime_state: dict[str, Any]) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO ops.agent_state (state_key, payload)
                VALUES ('coordinator', %s)
                ON CONFLICT (state_key) DO UPDATE
                SET payload = EXCLUDED.payload, updated_at = now()
                """,
                (Jsonb({
                    "coordinator": coordinator_state,
                    "runtime": runtime_state,
                }),),
            )
