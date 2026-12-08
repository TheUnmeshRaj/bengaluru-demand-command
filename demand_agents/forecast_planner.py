from math import isfinite

import pandas as pd


def forecast_demand(model, rows):
    predictions = list(model.predict(pd.DataFrame(rows)))
    if len(predictions) != len(rows):
        raise ValueError("Model must return one prediction per zone")
    forecasts = {}
    for row, prediction in zip(rows, predictions):
        prediction = float(prediction)
        if not isfinite(prediction):
            raise ValueError("Model returned a non-finite prediction")
        forecasts[row["Zone_ID"]] = round(max(0.0, prediction), 2)
    return forecasts


class PersistenceBaseline:
    """Project baseline for a replay without a trained model artifact."""

    def predict(self, features):
        return 3.0 * features["Rolling_Mean_15min"]
