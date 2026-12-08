"""Replay closed windows from JSON Lines and print one JSON result per window."""

import argparse
import json
from datetime import datetime
from pathlib import Path

import joblib

from .coordinator import Coordinator
from .forecast_planner import PersistenceBaseline


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("windows", type=Path, help="JSONL with window_end and events fields")
    model_options = parser.add_mutually_exclusive_group(required=True)
    model_options.add_argument("--model", type=Path, help="Trusted local joblib model")
    model_options.add_argument("--baseline", action="store_true", help="Use the persistence baseline")
    parser.add_argument("--mae-threshold", type=float, default=5.0)
    args = parser.parse_args()
    model = PersistenceBaseline() if args.baseline else joblib.load(args.model)
    coordinator = Coordinator(
        model,
        mae_threshold=args.mae_threshold,
        model_name=args.model.stem if args.model else "persistence_baseline",
    )
    with args.windows.open(encoding="utf-8") as windows:
        for line_number, line in enumerate(windows, start=1):
            if not line.strip():
                continue
            try:
                window = json.loads(line)
                events = window["events"]
                if not isinstance(events, list):
                    raise ValueError("events must be an array")
                result = coordinator.run_cycle(datetime.fromisoformat(window["window_end"]), events)
            except (KeyError, TypeError, ValueError) as error:
                parser.exit(1, f"{args.windows}:{line_number}: {error}\n")
            print(json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
