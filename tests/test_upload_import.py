import io
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
from flask import Flask
from sqlalchemy import insert
from sqlalchemy.dialects import postgresql

from app import db
from app.models import AnnualRecord, CampdRecord, Dataset, Facility, Unit, User
from app.routes.campd import campd_bp
from app.routes.download import download_bp
from app.routes.explorer import explorer_bp
from app.routes.main import main_bp


class UploadImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        template_folder = os.path.join(
            os.path.dirname(__file__),
            "..",
            "app",
            "templates",
        )
        cls.app = Flask(
            __name__,
            template_folder=template_folder,
        )
        cls.app.config.update(
            SQLALCHEMY_DATABASE_URI="sqlite://",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SECRET_KEY="upload-test-key",
        )
        db.init_app(cls.app)
        cls.app.register_blueprint(main_bp)
        cls.app.register_blueprint(explorer_bp)
        cls.app.register_blueprint(download_bp)
        cls.app.register_blueprint(campd_bp)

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
        self.upload_directory = tempfile.TemporaryDirectory()
        self.app.config["UPLOAD_FOLDER"] = self.upload_directory.name
        db.drop_all()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        self.app_context.pop()
        self.upload_directory.cleanup()

    def test_user_type_is_bound_as_postgresql_enum(self):
        statement = insert(User).values(user_type="facility_managers")
        type_sql = User.__table__.c.user_type.type.compile(
            dialect=postgresql.dialect(),
        )

        self.assertEqual(type_sql, "public.user_types")

    def test_uploaded_unit_data_is_available_in_explorer_and_download(self):
        dataset = Dataset(
            dataset_name="uploaded unit data",
            data_source="EPA uploaded file",
        )
        db.session.add(dataset)
        db.session.flush()

        coal_facility = Facility(
            dataset_id=dataset.id,
            epa_facility_id="1001",
            facility_name="Coal Test Facility",
            state="KY",
        )
        gas_facility = Facility(
            dataset_id=dataset.id,
            epa_facility_id="1002",
            facility_name="Gas Test Facility",
            state="KY",
        )
        db.session.add_all((coal_facility, gas_facility))
        db.session.flush()

        coal_unit = Unit(
            facility_id=coal_facility.id,
            epa_unit_id="COAL-1",
            unit_type="Boiler",
            primary_fuel="Coal",
            secondary_fuel="Natural Gas",
        )
        gas_unit = Unit(
            facility_id=gas_facility.id,
            epa_unit_id="GAS-1",
            unit_type="Turbine",
            primary_fuel="Pipeline Natural Gas",
        )
        db.session.add_all((coal_unit, gas_unit))
        db.session.flush()

        db.session.add_all((
            AnnualRecord(
                unit_id=coal_unit.id,
                reporting_year=2024,
                gross_load=100,
                co2_mass=50,
                so2_control="Wet Scrubber",
                nox_control="Selective Catalytic Reduction",
                pm_control="Baghouse",
            ),
            AnnualRecord(
                unit_id=gas_unit.id,
                reporting_year=2024,
                gross_load=80,
                co2_mass=20,
                nox_control="Water Injection",
            ),
        ))
        db.session.commit()

        client = self.app.test_client()
        explorer_form = client.get("/explorer/")
        self.assertEqual(explorer_form.status_code, 200)
        self.assertNotIn(b'name="dataset"', explorer_form.data)
        self.assertIn(b'value="Coal"', explorer_form.data)
        self.assertIn(b'value="Selective Catalytic Reduction"', explorer_form.data)

        explorer_results = client.get(
            "/explorer/results?show_results=1&fuel=Coal"
            "&control=Selective%20Catalytic%20Reduction&unit=COAL-1"
        )
        self.assertEqual(explorer_results.status_code, 200)
        self.assertIn(b"Records found: <strong>1</strong>", explorer_results.data)
        self.assertIn(b"Source", explorer_results.data)
        self.assertIn(b"Coal Test Facility", explorer_results.data)
        self.assertIn(b"Selective Catalytic Reduction", explorer_results.data)
        self.assertNotIn(b"Gas Test Facility", explorer_results.data)

        download_response = client.post(
            "/download/export",
            data={
                "dataset": f"local_dataset:{dataset.id}",
                "format": "csv",
                "state": "KY",
                "year": "2024",
                "fuel": "Coal",
                "control": "Selective Catalytic Reduction",
            },
        )
        self.assertEqual(download_response.status_code, 200)
        download_csv = download_response.get_data(as_text=True)
        self.assertIn("primary_fuel", download_csv)
        self.assertIn("so2_control", download_csv)
        self.assertIn("nox_control", download_csv)
        self.assertIn("pm_control", download_csv)
        self.assertIn("Wet Scrubber", download_csv)
        self.assertNotIn("Gas Test Facility", download_csv)

    def test_upload_validate_and_approve_reuses_and_updates_records(self):
        manager = User(
            email="manager@example.com",
            name="Facility Manager",
            user_type="facility_managers",
        )
        manager.set_password("manager-password")
        db.session.add(manager)
        db.session.commit()

        existing_dataset = Dataset(
            dataset_name="previous",
            data_source="EPA uploaded file",
        )
        db.session.add(existing_dataset)
        db.session.flush()

        facility = Facility(
            dataset_id=existing_dataset.id,
            epa_facility_id="54",
            facility_name="Smith Generating Facility",
            state="KY",
        )
        db.session.add(facility)
        db.session.flush()

        unit = Unit(
            facility_id=facility.id,
            epa_unit_id="1",
            unit_type="Boiler",
        )
        db.session.add(unit)
        db.session.flush()

        db.session.add(AnnualRecord(
            unit_id=unit.id,
            reporting_year=2024,
            gross_load=100.0,
        ))
        db.session.commit()

        dataframe = pd.DataFrame([{
            "epa_facility_id": "54",
            "facility_name": "Smith Generating Facility",
            "state": "KY",
            "epa_unit_id": "1",
            "unit_type": "Boiler",
            "primary_fuel": "Coal",
            "secondary_fuel": float("nan"),
            "reporting_year": 2024,
            "operating_time": 10.0,
            "gross_load": 200.0,
            "steam_load": float("nan"),
            "heat_input": 20.0,
            "co2_mass": 30.0,
            "so2_mass": 1.0,
            "nox_mass": 2.0,
            "so2_control": float("nan"),
            "nox_control": float("nan"),
            "pm_control": float("nan"),
            "program_code": "ARP",
        }])

        client = self.app.test_client()
        with client.session_transaction() as user_session:
            user_session["user_id"] = manager.id
        upload_response = client.post(
            "/upload",
            data={
                "file": (
                    io.BytesIO(dataframe.to_csv(index=False).encode("utf-8")),
                    "updated.csv",
                ),
            },
            content_type="multipart/form-data",
        )

        upload_html = upload_response.get_data(as_text=True)
        self.assertEqual(upload_response.status_code, 200)
        self.assertIn("Validation Passed", upload_html)
        saved_filename_match = re.search(
            r'name="saved_filename"\s+value="([^"]+)"',
            upload_html,
        )
        self.assertIsNotNone(saved_filename_match)

        approval_response = client.post(
            "/upload",
            data={
                "action": "approve",
                "saved_filename": saved_filename_match.group(1),
                "original_filename": "updated.csv",
            },
        )

        self.assertEqual(approval_response.status_code, 302)
        result_response = client.get(approval_response.headers["Location"])
        result_html = result_response.get_data(as_text=True)
        self.assertIn("Import successful. 1 annual records were processed;", result_html)
        self.assertIn("1 existing records were updated.", result_html)
        self.assertEqual(Facility.query.count(), 1)
        self.assertEqual(Unit.query.count(), 1)
        self.assertEqual(AnnualRecord.query.count(), 1)
        self.assertEqual(
            AnnualRecord.query.one().gross_load,
            200.0,
        )

        duplicate_upload_response = client.post(
            "/upload",
            data={
                "file": (
                    io.BytesIO(dataframe.to_csv(index=False).encode("utf-8")),
                    "updated.csv",
                ),
            },
            content_type="multipart/form-data",
        )

        duplicate_upload_html = duplicate_upload_response.get_data(
            as_text=True
        )
        duplicate_saved_filename_match = re.search(
            r'name="saved_filename"\s+value="([^"]+)"',
            duplicate_upload_html,
        )
        self.assertIsNotNone(duplicate_saved_filename_match)

        duplicate_approval_response = client.post(
            "/upload",
            data={
                "action": "approve",
                "saved_filename": duplicate_saved_filename_match.group(1),
                "original_filename": "updated.csv",
            },
        )

        self.assertEqual(duplicate_approval_response.status_code, 302)
        duplicate_result_response = client.get(
            duplicate_approval_response.headers["Location"]
        )
        self.assertIn(
            "This dataset has already been imported.",
            duplicate_result_response.get_data(as_text=True),
        )
        self.assertEqual(Dataset.query.count(), 2)

    def test_read_only_user_cannot_upload_or_see_upload_links(self):
        read_only_users = [
            User(
                email="student@example.com",
                name="Student Analyst",
                user_type="stu_analysts",
            ),
            User(
                email="researcher@example.com",
                name="Environmental Researcher",
                user_type="enviro_researchers",
            ),
            User(
                email="power@example.com",
                name="Power-Sector Analyst",
                user_type="pow-sect_analysts",
            ),
        ]
        for user in read_only_users:
            user.set_password("test-password")
        db.session.add_all(read_only_users)
        db.session.commit()

        client = self.app.test_client()
        for user in read_only_users:
            with client.session_transaction() as user_session:
                user_session["user_id"] = user.id

            upload_response = client.get("/upload")
            self.assertEqual(upload_response.status_code, 403)

            home_response = client.get("/")
            home_html = home_response.get_data(as_text=True)
            self.assertNotIn('href="/upload"', home_html)
            self.assertNotIn("<h3>Data Upload</h3>", home_html)

    @patch(
        "app.routes.campd.fetch_dataset",
        return_value={
            "records": [{"stateCode": "TN", "year": 2024}],
            "total": 1,
        },
    )
    @patch("app.routes.campd.render_template", return_value="CAMPD result")
    def test_read_only_user_campd_search_does_not_save_records(
        self,
        _render_template,
        _fetch_dataset,
    ):
        analyst = User(
            email="analyst@example.com",
            name="Student Analyst",
            user_type="stu_analysts",
        )
        analyst.set_password("analyst-password")
        db.session.add(analyst)
        db.session.commit()

        client = self.app.test_client()
        with client.session_transaction() as user_session:
            user_session["user_id"] = analyst.id

        response = client.get(
            "/campd/search?dataset=annual_state&state=TN&year=2024&search=1"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "CAMPD result")
        self.assertEqual(CampdRecord.query.count(), 0)

    def test_new_user_waits_24_hours_before_login(self):
        client = self.app.test_client()
        creation_response = client.post(
            "/create-user",
            data={
                "name": "Researcher",
                "email": "researcher@example.com",
                "user_type": "enviro_researchers",
                "password": "researcher-password",
                "confirm_password": "researcher-password",
            },
            follow_redirects=True,
        )
        user = User.query.filter_by(
            email="researcher@example.com",
        ).one()

        self.assertIn(b"after 24 hours", creation_response.data)
        self.assertEqual(user.user_type, "enviro_researchers")
        self.assertGreater(
            user.login_available_at,
            datetime.now(timezone.utc).replace(tzinfo=None),
        )

        blocked_response = client.post(
            "/login",
            data={
                "email": "researcher@example.com",
                "password": "researcher-password",
            },
        )
        self.assertEqual(blocked_response.status_code, 200)
        self.assertIn(b"Account verification is pending", blocked_response.data)
        with client.session_transaction() as user_session:
            self.assertNotIn("user_id", user_session)

        user.login_available_at = (
            datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(seconds=1)
        )
        db.session.commit()
        allowed_response = client.post(
            "/login",
            data={
                "email": "researcher@example.com",
                "password": "researcher-password",
            },
        )
        self.assertEqual(allowed_response.status_code, 302)
        with client.session_transaction() as user_session:
            self.assertEqual(user_session["user_type"], "enviro_researchers")

    def test_government_regulator_can_open_upload_page(self):
        regulator = User(
            email="regulator@example.com",
            name="Regulatory Personnel",
            user_type="gov_reg_personnel",
        )
        regulator.set_password("regulator-password")
        db.session.add(regulator)
        db.session.commit()

        client = self.app.test_client()
        with client.session_transaction() as user_session:
            user_session["user_id"] = regulator.id

        response = client.get("/upload")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Upload Environmental Data", response.data)

    def test_existing_user_without_verification_delay_can_login(self):
        user = User(
            email="existing@example.com",
            name="Existing User",
            user_type="gov_reg_personnel",
        )
        user.set_password("existing-password")
        db.session.add(user)
        db.session.commit()

        response = self.app.test_client().post(
            "/login",
            data={
                "email": "existing@example.com",
                "password": "existing-password",
            },
        )

        self.assertEqual(response.status_code, 302)
