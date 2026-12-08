def rank_zones(forecasts, counts, zones, limit=5):
    recommendations = []
    for zone, forecast in forecasts.items():
        baseline = counts[zone] * 3
        surge = round(forecast - baseline, 2)
        if surge > 0:
            recommendations.append({
                "zone_id": zone,
                "zone": zones[zone],
                "forecast_next_15m": forecast,
                "baseline_next_15m": baseline,
                "expected_increase": surge,
            })
    recommendations.sort(key=lambda item: (-item["expected_increase"], item["zone_id"]))
    return recommendations[:limit]
