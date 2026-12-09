import os
import unittest
from datetime import datetime
from unittest.mock import patch

from demand_agents.coordinator import Coordinator
from demand_features import IST


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.zone_names = {"Z01": "Indiranagar"}
        self.window_end = datetime(2026, 7, 1, 9, 5, tzinfo=IST)
        self.event = {
            "ride_id": "ride-1",
            "pickup_zone_id": "Z01",
            "event_time": "2026-07-01T09:03:00+05:30",
        }
        self.no_llm = patch.dict(os.environ, {"OLLAMA_BASE_URL": ""})
        self.no_llm.start()
        self.addCleanup(self.no_llm.stop)

    def test_graph_runs_fallback_and_escalates_repeated_fallbacks(self):
        coordinator = Coordinator(None, zones=self.zone_names)

        first = coordinator.run_cycle(self.window_end, [self.event])
        second = coordinator.run_cycle(
            datetime(2026, 7, 1, 9, 10, tzinfo=IST),
            [],
        )

        self.assertEqual(first["forecast_model"], "persistence_baseline")
        self.assertEqual(
            first["route"],
            [
                "data_guard",
                "demand_state",
                "forecast_planner",
                "fallback",
                "dispatch_advisor",
                "performance_learner",
                "coordinator",
            ],
        )
        self.assertIn("operator_review", second["route"])
        self.assertEqual(len(second["escalations"]), 1)

    def test_restore_keeps_deduplication_state(self):
        original = Coordinator(None, zones=self.zone_names)
        original.run_cycle(self.window_end, [self.event])

        restored = Coordinator(None, zones=self.zone_names)
        restored.restore(original.snapshot())
        duplicate = {
            **self.event,
            "event_time": "2026-07-01T09:07:00+05:30",
        }
        cycle = restored.run_cycle(
            datetime(2026, 7, 1, 9, 10, tzinfo=IST),
            [duplicate],
        )

        self.assertEqual(cycle["accepted"], 0)
        self.assertEqual(cycle["rejected"][0]["reason"], "duplicate_ride")

    def test_forecast_evaluation_waits_three_windows(self):
        coordinator = Coordinator(None, zones=self.zone_names)
        coordinator.run_cycle(self.window_end, [self.event])

        for minute in (10, 15):
            coordinator.run_cycle(datetime(2026, 7, 1, 9, minute, tzinfo=IST), [])
        evaluated = coordinator.run_cycle(
            datetime(2026, 7, 1, 9, 20, tzinfo=IST),
            [],
        )

        self.assertEqual(
            evaluated["evaluation"]["forecast_origin"],
            self.window_end.isoformat(),
        )
        self.assertEqual(evaluated["evaluation"]["actuals"]["Z01"], 0)

    def test_failed_fallback_routes_to_operator_review(self):
        coordinator = Coordinator(None, zones=self.zone_names)

        with patch("demand_agents.coordinator.forecast_demand", side_effect=RuntimeError("failed")):
            cycle = coordinator.run_cycle(self.window_end, [self.event])

        self.assertEqual(cycle["forecasts"], {})
        self.assertIn("Forecast unavailable", cycle["brief"])
        self.assertIn("operator_review", cycle["route"])
        self.assertTrue(cycle["escalations"])


if __name__ == "__main__":
    unittest.main()
