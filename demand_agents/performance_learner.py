from collections import deque
from datetime import timedelta
from math import sqrt

WINDOW = timedelta(minutes=5)
HORIZON = 3 * WINDOW


class PerformanceLearner:
    def __init__(self, mae_threshold):
        self.mae_threshold = mae_threshold
        self.actuals = deque(maxlen=3)
        self.pending = {}
        self.high_error_cycles = 0

    def observe(self, window_end, counts):
        self.actuals.append(counts)
        origin = window_end - HORIZON
        pending = self.pending.pop(origin, None)
        if pending is None:
            self.high_error_cycles = 0
            return None
        forecasts, model = pending
        actuals = {zone: sum(window[zone] for window in self.actuals) for zone in forecasts}
        errors = {zone: round(forecasts[zone] - count, 2) for zone, count in actuals.items()}
        mae = sum(abs(error) for error in errors.values()) / len(errors)
        rmse = sqrt(sum(error ** 2 for error in errors.values()) / len(errors))
        self.high_error_cycles = self.high_error_cycles + 1 if mae > self.mae_threshold else 0
        return {
            "model": model,
            "forecast_origin": origin.isoformat(),
            "actuals": actuals,
            "errors": errors,
            "mae": round(mae, 4),
            "rmse": round(rmse, 4),
            "review_requested": self.high_error_cycles >= 3,
            "retrain_requested": self.high_error_cycles >= 3,
        }

    def track(self, origin, forecasts, model):
        self.pending[origin] = (forecasts.copy(), model)
