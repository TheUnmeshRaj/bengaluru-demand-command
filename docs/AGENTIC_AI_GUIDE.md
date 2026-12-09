# Agentic AI: how this project works

This guide explains where the Agentic AI code lives, what happens to a ride
event, how the agents coordinate, what PostgreSQL remembers, and how to run and
check the system.

## In one sentence

Kafka delivers ride events to the streaming service; every completed
five-minute window is passed through a LangGraph workflow that validates the
rides, builds zone features, forecasts demand for the next 15 minutes, creates
driver advisories, evaluates older forecasts, and records the cycle in
PostgreSQL.

```text
CSV replay
  -> Kafka: ride_requests
  -> streaming_service.py: five-minute event-time windows
  -> LangGraph cycle in demand_agents/coordinator.py
  -> PostgreSQL memory + forecast outbox
  -> Kafka: predictions
  -> API state and /kafka dashboard
```

## Where to find the code

| File | What it does |
| --- | --- |
| `streaming_service.py` | Reads Kafka rides, groups them into five-minute windows, runs the coordinator, persists each completed cycle, publishes forecasts, and exposes `/health` and `/state`. |
| `demand_agents/coordinator.py` | Defines and runs the LangGraph workflow, branches to fallback or operator review, and returns a cycle result. |
| `demand_agents/agent_registry.py` | Lists the six role names, AIMA categories, and intended tools. |
| `demand_agents/data_guard.py` | Checks event timestamps, zone IDs, ride IDs, and duplicates. |
| `demand_agents/demand_state.py` | Counts rides by zone and constructs the model feature rows using recent history and ride context. |
| `demand_agents/forecast_planner.py` | Runs the loaded model and validates the predictions; also provides the persistence-baseline fallback. |
| `demand_agents/dispatch_advisor.py` | Ranks up to five zones whose forecast exceeds the recent-rate baseline. |
| `demand_agents/performance_learner.py` | Compares a forecast with actual demand once its 15-minute horizon has passed. |
| `demand_agents/coordinator_agent.py` | Writes a factual operator brief using rules by default, or optional local Ollama. |
| `demand_agents/postgres_memory.py` | Creates PostgreSQL tables, saves cycles and state, restores state, and tracks forecasts awaiting Kafka publication. |
| `kafka_ride_producer.py` | Replays ride rows from the CSV to Kafka and sends producer progress to `pipeline_logs`. |
| `app/kafka/page.tsx` | Shows the latest cycle route, counts, advisories, evaluation, and live pipeline logs. |

## What “agent” means here

The six roles are implemented as named LangGraph nodes using the existing
Python validation, feature-building, model, and scoring code. They are not six
independent LLM chatbots. `agent_registry.py` records their AIMA category and
intended tool names as project metadata; those tool names are not separate
external tools being dynamically invoked.

The Coordinator is the workflow supervisor. It only calls an LLM when
`OLLAMA_BASE_URL` is configured, and the LLM's task is limited to writing the
brief. The LLM does not make the numerical forecast, rank the driver zones, or
decide whether operator review is required. With the default configuration,
the brief is produced by deterministic Python rules.

## The six roles in a completed window

### 1. Data Guard — simple reflex

**Input:** events buffered for one five-minute window.

Checks that each event has a parseable timestamp inside that window, a known
pickup zone, and a non-empty ride ID. It rejects duplicate IDs both within the
window and against the restored/active seen-ID set. Valid events continue to
Demand State; rejected events are recorded with a reason.

### 2. Demand State — model-based reflex

Counts accepted rides per zone and builds the feature row for every known
zone. Features come from the project's shared `demand_features.py` logic and
include time, recent demand history, and available weather/event context.
After the cycle, the new counts are added to each zone's rolling history.

### 3. Forecast Planner — goal-based

The streaming service loads
`ml_results/models/RandomForest_contextual.joblib`. The planner supplies the
zone feature rows to that model and checks that it returned one finite
non-negative forecast per zone.

If the trained model is missing or fails, the workflow uses the explicit
`persistence_baseline` (`3 × Rolling_Mean_15min`) and marks the cycle degraded.
If both forecast paths fail, it requests operator review instead of claiming a
forecast was made.

The forecast horizon is the next 15 minutes: three consecutive five-minute
intervals.

### 4. Dispatch Advisor — utility-based

Compares each forecast with the zone's recent five-minute count multiplied by
three. It sorts positive forecast increases and returns up to five zones as
driver suggestions. These are advisory, not automatic dispatches or guarantees
of rides.

### 5. Performance Learner — learning

Keeps the latest three actual five-minute count maps. When the matching
15-minute horizon has elapsed, it compares observed demand with the saved
forecast and reports MAE and RMSE. Three consecutive above-threshold MAE
evaluations request operator review and model retraining consideration. The
code does **not** retrain or replace the production model automatically.

### 6. Coordinator — hierarchical supervisor

Records the route taken through the graph and creates the operator brief. It
adds operator review when both forecast paths fail, when fallback forecasting
has repeated, or when the learner requests review. The dashboard exposes the
route, brief, evaluations, advisories, and escalation messages.

## How the workflow branches

```text
Data Guard -> Demand State -> Forecast Planner
                                  |
                      model forecast succeeds?
                        /                 \
                      yes                  no
                       |                    v
                Dispatch Advisor       Fallback forecast
                       |                    |
                       +------> Performance Learner
                                      |
                             review needed?
                               /         \
                             yes          no
                              |            |
                       Operator Review    |
                              \            /
                               Coordinator
```

If the fallback also fails, it skips the Dispatch Advisor and reaches the
Performance Learner with no forecast; the graph then goes through Operator
Review and Coordinator.

## Kafka and the streaming service

- `ride_requests` carries producer ride events.
- `predictions` carries one next-15-minute zone prediction per forecasted zone.
- `pipeline_logs` carries producer progress for the live operations view.
- The streaming service has a ride consumer and a separate log consumer.
- It buffers by the event's timestamp, closes five-minute windows using its
  watermark/idle-flush behavior, and commits input offsets after the buffered
  work is finalized.
- `/state` includes counters, zone predictions, recent logs, and `agentCycle`.
  The Next.js `/kafka` page polls this API.

The service uses the same feature-building functions as the offline project
pipeline. The Kafka prediction event includes the prediction time, 15-minute
horizon, zone, predicted demand, observed last-five-minute count, and model
name.

## What PostgreSQL remembers

`PostgresMemory` creates the schemas/tables on startup:

| PostgreSQL table | Stored information |
| --- | --- |
| `rides.events_clean` | Accepted ride events, keyed by `ride_id`. |
| `rides.events_quarantine` | Invalid, duplicate, malformed, or late events and their rejection reason. |
| `features.zone_window` | Per-zone five-minute count and feature payload. |
| `predictions.zone_forecast` | Forecast value and Kafka payload; `published` marks outbox progress. |
| `metrics.forecast_error` | Forecast origin, model, MAE, RMSE, and evaluation payload when available. |
| `ops.briefs` | Cycle brief, route, advisories, escalations, and dashboard cycle payload. |
| `ops.agent_state` | Zone demand histories, recently seen IDs, pending evaluation state, fallback count, and runtime counters. |

Each completed cycle and its prediction rows are saved in a PostgreSQL
transaction. The streaming service publishes pending outbox rows to Kafka and
marks them published after Kafka confirms delivery. If the service stops before
that mark is saved, a row can be published again after restart. This is
**at-least-once** delivery, not exactly-once; consumers should be prepared for
duplicate prediction messages.

The Compose PostgreSQL volume survives `docker compose down`, which lets agent
state survive a normal restart. `docker compose down -v` deletes the database
volume (and the optional Ollama volume) and should only be used when a clean
demo reset is intended.

## Run the Agentic AI demo

Run commands from the repository root in PowerShell. Start Docker Desktop first.
The trained model should be present at
`ml_results/models/RandomForest_contextual.joblib`; the ride data should be at
`rides_contextual_synthetic.csv`.

### 1. Build and start the backend and dashboard

```powershell
docker compose up --build -d kafka postgres streaming web
```

This starts the broker, PostgreSQL, streaming API, and Next.js dashboard. It
does **not** start a ride replay.

### 2. Check services are healthy

```powershell
docker compose ps
Invoke-RestMethod http://localhost:8000/health
```

Wait for the streaming service health check to pass before sending rides.

### 3. Replay a bounded sample

```powershell
docker compose --profile replay run --rm producer python kafka_ride_producer.py --limit 500 --speedup 0
```

The producer prints its delivery summary. Its periodic progress messages are
also written to `pipeline_logs`. A 500-row sample may not cover enough
consecutive event-time windows for the 15-minute evaluation to appear; let more
windows close or increase the replay limit if needed.

### 4. Inspect the running agent cycle

Open [the Kafka operations page](http://localhost:3000/kafka). It shows the
latest agent route and brief alongside consumption/prediction counts,
advisories, evaluation results, and logs.

For the model-performance assessment, open the dashboard's **Predictions**
view and scroll to **Model Validation · Performance review** beside the
forecast register. This view reviews the saved offline test-split metrics; it
does not present them as live streaming scores.

For the raw API state:

```powershell
Invoke-RestMethod http://localhost:8000/state | ConvertTo-Json -Depth 8
```

Look for `agentCycle.route`, `agentCycle.brief`, `agentCycle.advisories`,
`agentCycle.evaluation`, and `agentCycle.escalations`. The forecast model
should be `RandomForest_contextual` when the trusted artifact loads; a labeled
`persistence_baseline` indicates fallback.

## Reading the model performance review

The Predictions view reads test-split metrics from the dashboard's prepared
`metrics` data, sourced from `ml_results/model_metrics.csv`. The currently
recorded test split contains 134,680 zone-window rows:

- The streaming Random Forest contextual model has MAE **2.31**, RMSE **3.16**,
  and WAPE **29.8%**.
- The persistence baseline has WAPE **37.8%**. The Random Forest result is
  lower by about **8.1 percentage points** (about **21.3% relative**).
- The Random Forest contextual result is only about **0.01 WAPE percentage
  points** lower than Random Forest historical-only in this test split. This
  is a very small observed change; these metrics do not establish that adding
  context materially improved that model.
- XGBoost historical has the lowest recorded WAPE, **29.6%**, about **0.16
  points** below the serving Random Forest contextual model. The live service
  remains configured for the Random Forest artifact.

MAE is the average absolute error in demand units per zone-window. RMSE also
measures error in demand units and gives larger misses more influence. WAPE is
the sum of absolute errors divided by the sum of actual demand; it is **not**
an accuracy percentage. These are batch test-set metrics, not a claim about
future live performance.

Separately, the live Performance Learner in
`demand_agents/performance_learner.py` computes MAE/RMSE when the actual
15-minute horizon arrives, three five-minute windows after a forecast. Those
live results appear under **Latest agent cycle** on `/kafka` when such a
completed evaluation exists. Early cycles may have no live evaluation yet.

### Optional: use Ollama for the Coordinator brief

The default rules-based brief is enough to run the workflow. To opt into the
local Qwen3 brief writer:

```powershell
$env:OLLAMA_BASE_URL = 'http://ollama:11434'
$env:OLLAMA_MODEL = 'qwen3'
docker compose --profile local-llm up -d ollama
docker compose exec ollama ollama pull qwen3
docker compose up -d --force-recreate streaming
```

The model download is large and optional. It does not change the forecaster or
dispatch scoring.

### Stop and reset

Stop containers while preserving agent memory:

```powershell
docker compose down
```

For a fresh state before replaying the same historical rides from the
beginning:

```powershell
docker compose down -v
```

## Offline graph run

The coordinator can also be exercised without Kafka or PostgreSQL using
JSON-lines input and the command-line runner. Each line contains a
timezone-aware `window_end` and that window's `events` array:

```powershell
python -m pip install -r requirements-streaming.txt
python -m demand_agents path\to\windows.jsonl --model ml_results\models\RandomForest_contextual.joblib
```

For an explicit baseline-only check, use `--baseline` instead of `--model`.
Each input line should represent the next consecutive five-minute window,
including empty windows.

## Current boundaries

- The six agents are deterministic LangGraph workflow nodes; the optional LLM
  is only used for the Coordinator's short brief.
- The driver recommendations are advisory; the system does not dispatch rides
  or accept trips automatically.
- Operator escalation is a request for a person to review; model retraining is
  not run automatically.
- PostgreSQL persistence plus the Kafka outbox is at-least-once. It is not a
  distributed exactly-once transaction.
- Runtime behavior involving Kafka and PostgreSQL should be confirmed with the
  bounded replay on the machine used for the demo.
