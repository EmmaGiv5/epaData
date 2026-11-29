# databse model for the users
# holds user information like username, email, and password (hashed)

from app import db
from werkzeug.security import generate_password_hash, check_password_hash


USER_TYPE_LABELS = {
    "facility_managers": "Facility Managers",
    "stu_analysts": "Student Analysts",
    "enviro_researchers": "Environmental Researchers",
    "gov_reg_personnel": "Government Regulatory Personnel",
    "pow-sect_analysts": "Power-Sector Analysts",
}
DATA_ADDING_USER_TYPES = frozenset({
    "facility_managers",
    "gov_reg_personnel",
})


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)

    email = db.Column(
        db.String(120),
        unique=True,
        nullable=False
    )

    name = db.Column(
        db.String,
        nullable=True
    )

    user_type = db.Column(
        db.Enum(
            *USER_TYPE_LABELS.keys(),
            name="user_types",
            schema="public",
            validate_strings=True,
        ),
        nullable=True,
    )

    password_hash = db.Column(
        db.String(256),
        nullable=False
    )

    login_available_at = db.Column(
        db.DateTime,
        nullable=True,
    )

    @property
    def can_add_data(self):
        return self.user_type in DATA_ADDING_USER_TYPES

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(
            self.password_hash,
            password
        )