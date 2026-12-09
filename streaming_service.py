"""Live Kafka aggregation, prediction, publication, and dashboard state API.

Run from the project root:
    python -m pip install -r requirements-streaming.txt
    python streaming_service.py

The service consumes ride_requests, closes five-minute zone windows, predicts
Target_Next_15min with the trained contextual model, and publishes predictions
to the predictions topic. It intentionally does not fabricate a live state
when Kafka is unavailable: the API reports a waiting status instead.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import joblib
from confluent_kafka import Consumer, KafkaError, KafkaException, Producer
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from demand_agents.coordinator import Coordinator
from demand_agents.postgres_memory import PostgresMemory
from demand_agents.data_guard import event_timestamp
from demand_agents.performance_learner import WINDOW
from demand_features import IST, ZONE_NAMES, window_start

ROOT = Path(__file__).resolve().parent
BROKER = os.getenv("KAFKA_BROKER", "localhost:9092")
INPUT_TOPIC = os.getenv("KAFKA_INPUT_TOPIC", "ride_requests")
OUTPUT_TOPIC = os.getenv("KAFKA_OUTPUT_TOPIC", "predictions")
LOG_TOPIC = os.getenv("KAFKA_LOG_TOPIC", "pipeline_logs")
GROUP_ID = os.getenv("KAFKA_GROUP_ID", "bengaluru-demand-predictor")
LOG_GROUP_ID = os.getenv("KAFKA_LOG_GROUP_ID", "bengaluru-dashboard-log-reader")
IDLE_FLUSH_SECONDS = float(os.getenv("STREAM_IDLE_FLUSH_SECONDS", "3"))
ALLOWED_LATENESS_MINUTES = float(os.getenv("STREAM_ALLOWED_LATENESS_MINUTES", "15"))
POSTGRES_DSN = os.getenv(
    "POSTGRES_DSN",
    "postgresql://rideheli:rideheli@postgres:5432/rideheli",
)
MODEL_PATH = ROOT / "ml_results" / "models" / "RandomForest_contextual.joblib"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("bengaluru-stream")

app = FastAPI(title="Bengaluru demand streaming service")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

state_lock = threading.Lock()
state: dict[str, Any] = {
    "status": "starting",
    "broker": BROKER,
    "inputTopic": INPUT_TOPIC,
    "outputTopic": OUTPUT_TOPIC,
    "window": "5 minutes",
    "horizon": "15 minutes",
    "predictor": None,
    "agentCycle": None,
    "rejected": 0,
    "delivery": "acks=all, idempotence enabled",
    "lastWindow": None,
    "consumed": 0,
    "published": 0,
    "errors": 0,
    "duplicates": 0,
    "lateEvents": 0,
    "logs": deque(maxlen=30),
    "zones": {},
}


def apply_cycle_state(cycle: dict[str, Any]) -> dict[str, Any]:
    timestamp = datetime.fromisoformat(cycle["cycle_id"])
    model_name = cycle["forecast_model"]
    zones = {}
    for zone_id, value in cycle["forecasts"].items():
        count = cycle["observed_counts"][zone_id]
        name = ZONE_NAMES[zone_id]
        zones[zone_id] = {
            "id": zone_id,
            "name": name,
            "average15": value,
            "total": value,
            "rows": 1,
            "latest": {
                "timestamp": timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                "demandLast5": count,
                "prediction15": value,
                "hour": timestamp.hour,
                **cycle["zone_context"][zone_id],
            },
        }
    with state_lock:
        state["zones"] = zones
        state["lastWindow"] = timestamp.strftime("%Y-%m-%d %H:%M:%S")
        state["predictor"] = model_name
        state["agentCycle"] = {
            key: cycle[key]
            for key in (
                "cycle_id",
                "brief",
                "route",
                "advisories",
                "evaluation",
                "escalations",
                "degraded",
                "coordinator_mode",
                "agent_registry",
            )
        }
    return zones


def publish_cycle(
    producer: Producer,
    memory: PostgresMemory,
    coordinator: Coordinator,
    cycle: dict[str, Any],
) -> None:
    errors = []

    def on_delivery(error, _message):
        if error is not None:
            errors.append(str(error))

    for zone_id, value in cycle["forecasts"].items():
        event = {
            "schema_version": 1,
            "prediction_time": cycle["cycle_id"],
            "prediction_horizon_minutes": 15,
            "zone_id": zone_id,
            "zone": ZONE_NAMES[zone_id],
            "predicted_demand": value,
            "demand_last_5min": cycle["observed_counts"][zone_id],
            "model": cycle["forecast_model"],
        }
        producer.produce(
            OUTPUT_TOPIC,
            key=zone_id.encode(),
            value=json.dumps(event).encode(),
            on_delivery=on_delivery,
        )
    if producer.flush(10) or errors:
        raise RuntimeError(f"Prediction delivery failed: {errors or 'flush timed out'}")

    memory.mark_published(cycle["cycle_id"])
    apply_cycle_state(cycle)
    with state_lock:
        state["published"] += len(cycle["forecasts"])
        runtime = {
            key: state[key]
            for key in ("consumed", "published", "errors", "rejected", "duplicates", "lateEvents")
        }
    memory.save_runtime(coordinator.snapshot(), runtime)
    if cycle["forecasts"]:
        append_log("PRED", f"Forecast published · {cycle['forecast_model']} · 15 min · {len(cycle['forecasts'])} zones")
    if cycle["degraded"]:
        append_log("WARN", f"Primary model unavailable for {cycle['cycle_id']}")
    for message in cycle["escalations"]:
        append_log("WARN", message)


def append_log(level: str, message: str) -> None:
    with state_lock:
        state["logs"].appendleft({
            "time": datetime.now(IST).strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        })


def log_consumer_loop() -> None:
    consumer = Consumer({
        "bootstrap.servers": BROKER,
        "group.id": LOG_GROUP_ID,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": True,
    })
    consumer.subscribe([LOG_TOPIC])
    append_log("INFO", f"Log reader subscribed to {LOG_TOPIC}")
    try:
        while True:
            message = consumer.poll(1.0)
            if message is None or message.error():
                continue
            payload = json.loads(message.value().decode("utf-8"))
            append_log(payload.get("level", "INFO"), payload.get("message", "Kafka event received"))
    except Exception:
        logger.exception("Kafka log consumer stopped")
    finally:
        consumer.close()


def consume_loop() -> None:
    consumer = Consumer({
        "bootstrap.servers": BROKER,
        "group.id": GROUP_ID,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
    })
    producer = Producer({
        "bootstrap.servers": BROKER,
        "enable.idempotence": True,
        "acks": "all",
        "client.id": "bengaluru-demand-predictor",
    })
    windows: dict[datetime, list[dict]] = defaultdict(list)
    max_event_time: datetime | None = None
    last_message_at = datetime.now(IST)
    finalized_window: datetime | None = None
    uncommitted = False

    def finalize_ready_windows(force: bool = False) -> None:
        nonlocal finalized_window
        if not windows or max_event_time is None:
            return
        watermark = max_event_time - timedelta(minutes=ALLOWED_LATENESS_MINUTES)
        last_ready = max(windows) if force else min(max(windows), window_start(watermark) - WINDOW)
        current = min(windows) if finalized_window is None else finalized_window + WINDOW
        while current <= last_ready:
            if coordinator.last_window_end and current + WINDOW <= coordinator.last_window_end:
                windows.pop(current, None)
                finalized_window = current
                current += WINDOW
                continue
            cycle = coordinator.run_cycle(current + WINDOW, windows.get(current, []))
            with state_lock:
                state["rejected"] += len(cycle["rejected"])
                state["duplicates"] += sum(
                    item["reason"] == "duplicate_ride"
                    for item in cycle["rejected"]
                )
                runtime = {
                    key: state[key]
                    for key in ("consumed", "published", "errors", "rejected", "duplicates", "lateEvents")
                }
            if memory.save_cycle(cycle, coordinator.snapshot(), runtime):
                publish_cycle(producer, memory, coordinator, cycle)
            windows.pop(current, None)
            finalized_window = current
            current += WINDOW

    try:
        try:
            model = joblib.load(MODEL_PATH)
        except Exception:
            logger.exception("Unable to load %s. Starting with the persistence fallback.", MODEL_PATH)
            model = None
        coordinator = Coordinator(model)
        memory = PostgresMemory(POSTGRES_DSN, ZONE_NAMES)
        coordinator_state, runtime_state, latest_cycle = memory.load()
        coordinator.restore(coordinator_state)
        if runtime_state:
            with state_lock:
                state.update(runtime_state)
        if latest_cycle:
            apply_cycle_state(latest_cycle)
        finalized_window = (
            coordinator.last_window_end - WINDOW
            if coordinator.last_window_end
            else None
        )
        for pending_cycle in memory.pending_cycles():
            publish_cycle(producer, memory, coordinator, pending_cycle)
        if latest_cycle:
            apply_cycle_state(latest_cycle)
        append_log("INFO", "PostgreSQL shared agent memory restored")
        consumer.subscribe([INPUT_TOPIC])
        append_log("INFO", f"Consumer subscribed to {INPUT_TOPIC}")
        while True:
            message = consumer.poll(1.0)
            if message is None:
                if uncommitted and (datetime.now(IST) - last_message_at).total_seconds() >= IDLE_FLUSH_SECONDS:
                    finalize_ready_windows(force=True)
                    consumer.commit(asynchronous=False)
                    uncommitted = False
                    with state_lock:
                        runtime = {
                            key: state[key]
                            for key in ("consumed", "published", "errors", "rejected", "duplicates", "lateEvents")
                        }
                    memory.save_runtime(coordinator.snapshot(), runtime)
                continue
            if message.error():
                if message.error().code() == KafkaError._PARTITION_EOF:
                    continue
                raise KafkaException(message.error())

            last_message_at = datetime.now(IST)
            uncommitted = True
            with state_lock:
                state["consumed"] += 1
                state["status"] = "connected"
            raw_value = message.value() or b"null"
            try:
                event = json.loads(raw_value)
            except (ValueError, UnicodeDecodeError):
                memory.save_quarantine(
                    datetime.now(IST),
                    -1,
                    "invalid_json",
                    {"raw_bytes_hex": raw_value.hex()},
                )
                with state_lock:
                    state["rejected"] += 1
                append_log("WARN", "Data Guard quarantined malformed JSON")
                continue
            timestamp = event_timestamp(event)
            if timestamp is None:
                memory.save_quarantine(datetime.now(IST), -1, "invalid_timestamp", event)
                with state_lock:
                    state["rejected"] += 1
                append_log("WARN", "Data Guard skipped a record without a usable event timestamp")
                continue
            current_window = window_start(timestamp)
            ride_id = event.get("ride_id") if isinstance(event, dict) else None
            if ride_id in coordinator.seen_ids:
                memory.save_quarantine(datetime.now(IST), -1, "duplicate_ride", event)
                with state_lock:
                    state["duplicates"] += 1
                append_log("WARN", f"Duplicate ride ignored · {ride_id}")
                continue
            if finalized_window is not None and current_window <= finalized_window:
                memory.save_quarantine(datetime.now(IST), -1, "late_event", event)
                with state_lock:
                    state["lateEvents"] += 1
                append_log("WARN", f"Late ride ignored · window={current_window.isoformat()}")
                continue
            windows[current_window].append(event)
            max_event_time = max(max_event_time, timestamp) if max_event_time is not None else timestamp
            finalize_ready_windows()
    except Exception:
        with state_lock:
            state["status"] = "error"
            state["errors"] += 1
        logger.exception("Kafka consumer stopped")
    finally:
        consumer.close()


@app.get("/health")
def health() -> dict[str, Any]:
    with state_lock:
        return {"status": state["status"], "broker": BROKER, "inputTopic": INPUT_TOPIC}


@app.get("/state")
def dashboard_state() -> dict[str, Any]:
    with state_lock:
        return {**state, "zones": list(state["zones"].values()), "logs": list(state["logs"])}


if __name__ == "__main__":
    import uvicorn

    threading.Thread(target=consume_loop, daemon=True).start()
    threading.Thread(target=log_consumer_loop, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("STREAMING_API_PORT", "8000")))
