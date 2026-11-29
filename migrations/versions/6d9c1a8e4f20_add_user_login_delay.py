"""add user types and a new-account login delay

Revision ID: 6d9c1a8e4f20
Revises: a79d4d21c604
"""
from alembic import op
import sqlalchemy as sa


revision = "6d9c1a8e4f20"
down_revision = "a79d4d21c604"
branch_labels = None
depends_on = None

USER_TYPE_VALUES = (
    "facility_managers",
    "stu_analysts",
    "enviro_researchers",
    "gov_reg_personnel",
    "pow-sect_analysts",
)


def upgrade():
    bind = op.get_bind()
    columns = {
        column["name"]: column
        for column in sa.inspect(bind).get_columns("users")
    }
    user_type_enum = sa.Enum(
        *USER_TYPE_VALUES,
        name="user_types",
        schema="public",
        validate_strings=True,
    )

    if bind.dialect.name == "postgresql":
        user_type_enum.create(bind, checkfirst=True)

    if "user_type" not in columns:
        op.add_column(
            "users",
            sa.Column("user_type", user_type_enum, nullable=True),
        )
    elif (
        bind.dialect.name == "postgresql"
        and not isinstance(columns["user_type"]["type"], sa.Enum)
    ):
        op.alter_column(
            "users",
            "user_type",
            existing_type=columns["user_type"]["type"],
            type_=user_type_enum,
            postgresql_using="user_type::text::public.user_types",
        )
    if "name" not in columns:
        op.add_column(
            "users",
            sa.Column("name", sa.String(), nullable=True),
        )
    if "login_available_at" not in columns:
        op.add_column(
            "users",
            sa.Column("login_available_at", sa.DateTime(), nullable=True),
        )


def downgrade():
    columns = {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns("users")
    }
    if "login_available_at" in columns:
        op.drop_column("users", "login_available_at")
