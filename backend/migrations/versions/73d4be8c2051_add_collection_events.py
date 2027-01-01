"""Persist append-only synthetic collection and recovery events."""

import sqlalchemy as sa
from alembic import op

revision = "73d4be8c2051"
down_revision = "e6d17a02bc45"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "collection_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("actor_type", sa.String(10), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("recorded_on", sa.Date(), nullable=False),
        sa.Column("grace_until", sa.Date()),
        sa.ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_collection_events_run_invoice",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "run_id", "invoice_id", "action", "actor_type", name="uq_collection_events_action"
        ),
        sa.CheckConstraint(
            "action IN ('attempt_collection', 'request_grace_period', 'request_payment_update')",
            name="ck_collection_events_action",
        ),
        sa.CheckConstraint(
            "actor_type = 'agent' OR (actor_type = 'system' AND action = 'attempt_collection')",
            name="ck_collection_events_actor",
        ),
        sa.CheckConstraint(
            "(action = 'attempt_collection' AND outcome = 'declined_expired') OR "
            "(action <> 'attempt_collection' AND outcome = 'requested')",
            name="ck_collection_events_outcome",
        ),
        sa.CheckConstraint(
            "(action = 'request_grace_period' AND grace_until IS NOT NULL AND grace_until > recorded_on) "
            "OR (action <> 'request_grace_period' AND grace_until IS NULL)",
            name="ck_collection_events_grace",
        ),
    )
    op.execute("""
        CREATE FUNCTION forbid_collection_event_changes() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Collection events are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER collection_events_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON collection_events
        FOR EACH STATEMENT EXECUTE FUNCTION forbid_collection_event_changes()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE collection_events IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM collection_events) THEN
                RAISE EXCEPTION 'Cannot discard collection events';
            END IF;
        END $$
    """)
    op.drop_table("collection_events")
    op.execute("DROP FUNCTION forbid_collection_event_changes()")
