from math import isfinite

from flask import Blueprint, jsonify, request

from machine_learning.config import ANALYSIS_STATES, MODEL_NAMES
from machine_learning.prediction_service import (
    get_model_metrics,
    get_persistence_baseline_metrics,
    get_state_baseline,
    get_state_baselines,
    get_state_history_summary,
    predict_all_states,
    predict_state,
)
from machine_learning.sensitivity import run_sensitivity

ml_bp = Blueprint("ml", __name__, url_prefix="/api/ml")


@ml_bp.get("/states")
def states():
    return jsonify(
        {
            "states": list(ANALYSIS_STATES),
            "available_models": MODEL_NAMES,
        }
    )


@ml_bp.get("/baseline")
def baseline():
    state = request.args.get("state")

    try:
        if state:
            result = get_state_baseline(state)

            if result is None:
                return jsonify({"error": f"No data found for state {state}"}), 404

            return jsonify(result)

        return jsonify(get_state_baselines())

    except ValueError as error:
        return jsonify({"error": str(error)}), 400


@ml_bp.route("/predict", methods=["GET", "POST"])
def predict():
    payload = request.get_json(silent=True) or {}
    state = payload.get("state") or request.args.get("state")
    model_name = payload.get("model") or request.args.get("model") or "ridge"

    if not isinstance(model_name, str) or model_name not in MODEL_NAMES:
        return jsonify({"error": f"Unknown model: {model_name}"}), 400

    try:
        if state:
            return jsonify(predict_state(state, model_name=model_name))

        return jsonify(predict_all_states(model_name=model_name))

    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except FileNotFoundError as error:
        return jsonify({"error": str(error)}), 503


@ml_bp.get("/metrics")
def metrics():
    return jsonify(
        {
            "models": get_model_metrics(),
            "persistence_baseline": get_persistence_baseline_metrics(),
        }
    )


@ml_bp.route("/sensitivity", methods=["GET", "POST"])
def sensitivity():
    payload = request.get_json(silent=True) or {}

    state = payload.get("state") or request.args.get("state")
    model_name = payload.get("model") or request.args.get("model") or "ridge"
    variation = payload.get("variation", request.args.get("variation", 0.2))
    steps = payload.get("steps", request.args.get("steps", 5))

    if not state:
        return jsonify({"error": "A state is required."}), 400

    if not isinstance(model_name, str) or model_name not in MODEL_NAMES:
        return jsonify({"error": f"Unknown model: {model_name}"}), 400

    try:
        result = run_sensitivity(
            state=state,
            model_name=model_name,
            variation=float(variation),
            steps=int(steps),
        )
        return jsonify(result)

    except (ValueError, TypeError) as error:
        return jsonify({"error": str(error)}), 400
    except FileNotFoundError as error:
        return jsonify({"error": str(error)}), 503


@ml_bp.post("/analysis")
def prediction_analysis():
    payload = request.get_json(silent=True) or {}
    state = payload.get("state")
    model_name = payload.get("model") or "ridge"

    if state is not None and not isinstance(state, str):
        return jsonify({"error": "State must be a state abbreviation."}), 400

    if not isinstance(model_name, str) or model_name not in MODEL_NAMES:
        return jsonify({"error": f"Unknown model: {model_name}"}), 400

    if state and state.strip().upper() not in ANALYSIS_STATES:
        return jsonify({"error": f"Unsupported state: {state}"}), 400

    raw_variation = payload.get("variation_percent", 20)
    raw_steps = payload.get("steps", 5)
    if isinstance(raw_variation, bool) or isinstance(raw_steps, bool):
        return jsonify({"error": "Variation and steps must be numbers."}), 400

    try:
        variation_percent = float(raw_variation)
        steps_value = float(raw_steps)
    except (TypeError, ValueError):
        return jsonify({"error": "Variation and steps must be numbers."}), 400

    if not isfinite(variation_percent) or not 0 < variation_percent <= 50:
        return jsonify(
            {"error": "Variation must be greater than 0 and no more than 50%."}
        ), 400

    if not isfinite(steps_value) or not steps_value.is_integer():
        return jsonify({"error": "Steps must be a whole number between 1 and 10."}), 400

    steps = int(steps_value)
    if not 1 <= steps <= 10:
        return jsonify({"error": "Steps must be a whole number between 1 and 10."}), 400

    selected_states = [state.strip().upper()] if state else ANALYSIS_STATES

    try:
        results = []
        for selected_state in selected_states:
            results.append(
                {
                    "forecast": predict_state(
                        selected_state,
                        model_name=model_name,
                    ),
                    "sensitivity": run_sensitivity(
                        selected_state,
                        model_name=model_name,
                        variation=variation_percent / 100,
                        steps=steps,
                    ),
                    "history": get_state_history_summary(selected_state),
                }
            )

        return jsonify(
            {
                "model": model_name,
                "variation_percent": variation_percent,
                "steps": steps,
                "results": results,
            }
        )

    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except FileNotFoundError as error:
        return jsonify({"error": str(error)}), 503