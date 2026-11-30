"""Train a baseline and two candidate models on a chronological split.

Split (by the year being predicted):
    train      = all target years before the validation year
    validation = second-most-recent target year
    test       = most recent target year
"""

import json

from app import create_app
import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


from machine_learning.config import (
    CATEGORICAL_FEATURES,
    FEATURES,
    MODEL_DIR,
    MODEL_NAMES,
    NUMERIC_FEATURES,
    TARGET,
)
from machine_learning.data_preparation import get_forecast_data


def _make_pipeline(model_name):
    numeric_pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
        ]
    )

    categorical_pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="most_frequent")),
            ("encoder", OneHotEncoder(handle_unknown="ignore")),
        ]
    )

    preprocessing = ColumnTransformer(
        transformers=[
            ("numeric", numeric_pipeline, NUMERIC_FEATURES),
            ("categorical", categorical_pipeline, CATEGORICAL_FEATURES),
        ]
    )

    if model_name == "ridge":
        estimator = Ridge(alpha=1.0)
    elif model_name == "random_forest":
        estimator = RandomForestRegressor(
            n_estimators=300,
            random_state=42,
            min_samples_leaf=1,
            n_jobs=-1,
        )
    else:
        raise ValueError(f"Unknown model: {model_name}")

    return Pipeline(
        steps=[
            ("preprocessing", preprocessing),
            ("model", estimator),
        ]
    )


def _calculate_metrics(actual, predicted):
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)

    metrics = {
        "mae": float(mean_absolute_error(actual, predicted)),
        "rmse": float(np.sqrt(mean_squared_error(actual, predicted))),
    }

    if len(actual) >= 2:
        metrics["r2"] = float(r2_score(actual, predicted))
    else:
        metrics["r2"] = None

    return metrics


def _train_all():
    frame = get_forecast_data()

    if frame.empty:
        raise ValueError(
            "No consecutive state-year CO2 records were found. "
            "Check calc_data_annual and the configured analysis states."
        )

    frame = frame.dropna(subset=FEATURES + [TARGET]).copy()
    frame["target_year"] = pd.to_numeric(frame["target_year"], errors="coerce")
    frame = frame.dropna(subset=["target_year"])
    frame["target_year"] = frame["target_year"].astype(int)

    train = frame[frame["target_year"] < 2024].copy()
    validation = frame[frame["target_year"] == 2024].copy()
    test = frame[frame["target_year"] == 2025].copy()

    if train.empty:
        raise ValueError("No training records exist for target years before 2024.")

    MODEL_DIR.mkdir(parents=True, exist_ok=True)

    results = {
        "training_rows": int(len(train)),
        "validation_rows": int(len(validation)),
        "test_rows": int(len(test)),
        "models": {},
    }

    for model_name in MODEL_NAMES:
        pipeline = _make_pipeline(model_name)

        X_train = train[FEATURES]
        y_train = train[TARGET].astype(float)
        pipeline.fit(X_train, y_train)

        model_results = {}

        if not validation.empty:
            validation_predictions = pipeline.predict(validation[FEATURES])
            model_results["validation_2024"] = _calculate_metrics(
                validation[TARGET],
                validation_predictions,
            )

        if not test.empty:
            test_predictions = pipeline.predict(test[FEATURES])
            model_results["test_2025"] = _calculate_metrics(
                test[TARGET],
                test_predictions,
            )

        model_path = MODEL_DIR / f"state_co2_{model_name}.joblib"
        joblib.dump(pipeline, model_path)

        results["models"][model_name] = {
            "display_name": MODEL_NAMES[model_name],
            "model_path": str(model_path),
            "metrics": model_results,
        }

    baseline_results = {}

    if not validation.empty:
        baseline_results["validation_2024"] = _calculate_metrics(
            validation[TARGET],
            validation["co2_mass_prev"],
        )

    if not test.empty:
        baseline_results["test_2025"] = _calculate_metrics(
            test[TARGET],
            test["co2_mass_prev"],
        )

    results["persistence_baseline"] = baseline_results

    metrics_path = MODEL_DIR / "state_co2_metrics.json"
    with metrics_path.open("w", encoding="utf-8") as file:
        json.dump(results, file, indent=2)

    return results

def train_all():
    app = create_app()
    with app.app_context():
        return _train_all()

if __name__ == "__main__":
    print(json.dumps(train_all(), indent=2))