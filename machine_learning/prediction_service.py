"""Load saved models once and make predictions from them."""

import joblib
import pandas as pd
from sqlalchemy import text

from app import db
from machine_learning.config import (
    ANALYSIS_STATES,
    FEATURES,
    MODEL_DIR,
    MODEL_NAMES,
)
from machine_learning.data_preparation import get_forecast_data


def get_latest_state_data():
    rows = db.session.execute(
        text(
            """
            SELECT
                "State" AS state,
                "Year" AS year,
                "CO2 Mass (short tons)" AS co2_mass
            FROM public.calc_data_annual
            ORDER BY "State", "Year"
            """
        )
    ).mappings().all()

    frame = pd.DataFrame(rows)

    if frame.empty:
        return frame

    frame["state"] = frame["state"].astype("string").str.strip().str.upper()
    frame["year"] = pd.to_numeric(frame["year"], errors="coerce")
    frame["co2_mass"] = pd.to_numeric(frame["co2_mass"], errors="coerce")

    frame = frame.dropna(subset=["state", "year", "co2_mass"])
    frame = frame[frame["state"].isin(ANALYSIS_STATES)]
    frame = frame[frame["co2_mass"] >= 0]
    frame["year"] = frame["year"].astype(int)

    frame = frame.sort_values(["state", "year"])
    return frame.drop_duplicates(subset=["state", "year"], keep="last")


def get_state_baselines():
    frame = get_latest_state_data()

    if frame.empty:
        return []

    latest = frame.groupby("state", as_index=False).tail(1)
    latest = latest.sort_values("state")

    return [
        {
            "state": row.state,
            "latest_year": int(row.year),
            "latest_co2": float(row.co2_mass),
        }
        for row in latest.itertuples(index=False)
    ]


def get_state_baseline(state):
    state = state.strip().upper()

    if state not in ANALYSIS_STATES:
        raise ValueError(f"Unsupported state: {state}")

    baselines = get_state_baselines()
    for baseline in baselines:
        if baseline["state"] == state:
            return baseline

    return None


def _load_model(model_name):
    if model_name not in MODEL_NAMES:
        raise ValueError(f"Unknown model: {model_name}")

    model_path = MODEL_DIR / f"state_co2_{model_name}.joblib"

    if not model_path.exists():
        raise FileNotFoundError(
            f"Model file not found: {model_path}. Train the models first."
        )

    return joblib.load(model_path)


def predict_state(state, model_name="ridge"):
    baseline = get_state_baseline(state)

    if baseline is None:
        raise ValueError(f"No CO2 data found for state {state.upper()}.")

    model = _load_model(model_name)

    input_frame = pd.DataFrame(
        [
            {
                "state": baseline["state"],
                "co2_mass_prev": baseline["latest_co2"],
            }
        ],
        columns=FEATURES,
    )

    prediction = float(model.predict(input_frame)[0])

    return {
        "state": baseline["state"],
        "latest_year": baseline["latest_year"],
        "target_year": baseline["latest_year"] + 1,
        "latest_co2": baseline["latest_co2"],
        "predicted_co2": max(0.0, prediction),
        "persistence_prediction": baseline["latest_co2"],
        "model": model_name,
        "model_name": MODEL_NAMES[model_name],
        "unit": "short tons",
    }


def predict_all_states(model_name="ridge"):
    return [
        predict_state(state, model_name=model_name)
        for state in ANALYSIS_STATES
        if get_state_baseline(state) is not None
    ]


def get_model_metrics():
    metrics_path = MODEL_DIR / "state_co2_metrics.json"

    if not metrics_path.exists():
        return {
            "message": "Metrics are not available yet. Train the models first."
        }

    import json

    with metrics_path.open("r", encoding="utf-8") as file:
        return json.load(file)


def get_persistence_baseline_metrics():
    frame = get_forecast_data()

    if frame.empty:
        return {}

    frame = frame.dropna(subset=["co2_mass_prev", "co2_mass_next"])
    results = {}

    for label, year in (("validation_2024", 2024), ("test_2025", 2025)):
        subset = frame[frame["target_year"] == year]

        if subset.empty:
            results[label] = None
            continue

        actual = subset["co2_mass_next"].astype(float)
        predicted = subset["co2_mass_prev"].astype(float)

        results[label] = {
            "rows": int(len(subset)),
            "mae": float((actual - predicted).abs().mean()),
            "rmse": float(((actual - predicted) ** 2).mean() ** 0.5),
        }

    return results