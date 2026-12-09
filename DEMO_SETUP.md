# Ride-Heli: complete demo setup and implementation record

This file records the work completed for the Bengaluru real-time ride-demand
prediction demo.

## Project purpose

The project demonstrates zone-level ride-demand prediction for Bengaluru using
the supplied synthetic ride, weather, event, and machine-learning data.

The documented streaming flow is:

```text
rides_contextual_synthetic.csv
  -> Kafka ride_requests
  -> five-minute zone aggregation
  -> next-15-minute contextual prediction
  -> Kafka predictions
  -> streaming API
  -> Next.js driver dashboard
```

The five-minute value is the aggregation window. The forecast target is the
next 15 minutes, represented by three five-minute intervals.

## What has been built

### Dashboard

The Next.js dashboard provides:

- Ride-Heli branding
- Neo-brutalist visual styling with strong borders, shadows, color blocks, and
  large touch-friendly controls
- Responsive desktop and mobile layouts
- Demand command center overview
- Zone-level prediction register
- Hotspot ranking
- Driver-oriented planning view
- Alerts based on supplied event and weather data
- Evening peak and weekend guidance based on the project EDA
- Kannada text alongside simple English labels
- Live Kafka connection/offline status
- Dedicated Kafka operations page at `/kafka`

The interface does not use a canvas or mock map for the primary visualization.

### OpenStreetMap visualization

The map uses Leaflet with OpenStreetMap tiles:

```text
https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png
```

It includes:

- Zone hotspot circles
- Zone selection and popups
- Demand intensity visualization
- Browser geolocation marker labelled as the driver’s location
- Clearly labelled simulated driver markers
- Driver actions such as selecting a hotspot and showing recommendations
- Geocoded zone coordinates from the project data

### Driver workflow

The driver plan is designed to be simple and action-oriented:

- Shows the strongest predicted zones for the next 15 minutes
- Provides a short list of places to try
- Allows a driver to select a zone and view it on the map
- Shows the evening peak guidance of 17:00–21:00, highest around 19:00
- Shows weekend demand guidance
- Shows synthetic event signals when supplied event data indicates them
- Shows supplied weather and rain signals
- Recommends checking the app after each five-minute update

The supplied event file does not contain Diwali. Therefore the application does
not claim a Diwali alert as a project result.

### Kafka operations page

The dedicated `/kafka` page shows:

- Broker status
- Input topic: `ride_requests`
- Output topic: `predictions`
- Five-minute aggregation window
- Fifteen-minute prediction horizon
- Events consumed
- Predictions published
- Consumer errors
- Pipeline stages
- Live producer and consumer log messages
- Kafka broker address and pipeline activity

The page displays live API state rather than pretending that static values are
live Kafka activity.

## Backend services

### Kafka

- Image: `apache/kafka:3.9.0`
- Host broker address: `localhost:9094`
- Host-side Kafka tools: `localhost:9094`
- Internal Compose broker address: `kafka:9092`
- Single-node KRaft configuration
- Automatic topic creation enabled
- Three Kafka partitions configured
- Healthcheck verifies that the broker responds

### Agentic workflow and shared memory

For an accessible walkthrough with the role-by-role behavior, workflow
branches, database contents, and presentation run commands, see
[the Agentic AI guide](docs/AGENTIC_AI_GUIDE.md).

LangGraph executes the six documented roles for each closed five-minute
window:

1. **Data Guard** (simple reflex): validates event timestamps, IDs, and zones;
   rejected records are written to PostgreSQL quarantine.
2. **Demand State** (model-based reflex): updates per-zone demand history and
   constructs the existing contextual model features.
3. **Forecast Planner** (goal-based): runs the trained Random Forest, selecting
   the labeled persistence baseline if that model is unavailable or fails.
4. **Dispatch Advisor** (utility-based): ranks forecast increases as advisory
   driver recommendations.
5. **Performance Learner** (learning): evaluates forecasts after the next three
   five-minute windows and requests operator review after repeated high error.
6. **Coordinator** (hierarchical supervisor): records the route, creates a
   factual brief, and includes any operator escalation.

PostgreSQL is the shared durable memory. The service creates these schema/table
groups on startup: `rides.events_clean`, `rides.events_quarantine`,
`features.zone_window`, `predictions.zone_forecast`, `metrics.forecast_error`,
`ops.briefs`, and `ops.agent_state`. Unpublished forecast rows form an outbox
that is retried after restart. Kafka output is therefore at-least-once, not
exactly-once.

The rule-based coordinator brief is the default and needs no model download.
Ollama/Qwen3 is optional. To enable it with Compose, first start Ollama and
download the model, then recreate streaming with its URL set:

```powershell
$env:OLLAMA_BASE_URL = 'http://ollama:11434'
$env:OLLAMA_MODEL = 'qwen3'
docker compose --profile local-llm up -d ollama
docker compose exec ollama ollama pull qwen3
docker compose up -d --force-recreate streaming
```

The language model only writes the operator brief. Forecasting, dispatch
ranking, and escalation rules remain in the existing Python pipeline.

The relevant topics are:

- `ride_requests`: incoming synthetic ride events
- `predictions`: zone-level next-15-minute predictions
- `pipeline_logs`: producer and pipeline observability messages

### Replay producer

`kafka_ride_producer.py`:

- Reads `rides_contextual_synthetic.csv`
- Converts rows into JSON ride events
- Publishes to `ride_requests`
- Uses idempotence and `acks=all`
- Reports delivered and failed messages
- Publishes producer progress to `pipeline_logs`
- Keeps the original ride time in `event_time` and uses Kafka's send timestamp
  for retention so historical rides are available to the streaming consumer
- Is bounded to 100,000 records in the Compose demo

The producer waits for the streaming service healthcheck, preventing it from
finishing before the consumer is ready. It is behind the Compose `replay`
profile, so ordinary `docker compose up` does not publish rides automatically.

### Streaming service

`streaming_service.py`:

- Consumes `ride_requests`
- Uses five-minute zone windows
- Maintains recent demand history for feature construction
- Builds time, zone, weather, and event features
- Runs LangGraph on each closed window to validate, forecast, advise, and evaluate
- Loads `ml_results/models/RandomForest_contextual.joblib` when available
- Uses the labeled persistence fallback if the primary model cannot forecast
- Publishes predictions to `predictions`
- Consumes `pipeline_logs` for dashboard-visible logs
- Tracks consumed events, predictions, errors, zones, and recent logs
- Exposes `/health`
- Exposes `/state`
- Commits Kafka offsets after buffered windows are published during an idle flush
- Uses `earliest` offsets so a fresh demo does not miss already-published replay
  events
- Ignores duplicate `ride_id` values
- Counts and logs late events that arrive after a finalized window
- Flushes an active window after the configured idle period

The service listens on `0.0.0.0` inside its container so the host dashboard can
reach port 8000.

### Model runtime

The streaming image installs:

- `confluent-kafka`
- `pandas`
- `joblib`
- `scikit-learn`
- `fastapi`
- `uvicorn`

The scikit-learn runtime is pinned to `1.6.1` to match the serialized model
artifact. XGBoost and NVIDIA/NCCL dependencies are not needed by the live
Random Forest service.

## Docker Compose services

| Service | Purpose | Host access |
|---|---|---|
| `kafka` | Kafka broker | `localhost:9094` |
| `postgres` | Durable agent memory and prediction outbox | `localhost:5432` |
| `streaming` | Consumer, aggregation, prediction, API | `localhost:8000` |
| `producer` | Synthetic ride replay (opt-in `replay` profile) | Container logs |
| `web` | Next.js dashboard | `localhost:3000` |
| `ollama` | Optional local Coordinator LLM (`local-llm` profile) | Internal Compose network |

The web image includes the Next.js standalone production output. The streaming
service mounts the model and dashboard data read-only. The producer mounts only
the replay script and ride dataset it needs.

Kafka exposes an internal listener at `kafka:9092` for Compose services and an
external listener at `localhost:9094` for host-side tools.
The PostgreSQL service uses trust authentication for this localhost-only
development demo; do not expose this Compose database to an untrusted network.

## Run the demo

Run from the repository root.

### First build and start

```powershell
docker compose up --build -d kafka postgres streaming web
```

This builds and starts the broker, database, streaming API, and dashboard. It
does not replay the ride CSV automatically.

### Run a small replay first

```powershell
docker compose --profile replay run --rm producer python kafka_ride_producer.py --limit 500 --speedup 0
```

Check the output and state before increasing the limit:

```powershell
docker compose logs --tail=80 streaming
Invoke-RestMethod http://localhost:8000/state | ConvertTo-Json -Depth 8
```

When the bounded replay works, run a larger demo replay explicitly:

```powershell
docker compose --profile replay run --rm producer python kafka_ride_producer.py --limit 100000 --speedup 3600 --max-sleep 0.02
```

### Normal start without rebuilding

```powershell
docker compose up -d
```

`docker compose down` removes the running containers but does not require a
rebuild next time unless source files or dependency manifests changed.

### Open the application

- Dashboard: http://localhost:3000
- Kafka operations: http://localhost:3000/kafka
- Streaming health: http://localhost:8000/health
- Streaming state: http://localhost:8000/state

### Inspect service status

```powershell
docker compose ps
```

### Follow all service logs

```powershell
docker compose logs -f
```

### Follow service and producer logs

```powershell
docker compose logs -f kafka postgres streaming
```

The `/kafka` page consumes producer messages published to `pipeline_logs` and
the streaming service's live state. The bounded `docker compose run` command
prints producer delivery totals in its terminal; periodic producer progress is
also forwarded to `pipeline_logs`.

### Reset for a repeat presentation

The PostgreSQL volume intentionally survives `docker compose down` so agent
state can recover after a restart. To clear that saved state before replaying
the same historical CSV from its beginning, run:

```powershell
docker compose down -v
```

This removes the Compose project's PostgreSQL and optional Ollama data volumes.
Do not use it when you need to preserve the agent's persisted state.

### Stop the demo

```powershell
docker compose down
```

## Troubleshooting

### Kafka image not found

The unavailable `bitnami/kafka:3.9` image was replaced with:

```text
apache/kafka:3.9.0
```

### Dashboard says Offline

Check the API first:

```powershell
Invoke-WebRequest http://localhost:8000/health
```

Then inspect the streaming service:

```powershell
docker compose logs --tail=120 streaming
```

The streaming API must listen on `0.0.0.0` inside Docker. This is already
configured.

### Counts remain zero

The bounded replay prints delivered and failed totals in the terminal. Producer
progress is also sent to the Kafka log topic for the `/kafka` view.

For a bounded smoke test:

```powershell
docker compose --profile replay run --rm producer python kafka_ride_producer.py --limit 100 --speedup 0
```

Expected state after the replay includes `status=connected`, consumed events,
published predictions, `errors=0`, and `lateEvents=0`. Replaying the same first
records again verifies duplicate handling; those records are counted under
`duplicates` and are not predicted twice.

### Rebuild one service

For a web-only change:

```powershell
docker compose up --build -d web
```

For a streaming or model change:

```powershell
docker compose up --build -d streaming
```

For producer changes:

```powershell
docker compose --profile replay build producer
```

Start larger replays only after the bounded smoke test succeeds:

```powershell
docker compose --profile replay run --rm producer python kafka_ride_producer.py --limit 100000 --speedup 3600 --max-sleep 0.02
```

Run the focused agent tests after installing the streaming requirements:

```powershell
python -m unittest discover -s tests
```

On this update, all four focused agent tests passed, including the three-window
evaluation, restore/deduplication, and operator-escalation cases. A smoke run
loaded the supplied Random Forest artifact and returned forecasts for all 52
zones. Python compilation and `docker compose config --quiet` also passed.
Docker Engine was unavailable, so Kafka/PostgreSQL runtime integration and
database-row verification remain untested here.

## Data and project integrity notes

- The project uses the supplied synthetic Bengaluru data.
- The project terminology remains zone, hotspot, five-minute aggregation, and
  next-15-minute prediction.
- No benchmark, algorithm, event, or result is invented in the dashboard.
- Weather and event alerts are labelled as supplied synthetic context.
- Diwali is not present in the supplied event file.
- OpenStreetMap attribution is shown in the dashboard footer.
- Git LFS is not used.
- Large source datasets are not copied into the web image.
- Model files remain under `ml_results/models/` and are mounted read-only for
  streaming inference.
