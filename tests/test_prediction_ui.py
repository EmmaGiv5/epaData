from pathlib import Path

from flask import Flask
import pandas as pd

from app.routes import ml as ml_routes
from app.routes.download import download_bp
from app.routes.explorer import explorer_bp
from app.routes.main import main_bp
from app.routes.ml import ml_bp
from machine_learning.config import ANALYSIS_STATES
from machine_learning import prediction_service


def create_test_app():
    template_folder = (
        Path(__file__).resolve().parents[1] / "app" / "templates"
    )
    app = Flask(__name__, template_folder=str(template_folder))
    app.register_blueprint(main_bp)
    app.register_blueprint(explorer_bp)
    app.register_blueprint(download_bp)
    app.register_blueprint(ml_bp)
    return app


def test_prediction_page_has_state_selection_and_sidebar_link():
    response = create_test_app().test_client().get("/prediction")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "All five states" in html
    assert all(f'value="{state}"' in html for state in ANALYSIS_STATES)
    assert 'href="/prediction"' in html
    assert "prediction.js" in html
    assert 'data-analysis-url="/api/ml/analysis"' in html
    assert "Analyze sensitivity and trends" in html
    assert "Tukey's 1.5×IQR fences" in html
    assert 'id="analysis-findings" class="finding-grid"' in html


def test_prediction_api_supports_one_state_and_all_five(monkeypatch):
    forecasts = [
        {
            "state": state,
            "latest_year": 2025,
            "latest_co2": 100.0,
            "target_year": 2026,
            "predicted_co2": 105.0,
        }
        for state in ANALYSIS_STATES
    ]
    monkeypatch.setattr(ml_routes, "predict_all_states", lambda model_name: forecasts)
    monkeypatch.setattr(
        ml_routes,
        "predict_state",
        lambda state, model_name: next(
            forecast for forecast in forecasts if forecast["state"] == state
        ),
    )
    client = create_test_app().test_client()

    all_response = client.post("/api/ml/predict", json={"model": "ridge"})
    one_response = client.post(
        "/api/ml/predict",
        json={"state": "KY", "model": "ridge"},
    )

    assert all_response.status_code == 200
    assert [row["state"] for row in all_response.get_json()] == list(
        ANALYSIS_STATES
    )
    assert one_response.status_code == 200
    assert one_response.get_json()["state"] == "KY"
    assert one_response.get_json()["target_year"] == 2026


def test_history_summary_flags_an_unusual_consecutive_year_change(monkeypatch):
    history = pd.DataFrame(
        [
            {"state": "AL", "year": year, "co2_mass": value}
            for year, value in (
                (2015, 100),
                (2016, 101),
                (2017, 102),
                (2018, 103),
                (2019, 104),
                (2020, 50),
                (2021, 51),
            )
        ]
    )
    monkeypatch.setattr(
        prediction_service,
        "get_latest_state_data",
        lambda: history,
    )

    summary = prediction_service.get_state_history_summary("AL")

    assert summary["history_start_year"] == 2015
    assert summary["history_end_year"] == 2021
    assert summary["net_change_percent"] == -49
    assert [row["year"] for row in summary["unusual_observations"]] == [2020, 2021]
    assert summary["outlier_assessment_available"] is True


def test_analysis_api_returns_sensitivity_and_history_for_all_states(monkeypatch):
    monkeypatch.setattr(
        ml_routes,
        "predict_state",
        lambda state, model_name: {
            "state": state,
            "latest_year": 2025,
            "latest_co2": 100.0,
            "target_year": 2026,
            "predicted_co2": 105.0,
        },
    )
    monkeypatch.setattr(
        ml_routes,
        "run_sensitivity",
        lambda state, model_name, variation, steps: {
            "state": state,
            "variation_percent": variation * 100,
            "points": [{"co2_change_percent": 0.0, "input_co2": 100.0}],
        },
    )
    monkeypatch.setattr(
        ml_routes,
        "get_state_history_summary",
        lambda state: {
            "state": state,
            "history_start_year": 2015,
            "history_end_year": 2025,
            "net_change_percent": -10.0,
            "median_annual_change_percent": -1.0,
            "latest_annual_change_percent": 2.0,
            "unusual_observations": [],
            "outlier_assessment_available": True,
        },
    )
    client = create_test_app().test_client()
    response = client.post(
        "/api/ml/analysis",
        json={"model": "ridge", "variation_percent": 20, "steps": 5},
    )
    one_state_response = client.post(
        "/api/ml/analysis",
        json={
            "state": "KY",
            "model": "ridge",
            "variation_percent": 20,
            "steps": 5,
        },
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert [result["forecast"]["state"] for result in payload["results"]] == list(
        ANALYSIS_STATES
    )
    assert payload["results"][0]["sensitivity"]["variation_percent"] == 20
    assert payload["results"][0]["history"]["net_change_percent"] == -10
    assert one_state_response.status_code == 200
    assert [
        row["forecast"]["state"]
        for row in one_state_response.get_json()["results"]
    ] == ["KY"]


def test_analysis_api_rejects_invalid_sensitivity_ranges():
    response = create_test_app().test_client().post(
        "/api/ml/analysis",
        json={"variation_percent": 80, "steps": 5},
    )

    assert response.status_code == 400
    assert "no more than 50%" in response.get_json()["error"]
