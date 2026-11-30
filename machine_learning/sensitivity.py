"""One-variable-at-a-time sensitivity curves and named scenarios.

These describe how a fitted model responds to input changes. They do not show
a real-world causal effect.
"""
from machine_learning.config import ANALYSIS_STATES
from machine_learning.prediction_service import get_state_baseline, predict_state


def run_sensitivity(state, model_name="ridge", variation=0.2, steps=5):
    state = state.strip().upper()

    if state not in ANALYSIS_STATES:
        raise ValueError(f"Unsupported state: {state}")

    if variation <= 0:
        raise ValueError("variation must be greater than zero.")

    if steps < 1:
        raise ValueError("steps must be at least 1.")

    baseline = get_state_baseline(state)

    if baseline is None:
        raise ValueError(f"No CO2 data found for state {state}.")

    baseline_value = baseline["latest_co2"]
    baseline_prediction = predict_state(state, model_name)["predicted_co2"]

    points = []

    for index in range(-steps, steps + 1):
        fraction = variation * index / steps
        changed_value = max(0.0, baseline_value * (1.0 + fraction))

        prediction = predict_state_with_value(
            state=state,
            model_name=model_name,
            co2_value=changed_value,
            latest_year=baseline["latest_year"],
        )

        points.append(
            {
                "co2_change_percent": fraction * 100.0,
                "input_co2": changed_value,
                "predicted_co2": prediction,
                "prediction_change": prediction - baseline_prediction,
            }
        )

    return {
        "state": state,
        "model": model_name,
        "baseline_input_co2": baseline_value,
        "baseline_prediction": baseline_prediction,
        "variation_percent": variation * 100.0,
        "points": points,
    }


def predict_state_with_value(state, model_name, co2_value, latest_year=None):
    from machine_learning.config import FEATURES, MODEL_DIR, MODEL_NAMES
    import joblib
    import pandas as pd

    if model_name not in MODEL_NAMES:
        raise ValueError(f"Unknown model: {model_name}")

    model_path = MODEL_DIR / f"state_co2_{model_name}.joblib"

    if not model_path.exists():
        raise FileNotFoundError(
            f"Model file not found: {model_path}. Train the models first."
        )

    model = joblib.load(model_path)

    input_frame = pd.DataFrame(
        [{"state": state, "co2_mass_prev": float(co2_value)}],
        columns=FEATURES,
    )

    return max(0.0, float(model.predict(input_frame)[0]))