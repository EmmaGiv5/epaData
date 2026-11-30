"""Shared settings for the prediction and sensitivity modules."""


from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = PROJECT_ROOT / "saved_models"

PIPELINE_VERSION = "state-co2-v1"

ANALYSIS_STATES = ("AL", "GA", "KY", "MS", "TN")

NUMERIC_FEATURES = ["co2_mass_prev"]
CATEGORICAL_FEATURES = ["state"]

FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES

TARGET = "co2_mass_next"

TARGET_UNIT = "short tons"

MODEL_NAMES = {
    "ridge": "Ridge regression",
    "random_forest": "Random forest",
}

VARIABLES = {
    "co2_mass_prev": {
        "label": "Previous year's CO2 emissions",
        "unit": "short tons",
    },
}

def model_filename(model_name):
    if model_name not in MODEL_NAMES:
        raise ValueError(f"Unknown model: {model_name}")
    return f"state_co2_{model_name}.joblib"
