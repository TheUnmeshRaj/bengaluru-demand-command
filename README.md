# Bengaluru ride-demand command center

This project demonstrates real-time, zone-level ride-demand prediction for
Bengaluru using the supplied synthetic ride, weather, event, and ML outputs.

## Dashboard

The Next.js dashboard includes:

- OpenStreetMap hotspot visualization for the 52 project zones
- Browser location and clearly labeled simulated driver markers
- Simple mobile driver plan with hotspot recommendations and alerts
- Prediction register for the next 15 minutes
- Dedicated Kafka pipeline page with live service counters and logs

## Streaming architecture

```text
rides_contextual_synthetic.csv
  -> Kafka ride_requests topic
  -> five-minute zone aggregation
  -> next-15-minute Random Forest contextual prediction
  -> Kafka predictions topic
  -> streaming API
  -> Next.js dashboard
```

The live Docker service loads the trained `RandomForest_contextual.joblib`
model and uses the same historical, weather, event, and zone features defined
by the project training pipeline.

## Run

```powershell
docker compose up --build -d
```

Open the dashboard at <http://localhost:3000>. Follow the actual pipeline with:

```powershell
docker compose logs -f kafka streaming producer
```

The supplied event file contains synthetic scenarios. It does not contain a
Diwali event, so the dashboard does not present Diwali as a project fact.

## Agent cycle and offline replay

The `demand_agents` package runs the agent cycle with LangGraph. It validates
records, updates zone state, forecasts demand, ranks zones, evaluates mature
forecasts, and returns a brief for a human operator. It uses the same feature
builder as the live service. The dispatch advisor ranks positive demand increases
against each zone's recent rate of three times its last five-minute count.
Scores are advisory and assume equal repositioning cost.

Install the existing streaming dependencies with
`python -m pip install -r requirements-streaming.txt`. The replay accepts
one closed window per line. Save the sample below as `windows.jsonl`.

```jsonl
{"window_end":"2025-01-01T09:05:00+05:30","events":[{"ride_id":"demo-1","pickup_zone_id":"Z01","event_time":"2025-01-01T09:03:00+05:30"}]}
{"window_end":"2025-01-01T09:10:00+05:30","events":[]}
{"window_end":"2025-01-01T09:15:00+05:30","events":[]}
{"window_end":"2025-01-01T09:20:00+05:30","events":[]}
```

```sh
python -m demand_agents windows.jsonl --baseline
python -m demand_agents windows.jsonl --model ml_results/models/RandomForest_contextual.joblib
```

The first command uses the project's persistence baseline. The second uses the
trained artifact from the project's training pipeline. Both write one JSON
result per window to stdout. The fourth sample result scores the first forecast
against the actual count over the three intervening windows. The default
review threshold is MAE above five rides per zone for three consecutive
evaluations. Set `--mae-threshold` to tune it. A review request is for the
operator to investigate and decide whether to retrain.

### Live Kafka and dashboard

The streaming service invokes the same LangGraph coordinator after Kafka closes
each five-minute window. The planner tries the contextual Random Forest first
and sends failed or unavailable predictions to the persistence fallback. The
selected model is labeled in every prediction. Repeated fallbacks and repeated
high forecast errors are surfaced for human review.

Run the existing Docker Compose setup and open the Kafka console at
`http://localhost:3000/kafka`. The console displays the latest graph route,
forecast source, advisory rankings, mature forecast errors, and review messages.
Input and output still use the configured ride and prediction topics. Forecast
timestamps mark the end of the observed five-minute window and the start of the
next fifteen minutes.

The Kafka consumer fills gaps between finalized event-time windows with empty
windows. The replay's idle timeout closes the final buffered windows. The
coordinator keeps recent counts, ride IDs, and pending evaluations in memory.
Restarting the service resets that state, so replay earlier windows to rebuild
history for an evaluation run.
