import logging
from collections import OrderedDict
from copy import deepcopy
from math import isfinite
from time import monotonic

from demand_features import IST, ZONE_NAMES, window_start
from .data_guard import validate_events
from .demand_state import DemandState
from .dispatch_advisor import rank_zones
from .forecast_planner import forecast_demand
from .performance_learner import HORIZON, WINDOW, PerformanceLearner

logger = logging.getLogger(__name__)


class Coordinator:
    """Process chronologically closed five-minute windows for a single replay or consumer."""

    def __init__(self, model, zones=None, *, mae_threshold=5.0):
        self.zones = dict(ZONE_NAMES if zones is None else zones)
        if not self.zones:
            raise ValueError("At least one known zone is required")
        if not isfinite(mae_threshold) or mae_threshold < 0:
            raise ValueError("MAE threshold must be finite and nonnegative")
        self.model = model
        self.state = DemandState(self.zones)
        self.learner = PerformanceLearner(mae_threshold)
        self.seen_ids = OrderedDict()
        self.last_window_end = None
        self.last_result = None
        self.forecast_failures = 0

    def run_cycle(self, window_end, events):
        if window_end.utcoffset() is None:
            raise ValueError("window_end must include a timezone")
        window_end = window_end.astimezone(IST)
        if window_end != window_start(window_end):
            raise ValueError("window_end must be aligned to a five-minute boundary")
        if window_end == self.last_window_end:
            return deepcopy(self.last_result)
        if self.last_window_end is not None and window_end != self.last_window_end + WINDOW:
            raise ValueError("Supply consecutive windows, including confirmed empty windows")

        started = monotonic()
        accepted, rejected = validate_events(events, window_end, self.zones, self.seen_ids)
        counts, rows = self.state.prepare(window_end, accepted)
        advisories = []
        escalations = []
        forecasts = {}
        try:
            forecasts = forecast_demand(self.model, rows)
        except Exception:
            logger.exception("Forecast failed for window ending %s", window_end.isoformat())
            self.forecast_failures += 1
            if self.forecast_failures >= 2:
                escalations.append("Repeated forecast failures. Review model availability and inputs.")
        else:
            self.forecast_failures = 0
            advisories = rank_zones(forecasts, counts, self.zones)
            self.learner.track(window_end, forecasts)

        evaluation = self.learner.observe(window_end, counts)
        if evaluation and evaluation["review_requested"]:
            escalations.append("MAE exceeded the threshold for three consecutive forecasts. Review model performance.")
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
            "advisories": advisories,
            "evaluation": evaluation,
            "escalations": escalations,
            "brief": (
                f"{len(accepted)} valid rides and {len(rejected)} rejected records. "
                f"{len(advisories)} zones with forecast demand above their recent rate. Advisory only."
                if forecasts
                else f"Forecast unavailable. Recorded {len(accepted)} valid rides for future cycles."
            ),
        }
        return deepcopy(self.last_result)
