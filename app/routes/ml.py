from flask import Blueprint, jsonify, request

from machine_learning.config import ANALYSIS_STATES, MODEL_NAMES
from machine_learning.prediction_service import (
    get_model_metrics,
    get_persistence_baseline_metrics,
    get_state_baseline,
    get_state_baselines,
    predict_all_states,
    predict_state,
)
from machine_learning.sensitivity import run_sensitivity

ml_bp = Blueprint("ml", __name__)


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

    if model_name not in MODEL_NAMES:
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

    if model_name not in MODEL_NAMES:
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