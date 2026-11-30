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


def get_state_history_summary(state):
    if not isinstance(state, str):
        raise ValueError("A state abbreviation is required.")
    state = state.strip().upper()

    if state not in ANALYSIS_STATES:
        raise ValueError(f"Unsupported state: {state}")

    frame = get_latest_state_data()
    if frame.empty:
        raise ValueError(f"No CO2 history found for state {state}.")

    history = frame[frame["state"] == state].sort_values("year")

    if history.empty:
        raise ValueError(f"No CO2 history found for state {state}.")

    rows = history[["year", "co2_mass"]].to_dict("records")
    annual_changes = []

    for previous, current in zip(rows, rows[1:]):
        if current["year"] != previous["year"] + 1 or previous["co2_mass"] <= 0:
            continue

        annual_changes.append(
            {
                "year": int(current["year"]),
                "change_percent": float(
                    (current["co2_mass"] / previous["co2_mass"] - 1) * 100
                ),
            }
        )

    first = rows[0]
    latest = rows[-1]
    net_change = None
    if first["co2_mass"] > 0:
        net_change = float(
            (latest["co2_mass"] / first["co2_mass"] - 1) * 100
        )

    unusual_observations = []
    median_annual_change = None
    outlier_assessment_available = len(annual_changes) >= 4

    if annual_changes:
        changes = pd.Series(
            [row["change_percent"] for row in annual_changes],
            dtype="float64",
        )
        median_annual_change = float(changes.median())

        if outlier_assessment_available:
            lower_quartile = float(changes.quantile(0.25))
            upper_quartile = float(changes.quantile(0.75))
            interquartile_range = upper_quartile - lower_quartile
            lower_fence = lower_quartile - 1.5 * interquartile_range
            upper_fence = upper_quartile + 1.5 * interquartile_range
            unusual_observations = [
                row
                for row in annual_changes
                if row["change_percent"] < lower_fence
                or row["change_percent"] > upper_fence
            ]

    latest_annual_change = next(
        (
            row["change_percent"]
            for row in reversed(annual_changes)
            if row["year"] == int(latest["year"])
        ),
        None,
    )

    return {
        "state": state,
        "history_start_year": int(first["year"]),
        "history_end_year": int(latest["year"]),
        "history_years": len(rows),
        "net_change_percent": net_change,
        "median_annual_change_percent": median_annual_change,
        "latest_annual_change_percent": latest_annual_change,
        "unusual_observations": unusual_observations,
        "outlier_assessment_available": outlier_assessment_available,
        "outlier_rule": "Tukey 1.5×IQR fences on consecutive year-over-year changes",
    }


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