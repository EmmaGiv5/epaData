# epaData

## What epaData is

epaData is a Flask web application for searching, exploring, uploading, and downloading environmental emissions data from the U.S. Environmental Protection Agency (EPA).

Features include:

* Searching emissions data through the Search Database page.
* Exploring local annual and hourly emissions datasets.
* Uploading supported data files.
* Retrieving live data through the EPA CAMPD API.
* Downloading supported records as CSV files.
* Tracking dataset metadata and retrieval history.

## How to install it

### Requirements

* Python 3.11.17
* Flask and Flask-SQLAlchemy
* Flask-Migrate and SQLAlchemy
* SQLite for local development, or PostgreSQL/Supabase when configured
* WSL with Ubuntu and Git

### Set up the environment

Open WSL and navigate to the project directory.

Create and activate a virtual environment, then install dependencies:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

If needed, install virtual environment support:

```bash
sudo apt install python3.11-venv
```

## How to configure it

The application uses environment variables for settings such as the Flask secret key, database connection, and EPA API key.

Create a `.env` file in the project root if required by the current configuration:

```dotenv
SECRET_KEY=your-development-secret
DATABASE_URL=your-database-connection-string
CAMPD_API_KEY=your-campd-api-key
```

Use the variable names expected by `app/config.py`. `DATABASE_URL` should point to the intended database; the application may use SQLite when no database URL is configured.

For live CAMPD searches, configure `CAMPD_API_KEY` or the supported alternative `EPA_API_KEY`. Keep credentials private and never commit `.env` to Git.

## How to run it

From the project directory, activate the environment and start Flask:

```bash
source .venv/bin/activate
python run.py
```

Open the local URL printed in the terminal, commonly:

`http://127.0.0.1:5000`

Keep the terminal running while using the application. Press `Ctrl+C` to stop the server.

## How to initialize the database

Check that the application is connected to the intended database before running migrations. Only use the command below for a database already managed by Alembic; do not run the full migration history against an existing unversioned database. For that case, see the targeted SQL under [User roles and account access](#user-roles-and-account-access).

For an Alembic-managed database, apply migrations with:

```bash
alembic -c migrations/alembic.ini upgrade head
```

If the project uses a different migration workflow, use that workflow instead.

Database initialization creates the required schema; it does **not** automatically populate emissions records. Data must be imported or uploaded separately. SQLite and Supabase/PostgreSQL databases are separate, so initialize the database your environment actually uses.

## User roles and account access

New accounts ask for a name, email, and account type. A simulated verification hold prevents login for 24 hours after registration; no verification email is sent. Existing accounts without a hold can continue logging in immediately.

Only `facility_managers` and `gov_reg_personnel` can upload and import data. The Upload link is hidden for other account types, and direct upload requests are denied. Read-only roles can still search CAMPD, but their results are not saved to the database.

On PostgreSQL, account types use the `public.user_types` enum.

For an existing PostgreSQL database that is not tracked by Alembic, add the nullable login-delay column before starting the updated app:

```sql
ALTER TABLE public.users
ADD COLUMN IF NOT EXISTS login_available_at TIMESTAMP WITHOUT TIME ZONE NULL;
```

The Alembic revision is available for databases managed by the project's configured migration workflow. Do not run the full migration history against an existing unversioned database.

## How to upload data

1. Log in as a facility manager or government regulatory personnel user and open the Upload page.
2. Select a supported file.
3. Submit it and review the application's response.

The application validates and processes uploads according to its import logic. Supported formats and required columns depend on the implementation. Uploading a file does not necessarily populate every table used by the Data Explorer.

## How to use the Data Explorer

Open the Data Explorer at:

`http://127.0.0.1:5000/explorer/`

Choose a dataset from the **Data Source** dropdown:

* `annual_emissions_facility` — annual records by facility.
* `annual_state` — annual state-level records from the `calc_data_annual` table.
* `hourly_emissions_facility` — hourly records by facility.
* `hourly_state` — hourly state-level records from the `calc_data_hourly` table.

Available fields can include state, facility name and ID, year, date, hour, gross load, steam load, CO₂ mass, SO₂ mass, NOₓ mass, and heat input.

Use the available filters, sorting options, and pagination to explore results. Fields and filters depend on the selected dataset. For example, fuel type, unit type, and control technology cannot be reliably filtered when that information is absent from the source table.

The Data Explorer queries **local database records**. Live CAMPD searches are separate and do not automatically save their returned emissions records locally.

Advanced Search uses the `facilities_data` table to match fuel and unit filters to facility IDs, then filters live annual CAMPD results by those facilities. CAMPD annual emissions are facility-level aggregates; matching a unit or fuel does not split those emissions by unit or fuel.

## Phase 2 analysis

The **Analysis Builder** is available from the sidebar or at
`/analysis-builder`. It analyzes imported normalized annual unit records from
`annual_records`, joined to the related `units` and `facilities` tables. Its
GET filters are retained in the URL for reproducibility and include reporting
years, state, facility, unit, primary fuel, unit type, control technology,
emissions program, minimum operating time, and minimum gross load.

The builder reports record/facility/unit/year counts, missing values, and
grouped descriptive statistics. It supports optional percentiles and derived
CO2/SO2/NOx intensities, heat rate, year-over-year changes, and operating-hours
share. Ratios with missing or zero gross load remain undefined. Operating-hours
share is operating time divided by the calendar year's hours; it is not
capacity factor.

Choose a bar chart, line chart, histogram, scatter plot, box plot, correlation
heat map, ranking, or facility map. Chart images can be downloaded for
Chart.js visualizations and selected records can be downloaded as CSV.
Facility maps require latitude and longitude data and network access to the
OpenStreetMap tiles. The builder previews up to 200 rows while its CSV includes
all filtered records.

The **Comparisons** page provides grouped summary statistics, rankings,
reference-group absolute/percentage differences, normalized indicators, and
bar or line charts. Its conclusions are descriptive; inferential tests such as
confidence intervals, two-sample tests, ANOVA, and nonparametric tests are not
implemented.

### Next-year emissions prediction and sensitivity

The comparison results page also includes a next-year emissions forecasting panel.
It trains on normalized `annual_records` joined to `units` and `facilities`,
pairs only consecutive annual reports for the same unit, and predicts the
unit's CO2, SOX (EPA SO2 mass), or NOX mass for the following year from its
current gross load, heat input, operating time, all three pollutant masses,
fuel, unit type, and state. Each target has separately trained median baseline,
Ridge regression, and random-forest models. Select the pollutant in the panel
after importing annual unit data:

The regional model is restricted to Kentucky (KY), Alabama (AL), Georgia (GA),
Tennessee (TN), and Mississippi (MS). Both model training and the unit selector
use only those states; other states are excluded from training.

```bash
python train_models.py
```

Training uses a chronological split by target year for each pollutant (earlier
years for training, the second-most-recent year for validation, and the most
recent year for testing). The panel reports validation/test MAE, RMSE, and
R-squared beside a persistence reference (next year's emissions equal this
year's). At least three target years with usable pollutant measurements are
required for each target; targets without enough records are not available for
prediction and show an unavailable-model message. Model files are written to
`saved_models/`; rerun training when the source data changes.

Choose a state and unit to prefill the latest reported inputs, or enter values
directly. The panel compares predictions from every available model, plots a
one-variable-at-a-time sensitivity curve, and compares predefined input
scenarios for the selected pollutant. Sensitivity curves and scenarios describe
fitted-model responses; they are not causal estimates. Predictions outside the
training ranges or unseen categories are flagged. Forecast mass is reported in
short tons.

The **Factored Calculations** page calculates potential TRACI 2.2 impacts from
normalized annual CAMPD unit records. It matches the exact pollutant names
`CARBON DIOXIDE`, `SULFUR DIOXIDE`, and `NITROGEN OXIDES` in
`CAMPD_Data_NEW/traci_2_2.csv`, uses air-emission factors, converts short tons
to kilograms, and keeps each impact category in its own equivalent unit.
Normalized records can be grouped by state, facility, unit, or primary fuel
and year. If only `calc_data_annual` is populated, the calculator supports
state-level results. Impact per MWh is omitted when gross load is missing or
zero. These are
potential-impact indicators, not predictions of local exposure, illness, or
proven environmental damage.

The analysis builder can use populated `annual_records`, `units`, and
`facilities` for unit-level analysis, or `calc_data_annual` (or `calc_data`)
for state-level analysis. The state-level source lists all states present in
that table and supports state/year grouping and available measurements; it
cannot provide facility, unit, fuel, control, program, or operating-time filters.
Facility/unit TRACI calculations require the normalized tables; state-level
TRACI calculations can use `calc_data_annual`. Live CAMPD API responses are not
automatically saved to those tables.

## Where the data comes from

epaData uses:

* **EPA CAMPD API:** Live emissions searches performed on demand.
* **Imported emissions datasets:** Local annual facility, annual state, hourly facility, and hourly state tables.
* **User uploads:** Files imported through the Upload page.
* **Metadata and provenance:** Information about datasets and successful data retrievals.

Live CAMPD responses are not automatically imported into the local emissions tables. Dataset metadata and retrieval history are stored separately from emissions records.

## What assumptions were made

* Imported data must have compatible columns and formats.
* The Data Explorer maps recognized source columns to common display fields.
* Annual and hourly records represent different reporting periods and may use different measurement units.
* Facility-level and state-level records represent different aggregation levels.
* Filters depend on the fields available in the selected dataset.
* Live API results, local emissions records, and retrieval metadata are separate.

## Known limitations

* Local searches require the correct database and populated tables.
* Available filters depend on the selected dataset's schema.
* Uploads depend on supported formats, required columns, and file-size limits.
* Live CAMPD searches require network access and a valid API key.
* Live CAMPD results are not automatically saved as local emissions records.
* Data coverage depends on the imported files and available EPA endpoints.
* Downloads currently support CSV; invalid-upload rows do not have a downloadable report.
* Optional inferential comparison methods are not currently available.
* Facility maps require populated facility coordinates and access to map tiles.

## Live CAMPD searches

The Search Database and Data Explorer pages support on-demand CAMPD searches for Alabama, Georgia, Kentucky, Mississippi, and Tennessee.

Choose a dataset and state, then provide a facility ID for by-facility datasets and a year or date range where required. Annual searches accept 2015–2025. Hourly searches must remain within 2015-01-01 through 2025-01-01.

Results come directly from the live API and are not saved as local emissions records. Each successful page retrieval is recorded in `datasets` and `data_provenance`, including retrieval time, non-secret query parameters, source endpoint, reporting year when applicable, and returned-record count. Each requested API page receives its own provenance entry.

Configure `CAMPD_API_KEY` or `EPA_API_KEY` in the server environment or `.env` file. The key should never appear in page markup. Local database searches work independently of the live API.

## Data downloads

The Data Download page supports CSV exports for local annual-emissions records, a selected uploaded dataset's annual records, CAMPD retrieval provenance, or one page of live CAMPD results.

Local and live filters depend on the available fields and endpoint. Live searches support state, year or hourly date range, and optional facility ID for by-facility datasets.

Invalid-upload rows are not downloadable because the application does not currently retain a downloadable invalid-record report.



## Current Reminders

### Recreate the WSL environment

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```



### Push and pull changes

```bash
git pull
git add .
git commit -m "Describe your changes"
git push
```

Before committing, verify that `.env`, database credentials, and API keys are excluded from version control.
