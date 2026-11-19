
from pathlib import Path
import math

import numpy as np
import pandas as pd
import pytest
from flask import Flask, render_template

from machine_learning import config, prediction_service, sensitivity
from app.routes.download import download_bp
from app.routes.explorer import explorer_bp
from app.routes.ml import ml_bp
from app.routes.main import main_bp

from machine_learning.data_preparation import build_forecast_frame
from machine_learning.training import train_all


def synthetic_records(n_units=60, years=range(2018, 2025), seed=0):
    rng = np.random.default_rng(seed)
    fuels = ["Coal", "Natural Gas"]
    factor = {"Coal": 2.2, "Natural Gas": 1.2}
    rows = []
    for unit in range(n_units):
        fuel = fuels[unit % 2]
        state = ["KY", "AL", "GA", "TN", "MS"][unit % 5]
        base_load = rng.uniform(1e4, 1e6)
        for year in years:
            load = base_load * rng.uniform(0.8, 1.2)
            heat = load * rng.uniform(9, 11)
            rows.append({
                "unit_id": unit, "year": year,
                "operating_time": rng.uniform(1000, 8000),
                "gross_load": load, "heat_input": heat,
                "co2_mass": heat * factor[fuel] / 20,
                "so2_mass": heat * factor[fuel] / 100,
                "nox_mass": heat * factor[fuel] / 80,
                "primary_fuel": fuel, "unit_type": "Boiler", "state": state,
            })
    return pd.DataFrame(rows)


@pytest.fixture()
def trained(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODEL_DIR", tmp_path)
    prediction_service.clear_cache()
    df = build_forecast_frame(synthetic_records())
    train_all(df=df, model_dir=tmp_path)
    return df


def baseline_inputs():
    return {
        "gross_load": 5e5, "heat_input": 5e6, "operating_time": 6000,
        "co2_mass_prev": 3e5, "so2_mass_prev": 5e4, "nox_mass_prev": 6e4,
        "primary_fuel": "Coal",
        "unit_type": "Boiler", "state": "KY",
    }


def test_only_consecutive_years_are_paired():
    df = synthetic_records(n_units=2, years=[2018, 2019, 2021])
    frame = build_forecast_frame(df)
    assert set(frame["year"]) == {2018}  # 2019 -> 2021 has a gap


def test_missing_sox_does_not_remove_other_pollutant_targets():
    rows = synthetic_records(n_units=1, years=[2018, 2019, 2020, 2021])
    rows.loc[rows["year"] == 2019, "so2_mass"] = -1

    frame = build_forecast_frame(rows)

    row = frame.loc[frame["year"] == 2018].iloc[0]
    assert row["co2_mass_next"] >= 0
    assert pd.isna(row["so2_mass_next"])


def test_training_data_is_limited_to_requested_states():
    rows = synthetic_records(n_units=10, years=[2018, 2019, 2020, 2021])
    outside_region = rows.copy()
    outside_region["unit_id"] += 100
    outside_region["state"] = "CA"

    frame = build_forecast_frame(pd.concat([rows, outside_region], ignore_index=True))

    assert set(frame["state"]) == set(config.ANALYSIS_STATES)
    assert len(frame) == len(rows) - 10


def test_training_restricts_prepared_input_to_requested_states(tmp_path):
    frame = build_forecast_frame(synthetic_records())
    outside_region = frame.copy()
    outside_region["unit_id"] += 1000
    outside_region["state"] = "CA"

    summaries = train_all(
        df=pd.concat([frame, outside_region], ignore_index=True),
        model_dir=tmp_path,
    )

    assert set(summaries[0]["categories"]["state"]) == set(config.ANALYSIS_STATES)
    assert summaries[0]["train_rows"] == 60 * 4


def test_chronological_split_and_files(trained, tmp_path):
    for pollutant in config.POLLUTANTS:
        for name in config.MODEL_NAMES:
            assert (tmp_path / config.model_filename(pollutant, name)).exists()
    saved = prediction_service.load_model("ridge")
    assert saved["train_target_years"][1] < saved["validation_year"] < saved["test_year"]
    assert saved["training_states"] == list(config.ANALYSIS_STATES)


def test_baseline_is_constant(trained):
    rows = [baseline_inputs(), {**baseline_inputs(), "gross_load": 9e5}]
    preds = prediction_service.predict_rows("baseline_median", rows)
    assert preds[0] == preds[1]


def test_sweep_flags_out_of_range(trained):
    result = sensitivity.oat_sweep(
        "ridge", baseline_inputs(), "gross_load", low=1, high=5e7, steps=10
    )
    assert any(p["out_of_range"] for p in result["points"])
    assert result["points"][0]["pct_change"] is None or math.isfinite(result["points"][0]["pct_change"])


def test_sweep_preserves_a_single_supplied_bound(trained):
    result = sensitivity.oat_sweep(
        "ridge", baseline_inputs(), "gross_load", low=1, steps=3
    )

    assert result["points"][0]["input"] == 1
    assert result["points"][-1]["input"] == pytest.approx(750000)


def test_sweep_rejects_non_finite_bounds(trained):
    with pytest.raises(ValueError, match="finite"):
        sensitivity.oat_sweep(
            "ridge", baseline_inputs(), "gross_load", low=1, high=float("inf")
        )


def test_scenarios_compare_with_baseline(trained):
    result = sensitivity.run_scenarios("ridge", baseline_inputs(), fuel="Natural Gas")
    names = [s["name"] for s in result["scenarios"]]
    assert names[0] == "Baseline" and "Fuel changed to Natural Gas" in names
    assert result["scenarios"][0]["abs_change"] == pytest.approx(0)


def test_invalid_input_rejected(trained):
    with pytest.raises(ValueError):
        prediction_service.normalize_inputs({**baseline_inputs(), "gross_load": -5})


def test_prediction_and_sensitivity_api(trained):
    app = Flask(__name__)
    app.register_blueprint(ml_bp)
    client = app.test_client()

    metrics_response = client.get("/api/ml/metrics")
    assert metrics_response.status_code == 200
    metrics = metrics_response.get_json()
    assert {model["name"] for model in metrics["models"]} == set(config.MODEL_NAMES)
    assert all(model["pollutant"] == "co2" for model in metrics["models"])
    assert metrics["models"][0]["training_states"] == list(config.ANALYSIS_STATES)
    assert metrics["persistence"]["test"]["mae"] >= 0

    prediction_response = client.post(
        "/api/ml/predict", json={"baseline": baseline_inputs()}
    )
    assert prediction_response.status_code == 200
    predictions = prediction_response.get_json()["predictions"]
    assert set(predictions) == set(config.MODEL_NAMES)
    assert all(np.isfinite(value) for value in predictions.values())

    for pollutant in ("sox", "nox"):
        pollutant_metrics = client.get(
            f"/api/ml/metrics?pollutant={pollutant}"
        )
        assert pollutant_metrics.status_code == 200
        assert pollutant_metrics.get_json()["pollutant"] == pollutant
        pollutant_prediction = client.post(
            "/api/ml/predict",
            json={"baseline": baseline_inputs(), "pollutant": pollutant},
        )
        assert pollutant_prediction.status_code == 200
        assert pollutant_prediction.get_json()["pollutant"] == pollutant
        assert all(
            np.isfinite(value)
            for value in pollutant_prediction.get_json()["predictions"].values()
        )
        pollutant_sensitivity = client.post(
            "/api/ml/sensitivity",
            json={
                "baseline": baseline_inputs(),
                "model": "ridge",
                "pollutant": pollutant,
                "variable": "gross_load",
                "min": 1000,
                "max": 900000,
                "steps": 3,
            },
        )
        assert pollutant_sensitivity.status_code == 200
        assert (
            pollutant_sensitivity.get_json()["metadata"]["pollutant"] == pollutant
        )

        pollutant_scenarios = client.post(
            "/api/ml/scenarios",
            json={
                "baseline": baseline_inputs(),
                "model": "ridge",
                "pollutant": pollutant,
            },
        )
        assert pollutant_scenarios.status_code == 200
        assert pollutant_scenarios.get_json()["metadata"]["pollutant"] == pollutant

    sensitivity_response = client.post(
        "/api/ml/sensitivity",
        json={
            "model": "ridge",
            "pollutant": "co2",
            "baseline": baseline_inputs(),
            "variable": "gross_load",
            "min": 1000,
            "max": 900000,
            "steps": 5,
        },
    )
    assert sensitivity_response.status_code == 200
    result = sensitivity_response.get_json()
    assert len(result["points"]) == 5
    assert result["points"][0]["input"] == 1000


def test_sensitivity_api_rejects_non_finite_bounds(trained):
    app = Flask(__name__)
    app.register_blueprint(ml_bp)

    response = app.test_client().post(
        "/api/ml/sensitivity",
        json={
            "model": "ridge",
            "baseline": baseline_inputs(),
            "variable": "gross_load",
            "min": 1,
            "max": float("inf"),
        },
    )

    assert response.status_code == 400
    assert "finite" in response.get_json()["error"]


def test_prediction_api_reports_missing_models(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MODEL_DIR", tmp_path)
    app = Flask(__name__)
    app.register_blueprint(ml_bp)

    response = app.test_client().post(
        "/api/ml/predict", json={"baseline": baseline_inputs()}
    )

    assert response.status_code == 503
    assert "Run train_models.py" in response.get_json()["error"]


def test_units_api_rejects_states_outside_the_region():
    app = Flask(__name__)
    app.register_blueprint(ml_bp)

    client = app.test_client()
    assert client.get("/api/ml/states").get_json()["states"] == list(
        config.ANALYSIS_STATES
    )
    response = client.get("/api/ml/units?state=CA")

    assert response.status_code == 400
    assert "supported analysis states" in response.get_json()["error"]


def test_prediction_api_rejects_unknown_pollutant():
    app = Flask(__name__)
    app.register_blueprint(ml_bp)

    response = app.test_client().post(
        "/api/ml/predict",
        json={"baseline": baseline_inputs(), "pollutant": "pm"},
    )

    assert response.status_code == 400
    assert "CO2, SOX, or NOX" in response.get_json()["error"]


def test_comparison_results_include_prediction_panel():
    template_folder = Path(__file__).resolve().parents[1] / "app" / "templates"
    app = Flask(__name__, template_folder=str(template_folder))
    app.register_blueprint(main_bp)
    app.register_blueprint(explorer_bp)
    app.register_blueprint(download_bp)
    app.register_blueprint(ml_bp)

    with app.test_request_context("/comparisons/results"):
        html = render_template(
            "comparisons_results.html",
            selected_dataset="annual_state",
            selected_metric="co2_mass",
            selected_group_by="state",
            selected_aggregation="mean",
            selected_chart_type="bar",
            selected_year_from="",
            selected_year_to="",
            selected_baseline="AL",
            metric_label="CO2 mass",
            units="short tons",
            comparison_error=None,
            summaries=[{
                "group": "AL",
                "rank": 1,
                "count": 1,
                "missing_count": 0,
                "mean": 10,
                "median": 10,
                "standard_deviation": None,
                "minimum": 10,
                "maximum": 10,
                "comparison_value": 10,
                "difference": 0,
                "percentage_difference": 0,
            }],
        )

    assert "Next-year emissions prediction" in html
    assert 'option value="co2">CO2' in html
    assert 'option value="sox">SOX' in html
    assert 'option value="nox">NOX' in html
    assert 'data-api-root="/api/ml"' in html
    assert "/static/js/ml_panel.js" in html
