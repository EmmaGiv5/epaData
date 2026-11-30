"""Build the modeling dataset from the Phase 1 database.

Each row is one unit-year (year t). Pollutant targets are measured for the
same unit in year t + 1, and only consecutive years are paired.
"""
import numpy as np
import pandas as pd

from machine_learning.config import ANALYSIS_STATES


def restrict_to_analysis_states(frame):
    """Keep annual rows for the five states included in the regional model."""
    frame = frame.copy()
    frame["state"] = frame["state"].astype("string").str.strip().str.upper()
    return frame[frame["state"].isin(ANALYSIS_STATES)].copy()


def get_forecast_data():
    # Imported here so the pure-ML modules can be tested without an app context.
    from app import db
    from sqlalchemy import text

    rows = db.session.execute(
        text("""
            SELECT
                "State" AS state,
                "Year" AS year,
                "CO2 Mass (short tons)" AS co2_mass
            FROM public.calc_data_annual
            ORDER BY "State", "Year"
        """)
    ).mappings().all()

    df = pd.DataFrame(rows)
    return build_forecast_frame(df)


def build_forecast_frame(df):
    """Pair each state-year CO2 value with the following year's value."""
    df = restrict_to_analysis_states(df)

    df["year"] = pd.to_numeric(df["year"], errors="coerce")
    df["co2_mass"] = pd.to_numeric(df["co2_mass"], errors="coerce")
    df = df.dropna(subset=["state", "year", "co2_mass"])

    df = df[df["co2_mass"] >= 0]
    df = df.drop_duplicates(subset=["state", "year"])
    df = df.sort_values(["state", "year"]).copy()

    grouped = df.groupby("state", sort=False)
    next_year = grouped["year"].shift(-1)

    df["co2_mass_next"] = grouped["co2_mass"].shift(-1)
    df["target_year"] = df["year"] + 1

    # Keep only pairs where the next record is exactly one year later.
    df = df[next_year == df["target_year"]].copy()

    df = df.rename(columns={"co2_mass": "co2_mass_prev"})

    return df[
        ["state", "year", "co2_mass_prev", "target_year", "co2_mass_next"]
    ].reset_index(drop=True)