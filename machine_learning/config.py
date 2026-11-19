"""Shared settings for the prediction and sensitivity modules."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = PROJECT_ROOT / "saved_models"
PIPELINE_VERSION = "phase2-multipollutant-v3"
ANALYSIS_STATES = ("KY", "AL", "GA", "TN", "MS")

POLLUTANTS = {
    "co2": {
        "label": "CO2",
        "target": "co2_mass_next",
        "previous": "co2_mass_prev",
    },
    "sox": {
        "label": "SOX",
        "target": "so2_mass_next",
        "previous": "so2_mass_prev",
    },
    "nox": {
        "label": "NOX",
        "target": "nox_mass_next",
        "previous": "nox_mass_prev",
    },
}
DEFAULT_POLLUTANT = "co2"

NUMERIC_FEATURES = [
    "gross_load",
    "heat_input",
    "operating_time",
    "co2_mass_prev",
    "so2_mass_prev",
    "nox_mass_prev",
]
CATEGORICAL_FEATURES = [
    "primary_fuel",
    "unit_type",
    "state",
]
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES

# Label and unit for every numeric input, used by the charts and exports.
VARIABLES = {
    "gross_load": {"label": "Gross load", "unit": "MWh"},
    "heat_input": {"label": "Heat input", "unit": "mmBtu"},
    "operating_time": {"label": "Operating time", "unit": "hours"},
    "co2_mass_prev": {"label": "CO2 mass in latest observed year", "unit": "short tons"},
    "so2_mass_prev": {"label": "SOX mass in latest observed year", "unit": "short tons"},
    "nox_mass_prev": {"label": "NOX mass in latest observed year", "unit": "short tons"},
}
TARGET_UNIT = "short tons"

# Whitelist of model ids (also prevents arbitrary file names reaching joblib.load)
MODEL_NAMES = {
    "baseline_median": "Baseline (median)",
    "ridge": "Ridge regression",
    "random_forest": "Random forest",
}


def model_filename(pollutant, model_name):
    """Return a safe artifact filename for a supported pollutant/model pair."""
    if pollutant not in POLLUTANTS:
        raise ValueError(f"Unknown pollutant: {pollutant}")
    if model_name not in MODEL_NAMES:
        raise ValueError(f"Unknown model: {model_name}")
    return f"{pollutant}_{model_name}.joblib"
