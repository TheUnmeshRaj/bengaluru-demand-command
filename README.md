# Bengaluru ride-demand command center

The dashboard shows observed and forecast ride demand across Bengaluru's 52
project zones. The Kafka operations page shows how each five-minute ride window
becomes a 15-minute forecast and a dispatch advisory.

## What changed

```text
Historical ride CSV -> Kafka ride_requests -> streaming service
  -> LangGraph: validate -> build zone features -> forecast -> advise -> evaluate
  -> Kafka predictions + streaming state API -> Next.js /kafka
```

| Module | Role |
| --- | --- |
| `demand_agents/data_guard.py` | Rejects invalid, unknown-zone, and duplicate ride records. |
| `demand_agents/demand_state.py` | Updates five-minute zone counts and builds lag, weather, and event features. |
| `demand_agents/forecast_planner.py` | Runs the contextual Random Forest. LangGraph selects the labeled persistence baseline if the model is missing or fails. |
| `demand_agents/dispatch_advisor.py` | Ranks zones by forecast demand above their recent rate. Recommendations are advisory. |
| `demand_agents/performance_learner.py` | Calculates MAE and RMSE once the next three five-minute windows have closed. |
| `demand_agents/coordinator.py` | Runs the graph and sends repeated fallbacks or repeated high errors to operator review. |

The streaming service already calls the coordinator. The producer keeps the
historical ride time in `event_time` for windowing and uses the send time for
Kafka retention. The dashboard shows the latest graph route, forecast source,
advisories, evaluation, and review messages.

## Run against an existing Kafka broker

Run these commands from the checkout root on the teammate's machine. The
examples use PowerShell. Use the installed Python packages and Next.js
dependencies. If the machine needs them, install with
`python -m pip install -r requirements-streaming.txt` and `npm ci`.

1. Place the team's CSV at `rides_contextual_synthetic.csv` and its trusted
   model at `ml_results/models/RandomForest_contextual.joblib`. The CSV path can
   also be set with `RIDE_DATASET_PATH`.
2. Start the streaming service in one terminal.

   ```powershell
   $env:KAFKA_BROKER = 'localhost:9094'
   python streaming_service.py
   ```

3. Start Next.js in another terminal. Open
   [the Kafka console](http://localhost:3000/kafka).

   ```powershell
   $env:STREAMING_STATE_URL = 'http://127.0.0.1:8000/state'
   npm run dev
   ```

4. Send a bounded CSV replay from a third terminal.

   ```powershell
   $env:KAFKA_BROKER = 'localhost:9094'
   python kafka_ride_producer.py --limit 100000 --speedup 3600 --max-sleep 0.02
   ```

Replace `localhost:9094` in both Kafka commands with the broker address that
your machine can reach. The defaults are `ride_requests`, `predictions`, and
`pipeline_logs`. For a clean run on a broker with prior demo data, use a fresh
input topic and log topic on **both** the producer and streaming service. Set
`KAFKA_INPUT_TOPIC` and `KAFKA_LOG_TOPIC` to those names, and set a fresh
`KAFKA_GROUP_ID`, `KAFKA_LOG_GROUP_ID`, and `KAFKA_OUTPUT_TOPIC` on the
streaming service. Create the topics first if broker auto-creation is disabled.

On a machine with Docker images already built, `docker compose up -d --no-build`
starts those images. Build the current images on a machine with sufficient
storage if they predate this change. See [demo setup](DEMO_SETUP.md) for the
existing Docker configuration.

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
  Restarting clears the agent's in-memory history and pending evaluations. Replay
  into fresh topics and a fresh consumer group to reproduce a complete run.

Verified with the project's CSV producer, a real Kafka broker, the streaming
service, and the running Next.js API. Synthetic replays published 312 forecasts
across six windows in each of the Random Forest and missing-model runs. The team
still needs to run the checks above with its trained model and full ride CSV.
The full Compose build was stopped when the test machine ran low on disk.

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
python -m demand_agents windows.jsonl --baseline
# Optional: use the trained artifact instead of the baseline.
python -m demand_agents windows.jsonl --model ml_results/models/RandomForest_contextual.joblib
```

Each output line is one cycle. The fourth line evaluates the 09:05 forecast
against the observed demand through 09:20.
