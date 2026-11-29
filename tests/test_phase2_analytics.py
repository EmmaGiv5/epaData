import os
import unittest

from flask import Flask
from sqlalchemy import text

from app import db
from app.models import AnnualRecord, Dataset, Facility, Unit, User
from app.routes.download import download_bp
from app.routes.explorer import explorer_bp
from app.routes.main import (
    _read_traci_factors,
    _traci_impact_unit,
    main_bp,
)
from app.services.analysis_service import (
    analysis_form_options,
    build_analysis,
)


class PhaseTwoAnalyticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(
            __name__,
            template_folder=os.path.join(
                os.path.dirname(__file__), "..", "app", "templates"
            ),
            static_folder=os.path.join(
                os.path.dirname(__file__), "..", "app", "static"
            ),
        )
        cls.app.config.update(
            SQLALCHEMY_DATABASE_URI="sqlite://",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SECRET_KEY="phase-two-test-key",
        )
        db.init_app(cls.app)
        cls.app.register_blueprint(main_bp)
        cls.app.register_blueprint(explorer_bp)
        cls.app.register_blueprint(download_bp)
        with cls.app.app_context():
            db.create_all()

    @classmethod
    def tearDownClass(cls):
        with cls.app.app_context():
            db.drop_all()
            db.session.remove()

    def setUp(self):
        self.app_context = self.app.app_context()
        self.app_context.push()
        db.drop_all()
        db.session.execute(text("DROP TABLE IF EXISTS calc_data_annual"))
        db.session.execute(text("DROP TABLE IF EXISTS calc_data"))
        db.create_all()

        dataset = Dataset(dataset_name="analysis fixture", data_source="test")
        db.session.add(dataset)
        db.session.flush()
        facility = Facility(
            dataset_id=dataset.id,
            epa_facility_id="101",
            facility_name="River Station",
            state="KY",
            latitude=37.5,
            longitude=-85.0,
        )
        db.session.add(facility)
        db.session.flush()
        coal_unit = Unit(
            facility_id=facility.id,
            epa_unit_id="1",
            unit_type="Boiler",
            primary_fuel="Coal",
        )
        gas_unit = Unit(
            facility_id=facility.id,
            epa_unit_id="2",
            unit_type="Turbine",
            primary_fuel="Gas",
        )
        db.session.add_all((coal_unit, gas_unit))
        db.session.flush()
        db.session.add_all((
            AnnualRecord(
                unit_id=coal_unit.id,
                reporting_year=2023,
                operating_time=4000,
                gross_load=100,
                heat_input=150,
                co2_mass=20,
                so2_mass=1,
                nox_mass=2,
                so2_control="Scrubber",
                nox_control="SCR",
                program_code="ARP",
            ),
            AnnualRecord(
                unit_id=coal_unit.id,
                reporting_year=2024,
                operating_time=4400,
                gross_load=200,
                heat_input=300,
                co2_mass=30,
                so2_mass=None,
                nox_mass=4,
                so2_control="Scrubber",
                nox_control="SCR",
                program_code="ARP",
            ),
            AnnualRecord(
                unit_id=gas_unit.id,
                reporting_year=2024,
                operating_time=None,
                gross_load=0,
                heat_input=100,
                co2_mass=10,
                so2_mass=2,
                nox_mass=1,
                program_code="CSAPR",
            ),
        ))
        db.session.commit()
        self.coal_unit_id = coal_unit.id

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()

    def test_analysis_filters_and_derived_year_over_year_values(self):
        result = build_analysis({
            "state": "KY",
            "fuel": "Coal",
            "year_from": "2024",
            "year_to": "2024",
            "min_gross_load": "100",
            "variable": "co2_intensity",
            "group_by": "fuel",
            "chart": "bar",
            "control": "SCR",
            "program_code": "ARP",
            "percentiles": "25, 90",
        })

        self.assertEqual(result["summary"], {
            "records": 1,
            "facilities": 1,
            "units": 1,
            "years": 1,
        })
        row = result["rows"][0]
        self.assertEqual(row["co2_intensity"], 0.15)
        self.assertAlmostEqual(row["previous_year_value"], 0.2)
        self.assertAlmostEqual(row["year_over_year_absolute"], -0.05)
        self.assertAlmostEqual(row["year_over_year_percent"], -25)
        self.assertAlmostEqual(
            row["operating_utilization"],
            4400 / 8784 * 100,
        )
        self.assertEqual(result["stats"][0]["percentiles"]["25"], 0.15)
        self.assertEqual(
            next(
                item for item in result["missing_summary"]
                if item["key"] == "so2_mass"
            )["missing"],
            1,
        )

    def test_zero_gross_load_leaves_intensity_missing(self):
        result = build_analysis({
            "unit_id": str(self.coal_unit_id + 1),
            "year_from": "2024",
            "year_to": "2024",
            "variable": "co2_intensity",
        })

        self.assertEqual(result["summary"]["records"], 1)
        self.assertIsNone(result["rows"][0]["co2_intensity"])
        self.assertEqual(result["stats"][0]["count"], 0)
        self.assertEqual(result["stats"][0]["missing_count"], 1)

    def test_minimum_gross_load_can_filter_out_every_record(self):
        result = build_analysis({
            "year_from": "2023",
            "year_to": "2024",
            "min_gross_load": "1000",
            "variable": "co2_mass",
            "group_by": "year",
        })

        self.assertEqual(result["summary"]["records"], 0)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["stats"], [])
        self.assertEqual(result["rankings"], [])

    def test_unmatched_year_filter_returns_zero_records(self):
        result = build_analysis({
            "year_from": "2020",
            "year_to": "2020",
            "variable": "co2_mass",
            "group_by": "year",
        })

        self.assertEqual(result["summary"]["records"], 0)
        self.assertEqual(result["preview_rows"], [])
        self.assertEqual(result["histogram"], [])
        self.assertEqual(result["map_markers"], [])

    def test_minimum_operating_time_can_filter_out_every_record(self):
        result = build_analysis({
            "year_from": "2023",
            "year_to": "2024",
            "min_operating_time": "5000",
            "variable": "co2_mass",
        })

        self.assertEqual(result["summary"]["records"], 0)
        self.assertEqual(result["summary"]["facilities"], 0)
        self.assertEqual(result["summary"]["units"], 0)
        self.assertEqual(result["summary"]["years"], 0)

    def test_zero_record_route_shows_filter_explanation(self):
        response = self.app.test_client().get(
            "/analysis-builder/results"
            "?year_from=2020&year_to=2020&variable=co2_mass"
            "&group_by=year&chart=bar"
        )

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("0 Annual unit records records", html)
        self.assertIn("No records matched this combination", html)
        self.assertIn("minimum operating-time or gross-load thresholds", html)

    def test_state_total_source_rejects_unit_only_filters(self):
        db.session.execute(text(
            'CREATE TABLE calc_data ('
            '"State" TEXT, "Year" INTEGER, '
            '"Gross Load (MWh)" REAL, "CO2 Mass (short tons)" REAL)'
        ))
        db.session.execute(text(
            'INSERT INTO calc_data '
            '("State", "Year", "Gross Load (MWh)", "CO2 Mass (short tons)") '
            'VALUES ("KY", 2024, 100, 20)'
        ))
        db.session.commit()

        options = analysis_form_options("state_annual")
        with self.assertRaisesRegex(
            ValueError,
            "Facility, unit, fuel, unit type, control, program",
        ):
            build_analysis({
                "source": "state_annual",
                "unit_id": "1",
                "variable": "co2_mass",
            }, options["options"], source_key="state_annual")

    def test_analysis_builder_uses_all_states_from_annual_state_table(self):
        db.session.execute(text(
            'CREATE TABLE calc_data ('
            '"State" TEXT, "Year" INTEGER, '
            '"Gross Load (MWh)" REAL, "Steam Load (1000 lb)" REAL, '
            '"SO2 Mass (short tons)" REAL, "CO2 Mass (short tons)" REAL, '
            '"NOx Mass (short tons)" REAL, "Heat Input (mmBtu)" REAL)'
        ))
        states = ("AL", "GA", "KY", "MS", "TN")
        for index, state in enumerate(states, start=1):
            db.session.execute(text(
                'INSERT INTO calc_data '
                '("State", "Year", "Gross Load (MWh)", '
                '"Steam Load (1000 lb)", "SO2 Mass (short tons)", '
                '"CO2 Mass (short tons)", "NOx Mass (short tons)", '
                '"Heat Input (mmBtu)") '
                'VALUES (:state, 2024, :load, 10, 1, :co2, 2, 15)'
            ), {
                "state": state,
                "load": index * 100,
                "co2": index * 20,
            })
        db.session.commit()

        options = analysis_form_options()
        result = build_analysis({
            "source": "state_annual",
            "year_from": "2024",
            "year_to": "2024",
            "variable": "co2_intensity",
            "group_by": "state",
        }, options["options"], source_key="state_annual")

        self.assertEqual(options["source_key"], "state_annual")
        self.assertEqual(options["options"]["states"], list(states))
        self.assertEqual(result["summary"]["records"], 5)
        self.assertEqual(result["summary"]["facilities"], None)
        self.assertEqual(result["summary"]["units"], None)
        self.assertEqual({row["state"] for row in result["rows"]}, set(states))
        self.assertEqual(len(result["stats"]), 5)
        self.assertAlmostEqual(result["rows"][0]["co2_intensity"], 0.2)

        response = self.app.test_client().get(
            "/analysis-builder/results?source=state_annual&year_from=2024"
            "&year_to=2024&variable=co2_intensity&group_by=state"
        )
        self.assertEqual(response.status_code, 200)
        for state in states:
            self.assertIn(state, response.get_data(as_text=True))

    def test_builder_page_renders_summary_statistics_and_selected_chart(self):
        response = self.app.test_client().get(
            "/analysis-builder/results?state=KY&variable=co2_mass"
            "&group_by=year&chart=box"
        )

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Selected dataset", html)
        self.assertIn("Missing-value summary", html)
        self.assertIn("Year-over-year change", html)
        self.assertIn("Analysis Builder", html)
        self.assertIn("2024", html)

    def test_analysis_form_hides_results_until_submission(self):
        response = self.app.test_client().get(
            "/analysis-builder?state=KY&chart=box"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'action="/analysis-builder/results"', response.data)
        self.assertIn(b"Build Analysis", response.data)
        self.assertNotIn(b"Selected dataset", response.data)
        self.assertNotIn(b"analysisChart", response.data)

    def test_analysis_results_back_link_preserves_selected_inputs(self):
        response = self.app.test_client().get(
            "/analysis-builder/results?state=KY&chart=box"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            b'href="/analysis-builder?state=KY&amp;chart=box"',
            response.data,
        )
        input_response = self.app.test_client().get(
            "/analysis-builder?state=KY&chart=box"
        )
        self.assertNotIn(b"Selected dataset", input_response.data)
        self.assertRegex(
            input_response.get_data(as_text=True),
            r'<option value="box"\s+selected>',
        )

    def test_calculation_cards_link_to_visualization_workspace(self):
        response = self.app.test_client().get("/calculate")

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        for function_key in (
            "analysis-builder",
            "descriptive-stats",
            "factored-calculations",
            "comparisons",
        ):
            self.assertNotIn(
                f'href="/visualize?function={function_key}"',
                html,
            )

    def test_visualization_workspace_links_back_to_originating_function(self):
        client = self.app.test_client()
        cases = (
            ("analysis-builder", "/analysis-builder", "Analysis Builder"),
            ("descriptive-stats", "/descriptive-stats", "Descriptive Statistics"),
        )
        for function_key, back_path, name in cases:
            with self.subTest(function_key=function_key):
                response = client.get(f"/visualize?function={function_key}")
                html = response.get_data(as_text=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(name, html)
                self.assertIn(f'href="{back_path}"', html)
                self.assertIn('href="/calculate"', html)

    def test_visualization_workspace_preserves_exact_results_back_link(self):
        response = self.app.test_client().get(
            "/visualize"
            "?function=descriptive-stats"
            "&back=/descriptive-stats/results"
            "?dataset=annual_state&variable=co2_mass"
        )

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            'href="/descriptive-stats/results',
            html,
        )

    def test_unknown_visualization_function_returns_to_calculations(self):
        response = self.app.test_client().get(
            "/visualize?function=unsupported",
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Calculate epaData", response.data)

    def test_calculation_pages_link_back_to_calculations_menu(self):
        db.session.execute(text(
            'CREATE TABLE calc_data_annual ('
            '"State" TEXT, "Year" INTEGER, '
            '"Gross Load (MWh)" REAL, "CO2 Mass (short tons)" REAL, '
            '"SO2 Mass (short tons)" REAL, "NOx Mass (short tons)" REAL, '
            '"Heat Input (mmBtu)" REAL)'
        ))
        db.session.commit()
        client = self.app.test_client()
        for path in (
            "/analysis-builder",
            "/descriptive-stats",
            "/factored-calculations",
            "/comparisons",
        ):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(
                    b'href="/calculate"> \xe2\x86\x90  Back To Calculations',
                    response.data,
                )
                if path == "/descriptive-stats":
                    self.assertIn(b"Calculate Statistics", response.data)
                    self.assertNotIn(b"Minimum", response.data)
                elif path == "/factored-calculations":
                    self.assertIn(b"Calculate Environmental Impacts", response.data)
                    self.assertIn(
                        b'action="/factored-calculations/results"',
                        response.data,
                    )
                    self.assertNotIn(b"factoredChart", response.data)
                elif path == "/comparisons":
                    self.assertIn(b"Compare", response.data)
                    self.assertNotIn(b"comparisonChart", response.data)

    def test_login_greeting_uses_user_name(self):
        user = User(email="name@example.com", name="Taylor Example")
        user.set_password("test-password")
        db.session.add(user)
        db.session.commit()

        response = self.app.test_client().post(
            "/login",
            data={"email": "name@example.com", "password": "test-password"},
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Logged in as Taylor Example", response.data)
        self.assertNotIn(b"Logged in as name@example.com", response.data)

    def test_existing_session_refreshes_user_name_from_database(self):
        user = User(email="name@example.com", name="Taylor Example")
        user.set_password("test-password")
        db.session.add(user)
        db.session.commit()

        client = self.app.test_client()
        with client.session_transaction() as user_session:
            user_session["user_id"] = user.id
            user_session["user_email"] = user.email
            user_session["user_name"] = user.email

        response = client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Logged in as Taylor Example", response.data)
        self.assertNotIn(b"Logged in as name@example.com", response.data)

    def test_descriptive_stats_renders_results_on_separate_view(self):
        db.session.execute(text(
            'CREATE TABLE calc_data_annual ('
            '"State" TEXT, "Year" INTEGER, '
            '"CO2 Mass (short tons)" REAL)'
        ))
        db.session.execute(text(
            'INSERT INTO calc_data_annual '
            '("State", "Year", "CO2 Mass (short tons)") '
            'VALUES ("KY", 2024, 20), ("TN", 2024, 40)'
        ))
        db.session.commit()

        response = self.app.test_client().get(
            "/descriptive-stats/results?dataset=annual_state&variable=co2_mass"
        )

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request.path, "/descriptive-stats/results")
        self.assertIn("Descriptive Statistics Results", html)
        self.assertIn(
            'href="/descriptive-stats?dataset=annual_state&amp;'
            'variable=co2_mass&amp;group_by=&amp;percentiles="',
            html,
        )
        self.assertNotIn('id="dataset"', html)
        self.assertIn("30.0", html)
        self.assertIn(">Visualize</a>", html)

        input_response = self.app.test_client().get(
            "/descriptive-stats?dataset=annual_state&variable=co2_mass"
            "&group_by=state&percentiles=90"
        )
        self.assertNotIn(b"Descriptive Statistics Results", input_response.data)
        self.assertRegex(
            input_response.get_data(as_text=True),
            r'<option value="co2_mass"\s+selected>',
        )
        self.assertIn(b'value="90"', input_response.data)

    def test_descriptive_stats_supports_normalized_annual_facility_records(self):
        response = self.app.test_client().get(
            "/descriptive-stats/results"
            "?dataset=annual_facility&variable=co2_mass"
        )

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Descriptive Statistics Results", html)
        self.assertIn("20.0", html)
        self.assertNotIn("table\":", html)

    def test_descriptive_stats_reports_missing_dataset_as_formatted_error(self):
        response = self.app.test_client().get(
            "/descriptive-stats/results"
            "?dataset=hourly_state&variable=gross_load"
        )

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Hourly state dataset is not available", html)
        self.assertIn('role="alert"', html)

    def test_builder_renders_each_visualization_mode(self):
        client = self.app.test_client()
        for chart_type in (
            "bar",
            "line",
            "histogram",
            "scatter",
            "box",
            "heatmap",
            "ranking",
            "map",
        ):
            with self.subTest(chart=chart_type):
                response = client.get(
                    f"/analysis-builder/results?state=KY&chart={chart_type}"
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn(chart_type.encode(), response.data)

    def test_analysis_csv_download_preserves_the_filter_query(self):
        response = self.app.test_client().get(
            "/analysis-download?state=KY&year_from=2024"
            "&year_to=2024&fuel=Coal"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.content_type)
        self.assertIn("attachment; filename=\"analysis-records.csv\"",
                      response.headers["Content-Disposition"])
        self.assertIn("River Station", response.get_data(as_text=True))
        self.assertIn("year_over_year_percent", response.get_data(as_text=True))

    def test_traci_factors_match_exact_pollutants_and_air_media(self):
        factors = _read_traci_factors()
        climate_category = next(
            category for category in factors
            if category.startswith("Global Climate Air")
        )
        acidification_category = next(
            category for category in factors
            if category.startswith("Acidification Air")
        )

        self.assertEqual(
            factors[climate_category]["CARBON DIOXIDE"],
            1.0,
        )
        self.assertEqual(
            factors[acidification_category]["SULFUR DIOXIDE"],
            1.0,
        )
        self.assertEqual(
            factors[acidification_category]["NITROGEN OXIDES"],
            0.7,
        )
        self.assertEqual(
            _traci_impact_unit(climate_category),
            "kg CO2 eq",
        )
        self.assertFalse(any(
            "Emission to cont. freshwater" in category
            for category in factors
        ))

    def test_traci_calculation_includes_factor_version_and_mass_intensity(self):
        response = self.app.test_client().post(
            "/factored-calculations",
            data={
                "state": "KY",
                "year_from": "2024",
                "year_to": "2024",
                "unit_id": str(self.coal_unit_id),
                "group_by": "unit",
            },
        )

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("TRACI 2.2", html)
        self.assertIn("907.18474 kg/short ton", html)
        self.assertIn("Impact per MWh", html)
        self.assertIn("Global Climate Air", html)
        self.assertIn("CO2", html)

    def test_calculations_hub_forwards_legacy_post_fields(self):
        response = self.app.test_client().post(
            "/calculate",
            data={
                "state": "KY",
                "year": "2024",
                "group_by": "unit",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"TRACI 2.2", response.data)
        self.assertIn(b"2024", response.data)
        self.assertIn(
            b'href="/factored-calculations?state=KY&amp;year=2024">'
            b'\xe2\x86\x90 Back To Factored Calculations',
            response.data,
        )

    def test_factored_form_submission_uses_results_route(self):
        client = self.app.test_client()
        response = client.post(
            "/factored-calculations/results",
            data={
                "state": "KY",
                "year_from": "2024",
                "year_to": "2024",
                "group_by": "state",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.request.path, "/factored-calculations/results")
        self.assertIn(b"TRACI 2.2 Environmental Impact Results", response.data)
        self.assertIn(
            b'href="/factored-calculations?state=KY&amp;year=2024">'
            b'\xe2\x86\x90 Back To Factored Calculations',
            response.data,
        )
        input_response = client.get(
            "/factored-calculations?state=KY&year=2024"
        )
        self.assertRegex(
            input_response.get_data(as_text=True),
            r'<option value="KY"\s+selected>',
        )
        self.assertRegex(
            input_response.get_data(as_text=True),
            r'<option value="2024"\s+selected>',
        )

    def test_traci_calculations_include_states_only_in_annual_state_totals(self):
        db.session.execute(text(
            'CREATE TABLE calc_data_annual ('
            '"State" TEXT, "Year" INTEGER, '
            '"Gross Load (MWh)" REAL, '
            '"CO2 Mass (short tons)" REAL, '
            '"SO2 Mass (short tons)" REAL, '
            '"NOx Mass (short tons)" REAL)'
        ))
        db.session.execute(text(
            'INSERT INTO calc_data_annual '
            '("State", "Year", "Gross Load (MWh)", '
            '"CO2 Mass (short tons)", "SO2 Mass (short tons)", '
            '"NOx Mass (short tons)") '
            'VALUES ("TN", 2024, 100, 2, 1, 1), '
            '("TN", 2026, 100, 2, 1, 1)'
        ))
        db.session.commit()

        client = self.app.test_client()
        form_response = client.get("/factored-calculations")
        self.assertEqual(form_response.status_code, 200)
        self.assertNotRegex(
            form_response.get_data(as_text=True),
            r'<option value="2026"\s*>',
        )
        self.assertRegex(
            form_response.get_data(as_text=True),
            r'<option value="TN"\s*>',
        )

        invalid_year_response = client.post(
            "/factored-calculations/results",
            data={"state": "TN", "year": "2026"},
        )
        self.assertIn(
            b"Choose a starting year available in the annual records.",
            invalid_year_response.data,
        )

        results_response = client.post(
            "/factored-calculations/results",
            data={"state": "TN", "year": "2024"},
        )
        self.assertEqual(results_response.status_code, 200)
        self.assertIn(b"<td>TN</td>", results_response.data)
        self.assertIn(b"Global Climate Air", results_response.data)

        all_states_response = client.post(
            "/factored-calculations/results",
            data={"year": "2024"},
        )
        self.assertEqual(all_states_response.status_code, 200)
        self.assertIn(b"<td>KY</td>", all_states_response.data)
        self.assertIn(b"<td>TN</td>", all_states_response.data)

    def test_traci_year_options_omit_2026_from_unit_records(self):
        db.session.add(AnnualRecord(
            unit_id=self.coal_unit_id,
            reporting_year=2026,
            gross_load=100,
            co2_mass=10,
            so2_mass=1,
            nox_mass=1,
        ))
        db.session.commit()

        client = self.app.test_client()
        form_response = client.get("/factored-calculations")
        self.assertNotRegex(
            form_response.get_data(as_text=True),
            r'<option value="2026"\s*>',
        )

        invalid_year_response = client.post(
            "/factored-calculations/results",
            data={"state": "KY", "year": "2026"},
        )
        self.assertIn(
            b"Choose a starting year available in the annual records.",
            invalid_year_response.data,
        )

    def test_traci_calculation_supports_state_level_annual_table(self):
        AnnualRecord.query.delete()
        db.session.execute(text(
            'CREATE TABLE calc_data_annual ('
            '"State" TEXT, "Year" INTEGER, '
            '"Gross Load (MWh)" REAL, "SO2 Mass (short tons)" REAL, '
            '"CO2 Mass (short tons)" REAL, "NOx Mass (short tons)" REAL)'
        ))
        db.session.execute(text(
            'INSERT INTO calc_data_annual '
            '("State", "Year", "Gross Load (MWh)", '
            '"SO2 Mass (short tons)", "CO2 Mass (short tons)", '
            '"NOx Mass (short tons)") '
            'VALUES ("TN", 2024, 100, 1, 2, 3)'
        ))
        db.session.commit()

        response = self.app.test_client().post(
            "/factored-calculations",
            data={
                "state": "TN",
                "year_from": "2024",
                "year_to": "2024",
                "group_by": "state",
            },
        )

        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Only state-level impact calculations", html)
        self.assertIn("Global Climate Air", html)
        self.assertIn("kg CO2 eq", html)


if __name__ == "__main__":
    unittest.main()
