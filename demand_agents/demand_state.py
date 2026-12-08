from collections import Counter, deque
from math import isfinite

from demand_features import feature_row, normalize_context


class DemandState:
    def __init__(self, zones):
        self.histories = {zone: deque(maxlen=12) for zone in zones}

    def prepare(self, window_end, events):
        counts = Counter()
        contexts = {}
        for _, event in sorted(events, key=lambda item: item[0]):
            zone = event["pickup_zone_id"]
            counts[zone] += 1
            contexts[zone] = normalize_context(event)

        rows = []
        for zone, history in self.histories.items():
            context = contexts.get(zone, {})
            for field in ("rain_intensity", "event_intensity"):
                if field in context and not isfinite(context[field]):
                    context[field] = 0.0
            rows.append(feature_row(zone, window_end, counts[zone], history, context))
        return {zone: counts[zone] for zone in self.histories}, rows

    def advance(self, counts):
        for zone, count in counts.items():
            self.histories[zone].append(count)
