"""JSON endpoints used by the prediction / sensitivity panel on Comparisons."""

import math

from flask import Blueprint, jsonify, request
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.models import AnnualRecord, Facility, Unit
from machine_learning import config
from machine_learning.data_preparation import get_unit_baseline
from machine_learning.prediction_service import (
    available_models,
    load_model,
    predict_all,
)
from machine_learning.sensitivity import oat_sweep, run_scenarios

ml_bp = Blueprint("ml", __name__, url_prefix="/api/ml")


def _error(message, status=400):
    return jsonify({"error": message}), status


@ml_bp.errorhandler(ValueError)
def _value_error(exc):
    return _error(str(exc), 400)


@ml_bp.errorhandler(FileNotFoundError)
def _missing_model(exc):
    return _error(str(exc), 503)


@ml_bp.errorhandler(SQLAlchemyError)
def _db_error(exc):
    return _error("Could not load data from the database.", 500)


def _body():
    return request.get_json(silent=True) or {}


def _model_name(data):
    name = data.get("model", "ridge")
    if name not in config.MODEL_NAMES:
        raise ValueError("Choose a valid model.")
    return name


def _pollutant_name(data):
    pollutant = data.get("pollutant", config.DEFAULT_POLLUTANT)
    if pollutant not in config.POLLUTANTS:
        raise ValueError("Choose CO2, SOX, or NOX as the prediction target.")
    return pollutant


def _optional_float(value):
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("Minimum and maximum must be numbers.")
    if not math.isfinite(number):
        raise ValueError("Minimum and maximum must be finite numbers.")
    return number


@ml_bp.route("/metrics")
def metrics():
    pollutant = request.args.get("pollutant", config.DEFAULT_POLLUTANT)
    if pollutant not in config.POLLUTANTS:
        return _error("Choose CO2, SOX, or NOX as the prediction target.")
    names = available_models(pollutant)
    if not names:
        label = config.POLLUTANTS[pollutant]["label"]
        return _error(
            f"No trained {label} models found. Run train_models.py first.", 503
        )

    models = []
    for name in names:
        saved = load_model(name, pollutant)
        models.append({
            "name": name,
            "label": saved["label"],
            "pollutant": saved["pollutant"],
            "pollutant_label": saved["pollutant_label"],
            "metrics": saved["metrics"],
            "params": saved["params"],
            "train_target_years": saved["train_target_years"],
            "validation_year": saved["validation_year"],
            "test_year": saved["test_year"],
            "train_rows": saved["train_rows"],
            "pipeline_version": saved["pipeline_version"],
            "trained_at": saved["trained_at"],
            "features": saved["features"],
            "target": saved["target"],
            "training_states": saved["training_states"],
        })

    reference = load_model(names[0], pollutant)
    return jsonify({
        "models": models,
        "pollutant": pollutant,
        "pollutant_label": config.POLLUTANTS[pollutant]["label"],
        "persistence": reference["persistence"],
        "train_ranges": reference["train_ranges"],
        "categories": reference["categories"],
        "variables": [
            {"key": key, **config.VARIABLES[key]} for key in config.NUMERIC_FEATURES
        ],
        "target_unit": config.TARGET_UNIT,
        "states": list(config.ANALYSIS_STATES),
    })


@ml_bp.route("/states")
def states():
    return jsonify({"states": list(config.ANALYSIS_STATES)})


@ml_bp.route("/units")
def units():
    state = request.args.get("state", "").strip()
    if state not in config.ANALYSIS_STATES:
        return _error("Choose one of the supported analysis states.")
    rows = (
        db.session.query(Unit.id, Facility.facility_name, Unit.epa_unit_id)
        .join(Facility, Unit.facility_id == Facility.id)
        .join(AnnualRecord, AnnualRecord.unit_id == Unit.id)
        .filter(func.upper(func.trim(Facility.state)) == state)
        .distinct()
        .order_by(Facility.facility_name, Unit.epa_unit_id)
        .limit(2000)
        .all()
    )
    return jsonify({
        "units": [
            {"id": r[0], "label": f"{r[1]} — Unit {r[2]}"} for r in rows
        ]
    })


@ml_bp.route("/baseline")
def baseline():
    unit_id = request.args.get("unit_id", type=int)
    if unit_id is None:
        return _error("Choose a unit.")
    result = get_unit_baseline(unit_id)
    if result is None:
        return _error("No annual records were found for that unit.", 404)
    return jsonify(result)


@ml_bp.route("/predict", methods=["POST"])
def predict():
    data = _body()
    pollutant = _pollutant_name(data)
    return jsonify({
        "pollutant": pollutant,
        "pollutant_label": config.POLLUTANTS[pollutant]["label"],
        "target_unit": config.TARGET_UNIT,
        "predictions": predict_all(data.get("baseline") or {}, pollutant),
    })


@ml_bp.route("/sensitivity", methods=["POST"])
def sensitivity_curve():
    data = _body()
    pollutant = _pollutant_name(data)
    return jsonify(oat_sweep(
        _model_name(data),
        data.get("baseline") or {},
        data.get("variable", ""),
        low=_optional_float(data.get("min")),
        high=_optional_float(data.get("max")),
        steps=int(data.get("steps") or 25),
        pollutant=pollutant,
    ))


@ml_bp.route("/scenarios", methods=["POST"])
def scenarios():
    data = _body()
    pollutant = _pollutant_name(data)
    return jsonify(run_scenarios(
        _model_name(data),
        data.get("baseline") or {},
        fuel=(data.get("fuel") or "").strip() or None,
        pollutant=pollutant,
    ))
