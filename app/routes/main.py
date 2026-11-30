# Handles general website pages.

# Such as: project intro, current data coverage, 
# number of facilities, number of units, and navigation

# Creates your first webpage

#import psycopg2
from dotenv import load_dotenv
import os
import re
# Load environment variables from .env
load_dotenv()

# Fetch variables
#DATABASE_URL = os.getenv("DATABASE_URL")

# Connect to the database
#connection = psycopg2.connect(DATABASE_URL)


import csv
import io
import math
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from sqlalchemy import (
    Integer,
    inspect,
    MetaData,
    Table,
    cast,
    func,
    or_,
    select,
    String,
)
from sqlalchemy.exc import SQLAlchemyError

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    Response,
    request,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from app.services.metadata_service import create_dataset_metadata
from app.services.analysis_service import (
    analysis_form_options,
    build_analysis,
)
from app.services.comparison_service import (
    DATASETS as COMPARISON_DATASETS,
    METRICS as COMPARISON_METRICS,
    build_comparison,
    comparison_metrics,
    comparison_options,
    comparison_states,
)

from app import db
from app.models import (
    Dataset,
    Facility,
    Unit,
    AnnualRecord,
    UploadedFile,
    DataProvenance,
    #dataset,
    USER_TYPE_LABELS,
    User,
)

from app.services.metadata_service import create_dataset_metadata
from app.services.validator import (
    read_uploaded_file,
    validate_dataframe,
    get_file_extension,
    normalize_columns,
)

from app.search_utils import (
    normalize_query,
    find_search_fields,
)

#from app.services.campd_service import (
#    CAMPDServiceError,
#    EMISSION_DATASETS,
#    STATE_OPTIONS,
#    build_dataset_filters,
#    fetch_dataset_with_provenance,
#)

from app.services.campd_service import (
    DATASETS as campd_datasets,
    EMISSION_DATASETS,
    STATE_OPTIONS,
    build_dataset_filters,
    fetch_dataset,
    fetch_dataset_with_provenance,
    CAMPDServiceError,
)
from machine_learning.config import ANALYSIS_STATES, MODEL_NAMES


main_bp = Blueprint("main", __name__)


@main_bp.before_app_request
def refresh_user_session():
    user_id = session.get("user_id")
    if user_id is None:
        return None

    user = db.session.get(User, user_id)
    if user is None:
        session.clear()
        return None

    session["user_email"] = user.email
    session["user_name"] = user.name
    session["user_type"] = user.user_type
    return None


TRACI_EMISSIONS_COLUMNS = {
    "CARBON DIOXIDE": "CO2 Mass (short tons)",
    "SULFUR DIOXIDE": "SO2 Mass (short tons)",
    "NITROGEN OXIDES": "NOx Mass (short tons)",
}
SHORT_TON_TO_KILOGRAMS = 907.18474


def _read_traci_factors():
    factor_path = (
        Path(__file__).resolve().parents[2]
        / "CAMPD_Data_NEW"
        / "traci_2_2.csv"
    )
    factors_by_category = {}

    with factor_path.open(encoding="utf-8-sig", newline="") as factor_file:
        reader = csv.DictReader(factor_file)
        if not reader.fieldnames or "Substance Name" not in reader.fieldnames:
            raise ValueError("The TRACI factor file has an invalid format.")

        for row in reader:
            substance = (row.get("Substance Name") or "").strip().upper()
            if substance not in TRACI_EMISSIONS_COLUMNS:
                continue

            for category, raw_factor in row.items():
                if category in (
                    "CAS #",
                    "Formatted CAS #",
                    "Substance Name",
                ):
                    continue
                normalized_category = category.strip().casefold()
                if not (
                    " air (" in normalized_category
                    or "emission to urban air" in normalized_category
                    or "emission to cont. rural air" in normalized_category
                    or "em.airu" in normalized_category
                    or "em.airc" in normalized_category
                ):
                    continue
                if not raw_factor or raw_factor.strip().lower() in ("n/a", "x"):
                    continue

                try:
                    factor_value = float(raw_factor.strip().replace(",", ""))
                except ValueError:
                    continue
                if not math.isfinite(factor_value):
                    continue

                factors_by_category.setdefault(category, {})[
                    substance
                ] = factor_value

    if not factors_by_category:
        raise ValueError("No matching TRACI factors were found.")

    return factors_by_category


def _traci_impact_unit(category):
    if "(" in category and ")" in category:
        factor_unit = category[category.find("(") + 1:category.rfind(")")]
    elif "[" in category and "]" in category:
        factor_unit = category[category.find("[") + 1:category.rfind("]")]
    else:
        return ""
    return factor_unit.split("/", 1)[0].strip()


@main_bp.route("/")
def home():
    return render_template("index.html")


@main_bp.route("/visualize")
def visualize():
    function_key = request.args.get("function", "").strip()
    back_url = request.args.get("back", "").strip()
    if not back_url.startswith("/") or back_url.startswith("//"):
        back_url = url_for("main.calculate")
    functions = {
        "analysis-builder": {
            "name": "Analysis Builder",
            "endpoint": "main.analysis_builder",
            "description": (
                "Filter annual records and choose a chart for the selected "
                "analysis data."
            ),
        },
        "descriptive-stats": {
            "name": "Descriptive Statistics",
            "endpoint": "main.descriptive_stats",
            "description": (
                "Review grouped summaries and distributions for a numeric "
                "emissions variable."
            ),
        },
    }
    selected = functions.get(function_key)
    if selected is None:
        return redirect(url_for("main.calculate"))
    return render_template(
        "visualize.html",
        function_name=selected["name"],
        function_description=selected["description"],
        back_url=(
            back_url
            if back_url != url_for("main.calculate")
            else url_for(selected["endpoint"])
        ),
        calculations_url=url_for("main.calculate"),
    )


@main_bp.route("/analysis-builder/results", endpoint="analysis_builder_results")
@main_bp.route("/analysis-builder")
def analysis_builder():
    show_results = request.endpoint == "main.analysis_builder_results"
    analysis = None
    analysis_error = None
    form_options = {
        "options": {
            "states": [],
            "facilities": [],
            "units": [],
            "fuels": [],
            "unit_types": [],
            "years": [],
        },
        "sources": [{"key": "unit_annual", "label": "Annual unit records"}],
        "source_key": "unit_annual",
        "variables": [],
        "groups": [],
        "chart_types": [],
        "available_fields": [],
    }
    try:
        requested_source = request.args.get("source", "").strip() or None
        form_options = analysis_form_options(requested_source)
        if requested_source and requested_source != form_options["source_key"]:
            raise ValueError("The selected annual dataset is not available.")
        if show_results:
            analysis = build_analysis(
                request.args,
                form_options["options"],
                source_key=form_options["source_key"],
            )
    except (ValueError, TypeError) as exc:
        analysis_error = str(exc)
    except SQLAlchemyError:
        current_app.logger.exception("Unable to build filtered analysis")
        analysis_error = (
            "Could not load annual analysis data. Verify the database "
            "connection and that annual records are available."
        )
    return render_template(
        "analysis_builder.html",
        analysis=analysis,
        analysis_error=analysis_error,
        form_options=form_options,
        show_results=show_results,
    )


@main_bp.route("/analysis-download")
def analysis_download():
    try:
        analysis = build_analysis(request.args)
    except (ValueError, TypeError) as exc:
        return Response(str(exc), status=400, mimetype="text/plain")
    except SQLAlchemyError:
        current_app.logger.exception("Unable to export filtered analysis")
        return Response(
            "Could not load annual analysis data.",
            status=500,
            mimetype="text/plain",
        )

    columns = (
        "state",
        "facility_name",
        "facility_id",
        "unit_id",
        "unit_type",
        "fuel",
        "secondary_fuel",
        "year",
        "operating_time",
        "gross_load",
        "steam_load",
        "heat_input",
        "co2_mass",
        "so2_mass",
        "nox_mass",
        "co2_intensity",
        "so2_intensity",
        "nox_intensity",
        "heat_rate",
        "operating_utilization",
        "previous_year_value",
        "year_over_year_absolute",
        "year_over_year_percent",
        "so2_control",
        "nox_control",
        "pm_control",
        "program_code",
        "latitude",
        "longitude",
    )
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(analysis["rows"])
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="analysis-records.csv"'
        },
    )

@main_bp.route("/calculate", methods=["GET", "POST"])
def calculate():
    if request.method == "POST":
        return redirect(
            url_for("main.factored_calculations"),
            code=307,
        )
    return render_template("calc.html")


@main_bp.get("/prediction/visualize/<chart_type>")
def prediction_visualization(chart_type):
    if chart_type not in ("prediction", "sensitivity"):
        return redirect(url_for("main.prediction"))
    return render_template("prediction_visualization.html", chart_type=chart_type, back_url=url_for("main.prediction"))


@main_bp.get("/prediction")
def prediction():
    return render_template(
        "prediction.html",
        states=ANALYSIS_STATES,
        models=MODEL_NAMES,
    )


@main_bp.route("/factored-calculations", methods=["GET", "POST"])
@main_bp.route(
    "/factored-calculations/results",
    methods=["POST"],
    endpoint="factored_calculations_results",
)
def factored_calculations():


    states = []
    years = []
    facilities = []
    units = []
    fuels = []
    calc_state = ""
    calc_year = ""
    calc_year_from = ""
    calc_year_to = ""
    calc_facility_id = ""
    calc_unit_id = ""
    calc_fuel = ""
    calc_group_by = "state"
    calc_results = []
    calc_state = ""
    calc_year = ""
    calc_submitted = request.method == "POST"
    calc_error = None
    calc_state_only = False


    if not calc_submitted:
        calc_state = request.args.get("state", "").strip()
        calc_year = request.args.get(
            "year",
            request.args.get("year_from", ""),
        ).strip()

    try:
        joined_records = (
            db.session.query(AnnualRecord)
            .join(Unit, AnnualRecord.unit_id == Unit.id)
            .join(Facility, Unit.facility_id == Facility.id)
        )
        has_unit_records = joined_records.first() is not None
        fallback_table = None
        unit_states = set()
        fallback_states = set()
        fallback_years = []
        if has_unit_records:
            unit_states = {
                row[0] for row in joined_records.with_entities(
                    Facility.state
                ).filter(
                    Facility.state.isnot(None)
                ).distinct().order_by(Facility.state).all()
            }
            years = [
                int(row[0]) for row in joined_records.with_entities(
                    AnnualRecord.reporting_year
                ).distinct().order_by(AnnualRecord.reporting_year.desc()).all()
                if int(row[0]) != 2026
            ]
            facilities = [
                {"id": row[0], "name": row[1], "state": row[2]}
                for row in joined_records.with_entities(
                    Facility.epa_facility_id,
                    Facility.facility_name,
                    Facility.state,
                ).distinct().order_by(Facility.facility_name).all()
            ]
            units = [
                {
                    "id": row[0],
                    "label": f"{row[1]} — {row[2]}",
                    "facility_id": row[3],
                }
                for row in joined_records.with_entities(
                    Unit.id,
                    Facility.facility_name,
                    Unit.epa_unit_id,
                    Facility.epa_facility_id,
                ).distinct().order_by(
                    Facility.facility_name,
                    Unit.epa_unit_id,
                ).all()
            ]
            fuels = [
                row[0] for row in joined_records.with_entities(
                    Unit.primary_fuel
                ).filter(
                    Unit.primary_fuel.isnot(None)
                ).distinct().order_by(Unit.primary_fuel).all()
            ]
        if inspect(db.engine).has_table("calc_data_annual"):
            fallback_table = Table(
                "calc_data_annual",
                MetaData(),
                autoload_with=db.engine,
            )
            required_columns = (
                "State",
                "Year",
                *TRACI_EMISSIONS_COLUMNS.values(),
            )
            missing_columns = [
                name for name in required_columns if name not in fallback_table.c
            ]
            if missing_columns:
                raise ValueError(
                    "The calc_data_annual table is missing required columns: "
                    + ", ".join(missing_columns)
                )
            fallback_states = {
                row[0] for row in db.session.execute(
                    select(fallback_table.c["State"])
                    .where(fallback_table.c["State"].is_not(None))
                    .distinct()
                    .order_by(fallback_table.c["State"])
                ).all()
            }
            fallback_years = [
                int(row[0]) for row in db.session.execute(
                    select(fallback_table.c["Year"])
                    .where(fallback_table.c["Year"].is_not(None))
                    .distinct()
                    .order_by(fallback_table.c["Year"].desc())
                ).all()
                if int(row[0]) != 2026
            ]
            years = sorted(
                set(years).union(fallback_years),
                reverse=True,
            )
        states = sorted(unit_states.union(fallback_states))
        if not has_unit_records:
            years = fallback_years

        if request.method == "POST":
            calc_state = request.form.get("state", "").strip()
            calc_year = request.form.get(
                "year",
                request.form.get("year_from", ""),
            ).strip()
            calc_year_from = request.form.get(
                "year_from",
                request.form.get("year", ""),
            ).strip()
            calc_year_to = request.form.get(
                "year_to",
                request.form.get("year", ""),
            ).strip()
            calc_facility_id = request.form.get("facility_id", "").strip()
            calc_unit_id = request.form.get("unit_id", "").strip()
            calc_fuel = request.form.get("fuel", "").strip()
            calc_group_by = request.form.get("group_by", "state").strip()

            if calc_state and calc_state not in states:
                raise ValueError("Choose a state available in the annual data.")
            use_fallback_records = (
                not has_unit_records
                or (calc_state and calc_state not in unit_states)
            )
            calc_state_only = use_fallback_records
            if use_fallback_records and (
                calc_facility_id or calc_unit_id or calc_fuel
            ):
                raise ValueError(
                    "Facility, unit, and fuel filters require normalized "
                    "annual unit records."
                )
            if calc_facility_id and calc_facility_id not in {
                item["id"] for item in facilities
            }:
                raise ValueError("Choose a facility available in the annual records.")
            if calc_unit_id and calc_unit_id not in {
                str(item["id"]) for item in units
            }:
                raise ValueError("Choose a unit available in the annual records.")
            if calc_fuel and calc_fuel not in fuels:
                raise ValueError("Choose a fuel available in the annual records.")
            allowed_groups = (
                ("state", "facility", "unit", "fuel")
                if not use_fallback_records
                else ("state",)
            )
            if calc_group_by not in allowed_groups:
                raise ValueError("Choose a supported impact grouping.")
            if calc_year_from and (
                not calc_year_from.isdigit()
                or int(calc_year_from) not in years
            ):
                raise ValueError("Choose a starting year available in the annual records.")
            if calc_year_to and (
                not calc_year_to.isdigit()
                or int(calc_year_to) not in years
            ):
                raise ValueError("Choose an ending year available in the annual records.")
            if (
                calc_year_from
                and calc_year_to
                and int(calc_year_from) > int(calc_year_to)
            ):
                raise ValueError("The starting year cannot exceed the ending year.")

            factors_by_category = _read_traci_factors()
            groups = {}

            def add_fallback_groups(state_filter=None):
                selections = [
                    fallback_table.c["State"].label("state"),
                    fallback_table.c["Year"].label("year"),
                    *[
                        func.sum(fallback_table.c[column]).label(substance)
                        for substance, column in TRACI_EMISSIONS_COLUMNS.items()
                    ],
                ]
                has_gross_column = "Gross Load (MWh)" in fallback_table.c
                if has_gross_column:
                    selections.append(
                        func.sum(
                            fallback_table.c["Gross Load (MWh)"]
                        ).label("gross_load")
                    )
                fallback_query = select(*selections).group_by(
                    fallback_table.c["State"],
                    fallback_table.c["Year"],
                ).where(fallback_table.c["Year"].is_not(None))
                if state_filter is not None:
                    fallback_query = fallback_query.where(
                        fallback_table.c["State"].in_(state_filter)
                    )
                if calc_year_from:
                    fallback_query = fallback_query.where(
                        fallback_table.c["Year"] >= int(calc_year_from)
                    )
                if calc_year_to:
                    fallback_query = fallback_query.where(
                        fallback_table.c["Year"] <= int(calc_year_to)
                    )
                for emission_group in db.session.execute(
                    fallback_query
                ).mappings():
                    label = emission_group["state"] or "(Missing state)"
                    group_key = (label, int(emission_group["year"]))
                    bucket = groups.setdefault(group_key, {
                        "states": {emission_group["state"] or ""},
                        "emissions": {},
                        "gross_load": 0.0,
                        "has_gross_load": False,
                    })
                    for substance in TRACI_EMISSIONS_COLUMNS:
                        mass = emission_group[substance]
                        if mass is not None and math.isfinite(float(mass)):
                            bucket["emissions"][substance] = float(mass)
                    if (
                        has_gross_column
                        and emission_group["gross_load"] is not None
                        and math.isfinite(float(emission_group["gross_load"]))
                    ):
                        bucket["gross_load"] = float(
                            emission_group["gross_load"]
                        )
                        bucket["has_gross_load"] = True

            if not use_fallback_records:
                query = joined_records
                if calc_state:
                    query = query.filter(Facility.state == calc_state)
                if calc_facility_id:
                    query = query.filter(
                        Facility.epa_facility_id == calc_facility_id
                    )
                if calc_unit_id:
                    query = query.filter(Unit.id == int(calc_unit_id))
                if calc_fuel:
                    query = query.filter(Unit.primary_fuel == calc_fuel)
                if calc_year_from:
                    query = query.filter(
                        AnnualRecord.reporting_year >= int(calc_year_from)
                    )
                if calc_year_to:
                    query = query.filter(
                        AnnualRecord.reporting_year <= int(calc_year_to)
                    )

                for record, facility, unit in query.with_entities(
                    AnnualRecord,
                    Facility,
                    Unit,
                ).all():
                    if calc_group_by == "facility":
                        label = facility.facility_name or "(Missing facility)"
                    elif calc_group_by == "unit":
                        label = f"{facility.facility_name} — Unit {unit.epa_unit_id}"
                    elif calc_group_by == "fuel":
                        label = unit.primary_fuel or "(Missing fuel)"
                    else:
                        label = facility.state or "(Missing state)"

                    group_key = (label, record.reporting_year)
                    bucket = groups.setdefault(group_key, {
                        "states": set(),
                        "emissions": {},
                        "gross_load": 0.0,
                        "has_gross_load": False,
                    })
                    bucket["states"].add(facility.state or "")
                    for substance, column_name in TRACI_EMISSIONS_COLUMNS.items():
                        record_attribute = {
                            "CO2 Mass (short tons)": "co2_mass",
                            "SO2 Mass (short tons)": "so2_mass",
                            "NOx Mass (short tons)": "nox_mass",
                        }[column_name]
                        mass = getattr(record, record_attribute)
                        if mass is not None:
                            mass = float(mass)
                            if not math.isfinite(mass):
                                continue
                            bucket["emissions"][substance] = (
                                bucket["emissions"].get(substance, 0.0)
                                + mass
                            )
                    if record.gross_load is not None:
                        gross_load = float(record.gross_load)
                        if math.isfinite(gross_load):
                            bucket["gross_load"] += gross_load
                            bucket["has_gross_load"] = True
                if (
                    fallback_table is not None
                    and calc_group_by == "state"
                    and not calc_facility_id
                    and not calc_unit_id
                    and not calc_fuel
                ):
                    fallback_only_states = fallback_states - unit_states
                    if fallback_only_states:
                        add_fallback_groups(fallback_only_states)
            else:
                add_fallback_groups({calc_state} if calc_state else None)

            for (group_label, group_year), bucket in groups.items():
                state_label = next(
                    iter(bucket["states"]),
                    "",
                ) or group_label
                for category, category_factors in factors_by_category.items():
                    impact_value = 0.0
                    contributing_substances = []
                    for substance, factor in category_factors.items():
                        mass = bucket["emissions"].get(substance)
                        if mass is None:
                            continue
                        mass_kg = float(mass) * SHORT_TON_TO_KILOGRAMS
                        impact_value += mass_kg * factor
                        contributing_substances.append(substance)
                    if not contributing_substances:
                        continue
                    unit_start = category.find("(")
                    unit_end = category.rfind(")")
                    impact_unit = (
                        category[unit_start + 1:unit_end]
                        if unit_start >= 0 and unit_end > unit_start
                        else ""
                    )
                    impact_per_mwh = None
                    if bucket["has_gross_load"] and bucket["gross_load"] > 0:
                        impact_per_mwh = impact_value / bucket["gross_load"]
                    calc_results.append({
                        "state": state_label,
                        "group": group_label,
                        "year": group_year,
                        "category": category.split(" (", 1)[0],
                        "value": impact_value,
                        "unit": impact_unit,
                        "impact_per_mwh": impact_per_mwh,
                        "substances": ", ".join(contributing_substances),
                    })


    except (SQLAlchemyError, OSError, ValueError) as exc:


        current_app.logger.exception(
            "Factored calculation failed"
        )


        calc_error = str(exc)


    return render_template(
        (
            "factored_calculations_results.html"
            if calc_submitted
            else "factored_calculations.html"
        ),
        states=states,
        years=years,
        calc_state=calc_state,
        calc_year=calc_year,
        calc_year_from=calc_year_from,
        calc_year_to=calc_year_to,
        calc_facility_id=calc_facility_id,
        calc_unit_id=calc_unit_id,
        calc_fuel=calc_fuel,
        calc_group_by=calc_group_by,
        calc_results=calc_results,
        calc_submitted=calc_submitted,
        calc_error=calc_error,
        calc_state_only=calc_state_only,
    )


@main_bp.route("/check-calc-columns")
def check_calc_columns():
    inspector = inspect(db.engine)
    if not inspector.has_table("calc_data_annual"):
        return {"table": "calc_data_annual", "columns": []}
    annual_data = Table("calc_data_annual", MetaData(), autoload_with=db.engine)
    return {"table": "calc_data_annual", "columns": list(annual_data.c.keys())}


@main_bp.route(
    "/descriptive-stats/results",
    endpoint="descriptive_stats_results",
)
@main_bp.route("/descriptive-stats", endpoint="descriptive_stats")
def descriptive_stats():
    dataset_key = request.args.get("dataset", "annual_state").strip()
    variable = request.args.get("variable", "gross_load").strip()
    group_by = request.args.get("group_by", "").strip()
    selected_percentiles = request.args.get("percentiles", "").strip()

    datasets = {
        "annual_state": ("calc_data_annual", "calc_data"),
        "annual_facility": ("annual_emissions_facility",),
        "hourly_state": ("calc_data_hourly",),
        "hourly_facility": ("hourly_emissions_facility",),
    }
    variable_columns = {
        "gross_load": ("Gross Load (MWh)", "Gross Load (MW)", "gross_load"),
        "steam_load": (
            "Steam Load (1000 lb)",
            "Steam Load (1000 lb/hr)",
            "steam_load",
        ),
        "co2_mass": ("CO2 Mass (short tons)", "co2_mass"),
        "so2_mass": (
            "SO2 Mass (short tons)",
            "SO2 Mass (lbs)",
            "so2_mass",
        ),
        "nox_mass": ("NOx Mass (short tons)", "NOx Mass (lbs)", "nox_mass"),
        "heat_input": ("Heat Input (mmBtu)", "heat_input"),
    }
    group_columns = {
        "state": ("State", "state"),
        "year": ("Year", "year"),
        "facility_name": ("Facility Name", "facility_name"),
    }
    selected_dataset = dataset_key or "annual_state"
    selected_variable = variable or "gross_load"
    stats = []
    stats_error = None

    if request.endpoint == "main.descriptive_stats":
        return render_template(
            "descriptive_stats.html",
            selected_dataset=selected_dataset,
            selected_variable=selected_variable,
            selected_group_by=group_by,
            selected_percentiles=selected_percentiles,
        )

    try:
        if selected_dataset not in datasets:
            raise ValueError("Choose a supported dataset.")
        if selected_variable not in variable_columns:
            raise ValueError("Choose a supported numeric variable.")

        percentile_values = []
        if selected_percentiles:
            for value in selected_percentiles.split(","):
                percentile = float(value.strip())
                if not 0 <= percentile <= 100:
                    raise ValueError(
                        "Percentiles must be between 0 and 100."
                    )
                if percentile not in percentile_values:
                    percentile_values.append(percentile)

        inspector = inspect(db.engine)
        dataset_table = None
        query_from = None
        normalized_value_column = None
        normalized_group_column = None

        for table_name in datasets[selected_dataset]:
            if inspector.has_table(table_name):
                dataset_table = Table(
                    table_name,
                    MetaData(),
                    autoload_with=db.engine,
                )
                query_from = dataset_table
                break

        if dataset_table is None:
            normalized_tables = (
                "annual_records",
                "units",
                "facilities",
            )
            if (
                selected_dataset == "annual_facility"
                and all(inspector.has_table(name) for name in normalized_tables)
            ):
                annual_table = Table(
                    "annual_records", MetaData(), autoload_with=db.engine
                )
                unit_table = Table("units", MetaData(), autoload_with=db.engine)
                facility_table = Table(
                    "facilities", MetaData(), autoload_with=db.engine
                )
                query_from = (
                    annual_table
                    .join(unit_table, annual_table.c.unit_id == unit_table.c.id)
                    .join(
                        facility_table,
                        unit_table.c.facility_id == facility_table.c.id,
                    )
                )
                normalized_values = {
                    "gross_load": ("gross_load",),
                    "steam_load": ("steam_load",),
                    "co2_mass": ("co2_mass",),
                    "so2_mass": ("so2_mass",),
                    "nox_mass": ("nox_mass",),
                    "heat_input": ("heat_input",),
                }
                normalized_value_column = next(
                    (
                        annual_table.c[name]
                        for name in normalized_values[selected_variable]
                        if name in annual_table.c
                    ),
                    None,
                )
                normalized_groups = {
                    "state": facility_table.c.state,
                    "year": annual_table.c.reporting_year,
                    "facility_name": facility_table.c.facility_name,
                }
                if group_by:
                    if group_by not in normalized_groups:
                        raise ValueError("Choose a supported grouping field.")
                    normalized_group_column = normalized_groups[group_by]
            else:
                labels = {
                    "annual_state": "Annual state",
                    "annual_facility": "Annual facility",
                    "hourly_state": "Hourly state",
                    "hourly_facility": "Hourly facility",
                }
                raise ValueError(
                    f"The {labels[selected_dataset]} dataset is not available "
                    "in the connected database."
                )

        if dataset_table is not None:
            value_column = next(
                (
                    dataset_table.c[name]
                    for name in variable_columns[selected_variable]
                    if name in dataset_table.c
                ),
                None,
            )
            if value_column is None:
                raise ValueError(
                    f"The selected dataset does not contain a "
                    f"{selected_variable.replace('_', ' ')} column."
                )
            normalized_value_column = value_column

        query_columns = [normalized_value_column.label("value")]
        group_column = None
        if dataset_table is not None and group_by:
            if group_by not in group_columns:
                raise ValueError("Choose a supported grouping field.")
            if (
                selected_dataset.startswith("hourly_")
                and group_by == "year"
                and "Date" in dataset_table.c
            ):
                group_column = cast(
                    func.substr(cast(dataset_table.c["Date"], String), 1, 4),
                    Integer,
                )
            elif (
                selected_dataset.startswith("hourly_")
                and group_by == "year"
                and "date" in dataset_table.c
            ):
                group_column = cast(
                    func.substr(cast(dataset_table.c["date"], String), 1, 4),
                    Integer,
                )
            else:
                group_column = next(
                    (
                        dataset_table.c[name]
                        for name in group_columns[group_by]
                        if name in dataset_table.c
                    ),
                    None,
                )
            if group_column is None:
                raise ValueError(
                    "The selected dataset does not contain the chosen "
                    "grouping field."
                )
        elif normalized_group_column is not None:
            group_column = normalized_group_column

        if normalized_value_column is None:
            raise ValueError(
                f"The selected dataset does not contain a "
                f"{selected_variable.replace('_', ' ')} column."
            )

        if group_column is not None:
            query_columns.append(group_column.label("group_value"))

        records = db.session.execute(
            select(*query_columns).select_from(query_from)
        ).mappings().all()
        buckets = {}
        if group_column is None:
            buckets["All records"] = [row["value"] for row in records]
        else:
            for row in records:
                group_value = row["group_value"]
                if group_value is None:
                    group_label = "(Missing group)"
                elif group_by == "year":
                    group_label = str(int(group_value))
                else:
                    group_label = str(group_value)
                buckets.setdefault(group_label, []).append(row["value"])

        if not buckets and group_column is None:
            buckets["All records"] = []

        for group_label, raw_values in sorted(
            buckets.items(),
            key=lambda item: item[0],
        ):
            numeric_values = pd.to_numeric(
                pd.Series(raw_values, dtype="object"),
                errors="coerce",
            ).dropna()
            values = numeric_values.to_numpy(dtype=float)
            values = values[np.isfinite(values)]
            count = len(values)
            missing_count = len(raw_values) - count

            if count:
                q1, median, q3 = np.percentile(values, [25, 50, 75])
                standard_deviation = (
                    float(np.std(values, ddof=1)) if count > 1 else None
                )
                percentile_results = {
                    f"{percentile:g}": float(
                        np.percentile(values, percentile)
                    )
                    for percentile in percentile_values
                }
                stats.append({
                    "group": group_label,
                    "count": count,
                    "missing_count": missing_count,
                    "minimum": float(np.min(values)),
                    "maximum": float(np.max(values)),
                    "mean": float(np.mean(values)),
                    "median": float(median),
                    "standard_deviation": standard_deviation,
                    "q1": float(q1),
                    "q3": float(q3),
                    "iqr": float(q3 - q1),
                    "percentiles": percentile_results,
                })
            else:
                stats.append({
                    "group": group_label,
                    "count": 0,
                    "missing_count": missing_count,
                    "minimum": None,
                    "maximum": None,
                    "mean": None,
                    "median": None,
                    "standard_deviation": None,
                    "q1": None,
                    "q3": None,
                    "iqr": None,
                    "percentiles": {
                        f"{percentile:g}": None
                        for percentile in percentile_values
                    },
                })

    except (ValueError, TypeError) as exc:
        stats_error = str(exc)
    except SQLAlchemyError:
        current_app.logger.exception(
            "Unable to calculate descriptive statistics"
        )
        stats_error = (
            "Could not load statistics data. Verify the database connection "
            "and that the selected dataset is available."
        )

    return render_template(
        "descriptive_stats_results.html",
        selected_dataset=selected_dataset,
        selected_variable=selected_variable,
        selected_group_by=group_by,
        selected_percentiles=selected_percentiles,
        stats=stats,
        stats_error=stats_error,
    )

@main_bp.route("/comparisons/results", endpoint="comparisons_results")
@main_bp.route("/comparisons", endpoint="comparisons")
def comparisons():
    requested_dataset_key = request.args.get("dataset", "annual_state").strip()
    dataset_key = (
        requested_dataset_key
        if requested_dataset_key in COMPARISON_DATASETS
        else "annual_state"
    )

    metric_key = request.args.get("metric", "co2_mass").strip()
    group_by_provided = "group_by" in request.args
    group_key = request.args.get("group_by", "state").strip()
    aggregation = request.args.get("aggregation", "mean").strip()
    chart_type = request.args.get("chart", "bar").strip()
    baseline = request.args.get("baseline", "").strip()
    requested_states = request.args.getlist("states")
    states_filter_present = (
        request.args.get("states_filter_present") == "1"
    )
    year_from_text = request.args.get("year_from", "").strip()
    year_to_text = request.args.get("year_to", "").strip()

    datasets = [
        {"key": key, "label": value["label"]}
        for key, value in COMPARISON_DATASETS.items()
    ]
    available_groups = []
    available_metrics = []
    available_states = []
    selected_states = []
    summaries = []
    units = ""
    baseline_label = ""
    metric_label = ""
    comparison_error = None

    try:
        available_groups = comparison_options(dataset_key)
        available_metrics = comparison_metrics(dataset_key)
        available_states = comparison_states(dataset_key)
        if states_filter_present and not requested_states:
            raise ValueError("Select at least one state to compare.")
        if requested_states:
            invalid_states = set(requested_states) - set(available_states)
            if invalid_states:
                raise ValueError(
                    "Choose states available in the selected dataset."
                )
            selected_states = list(dict.fromkeys(requested_states))
        else:
            selected_states = available_states
        if requested_dataset_key not in COMPARISON_DATASETS:
            raise ValueError("Choose a supported comparison dataset.")

        metric_keys = {item["key"] for item in available_metrics}
        if metric_key not in metric_keys and "metric" in request.args:
            raise ValueError("Choose a measurement available in this dataset.")
        if metric_key not in metric_keys:
            metric_key = (
                "co2_mass" if "co2_mass" in metric_keys
                else (available_metrics[0]["key"] if available_metrics else "")
            )
        group_keys = {item["key"] for item in available_groups}
        if group_by_provided and group_key and group_key not in group_keys:
            raise ValueError("Choose a comparison group available in this dataset.")
        if not group_by_provided and available_groups:
            group_key = (
                "state" if "state" in group_keys else available_groups[0]["key"]
            )
        if aggregation not in ("mean", "sum"):
            raise ValueError("Choose mean or total as the comparison statistic.")
        if chart_type not in ("bar", "line"):
            raise ValueError("Choose a supported comparison chart.")
        if (
            aggregation == "sum"
            and metric_key in metric_keys
            and "columns" not in COMPARISON_METRICS[metric_key]
        ):
            raise ValueError(
                "Totals are only meaningful for raw measurements. "
                "Use mean for intensities and heat rate."
            )

        if year_from_text and not year_from_text.isdigit():
            raise ValueError("The starting year must be a whole number.")
        if year_to_text and not year_to_text.isdigit():
            raise ValueError("The ending year must be a whole number.")
        year_from = int(year_from_text) if year_from_text else None
        year_to = int(year_to_text) if year_to_text else None
        if year_from is not None and year_to is not None and year_from > year_to:
            raise ValueError("The starting year cannot exceed the ending year.")

        if metric_key and request.endpoint == "main.comparisons_results":
            result = build_comparison(
                dataset_key=dataset_key,
                metric_key=metric_key,
                group_key=group_key,
                aggregation=aggregation,
                baseline=baseline,
                year_from=year_from,
                year_to=year_to,
                states=(
                    selected_states
                    if set(selected_states) != set(available_states)
                    else None
                ),
            )
            summaries = result["summaries"]
            available_groups = result["available_groups"]
            units = result["units"]
            baseline_label = result["baseline"]
            metric_label = result["metric_label"]
        else:
            comparison_error = (
                "The selected dataset does not contain supported numeric measurements."
            )
    except (ValueError, TypeError) as exc:
        comparison_error = str(exc)
    except SQLAlchemyError:
        current_app.logger.exception("Unable to load comparison data")
        comparison_error = (
            "Could not load comparison data. Check the database connection "
            "and the selected dataset tables."
        )

    if (
        request.endpoint == "main.comparisons_results"
        and not request.args
        and comparison_error is None
    ):
        comparison_error = "Submit the comparison form to calculate results."

    return render_template(
        (
            "comparisons_results.html"
            if request.endpoint == "main.comparisons_results"
            else "comparisons.html"
        ),
        datasets=datasets,
        available_metrics=available_metrics,
        available_groups=available_groups,
        available_states=available_states,
        selected_states=selected_states,
        selected_dataset=dataset_key,
        selected_metric=metric_key,
        selected_group_by=group_key,
        selected_aggregation=aggregation,
        selected_baseline=baseline_label or baseline,
        metric_label=metric_label or metric_key.replace("_", " "),
        selected_year_from=year_from_text,
        selected_year_to=year_to_text,
        summaries=summaries,
        units=units,
        selected_chart_type=chart_type,
        comparison_error=comparison_error,
    )


@main_bp.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        user = User.query.filter_by(email=email).first()

        if user and user.check_password(password):
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if (
                user.login_available_at is not None
                and user.login_available_at > now
            ):
                available_at = user.login_available_at.strftime(
                    "%Y-%m-%d %H:%M UTC"
                )
                flash(
                    "Account verification is pending. You can log in after "
                    f"{available_at}.",
                    "error",
                )
                return render_template("login.html")

            session.clear()
            session["user_id"] = user.id
            session["user_email"] = user.email
            session["user_name"] = user.name
            session["user_type"] = user.user_type

            flash("Login successful!", "success")

            return redirect(url_for("main.home"))

        flash(
            "Invalid email or password.",
            "error"
        )

    return render_template("login.html")


@main_bp.route("/logout")
def logout():

    session.clear()

    flash(
        "You have been logged out.",
        "success"
    )

    return redirect(
        url_for("main.login")
    )


@main_bp.route("/create-user", methods=["GET", "POST"])
def create_user():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        name = request.form.get("name", "").strip()
        user_type = request.form.get("user_type", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get(
            "confirm_password",
            ""
        )
        form_data = {
            "email": email,
            "name": name,
            "user_type": user_type,
        }

        if not email or not name or not password or not confirm_password:
            flash("Complete all required fields.", "error")
            return render_template(
                "create_user.html",
                user_types=USER_TYPE_LABELS,
                form_data=form_data,
            )

        if user_type not in USER_TYPE_LABELS:
            flash("Choose a valid account type.", "error")
            return render_template(
                "create_user.html",
                user_types=USER_TYPE_LABELS,
                form_data=form_data,
            )

        # Check that the passwords match
        if password != confirm_password:

            flash(
                "Passwords do not match.",
                "error"
            )

            return render_template(
                "create_user.html",
                user_types=USER_TYPE_LABELS,
                form_data=form_data,
            )

        # Check whether the email already exists
        existing_user = User.query.filter_by(
            email=email
        ).first()

        if existing_user:

            flash(
                "An account with that email already exists.",
                "error"
            )

            return render_template(
                "create_user.html",
                user_types=USER_TYPE_LABELS,
                form_data=form_data,
            )

        # Create the new user
        login_available_at = (
            datetime.now(timezone.utc).replace(tzinfo=None)
            + timedelta(days=1)
        )
        user = User(
            email=email,
            name=name,
            user_type=user_type,
            login_available_at=login_available_at,
        )

        user.set_password(password)

        db.session.add(user)
        db.session.commit()

        flash(
            "Account created. Verification is pending; you can log in "
            "after 24 hours.",
            "success"
        )

        return redirect(
            url_for("main.login")
        )

    return render_template(
        "create_user.html",
        user_types=USER_TYPE_LABELS,
        form_data={},
    )


@main_bp.route("/forgot-password")
def forgot_password():
    return render_template("forgot_password.html")


@main_bp.route("/upload", methods=["GET", "POST"])
def upload():
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id is not None else None
    if user is None:
        session.clear()
        return redirect(url_for("main.login"))
    if not user.can_add_data:
        abort(403, description="Your account type does not permit data uploads.")

    validation_results = None
    preview = None
    filename = None
    saved_filename = None

    if request.method == "POST":

        # Approval request
        if request.form.get("action") == "approve":

            saved_filename = request.form.get("saved_filename")

            if not saved_filename:
                flash("No validated file was found.", "error")
                return redirect(url_for("main.upload"))

            file_path = os.path.join(
                current_app.config["UPLOAD_FOLDER"],
                saved_filename,
            )

            if not os.path.exists(file_path):
                flash("The uploaded file could not be found.", "error")
                return redirect(url_for("main.upload"))

            original_filename = secure_filename(
                request.form.get("original_filename")
                or saved_filename
            )

            already_imported = Dataset.query.filter_by(
                original_filename=original_filename,
                data_source="EPA uploaded file",
            ).first()

            if already_imported is not None:
                flash(
                    "This dataset has already been imported.",
                    "error",
                )
                return redirect(url_for("main.upload"))

            try:
                dataframe = read_uploaded_file(file_path)
                dataframe = normalize_columns(dataframe)

                validation_results = validate_dataframe(dataframe)

                if not validation_results["valid"]:
                    flash(
                        "The file cannot be imported because it did not pass validation.",
                        "error",
                    )

                    return render_template(
                        "upload.html",
                        validation_results=validation_results,
                        preview=dataframe.head(10).to_html(
                            classes="data-preview",
                            index=False
                        ),
                        filename=request.form.get("original_filename"),
                        saved_filename=saved_filename,
                    )

                imported_count, updated_count = import_dataframe(
                    dataframe,
                    original_filename,
                )

                flash(
                    f"Import successful. {imported_count} annual records were processed; "
                    f"{updated_count} existing records were updated.",
                    "success",
                )

                return redirect(url_for("main.upload"))

            except Exception as exc:
                db.session.rollback()

                flash(
                    f"Import failed: {exc}",
                    "error",
                )

                return render_template(
                    "upload.html",
                    validation_results=validation_results,
                    preview=preview,
                    filename=filename,
                    saved_filename=saved_filename,
                )

        # Normal upload/validation
        uploaded_file = request.files.get("file")

        if not uploaded_file or not uploaded_file.filename:
            flash("Please select a file.", "error")
            return redirect(url_for("main.upload"))

        filename = secure_filename(uploaded_file.filename)

        extension = get_file_extension(filename)

        if extension not in {".csv", ".xlsx", ".xls"}:
            flash(
                "Unsupported file type. Please upload CSV or Excel.",
                "error",
            )
            return redirect(url_for("main.upload"))

        upload_folder = current_app.config["UPLOAD_FOLDER"]

        os.makedirs(upload_folder, exist_ok=True)

        saved_filename = (
            f"{uuid.uuid4().hex}{extension}"
        )

        file_path = os.path.join(
            upload_folder,
            saved_filename,
        )

        uploaded_file.save(file_path)

        try:
            dataframe = read_uploaded_file(file_path)

            dataframe = normalize_columns(dataframe)

            print("Original Columns")
            print(list(
                read_uploaded_file(file_path).columns
            ))

            print("Normalized Columns")
            print(list(dataframe.columns))

            validation_results = validate_dataframe(
                dataframe
            )

            preview = dataframe.head(10).to_html(
                classes="data-preview",
                index=False,
            )

        except Exception as exc:

            flash(
                f"Validation failed: {exc}",
                "error",
            )

            return render_template(
                "upload.html",
                validation_results=None,
                preview=None,
                filename=filename,
                saved_filename=None,
            )

    return render_template(
        "upload.html",
        validation_results=validation_results,
        preview=preview,
        filename=filename,
        saved_filename=saved_filename,
    )


def import_dataframe(dataframe, original_filename):

    # ---------------------------------------------------------
    # Determine the reporting years in the uploaded dataset
    # ---------------------------------------------------------

    years = sorted(
        dataframe["reporting_year"]
        .dropna()
        .astype(int)
        .unique()
        .tolist()
    )

    if len(years) == 1:
        dataset_reporting_year = years[0]
        year_description = str(years[0])
    else:
        dataset_reporting_year = None
        year_description = (
            f"{years[0]}-{years[-1]}"
            if years
            else "Unknown"
        )

    # ---------------------------------------------------------
    # Create the Dataset
    # ---------------------------------------------------------

    dataset = Dataset(
        dataset_name=os.path.splitext(
            original_filename
        )[0],
        data_source="EPA uploaded file",
        reporting_year=dataset_reporting_year,
        retrieval_upload_date=datetime.utcnow(),
        original_filename=original_filename,
        raw_record_count=len(dataframe),
        accepted_record_count=0,
        notes=(
            "Imported through epaData upload workflow. "
            f"Reporting years: {year_description}."
        ),
    )

    db.session.add(dataset)
    db.session.flush()

    # ---------------------------------------------------------
    # Create UploadedFile record
    # ---------------------------------------------------------

    uploaded = UploadedFile(
        dataset_id=dataset.id,
        original_filename=original_filename,
        stored_filename=original_filename,
        file_type=get_file_extension(
            original_filename
        ).replace(".", ""),
        file_size=0,
        upload_date=datetime.utcnow(),
        status="imported",
    )

    db.session.add(uploaded)

    # ---------------------------------------------------------
    # Caches prevent duplicate facilities and units
    # ---------------------------------------------------------

    facility_cache = {}
    unit_cache = {}

    imported_count = 0
    updated_count = 0

    # ---------------------------------------------------------
    # Import each row
    # ---------------------------------------------------------

    for _, row in dataframe.iterrows():

        # -----------------------------------------------------
        # Facility
        # -----------------------------------------------------

        facility_key = str(
            row["epa_facility_id"]
        )

        if facility_key not in facility_cache:

            facility = Facility.query.filter_by(
                epa_facility_id=facility_key
            ).one_or_none()

            if facility is None:
                facility = Facility(
                    dataset_id=dataset.id,
                    epa_facility_id=facility_key,
                    facility_name=str(
                        row["facility_name"]
                    ),
                    state=str(
                        row["state"]
                    ),
                    source_category=None
                )

                db.session.add(facility)
                db.session.flush()

            facility_cache[facility_key] = facility

        facility = facility_cache[facility_key]

        # -----------------------------------------------------
        # Unit
        # -----------------------------------------------------

        unit_key = (
            facility.id,
            str(row["epa_unit_id"])
        )

        if unit_key not in unit_cache:

            unit = Unit.query.filter_by(
                facility_id=facility.id,
                epa_unit_id=str(row["epa_unit_id"]),
            ).one_or_none()

            if unit is None:
                unit = Unit(
                    facility_id=facility.id,
                    epa_unit_id=str(
                        row["epa_unit_id"]
                    ),
                    unit_type=(
                        None
                        if str(row["unit_type"]) == "nan"
                        else str(row["unit_type"])
                    ),
                    primary_fuel=(
                        None
                        if str(row["primary_fuel"]) == "nan"
                        else str(row["primary_fuel"])
                    ),
                    secondary_fuel=(
                        None
                        if str(row["secondary_fuel"]) == "nan"
                        else str(row["secondary_fuel"])
                    ),
                )

                db.session.add(unit)
                db.session.flush()

            unit_cache[unit_key] = unit

        unit = unit_cache[unit_key]

        # -----------------------------------------------------
        # Annual Record
        # -----------------------------------------------------

        record_values = {
            "unit_id": unit.id,
            "reporting_year": int(row["reporting_year"]),
            "operating_time": (
                None
                if str(row["operating_time"]) == "nan"
                else float(row["operating_time"])
            ),
            "gross_load": (
                None
                if str(row["gross_load"]) == "nan"
                else float(row["gross_load"])
            ),
            "steam_load": (
                None
                if str(row["steam_load"]) == "nan"
                else float(row["steam_load"])
            ),
            "heat_input": (
                None
                if str(row["heat_input"]) == "nan"
                else float(row["heat_input"])
            ),
            "co2_mass": (
                None
                if str(row["co2_mass"]) == "nan"
                else float(row["co2_mass"])
            ),
            "so2_mass": (
                None
                if str(row["so2_mass"]) == "nan"
                else float(row["so2_mass"])
            ),
            "nox_mass": (
                None
                if str(row["nox_mass"]) == "nan"
                else float(row["nox_mass"])
            ),
            "so2_control": (
                None
                if str(row["so2_control"]) == "nan"
                else str(row["so2_control"])
            ),
            "nox_control": (
                None
                if str(row["nox_control"]) == "nan"
                else str(row["nox_control"])
            ),
            "pm_control": (
                None
                if str(row["pm_control"]) == "nan"
                else str(row["pm_control"])
            ),
            "program_code": (
                None
                if str(row["program_code"]) == "nan"
                else str(row["program_code"])
            ),
        }

        record = AnnualRecord.query.filter_by(
            unit_id=unit.id,
            reporting_year=record_values["reporting_year"],
        ).one_or_none()

        if record is None:
            db.session.add(AnnualRecord(**record_values))
        else:
            for field, value in record_values.items():
                setattr(record, field, value)
            updated_count += 1

        imported_count += 1

        dataset.accepted_record_count = imported_count

    # ---------------------------------------------------------
    # Create Dataset Metadata
    # ---------------------------------------------------------

    create_dataset_metadata(
        dataset=dataset,
        title=(
            f"EPA Electric Generating Unit Annual Data "
            f"({year_description})"
        ),
        description=(
            "Annual EPA electric generating unit data "
            "imported through the epaData upload workflow."
        ),
        source="U.S. Environmental Protection Agency",
        source_url=None,
        geographic_scope=", ".join(
            sorted(
                dataframe["state"]
                .dropna()
                .astype(str)
                .unique()
            )
        ),
        filters_applied=None,
        file_format=get_file_extension(
            original_filename
        ).replace(".", "").upper(),
        notes=(
            "Metadata generated automatically during "
            "dataset import. "
            f"Reporting years: {year_description}."
        ),
        record_count=len(dataframe),
    )

    # ---------------------------------------------------------
    # Save everything to the database
    # ---------------------------------------------------------

    db.session.commit()

    return imported_count, updated_count

@main_bp.route("/data")
def data_explorer():
    records = (
        db.session.query(
            AnnualRecord,
            Unit,
            Facility
        )
        .join(
            Unit,
            AnnualRecord.unit_id == Unit.id
        )
        .join(
            Facility,
            Unit.facility_id == Facility.id
        )
        .order_by(
            AnnualRecord.reporting_year.desc(),
            Facility.facility_name,
            Unit.epa_unit_id
        )
        .all()
    )

    states = (
        db.session.query(Facility.state)
        .distinct()
        .order_by(Facility.state)
        .all()
    )

    facilities = (
        db.session.query(
            Facility.id,
            Facility.facility_name
        )
        .distinct()
        .order_by(Facility.facility_name)
        .all()
    )

    years = (
        db.session.query(
            AnnualRecord.reporting_year
        )
        .distinct()
        .order_by(
            AnnualRecord.reporting_year.desc()
        )
        .all()
    )

    return render_template(
        "data_explorer.html",
        records=records,
        states=[row[0] for row in states if row[0]],
        facilities=facilities,
        years=[row[0] for row in years if row[0]],
    )
    
    

STATE_NAMES = {
    "AL": "Alabama",
    "GA": "Georgia",
    "KY": "Kentucky",
    "MS": "Mississippi",
    "TN": "Tennessee",
}


def interpret_basic_query(query):
    """Turn common descriptive phrases into database filters."""
    remaining = query.lower()
    filters = {}

    # Match full state names first so "in Kentucky" is not
    # mistaken for the state abbreviation IN (Indiana).
    for code, name in STATE_NAMES.items():
        pattern = rf"\b{re.escape(name.lower())}\b"
        if re.search(pattern, remaining):
            filters["state"] = (code, name)
            remaining = re.sub(pattern, " ", remaining)
            break

    # Match state abbreviations when the query makes it clear
    # that the abbreviation is intended as a state.
    if "state" not in filters:
        original = query

        for code, name in STATE_NAMES.items():
            # Accept an uppercase abbreviation such as KY,
            # an abbreviation after "in", or a query that is
            # exactly the abbreviation.
            patterns = [
                rf"\b{re.escape(code)}\b",
                rf"\b(?:in|state)\s+{re.escape(code.lower())}\b",
            ]

            matched_pattern = None

            if original == code:
                matched_pattern = rf"\b{re.escape(code.lower())}\b"
            elif re.search(patterns[1], remaining):
                matched_pattern = patterns[1]
            elif re.search(patterns[0], original):
                matched_pattern = rf"\b{re.escape(code.lower())}\b"

            if matched_pattern:
                filters["state"] = (code, name)
                remaining = re.sub(
                    matched_pattern, " ", remaining, count=1
                )
                break

    # Recognize a reporting year.
    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", remaining)
    if year_match:
        year_text = year_match.group(0)
        filters["year"] = int(year_text)
        remaining = re.sub(rf"\b{year_text}\b", " ", remaining, count=1)

    # Recognize common fuel descriptions. Longer phrases come first.
    fuel_terms = (
        "natural gas", "petroleum coke", "biomass",
        "coal", "oil", "gas", "nuclear", "wood",
    )
    for fuel in fuel_terms:
        pattern = rf"\b{re.escape(fuel)}\b"
        if re.search(pattern, remaining):
            filters["fuel"] = fuel
            remaining = re.sub(pattern, " ", remaining, count=1)
            break

    # Initial rule: "high CO2" means CO2 mass greater than 500,000.
    high_co2 = re.search(
        r"\b(?:high|highly elevated|large)\b.{0,20}"
        r"\b(?:co2|carbon dioxide)\b"
        r"|\b(?:co2|carbon dioxide)\b.{0,20}"
        r"\b(?:high|highly elevated|large)\b",
        remaining,
    )

    if high_co2:
        filters["co2_gt"] = 500000
        remaining = re.sub(
            r"\b(?:high|highly elevated|large)\b", " ", remaining
        )
        remaining = re.sub(
            r"\b(?:co2|carbon dioxide|emissions?|tons?)\b",
            " ", remaining,
        )

    # Remove conversational filler and keep useful search terms.
    filler = {
        "find", "show", "me", "all", "the", "with", "in", "for",
        "units", "unit", "facility", "facilities", "records",
        "where", "having", "that", "are", "is", "of", "and",
        "from", "emissions", "emission",
    }

    words = re.findall(r"[a-z0-9_-]+", remaining)
    residual = " ".join(word for word in words if word not in filler)

    return filters, residual

# reusable helpers for EPA records

def _normalized_api_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _api_value(record, *names):
    """Find an API field even if its casing or underscores differ."""
    wanted = {_normalized_api_key(name) for name in names}

    for key, value in record.items():
        if _normalized_api_key(key) in wanted:
            return value

    return None


def _api_number(value):
    """Convert a numeric API value to float, if possible."""
    if value is None or value == "":
        return None

    try:
        return float(str(value).replace(",", ""))
    except (ValueError, TypeError):
        return None


def _normalized_facility_id(value):
    if value is None:
        return None

    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    if text.isdigit():
        return str(int(text))
    return text.upper()


def _facilities_data_table():
    try:
        table = Table(
            "facilities_data",
            MetaData(),
            autoload_with=db.engine,
        )
    except NoSuchTableError as exc:
        raise CAMPDServiceError(
            "Fuel and unit filters require the facilities_data table."
        ) from exc

    required_columns = (
        "State",
        "Year",
        "Facility ID",
        "Unit ID",
        "Primary Fuel Type",
        "Secondary Fuel Type",
    )
    missing_columns = [
        name for name in required_columns if name not in table.c
    ]
    if missing_columns:
        raise CAMPDServiceError(
            "The facilities_data table is missing required columns: "
            + ", ".join(missing_columns)
        )

    return table


def _facility_ids_for_search(table, state_code, year, fuel="", unit_id=""):
    """Find facility IDs with matching fuel or unit metadata for a year."""
    conditions = [
        table.c["State"] == state_code,
        table.c["Year"] == year,
    ]

    if fuel:
        fuel_pattern = f"%{fuel}%"
        conditions.append(
            or_(
                table.c["Primary Fuel Type"].ilike(fuel_pattern),
                table.c["Secondary Fuel Type"].ilike(fuel_pattern),
            )
        )

    if unit_id:
        conditions.append(
            cast(table.c["Unit ID"], String).ilike(f"%{unit_id}%")
        )

    facility_ids = db.session.execute(
        select(table.c["Facility ID"]).where(*conditions)
    ).scalars()
    return {
        normalized_id
        for value in facility_ids
        if (normalized_id := _normalized_facility_id(value)) is not None
    }


def _record_facility_id(record):
    return _normalized_facility_id(
        _api_value(
            record,
            "orisCode",
            "facilityId",
            "facility_id",
            "facilityNumber",
        )
    )


def _fetch_annual_facility_records(state_code, year, oris_code=""):
    """Fetch up to 500 annual facility records for a state/year."""
    filters = build_dataset_filters(
        dataset="annual_facility",
        state_code=state_code,
        year=str(year),
        oris_code=oris_code,
    )

    first_page = fetch_dataset(
        "annual_facility",
        filters=filters,
        page=1,
        per_page=100,
    )

    records = list(first_page["records"])
    total = int(first_page.get("total", len(records)) or 0)

    # Limit each state/year request to five pages to avoid excessive
    # API requests. The returned total still reports EPA's total count.
    page_count = min((total + 99) // 100, 5)

    for page in range(2, page_count + 1):
        response = fetch_dataset(
            "annual_facility",
            filters=filters,
            page=page,
            per_page=100,
        )
        records.extend(response["records"])

    return records, total


@main_bp.route("/search", methods=["GET"])
def search():
    """Search landing page."""
    return render_template("search.html")


@main_bp.route("/results", methods=["GET"])
def results():
    """Dispatch a submitted search to its dedicated results view."""
    search_handlers = {
        "basic": basic_search,
        "advanced": advanced_search,
        "campd": campd_search,
    }
    search_type = request.args.get("search_type", "")
    handler = search_handlers.get(search_type)

    if handler is None:
        return redirect(url_for("main.search"))

    return handler()


@main_bp.route("/basic-search", methods=["GET"])
def basic_search():
    """Basic and description-based EPA search."""
    query_text = request.args.get("query", "").strip()
    edit_mode = request.args.get("edit") == "1"
    interpreted, residual = interpret_basic_query(query_text)

    results = []
    basic_error = None
    basic_notice = None

    if query_text and not edit_mode:
        try:
            state_codes = [code for code, _ in STATE_OPTIONS]

            if "state" in interpreted:
                selected_state = interpreted["state"][0]

                if selected_state not in state_codes:
                    raise CAMPDServiceError(
                        "That state is not currently supported."
                    )

                state_codes = [selected_state]

            if "year" in interpreted:
                years = [int(interpreted["year"])]

                if not 2015 <= years[0] <= 2025:
                    raise CAMPDServiceError(
                        "Choose a reporting year from 2015 through 2025."
                    )
            else:
                years = list(range(2025, 2014, -1))

            residual_terms = residual.lower().split()
            matches = []
            facility_table = (
                _facilities_data_table()
                if "fuel" in interpreted
                else None
            )

            for state_code in state_codes:
                for year in years:
                    matching_facility_ids = None
                    if "fuel" in interpreted:
                        matching_facility_ids = _facility_ids_for_search(
                            facility_table,
                            state_code,
                            year,
                            fuel=interpreted["fuel"],
                        )
                        if not matching_facility_ids:
                            continue

                    records, _ = _fetch_annual_facility_records(
                        state_code, year
                    )

                    year_matches = []

                    for record in records:
                        if not isinstance(record, dict):
                            continue

                        if "co2_gt" in interpreted:
                            co2_value = _api_number(
                                _api_value(record, "co2Mass", "co2_mass")
                            )

                            if (
                                co2_value is None
                                or co2_value <= interpreted["co2_gt"]
                            ):
                                continue

                        if "fuel" in interpreted:
                            facility_id = _record_facility_id(record)
                            if facility_id is None:
                                raise CAMPDServiceError(
                                    "CAMPD did not return a facility ID, so "
                                    "the fuel filter could not be applied."
                                )
                            if facility_id not in matching_facility_ids:
                                continue

                        searchable_text = " ".join(
                            str(value)
                            for value in record.values()
                            if value is not None
                        ).lower()

                        if not all(
                            term in searchable_text
                            for term in residual_terms
                        ):
                            continue

                        record.setdefault("stateCode", state_code)
                        record.setdefault("year", year)
                        year_matches.append(record)

                    if year_matches:
                        matches.extend(year_matches)

                        if "year" not in interpreted:
                            break

            results = matches

            if not results:
                basic_notice = (
                    "No matching records were found in the annual facility "
                    "data returned by EPA. Try another query or reporting year."
                )

        except (CAMPDServiceError, ValueError, TypeError) as exc:
            basic_error = str(exc)
            results = []

    if query_text and not edit_mode and basic_error is None:
        return render_template(
            "results.html",
            result_kind="records",
            result_title="Basic Search Results",
            result_source="EPA annual facility data",
            query=query_text,
            results=results,
            notice=basic_notice,
            back_url=url_for(
                "main.basic_search",
                query=query_text,
                edit=1,
            ),
        )

    return render_template(
        "basic_search.html",
        back_url=url_for("main.search"),
        query=query_text,
        results=results,
        search_performed=bool(query_text),
        basic_error=basic_error,
        basic_notice=basic_notice,
    )


@main_bp.route("/campd-search", methods=["GET"])
def campd_search():
    """Live EPA CAMPD search with independent pagination."""
    campd_records = []
    campd_columns = []
    campd_total = None
    campd_error = None

    campd_searched = request.args.get("campd_search") == "1"
    campd_state = request.args.get("campd_state", "").strip().upper()
    campd_dataset = request.args.get(
        "campd_dataset", "annual_facility"
    ).strip()
    campd_year = request.args.get("campd_year", "").strip()
    campd_oris_code = request.args.get("campd_oris_code", "").strip()
    campd_begin_date = request.args.get("campd_begin_date", "").strip()
    campd_end_date = request.args.get("campd_end_date", "").strip()
    campd_page = max(request.args.get("campd_page", 1, type=int), 1)
    campd_per_page = request.args.get("campd_per_page", 50, type=int)

    if campd_per_page not in (25, 50, 100, 500):
        campd_per_page = 50

    if campd_searched:
        try:
            filters = build_dataset_filters(
                dataset=campd_dataset,
                state_code=campd_state,
                year=campd_year,
                begin_date=campd_begin_date,
                end_date=campd_end_date,
                oris_code=campd_oris_code,
            )

            api_result = fetch_dataset_with_provenance(
                dataset=campd_dataset,
                filters=filters,
                page=campd_page,
                per_page=campd_per_page,
            )

            campd_records = [
                record
                for record in api_result["records"]
                if isinstance(record, dict)
            ]
            campd_total = api_result["total"]

            for record in campd_records:
                for key in record:
                    if key not in campd_columns and len(campd_columns) < 12:
                        campd_columns.append(key)

        except CAMPDServiceError as exc:
            campd_error = str(exc)

    if campd_searched:
        return render_template(
            "results.html",
            result_kind="campd",
            result_title="Live CAMPD Results",
            result_source="EPA CAMPD API",
            campd_datasets=campd_datasets,
            campd_states=STATE_OPTIONS,
            campd_state=campd_state,
            campd_dataset=campd_dataset,
            campd_year=campd_year,
            campd_oris_code=campd_oris_code,
            campd_begin_date=campd_begin_date,
            campd_end_date=campd_end_date,
            campd_page=campd_page,
            campd_per_page=campd_per_page,
            campd_records=campd_records,
            campd_columns=campd_columns,
            campd_total=campd_total,
            campd_error=campd_error,
            back_url=url_for(
                "main.campd_search",
                campd_state=campd_state,
                campd_dataset=campd_dataset,
                campd_year=campd_year,
                campd_oris_code=campd_oris_code,
                campd_begin_date=campd_begin_date,
                campd_end_date=campd_end_date,
                campd_per_page=campd_per_page,
            ),
        )

    return render_template(
        "campd_search.html",
        back_url=url_for("main.search"),
        campd_datasets=campd_datasets,
        campd_states=STATE_OPTIONS,
        campd_emission_datasets=EMISSION_DATASETS,
        campd_state=campd_state,
        campd_dataset=campd_dataset,
        campd_year=campd_year,
        campd_oris_code=campd_oris_code,
        campd_begin_date=campd_begin_date,
        campd_end_date=campd_end_date,
        campd_page=campd_page,
        campd_per_page=campd_per_page,
        campd_records=campd_records,
        campd_columns=campd_columns,
        campd_total=campd_total,
        campd_error=campd_error,
        campd_searched=campd_searched,
    )
    
    
@main_bp.route("/advanced-search", methods=["GET"])
def advanced_search():
    values = {
        "state": request.args.get("state", "").strip().upper(),
        "year_from": request.args.get("year_from", "").strip(),
        "year_to": request.args.get("year_to", "").strip(),
        "fuel": request.args.get("fuel", "").strip(),
        "facility_id": request.args.get("facility_id", "").strip(),
        "unit_id": request.args.get("unit_id", "").strip(),
        "metric": request.args.get("metric", "co2_mass").strip(),
        "operator": request.args.get("operator", ">").strip(),
        "value": request.args.get("value", "").strip(),
        "value_to": request.args.get("value_to", "").strip(),
    }

    performed = any(values[key] for key in (
        "state", "year_from", "year_to", "fuel",
        "facility_id", "unit_id", "value",
    ))
    search_requested = performed and request.args.get("edit") != "1"

    results = []
    error = None
    notice = None

    metric_fields = {
        "co2_mass": ("co2Mass", "co2_mass"),
        "so2_mass": ("so2Mass", "so2_mass"),
        "nox_mass": ("noxMass", "nox_mass"),
        "heat_input": ("heatInput", "heat_input"),
        "gross_load": ("grossLoad", "gross_load"),
        "steam_load": ("steamLoad", "steam_load"),
        "operating_time": ("operatingTime", "operating_time"),
    }

    operators = {"=", ">", ">=", "<", "<=", "between"}

    if search_requested:
        try:
            state_codes = [code for code, _ in STATE_OPTIONS]

            if values["state"]:
                if values["state"] not in state_codes:
                    raise ValueError("Choose a supported state.")
                state_codes = [values["state"]]

            year_from = (
                int(values["year_from"]) if values["year_from"] else None
            )
            year_to = (
                int(values["year_to"]) if values["year_to"] else None
            )

            if year_from is not None and not 2015 <= year_from <= 2025:
                raise ValueError("The starting year must be from 2015 to 2025.")

            if year_to is not None and not 2015 <= year_to <= 2025:
                raise ValueError("The ending year must be from 2015 to 2025.")

            if year_from and year_to and year_from > year_to:
                raise ValueError(
                    "The starting year must not exceed the ending year."
                )

            if values["facility_id"] and not values["facility_id"].isdigit():
                raise ValueError("Facility ID must contain digits only.")

            metric_names = metric_fields.get(values["metric"])
            operator = values["operator"]

            if values["value"]:
                if metric_names is None or operator not in operators:
                    raise ValueError(
                        "Choose a valid measurement and operator."
                    )

                first = float(values["value"].replace(",", ""))
                second = None

                if operator == "between":
                    if not values["value_to"]:
                        raise ValueError(
                            "Enter an upper value for the range search."
                        )

                    second = float(values["value_to"].replace(",", ""))

                    if second < first:
                        raise ValueError(
                            "The upper value must not be below the lower value."
                        )

            # If no year is supplied, find the latest matching year for
            # each state. If a range is supplied, query every year in it.
            explicit_year_range = year_from is not None or year_to is not None

            if explicit_year_range:
                first_year = year_from if year_from is not None else 2015
                last_year = year_to if year_to is not None else 2025
                years = list(range(first_year, last_year + 1))
            else:
                years = list(range(2025, 2014, -1))

            facility_table = (
                _facilities_data_table()
                if values["fuel"] or values["unit_id"]
                else None
            )

            for state_code in state_codes:
                for year in years:
                    matching_facility_ids = None
                    if values["fuel"] or values["unit_id"]:
                        matching_facility_ids = _facility_ids_for_search(
                            facility_table,
                            state_code,
                            year,
                            fuel=values["fuel"],
                            unit_id=values["unit_id"],
                        )
                        if values["facility_id"]:
                            requested_facility_id = _normalized_facility_id(
                                values["facility_id"]
                            )
                            matching_facility_ids.intersection_update(
                                {requested_facility_id}
                            )
                        if not matching_facility_ids:
                            continue

                    records, _ = _fetch_annual_facility_records(
                        state_code,
                        year,
                        oris_code=values["facility_id"],
                    )

                    year_matches = []

                    for record in records:
                        if not isinstance(record, dict):
                            continue

                        if matching_facility_ids is not None:
                            facility_id = _record_facility_id(record)
                            if facility_id is None:
                                raise CAMPDServiceError(
                                    "CAMPD did not return a facility ID, "
                                    "so the fuel or unit filter could not "
                                    "be applied."
                                )
                            if facility_id not in matching_facility_ids:
                                continue

                        record.setdefault("stateCode", state_code)
                        record.setdefault("year", year)

                        if values["value"]:
                            raw_metric = _api_value(record, *metric_names)
                            metric_value = _api_number(raw_metric)

                            # Do not claim a metric filter worked if the
                            # API record does not include that measurement.
                            if metric_value is None:
                                continue

                            if operator == "=" and metric_value != first:
                                continue
                            if operator == ">" and metric_value <= first:
                                continue
                            if operator == ">=" and metric_value < first:
                                continue
                            if operator == "<" and metric_value >= first:
                                continue
                            if operator == "<=" and metric_value > first:
                                continue
                            if (
                                operator == "between"
                                and not first <= metric_value <= second
                            ):
                                continue

                        year_matches.append(record)

                    results.extend(year_matches)

                    # Without a year range, keep only the latest year
                    # that has matching results for each state.
                    if year_matches and not explicit_year_range:
                        break

            if not results:
                notice = (
                    "No EPA records matched these filters. The annual "
                    "facility endpoint may not expose every requested field."
                )

        except CAMPDServiceError as exc:
            error = str(exc)
        except (ValueError, TypeError) as exc:
            error = str(exc) or (
                "Please check the year and measurement values."
            )

    if search_requested and error is None:
        return render_template(
            "results.html",
            result_kind="records",
            result_title="Advanced Search Results",
            result_source="EPA annual facility data",
            results=results,
            notice=notice,
            back_url=url_for(
                "main.advanced_search",
                **{
                    **request.args.to_dict(),
                    "edit": "1",
                },
            ),
        )

    return render_template(
        "advanced_search.html",
        back_url=url_for("main.search"),
        query="",
        results=[],
        search_performed=False,
        search_mode="advanced",
        advanced_results=results,
        advanced_performed=search_requested,
        advanced_error=error,
        advanced_notice=notice,
        advanced_states=sorted(STATE_NAMES.items()),
        advanced_values=values,

        campd_datasets=campd_datasets,
        campd_states=STATE_OPTIONS,
        campd_emission_datasets=EMISSION_DATASETS,
        campd_state="",
        campd_dataset="annual_facility",
        campd_year="",
        campd_oris_code="",
        campd_begin_date="",
        campd_end_date="",
        campd_page=1,
        campd_per_page=50,
        campd_records=[],
        campd_columns=[],
        campd_total=None,
        campd_error=None,
        campd_searched=False,
    )