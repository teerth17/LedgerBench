"""Add run-scoped customers, vendors, and synthetic payment destinations."""

import sqlalchemy as sa
from alembic import op

revision = "6d2eb4a1973c"
down_revision = "1f8a32cb7e64"
branch_labels = None
depends_on = None

WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)
DESTINATIONS = "vendor_payment_destinations"


def _create_party(table: str, code: str) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column(code, sa.String(50), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(254)),
        sa.Column("status", sa.String(8), server_default="active", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["benchmark_runs.id"], name=f"fk_{table}_run", ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("run_id", "id", name=f"uq_{table}_run_id"),
        sa.UniqueConstraint("run_id", code, name=f"uq_{table}_run_code"),
        sa.CheckConstraint(
            f"{code} <> '' AND {code} = btrim({code}, {WHITESPACE})",
            name=f"ck_{table}_code_nonblank_trimmed",
        ),
        sa.CheckConstraint(f"btrim(name, {WHITESPACE}) <> ''", name=f"ck_{table}_name_nonblank"),
        sa.CheckConstraint(
            f"email ~ '^[^@]+@[^@]+$' AND translate(email, {WHITESPACE}, '') = email",
            name=f"ck_{table}_email_format",
        ),
        sa.CheckConstraint("status IN ('active', 'inactive')", name=f"ck_{table}_status"),
    )


def upgrade() -> None:
    _create_party("customers", "customer_code")
    _create_party("vendors", "vendor_code")
    op.create_table(
        DESTINATIONS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("vendor_id", sa.Uuid(), nullable=False),
        sa.Column("destination_reference", sa.String(100), nullable=False),
        sa.Column(
            "verification_status", sa.String(10), server_default="unverified", nullable=False
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_vendor_payment_destinations"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["benchmark_runs.id"],
            name="fk_vendor_payment_destinations_run",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "vendor_id"],
            ["vendors.run_id", "vendors.id"],
            name="fk_vendor_destinations_run_vendor",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("run_id", "id", name="uq_vendor_destinations_run_id"),
        sa.UniqueConstraint(
            "run_id",
            "vendor_id",
            "destination_reference",
            name="uq_vendor_destinations_run_vendor_reference",
        ),
        sa.CheckConstraint(
            """destination_reference COLLATE "C" ~ '^sim_dest_[0-9a-f]{32}$'""",
            name="ck_vendor_destinations_synthetic_reference",
        ),
        sa.CheckConstraint(
            "verification_status IN ('verified', 'unverified')",
            name="ck_vendor_destinations_verification_status",
        ),
    )


def downgrade() -> None:
    op.drop_table(DESTINATIONS)
    op.drop_table("vendors")
    op.drop_table("customers")
