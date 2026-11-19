"""Build the modeling dataset from the Phase 1 database.

Each row is one unit-year (year t). Pollutant targets are measured for the
same unit in year t + 1, and only consecutive years are paired.
"""

import numpy as np
import pandas as pd
from sqlalchemy import func

from machine_learning.config import (
    ANALYSIS_STATES,
    CATEGORICAL_FEATURES,
    NUMERIC_FEATURES,
    POLLUTANTS,
)


def coerce_frame(frame):
    """Make numeric columns numeric and missing categories a real NaN."""
    frame = frame.copy()
    for column in NUMERIC_FEATURES:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    for column in CATEGORICAL_FEATURES:
        series = frame[column].astype(object)
        frame[column] = series.where(series.notna(), np.nan)
    return frame


def restrict_to_analysis_states(frame):
    """Keep annual rows for the five states included in the regional model."""
    frame = frame.copy()
    frame["state"] = frame["state"].astype("string").str.strip().str.upper()
    return frame[frame["state"].isin(ANALYSIS_STATES)].copy()


def get_forecast_data():
    # Imported here so the pure-ML modules can be tested without an app context.
    from app import db
    from app.models import AnnualRecord, Facility, Unit

    rows = (
        db.session.query(
            AnnualRecord.unit_id,
            AnnualRecord.reporting_year,
            AnnualRecord.operating_time,
            AnnualRecord.gross_load,
            AnnualRecord.heat_input,
            AnnualRecord.co2_mass,
            AnnualRecord.so2_mass,
            AnnualRecord.nox_mass,
            Unit.primary_fuel,
            Unit.unit_type,
            Facility.state,
        )
        .join(Unit, AnnualRecord.unit_id == Unit.id)
        .join(Facility, Unit.facility_id == Facility.id)
        .all()
    )

    df = pd.DataFrame(
        rows,
        columns=[
            "unit_id", "year", "operating_time", "gross_load", "heat_input",
            "co2_mass", "so2_mass", "nox_mass", "primary_fuel", "unit_type",
            "state",
        ],
    )
    return build_forecast_frame(df)


def build_forecast_frame(df):
    """Pair unit-year features with each pollutant reported one year later."""
    df = restrict_to_analysis_states(df)
    df = df.rename(columns={
        f"{pollutant['previous'][:-5]}": pollutant["previous"]
        for pollutant in POLLUTANTS.values()
    })
    emissions_columns = [
        pollutant["previous"] for pollutant in POLLUTANTS.values()
    ]
    for column in ("operating_time", "gross_load", "heat_input", *emissions_columns):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    for column in emissions_columns:
        df[column] = df[column].where(df[column] >= 0)

    df = df.drop_duplicates(subset=["unit_id", "year"])
    df = df.sort_values(["unit_id", "year"])

    grouped = df.groupby("unit_id")
    next_year = grouped["year"].shift(-1)

    # Only keep the next value when it is exactly one year later (no gaps).
    for pollutant in POLLUTANTS.values():
        previous = pollutant["previous"]
        target = pollutant["target"]
        df[target] = grouped[previous].shift(-1).where(
            next_year == df["year"] + 1
        )
    df["target_year"] = df["year"] + 1

    df = df.dropna(subset=["gross_load", "heat_input"])
    df = df[
        (df["gross_load"] > 0)
        & (df["heat_input"] >= 0)
    ]
    df = df.dropna(subset=[p["target"] for p in POLLUTANTS.values()], how="all")
    return df.reset_index(drop=True)


def get_unit_baseline(unit_id):
    """Latest-year inputs for one unit, used to pre-fill the comparison page."""
    from app import db
    from app.models import AnnualRecord, Facility, Unit

    row = (
        db.session.query(
            AnnualRecord.reporting_year,
            AnnualRecord.operating_time,
            AnnualRecord.gross_load,
            AnnualRecord.heat_input,
            AnnualRecord.co2_mass,
            AnnualRecord.so2_mass,
            AnnualRecord.nox_mass,
            Unit.primary_fuel,
            Unit.unit_type,
            Unit.epa_unit_id,
            Facility.state,
            Facility.facility_name,
        )
        .join(Unit, AnnualRecord.unit_id == Unit.id)
        .join(Facility, Unit.facility_id == Facility.id)
        .filter(AnnualRecord.unit_id == unit_id)
        .filter(func.upper(func.trim(Facility.state)).in_(ANALYSIS_STATES))
        .order_by(AnnualRecord.reporting_year.desc())
        .first()
    )
    if row is None:
        return None

    def number(value):
        return None if value is None else float(value)

    return {
        "label": f"{row.facility_name} — Unit {row.epa_unit_id}",
        "observed_year": int(row.reporting_year),
        "predicted_year": int(row.reporting_year) + 1,
        "inputs": {
            "gross_load": number(row.gross_load),
            "heat_input": number(row.heat_input),
            "operating_time": number(row.operating_time),
            "co2_mass_prev": number(row.co2_mass),
            "so2_mass_prev": number(row.so2_mass),
            "nox_mass_prev": number(row.nox_mass),
            "primary_fuel": row.primary_fuel,
            "unit_type": row.unit_type,
            "state": row.state,
        },
    }
