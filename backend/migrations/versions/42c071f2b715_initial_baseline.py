"""Initial database baseline."""

revision = "42c071f2b715"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Record the baseline revision without creating domain tables."""


def downgrade() -> None:
    """Remove the baseline revision without dropping domain tables."""
