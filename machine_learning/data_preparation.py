"""Build the modeling dataset from the Phase 1 database.

Each row is one unit-year (year t). Pollutant targets are measured for the
same unit in year t + 1, and only consecutive years are paired.
"""

import pandas as pd

from machine_learning.config import ANALYSIS_STATES


def restrict_to_analysis_states(frame):
    frame = frame.copy()
    frame["state"] = (
        frame["state"].astype("string").str.strip().str.upper()
    )
    return frame[frame["state"].isin(ANALYSIS_STATES)].copy()


def get_forecast_data():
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

    return build_forecast_frame(pd.DataFrame(rows))


def build_forecast_frame(frame):
    frame = restrict_to_analysis_states(frame)

    frame["year"] = pd.to_numeric(frame["year"], errors="coerce")
    frame["co2_mass"] = pd.to_numeric(
        frame["co2_mass"], errors="coerce"
    )

    frame = frame.dropna(
        subset=["state", "year", "co2_mass"]
    )

    frame = frame[frame["co2_mass"] >= 0]

    frame = frame.drop_duplicates(
        subset=["state", "year"]
    )

    frame = frame.sort_values(
        ["state", "year"]
    ).copy()

    grouped = frame.groupby("state", sort=False)

    next_year = grouped["year"].shift(-1)
    frame["co2_mass_next"] = grouped["co2_mass"].shift(-1)
    frame["target_year"] = frame["year"] + 1

    frame = frame[
        next_year == frame["target_year"]
    ].copy()

    frame = frame.rename(
        columns={"co2_mass": "co2_mass_prev"}
    )

    return frame[
        [
            "state",
            "year",
            "co2_mass_prev",
            "target_year",
            "co2_mass_next",
        ]
    ].reset_index(drop=True)
