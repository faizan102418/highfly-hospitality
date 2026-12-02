"""Add staff session controls and durable Daily Closing exports."""

import sqlalchemy as sa
from alembic import op

revision = "0026_staff_closing_archive"
down_revision = "0025_housekeeping_property_date"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("users")}
    if "disabled" not in columns:
        op.add_column("users", sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    if "auth_version" not in columns:
        op.add_column("users", sa.Column("auth_version", sa.Integer(), nullable=False, server_default="0"))
    if not inspector.has_table("daily_closing_archives"):
        op.create_table(
            "daily_closing_archives",
            sa.Column("property_id", sa.Integer(), sa.ForeignKey("properties.id"), primary_key=True),
            sa.Column("business_date", sa.Date(), primary_key=True),
            sa.Column("filename", sa.String(60), primary_key=True),
            sa.Column("content", sa.LargeBinary(), nullable=False),
        )


def downgrade() -> None:
    raise RuntimeError("Restore a verified backup to roll back durable archives and staff session controls.")
