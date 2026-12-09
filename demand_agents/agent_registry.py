AGENTS = {
    "data_guard": {
        "category": "Simple reflex",
        "tools": ["check_schema", "lookup_zone", "quarantine_event"],
    },
    "demand_state": {
        "category": "Model-based reflex",
        "tools": ["aggregate_window", "get_zone_state", "update_features"],
    },
    "forecast_planner": {
        "category": "Goal-based",
        "tools": ["get_features", "select_model", "run_forecast"],
    },
    "dispatch_advisor": {
        "category": "Utility-based",
        "tools": ["get_forecasts", "score_zones", "write_advisory"],
    },
    "performance_learner": {
        "category": "Learning",
        "tools": ["get_errors", "calculate_metrics", "request_retrain"],
    },
    "coordinator": {
        "category": "Hierarchical supervisor",
        "tools": ["route_cycle", "write_brief", "escalate"],
    },
}
