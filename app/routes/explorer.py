
# Handles local unit records and existing Supabase emissions tables.

from flask import Blueprint, render_template, request, url_for
from sqlalchemy import (
    Float,
    Integer,
    MetaData,
    String,
    Table,
    cast,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.exc import SQLAlchemyError

from app import db
from app.models import AnnualRecord, Facility, Unit
from app.services.export_service import csv_download

from app.services.campd_service import (
    CAMPDServiceError,
    EMISSION_DATASETS,
    STATE_OPTIONS,
    build_dataset_filters,
    fetch_dataset_with_provenance,
)

explorer_bp = Blueprint("explorer", __name__, url_prefix="/explorer")


EXTERNAL_SOURCES = (
    ("calc_data_annual", "Annual state (MWh, short tons)", False),
    ("annual_emissions_facility", "Annual facility (MWh, short tons)", False),
    (
        "calc_data_hourly",
        "Hourly state (MW; SO2/NOx lb converted to short tons)",
        True,
    ),
    (
        "hourly_emissions_facility",
        "Hourly facility (MW; SO2/NOx lb converted to short tons)",
        True,
    ),
)

COLUMN_CANDIDATES = {
    "state": ["State"],
    "facility_name": ["Facility Name"],
    "facility_id": ["Facility ID"],
    "year": ["Year"],
    "date": ["Date"],
    "hour": ["Hour"],
    "unit_id": ["Unit ID"],
    "unit_type": ["Unit Type"],
    "primary_fuel": ["Primary Fuel Type", "Primary Fuel"],
    "secondary_fuel": ["Secondary Fuel Type", "Secondary Fuel"],
    "gross_load": ["Gross Load (MWh)", "Gross Load (MW)"],
    "co2_mass": ["CO2 Mass (short tons)"],
    "so2_mass": ["SO2 Mass (short tons)", "SO2 Mass (lbs)"],
    "nox_mass": ["NOx Mass (short tons)", "NOx Mass (lbs)"],
    "heat_input": ["Heat Input (mmBtu)"],
    "steam_load": ["Steam Load (1000 lb)", "Steam Load (1000 lb/hr)"],
    "so2_control": ["SO2 Controls", "SO2 Control"],
    "nox_control": ["NOx Controls", "NOx Control"],
    "pm_control": ["PM Controls", "PM Control"],
}

# Safety cap for a single CSV export.
EXPORT_ROW_LIMIT = 100000

RESULT_FIELDS = (
    "source",
    "year",
    "date",
    "hour",
    "state",
    "facility_name",
    "facility_id",
    "unit_id",
    "unit_type",
    "primary_fuel",
    "secondary_fuel",
    "operating_time",
    "gross_load",
    "co2_mass",
    "so2_mass",
    "nox_mass",
    "heat_input",
    "steam_load",
    "so2_control",
    "nox_control",
    "pm_control",
)

RESULT_TYPES = {
    "year": Integer(),
    "operating_time": Float(),
    "gross_load": Float(),
    "co2_mass": Float(),
    "so2_mass": Float(),
    "nox_mass": Float(),
    "heat_input": Float(),
}


def get_column(table, candidates):
    """Return the first matching reflected database column, if available."""
    for name in candidates:
        if name in table.c:
            return table.c[name]
    return None


def _normalized_source_query(
    source_name,
    source_columns,
    source_from=None,
    hourly=False,
):
    expressions = []
    for field in RESULT_FIELDS:
        if field == "source":
            expression = literal(source_name, type_=String())
        else:
            column = source_columns.get(field)
            result_type = RESULT_TYPES.get(field, String())
            expression = (
                cast(column, result_type)
                if column is not None
                else cast(null(), result_type)
            )
            if (
                hourly
                and field in ("so2_mass", "nox_mass")
                and column is not None
                and "lbs" in column.name.lower()
            ):
                expression = expression / 2000.0
        expressions.append(expression.label(field))

    query = select(*expressions)
    if source_from is not None:
        query = query.select_from(source_from)
    return query


def _unit_annual_source():
    annual_table = AnnualRecord.__table__
    unit_table = Unit.__table__
    facility_table = Facility.__table__
    source_from = annual_table.join(
        unit_table,
        annual_table.c.unit_id == unit_table.c.id,
    ).join(
        facility_table,
        unit_table.c.facility_id == facility_table.c.id,
    )
    source_columns = {
        "state": facility_table.c.state,
        "facility_name": facility_table.c.facility_name,
        "facility_id": facility_table.c.epa_facility_id,
        "year": annual_table.c.reporting_year,
        "unit_id": unit_table.c.epa_unit_id,
        "unit_type": unit_table.c.unit_type,
        "primary_fuel": unit_table.c.primary_fuel,
        "secondary_fuel": unit_table.c.secondary_fuel,
        "operating_time": annual_table.c.operating_time,
        "gross_load": annual_table.c.gross_load,
        "co2_mass": annual_table.c.co2_mass,
        "so2_mass": annual_table.c.so2_mass,
        "nox_mass": annual_table.c.nox_mass,
        "heat_input": annual_table.c.heat_input,
        "steam_load": annual_table.c.steam_load,
        "so2_control": annual_table.c.so2_control,
        "nox_control": annual_table.c.nox_control,
        "pm_control": annual_table.c.pm_control,
    }
    return _normalized_source_query(
        "Annual unit (MWh, short tons)",
        source_columns,
        source_from,
    )


def _external_source_query(table, source_name, hourly):
    columns = {
        key: get_column(table, candidates)
        for key, candidates in COLUMN_CANDIDATES.items()
    }
    date_column = columns.get("date")
    if columns.get("year") is None and date_column is not None:
        columns["year"] = cast(
            func.substr(cast(date_column, String), 1, 4),
            Integer,
        )
    return _normalized_source_query(
        source_name,
        columns,
        hourly=hourly,
    )


def parse_number(value):
    """Convert a non-empty filter value to a number, or ignore invalid input."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@explorer_bp.route("/results", methods=["GET"])
def results():
    """Render the Data Explorer query on its dedicated results URL."""
    return explorer()


@explorer_bp.route("/", methods=["GET"])
def explorer():
    args = request.args
    export_csv = args.get("export") == "csv"

    facility_name = args.get("facility", "").strip()
    state = args.get("state", "").strip()
    year = args.get("year", "").strip()
    min_year = args.get("min_year", "").strip()
    max_year = args.get("max_year", "").strip()

    min_gross_load = args.get("min_gross_load", "").strip()
    max_gross_load = args.get("max_gross_load", "").strip()
    min_co2 = args.get("min_co2", "").strip()
    max_co2 = args.get("max_co2", "").strip()
    min_so2 = args.get("min_so2", "").strip()
    max_so2 = args.get("max_so2", "").strip()
    min_nox = args.get("min_nox", "").strip()
    max_nox = args.get("max_nox", "").strip()
    min_heat_input = args.get("min_heat_input", "").strip()
    max_heat_input = args.get("max_heat_input", "").strip()

    unit_id = args.get("unit", "").strip()
    fuel = args.get("fuel", "").strip()
    control = args.get("control", "").strip()

    sort_by = args.get("sort_by", "").strip()
    sort_order = args.get("sort_order", "desc").strip().lower()
    if sort_order not in ("asc", "desc"):
        sort_order = "desc"

    rank_mode = args.get("rank_mode", "").strip()
    rank_by = args.get("rank_by", "co2_mass").strip()
    rank_n = max(1, min(args.get("rank_n", 10, type=int) or 10, 1000))
    page = max(1, args.get("page", 1, type=int) or 1)
    per_page = 25

    # Keep the live CAMPD API search independent of the local imported data.
    campd_search = args.get("campd_search") == "1"
    campd_dataset = args.get("campd_dataset", "annual_facility").strip()
    campd_state = args.get("campd_state", state).strip().upper()
    campd_year = args.get("campd_year", year).strip()
    campd_oris_code = args.get("campd_oris_code", "").strip()
    campd_page = max(1, args.get("campd_page", 1, type=int) or 1)
    campd_per_page = args.get("campd_per_page", 50, type=int) or 50

    if campd_per_page not in (25, 50, 100, 500):
        campd_per_page = 50

    campd_records = []
    campd_columns = []
    campd_total = None
    campd_error = None

    if campd_search:
        try:
            if campd_state not in {code for code, _ in STATE_OPTIONS}:
                raise CAMPDServiceError("Choose a state before searching CAMPD.")

            if campd_dataset.startswith("hourly_"):
                begin_date = args.get("campd_begin_date", "").strip()
                end_date = args.get("campd_end_date", "").strip()

                if not begin_date and campd_year.isdigit():
                    begin_date = f"{campd_year}-01-01"
                if not end_date and campd_year.isdigit():
                    end_date = f"{int(campd_year) + 1}-01-01"
            else:
                begin_date = ""
                end_date = ""

            filters = build_dataset_filters(
                dataset=campd_dataset,
                state_code=campd_state,
                year=campd_year,
                begin_date=begin_date,
                end_date=end_date,
                oris_code=campd_oris_code,
            )

            result = fetch_dataset_with_provenance(
                dataset=campd_dataset,
                filters=filters,
                page=campd_page,
                per_page=campd_per_page,
            )

            campd_records = [
                item for item in result["records"] if isinstance(item, dict)
            ]
            campd_total = result["total"]

            for item in campd_records:
                for key in item:
                    if key not in campd_columns and len(campd_columns) < 12:
                        campd_columns.append(key)

        except CAMPDServiceError as exc:
            campd_error = str(exc)

    source_queries = [_unit_annual_source()]
    if db.engine.dialect.name == "postgresql":
        metadata = MetaData()
        for table_name, source_name, hourly in EXTERNAL_SOURCES:
            try:
                table = Table(
                    table_name,
                    metadata,
                    schema="public",
                    autoload_with=db.engine,
                )
            except SQLAlchemyError as exc:
                explorer_bp.logger.exception(
                    "Unable to reflect emissions source %s",
                    table_name,
                )
                raise RuntimeError(
                    f"Unable to load emissions source '{table_name}'. "
                    "Check the database connection and table permissions."
                ) from exc
            source_queries.append(
                _external_source_query(table, source_name, hourly)
            )

    combined_table = union_all(*source_queries).subquery("combined_records")
    columns = {
        field: combined_table.c[field]
        for field in RESULT_FIELDS
    }

    def selected_column(key):
        column = columns.get(key)
        return column if column is not None else None

    # Select into predictable names so the template doesn't depend on
    # database column names containing spaces or units.
    select_items = []
    for key, column in columns.items():
        if column is not None:
            select_items.append(column.label(key))

    if not select_items:
        records = []
        pagination = None
        years = []
        fuels = []
        controls = []
        state_options = STATE_OPTIONS
    else:
        query = select(*select_items)
        conditions = []

        # Sources without facility details naturally do not match this filter.
        if facility_name and selected_column("facility_name") is not None:
            conditions.append(
                selected_column("facility_name").ilike(f"%{facility_name}%")
            )

        if state and selected_column("state") is not None:
            conditions.append(selected_column("state") == state)

        if unit_id and selected_column("unit_id") is not None:
            conditions.append(
                selected_column("unit_id").ilike(f"%{unit_id}%")
            )

        if fuel and selected_column("primary_fuel") is not None:
            conditions.append(
                selected_column("primary_fuel").ilike(f"%{fuel}%")
            )

        if control:
            control_columns = [
                selected_column(key)
                for key in ("so2_control", "nox_control", "pm_control")
                if selected_column(key) is not None
            ]
            if control_columns:
                conditions.append(or_(*(
                    column.ilike(f"%{control}%")
                    for column in control_columns
                )))

        # The source union exposes one normalized year column.
        year_column = selected_column("year")
        date_column = selected_column("date")

        def year_expression():
            if year_column is not None:
                return year_column
            if date_column is not None:
                return cast(
                    func.substr(cast(date_column, String), 1, 4),
                    Integer,
                )
            return None

        year_expr = year_expression()

        if year and year.isdigit() and year_expr is not None:
            conditions.append(year_expr == int(year))

        if min_year.isdigit() and year_expr is not None:
            conditions.append(year_expr >= int(min_year))

        if max_year.isdigit() and year_expr is not None:
            conditions.append(year_expr <= int(max_year))

        # Missing measurements are NULL and do not match numeric ranges.
        numeric_filters = [
            ("gross_load", min_gross_load, max_gross_load),
            ("co2_mass", min_co2, max_co2),
            ("so2_mass", min_so2, max_so2),
            ("nox_mass", min_nox, max_nox),
            ("heat_input", min_heat_input, max_heat_input),
        ]

        for key, minimum, maximum in numeric_filters:
            column = selected_column(key)
            if column is None:
                continue

            low = parse_number(minimum)
            high = parse_number(maximum)

            if low is not None:
                conditions.append(column >= low)
            if high is not None:
                conditions.append(column <= high)

        if conditions:
            query = query.where(*conditions)

        # Count matching records before pagination.
        count_query = select(func.count()).select_from(
            query.order_by(None).subquery()
        )
        total = db.session.execute(count_query).scalar_one()

        # Sorting and Top/Bottom N use only known numeric/date columns.
        allowed_sort_columns = {
            key: selected_column(key)
            for key in (
                "year",
                "gross_load",
                "co2_mass",
                "so2_mass",
                "nox_mass",
                "heat_input",
            )
            if selected_column(key) is not None
        }

        if rank_mode in ("top", "bottom"):
            metric = allowed_sort_columns.get(rank_by)
            if metric is not None:
                query = query.where(metric.isnot(None))
                query = query.order_by(
                    metric.desc().nulls_last()
                    if rank_mode == "top"
                    else metric.asc().nulls_last()
                )
            elif year_expr is not None:
                query = query.order_by(year_expr.desc())
            query = query.limit(rank_n)
            pagination = None
            result_rows = db.session.execute(query).mappings().all()
        else:
            metric = allowed_sort_columns.get(sort_by)
            if metric is not None:
                query = query.order_by(
                    metric.asc().nulls_last()
                    if sort_order == "asc"
                    else metric.desc().nulls_last()
                )
            elif year_expr is not None:
                query = query.order_by(year_expr.desc())

            query = query.order_by(
                combined_table.c.source.asc(),
                combined_table.c.state.asc(),
                combined_table.c.date.desc().nulls_last(),
                combined_table.c.hour.desc().nulls_last(),
            )
            if selected_column("facility_name") is not None:
                query = query.order_by(selected_column("facility_name").asc())

            if export_csv:
                query = query.limit(EXPORT_ROW_LIMIT)
            else:
                query = query.limit(per_page).offset((page - 1) * per_page)
            result_rows = db.session.execute(query).mappings().all()

            # A small pagination object compatible with the existing template.
            class Pagination:
                def __init__(self, current_page, page_size, total_rows):
                    self.page = current_page
                    self.per_page = page_size
                    self.total = total_rows
                    self.pages = (total_rows + page_size - 1) // page_size
                    self.has_prev = current_page > 1
                    self.has_next = current_page < self.pages
                    self.prev_num = current_page - 1
                    self.next_num = current_page + 1

            pagination = Pagination(page, per_page, total)

        # Convert SQLAlchemy mapping rows to dictionaries with the same keys
        # expected by the revised results table.
        records = [dict(row) for row in result_rows]

        if export_csv:
            return csv_download(
                list(RESULT_FIELDS),
                records,
                "data-explorer-results.csv",
            )

        years = []
        if year_column is not None:
            years = [
                row[0]
                for row in db.session.execute(
                    select(year_column).distinct().order_by(year_column.desc())
                ).all()
                if row[0] is not None
            ]
        elif date_column is not None:
            years = [
                row[0]
                for row in db.session.execute(
                    select(year_expr.label("yr"))
                    .distinct()
                    .order_by(year_expr.desc())
                ).all()
                if row[0] is not None
            ]

        years = sorted({int(y) for y in years}, reverse=True)

        def distinct_values(column):
            if column is None:
                return []
            statement = (
                select(column)
                .distinct()
                .where(column.isnot(None))
            )
            return [
                value
                for (value,) in db.session.execute(statement).all()
                if str(value).strip()
            ]

        fuels = sorted({
            str(value).strip()
            for value in distinct_values(selected_column("primary_fuel"))
        })
        controls = sorted({
            technology.strip()
            for key in ("so2_control", "nox_control", "pm_control")
            for value in distinct_values(selected_column(key))
            for technology in str(value).split("|")
            if technology.strip()
        })
        state_names = dict(STATE_OPTIONS)
        state_options = [
            (state_code, state_names.get(state_code, state_code))
            for state_code in sorted({
                str(value).strip().upper()
                for value in distinct_values(selected_column("state"))
            })
        ] or STATE_OPTIONS

    show_results = args.get("show_results") == "1"
    previous_results_url = None
    next_results_url = None
    back_args = args.to_dict()
    back_args.pop("show_results", None)
    back_args.pop("page", None)
    back_args.pop("dataset", None)

    if show_results and pagination:
        pagination_args = args.to_dict()
        pagination_args["show_results"] = "1"
        pagination_args.pop("dataset", None)

        if pagination.has_prev:
            previous_args = dict(pagination_args)
            previous_args["page"] = pagination.prev_num
            previous_results_url = url_for(
                "explorer.results",
                **previous_args,
            )

        if pagination.has_next:
            next_args = dict(pagination_args)
            next_args["page"] = pagination.next_num
            next_results_url = url_for(
                "explorer.results",
                **next_args,
            )

    return render_template(
        "results.html" if show_results else "explorer.html",
        result_kind="explorer",
        result_title="Data Explorer Results",
        result_source="All connected local sources",
        back_url=url_for("explorer.explorer", **back_args),
        previous_results_url=previous_results_url,
        next_results_url=next_results_url,
        records=records,
        pagination=pagination,
        state_options=state_options,
        years=years,
        fuels=fuels,
        controls=controls,
        selected_facility=facility_name,
        selected_state=state,
        selected_unit=unit_id,
        selected_fuel=fuel,
        selected_year=year,
        selected_control=control,
        min_gross_load=min_gross_load,
        max_gross_load=max_gross_load,
        min_co2=min_co2,
        max_co2=max_co2,
        min_so2=min_so2,
        max_so2=max_so2,
        min_nox=min_nox,
        max_nox=max_nox,
        min_heat_input=min_heat_input,
        max_heat_input=max_heat_input,
        min_year=min_year,
        max_year=max_year,
        sort_by=sort_by,
        sort_order=sort_order,
        rank_mode=rank_mode,
        rank_by=rank_by,
        rank_n=rank_n,
        campd_records=campd_records,
        campd_columns=campd_columns,
        campd_total=campd_total,
        campd_error=campd_error,
        campd_searched=campd_search,
        campd_page=campd_page,
        campd_per_page=campd_per_page,
        campd_datasets=EMISSION_DATASETS,
        campd_states=STATE_OPTIONS,
        campd_state=campd_state,
        campd_year=campd_year,
        campd_oris_code=campd_oris_code,
        campd_begin_date=args.get("campd_begin_date", ""),
        campd_end_date=args.get("campd_end_date", ""),
    )