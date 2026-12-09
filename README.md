# Bengaluru ride-demand command center

The dashboard shows observed and forecast ride demand across Bengaluru's 52
project zones. The Kafka operations page shows how each five-minute ride window
becomes a 15-minute forecast and a dispatch advisory.

## What changed

```text
Historical ride CSV -> Kafka ride_requests -> streaming service
  -> LangGraph six-agent cycle: Data Guard -> Demand State -> Forecast Planner
     -> Dispatch Advisor -> Performance Learner -> Coordinator
  -> PostgreSQL shared state/outbox -> Kafka predictions -> streaming API -> Next.js
```

| Module | Role |
| --- | --- |
| `demand_agents/data_guard.py` | Rejects invalid, unknown-zone, and duplicate ride records. |
| `demand_agents/demand_state.py` | Updates five-minute zone counts and builds lag, weather, and event features. |
| `demand_agents/forecast_planner.py` | Runs the contextual Random Forest. LangGraph selects the labeled persistence baseline if the model is missing or fails. |
| `demand_agents/dispatch_advisor.py` | Ranks zones by forecast demand above their recent rate. Recommendations are advisory. |
| `demand_agents/performance_learner.py` | Calculates MAE and RMSE once the next three five-minute windows have closed. |
| `demand_agents/coordinator.py` | Coordinates the graph, tracks agent routes, and requests operator review after repeated fallbacks or high errors. |
| `demand_agents/agent_registry.py` | Describes the six roles, AIMA categories, and each role's tool allowlist. |
| `demand_agents/coordinator_agent.py` | Produces a factual operator brief with optional local Ollama/Qwen3; uses a deterministic brief when disabled or unavailable. |
| `demand_agents/postgres_memory.py` | Persists ride/quarantine records, zone windows, forecasts, errors, briefs, agent state, and a prediction outbox. |

The streaming service loads `RandomForest_contextual.joblib` and uses the same
feature builder as the offline pipeline. PostgreSQL restores demand history,
deduplication state, metrics, and pending forecasts across service restarts.
The database outbox provides at-least-once publication; it does not claim
exactly-once delivery. Dispatch recommendations are advisory. A repeated
high-error signal requests model retraining for operator review; it does not
silently retrain the production model.

## Run locally

Start Kafka and PostgreSQL first:

```powershell
docker compose up -d kafka postgres
```

Install dependencies if needed with:

```powershell
python -m pip install -r requirements-streaming.txt
npm ci
```

Then start the streaming service in one terminal:

```powershell
$env:KAFKA_BROKER = 'localhost:9094'
$env:POSTGRES_DSN = 'postgresql://rideheli@localhost:5432/rideheli'
python streaming_service.py
```

Start Next.js in a second terminal:

```powershell
$env:STREAMING_STATE_URL = 'http://127.0.0.1:8000/state'
npm run dev
```

Replay a small sample from a third terminal before increasing the limit:

```powershell
$env:KAFKA_BROKER = 'localhost:9094'
python kafka_ride_producer.py --limit 500 --speedup 0
```

See [demo setup](DEMO_SETUP.md) for the bounded Docker workflow, repeat-run
reset instructions, optional local Ollama coordinator, and service monitoring.
For a detailed, step-by-step explanation of the agents and shared memory, read
[the Agentic AI guide](docs/AGENTIC_AI_GUIDE.md).

## Handoff checks

- With the trained model present, the Kafka console should report
  `RandomForest_contextual` and show the forecast count increasing. The
  browser reads the streaming state at `/api/streaming/state`.
- Let at least four consecutive five-minute event-time windows close. The fourth
  window can score the first forecast. Check the evaluation and its
  `forecast_origin` in `agentCycle.evaluation`. A short replay that covers
  fewer windows needs more input records.
- For the fallback check, start a separate replay without a model mounted.
  Look for `persistence_baseline` on predictions and `operator_review` in the
  graph route after repeated fallbacks.
- The service buffers events until the event-time watermark or replay idle flush.
  PostgreSQL restores the latest agent history and pending evaluation on
  restart. Use `docker compose down -v` when you intentionally want to replay
  the same historical data from a clean state.

The base Kafka/model path was verified earlier with bounded synthetic replays.
Run the focused agent tests below for the persistent-state and graph changes.
A full Kafka/PostgreSQL replay was not verified on this update unless those
services are available on the current machine.

## Offline check without Kafka

With the Python dependencies already installed, save these four lines as
`windows.jsonl`.

```jsonl
{"window_end":"2025-01-01T09:05:00+05:30","events":[{"ride_id":"demo-1","pickup_zone_id":"Z01","event_time":"2025-01-01T09:03:00+05:30"}]}
{"window_end":"2025-01-01T09:10:00+05:30","events":[]}
{"window_end":"2025-01-01T09:15:00+05:30","events":[]}
{"window_end":"2025-01-01T09:20:00+05:30","events":[]}
```

```powershell
python -m unittest discover -s tests
python -m demand_agents windows.jsonl --baseline
# Optional: use the trained artifact instead of the baseline.
python -m demand_agents windows.jsonl --model ml_results/models/RandomForest_contextual.joblib
```

Each output line is one cycle. The fourth line evaluates the 09:05 forecast
against the observed demand through 09:20.
