import logging
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from copy import deepcopy
from datetime import datetime
from math import isfinite
from time import monotonic
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph #type: ignore 

from demand_features import IST, ZONE_NAMES, window_start
from .agent_registry import AGENTS
from .coordinator_agent import CoordinatorAgent
from .data_guard import validate_events
from .demand_state import DemandState
from .dispatch_advisor import rank_zones
from .forecast_planner import PersistenceBaseline, forecast_demand
from .performance_learner import HORIZON, WINDOW, PerformanceLearner

logger = logging.getLogger(__name__)


class CycleState(TypedDict, total=False):
    window_end: datetime
    events: Iterable[object]
    accepted: list[tuple[datetime, Mapping]]
    rejected: list[dict]
    counts: dict[str, int]
    rows: list[dict[str, Any]]
    forecasts: dict[str, float]
    forecast_model: str | None
    degraded: bool
    advisories: list[dict]
    evaluation: dict | None
    consecutive_fallbacks: int
    escalations: list[str]
    route: list[str]
    brief: str
    coordinator_mode: str


class Coordinator:
    """Process chronologically closed five-minute windows for a single replay or consumer."""

    def __init__(self, model, zones=None, *, mae_threshold=5.0, model_name="RandomForest_contextual"):
        self.zones = dict(ZONE_NAMES if zones is None else zones)
        if not self.zones:
            raise ValueError("At least one known zone is required")
        if not isfinite(mae_threshold) or mae_threshold < 0:
            raise ValueError("MAE threshold must be finite and nonnegative")
        self.model = model
        self.model_name = "persistence_baseline" if isinstance(model, PersistenceBaseline) else model_name
        self.baseline = PersistenceBaseline()
        self.state = DemandState(self.zones)
        self.learner = PerformanceLearner(mae_threshold)
        self.seen_ids = OrderedDict()
        self.last_window_end = None
        self.last_result = None
        self.forecast_failures = 0
        self.supervisor = CoordinatorAgent()

        graph = StateGraph(CycleState)
        graph.add_node("data_guard", self._guard)
        graph.add_node("demand_state", self._prepare)
        graph.add_node("forecast_planner", self._plan)
        graph.add_node("fallback", self._fallback)
        graph.add_node("dispatch_advisor", self._advise)
        graph.add_node("performance_learner", self._evaluate)
        graph.add_node("coordinator", self._coordinate)
        graph.add_node("operator_review", self._review)
        graph.add_edge(START, "data_guard")
        graph.add_edge("data_guard", "demand_state")
        graph.add_edge("demand_state", "forecast_planner")
        graph.add_conditional_edges("forecast_planner", self._forecast_route)
        graph.add_conditional_edges("fallback", self._advisory_route)
        graph.add_edge("dispatch_advisor", "performance_learner")
        graph.add_conditional_edges("performance_learner", self._review_route)
        graph.add_edge("operator_review", "coordinator")
        graph.add_edge("coordinator", END)
        self.graph = graph.compile()

    def _guard(self, state):
        accepted, rejected = validate_events(
            state["events"], state["window_end"], self.zones, self.seen_ids
        )
        return {"accepted": accepted, "rejected": rejected, "route": ["data_guard"]}

    def _prepare(self, state):
        counts, rows = self.state.prepare(state["window_end"], state["accepted"])
        return {"counts": counts, "rows": rows, "route": [*state["route"], "demand_state"]}

    def _plan(self, state):
        result = {"route": [*state["route"], "forecast_planner"]}
        if self.model is not None:
            try:
                forecasts = forecast_demand(self.model, state["rows"])
                return {**result, "forecasts": forecasts, "forecast_model": self.model_name}
            except Exception:
                logger.exception("Primary forecast failed for %s", state["window_end"])
        return {**result, "forecasts": {}, "forecast_model": None, "degraded": True}

    def _forecast_route(self, state) -> Literal["fallback", "dispatch_advisor"]:
        return "dispatch_advisor" if state["forecasts"] else "fallback"

    def _fallback(self, state):
        result = {"route": [*state["route"], "fallback"]}
        try:
            forecasts = forecast_demand(self.baseline, state["rows"])
        except Exception:
            logger.exception("Fallback forecast failed for %s", state["window_end"])
            return {
                **result,
                "forecasts": {},
                "forecast_model": None,
            }
        return {**result, "forecasts": forecasts, "forecast_model": "persistence_baseline"}

    def _advisory_route(self, state) -> Literal["dispatch_advisor", "performance_learner"]:
        return "dispatch_advisor" if state.get("forecasts") else "performance_learner"

    def _advise(self, state):
        return {
            "advisories": rank_zones(state["forecasts"], state["counts"], self.zones),
            "route": [*state["route"], "dispatch_advisor"],
        }

    def _evaluate(self, state):
        if state["forecasts"]:
            self.learner.track(state["window_end"], state["forecasts"], state["forecast_model"])
        return {
            "evaluation": self.learner.observe(state["window_end"], state["counts"]),
            "consecutive_fallbacks": self.forecast_failures + 1 if state.get("degraded") else 0,
            "route": [*state["route"], "performance_learner"],
        }

    def _coordinate(self, state):
        brief, mode = self.supervisor.write_brief(state)
        return {
            "brief": brief,
            "coordinator_mode": mode,
            "route": [*state["route"], "coordinator"],
        }

    def _review_route(self, state) -> Literal["operator_review", "coordinator"]:
        evaluation = state["evaluation"]
        if not state.get("forecasts") or state["consecutive_fallbacks"] >= 2:
            return "operator_review"
        return "operator_review" if evaluation and evaluation["review_requested"] else "coordinator"

    def _review(self, state):
        escalations = []
        if not state.get("forecasts"):
            escalations.append("Both forecast paths failed. Review model inputs.")
        elif state["consecutive_fallbacks"] >= 2:
            escalations.append("Repeated fallback forecasts. Review the primary model.")
        if state["evaluation"] and state["evaluation"]["retrain_requested"]:
            escalations.append(
                "MAE exceeded the threshold for three consecutive forecasts. "
                "Model retraining is requested for operator review."
            )
        return {"escalations": escalations, "route": [*state["route"], "operator_review"]}

    def run_cycle(self, window_end, events):
        if window_end.utcoffset() is None:
            raise ValueError("window_end must include a timezone")
        window_end = window_end.astimezone(IST)
        if window_end != window_start(window_end):
            raise ValueError("window_end must be aligned to a five-minute boundary")
        if window_end == self.last_window_end:
            if self.last_result is None:
                raise ValueError("This window was restored from persistence without its full result")
            return deepcopy(self.last_result)
        if self.last_window_end is not None and window_end != self.last_window_end + WINDOW:
            raise ValueError("Supply consecutive windows, including confirmed empty windows")

        started = monotonic()
        result = self.graph.invoke({"events": list(events), "window_end": window_end})
        accepted, rejected = result["accepted"], result["rejected"]
        counts, forecasts = result["counts"], result["forecasts"]
        advisories = result.get("advisories", [])
        escalations = result.get("escalations", [])
        degraded = result.get("degraded", False)
        self.forecast_failures = result["consecutive_fallbacks"]
        evaluation = result["evaluation"]
        self.state.advance(counts)
        for _, event in accepted:
            self.seen_ids[event["ride_id"]] = None
            if len(self.seen_ids) > 100_000:
                self.seen_ids.popitem(last=False)
        if monotonic() - started >= WINDOW.total_seconds():
            escalations.append("Cycle exceeded five minutes. Review processing latency.")

        self.last_window_end = window_end
        self.last_result = {
            "cycle_id": window_end.isoformat(),
            "observed_from": (window_end - WINDOW).isoformat(),
            "accepted": len(accepted),
            "rejected": rejected,
            "observed_counts": counts,
            "forecast_until": (window_end + HORIZON).isoformat(),
            "forecasts": forecasts,
            "forecast_model": result["forecast_model"],
            "degraded": degraded,
            "route": result["route"],
            "zone_context": {
                row["Zone_ID"]: {
                    "weather": row["Weather_Condition"],
                    "rain": row["Rain_Intensity"],
                    "event": bool(row["Event_Active"]),
                    "eventType": row["Event_Type"],
                }
                for row in result["rows"]
            },
            "advisories": advisories,
            "evaluation": evaluation,
            "escalations": escalations,
            "brief": result.get("brief", "Forecast unavailable."),
            "coordinator_mode": result.get("coordinator_mode", "rules"),
            "agent_registry": AGENTS,
            "accepted_events": [dict(event) for _, event in accepted],
            "features": result["rows"],
        }
        return deepcopy(self.last_result)

    def snapshot(self):
        return {
            "histories": {
                zone: list(history)
                for zone, history in self.state.histories.items()
            },
            "seen_ids": list(self.seen_ids),
            "last_window_end": (
                self.last_window_end.isoformat()
                if self.last_window_end
                else None
            ),
            "forecast_failures": self.forecast_failures,
            "learner": {
                "actuals": list(self.learner.actuals),
                "pending": {
                    origin.isoformat(): {
                        "forecasts": forecasts,
                        "model": model,
                    }
                    for origin, (forecasts, model) in self.learner.pending.items()
                },
                "high_error_cycles": self.learner.high_error_cycles,
            },
        }

    def restore(self, snapshot):
        if not snapshot:
            return
        for zone, history in snapshot.get("histories", {}).items():
            if zone in self.state.histories:
                self.state.histories[zone].extend(history[-12:])
        self.seen_ids.update(
            (ride_id, None) for ride_id in snapshot.get("seen_ids", [])[-100_000:]
        )
        last_window = snapshot.get("last_window_end")
        self.last_window_end = datetime.fromisoformat(last_window) if last_window else None
        self.last_result = None
        self.forecast_failures = snapshot.get("forecast_failures", 0)
        learner = snapshot.get("learner", {})
        self.learner.actuals.extend(learner.get("actuals", [])[-3:])
        self.learner.pending.update({
            datetime.fromisoformat(origin): (
                item["forecasts"],
                item["model"],
            )
            for origin, item in learner.get("pending", {}).items()
        })
        self.learner.high_error_cycles = learner.get("high_error_cycles", 0)
