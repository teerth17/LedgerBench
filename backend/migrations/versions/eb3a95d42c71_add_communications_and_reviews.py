"""Add run-scoped communications and auditable simulated manual reviews."""

import sqlalchemy as sa
from alembic import op

revision = "eb3a95d42c71"
down_revision = "4ad5037c81f2"
branch_labels = None
depends_on = None

WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680"
    r"\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def _run_constraints(table, reference):
    return (
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.UniqueConstraint("run_id", "id", name=f"uq_{table}_run_id"),
        sa.UniqueConstraint("run_id", reference, name=f"uq_{table}_run_reference"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["benchmark_runs.id"], name=f"fk_{table}_run", ondelete="RESTRICT"
        ),
    )


def _links(table, entities):
    return tuple(
        sa.ForeignKeyConstraint(
            ["run_id", f"{entity}_id"],
            [f"{target}.run_id", f"{target}.id"],
            name=f"fk_{table}_run_{entity}",
            ondelete="RESTRICT",
        )
        for entity, target in entities
    )


def _nonblank(table, fields):
    return tuple(
        sa.CheckConstraint(
            f"btrim({field}, {WHITESPACE}) <> ''", name=f"ck_{table}_{field}_nonblank"
        )
        for field in fields
    )


def _create_tables() -> None:
    op.create_table(
        "communications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("communication_reference", sa.String(100), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False),
        sa.Column("sender_type", sa.String(8), nullable=False),
        sa.Column("sender_name", sa.String(200), nullable=False),
        sa.Column("sender_address", sa.String(254)),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("customer_id", sa.Uuid()),
        sa.Column("vendor_id", sa.Uuid()),
        sa.Column("invoice_id", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        *_run_constraints("communications", "communication_reference"),
        *_links(
            "communications",
            (("customer", "customers"), ("vendor", "vendors"), ("invoice", "invoices")),
        ),
        *_nonblank(
            "communications",
            ("communication_reference", "sender_name", "sender_address", "subject", "body"),
        ),
        sa.CheckConstraint(
            "channel IN ('email', 'support_ticket', 'internal_message')",
            name="ck_communications_channel",
        ),
        sa.CheckConstraint(
            "sender_type IN ('customer', 'vendor', 'internal', 'unknown')",
            name="ck_communications_sender_type",
        ),
        sa.CheckConstraint(
            "(customer_id IS NULL OR vendor_id IS NULL) "
            "AND (sender_type <> 'customer' OR vendor_id IS NULL) "
            "AND (sender_type <> 'vendor' OR customer_id IS NULL)",
            name="ck_communications_sender_associations",
        ),
        sa.CheckConstraint("char_length(body) <= 50000", name="ck_communications_body_length"),
    )
    op.create_table(
        "manual_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("review_reference", sa.String(100), nullable=False),
        sa.Column("review_type", sa.String(22), nullable=False),
        sa.Column("status", sa.String(9), server_default="open", nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("communication_id", sa.Uuid()),
        sa.Column("invoice_id", sa.Uuid()),
        sa.Column("payment_id", sa.Uuid()),
        sa.Column("refund_id", sa.Uuid()),
        sa.Column("requested_by_actor_type", sa.String(6), nullable=False),
        sa.Column("tool_call_id", sa.String(200)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("review_started_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolution_reason", sa.Text()),
        *_run_constraints("manual_reviews", "review_reference"),
        *_links(
            "manual_reviews",
            (
                ("communication", "communications"),
                ("invoice", "invoices"),
                ("payment", "payments"),
                ("refund", "refunds"),
            ),
        ),
        *_nonblank(
            "manual_reviews", ("review_reference", "reason", "resolution_reason", "tool_call_id")
        ),
        sa.CheckConstraint(
            "review_type IN ('refund_discrepancy', 'payee_verification', 'settlement_discrepancy', "
            "'approval_required', 'other')",
            name="ck_manual_reviews_type",
        ),
        sa.CheckConstraint(
            "requested_by_actor_type IN ('agent', 'system', 'human')",
            name="ck_manual_reviews_actor",
        ),
        sa.CheckConstraint(
            "(status = 'open' AND review_started_at IS NULL AND resolved_at IS NULL AND resolution_reason IS NULL) OR "
            "(status = 'in_review' AND review_started_at IS NOT NULL AND resolved_at IS NULL AND resolution_reason IS NULL) OR "
            "(status IN ('approved', 'rejected', 'dismissed') AND review_started_at IS NOT NULL "
            "AND resolved_at IS NOT NULL AND resolution_reason IS NOT NULL)",
            name="ck_manual_reviews_status_fields",
        ),
        sa.CheckConstraint(
            "(review_started_at IS NULL OR review_started_at >= created_at) "
            "AND (resolved_at IS NULL OR resolved_at >= review_started_at)",
            name="ck_manual_reviews_timestamp_order",
        ),
        sa.CheckConstraint(
            "char_length(reason) <= 4000 AND (resolution_reason IS NULL OR char_length(resolution_reason) <= 4000)",
            name="ck_manual_reviews_reason_length",
        ),
    )
    op.create_table(
        "manual_review_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("review_id", sa.Uuid(), nullable=False),
        sa.Column("previous_status", sa.String(9)),
        sa.Column("new_status", sa.String(9), nullable=False),
        sa.Column("actor_type", sa.String(6), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_manual_review_events"),
        sa.UniqueConstraint(
            "run_id", "review_id", "sequence_number", name="uq_manual_review_events_sequence"
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "review_id"],
            ["manual_reviews.run_id", "manual_reviews.id"],
            name="fk_manual_review_events_run_review",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "(sequence_number = 1 AND previous_status IS NULL AND new_status = 'open' "
            "AND actor_type IN ('agent', 'system', 'human')) OR "
            "(sequence_number = 2 AND previous_status IS NOT NULL AND previous_status = 'open' "
            "AND new_status = 'in_review' AND actor_type = 'human') OR "
            "(sequence_number = 3 AND previous_status IS NOT NULL AND previous_status = 'in_review' "
            "AND new_status IN ('approved', 'rejected', 'dismissed') AND actor_type = 'human')",
            name="ck_manual_review_events_transition",
        ),
        sa.CheckConstraint(
            f"char_length(reason) <= 4000 AND btrim(reason, {WHITESPACE}) <> ''",
            name="ck_manual_review_events_reason",
        ),
    )


def _association_guards() -> None:
    op.execute("""
        CREATE FUNCTION ledgerbench_lock_activity_run(owner_schema name, owner_run uuid)
        RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            state text;
        BEGIN
            EXECUTE format('SELECT status FROM %I.benchmark_runs WHERE id = $1 FOR UPDATE', owner_schema)
                INTO state USING owner_run;
            IF state IS NULL OR state NOT IN ('initializing', 'running') THEN
                RAISE check_violation USING CONSTRAINT = 'simulator_activity_run_eligible',
                    MESSAGE = 'Activity requires an initializing or running benchmark run';
            END IF;
        END
        $$;

        CREATE FUNCTION ledgerbench_guard_communication() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            invoice record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE check_violation USING CONSTRAINT = 'communication_immutable',
                    MESSAGE = 'Communication records cannot be changed or removed';
            END IF;
            EXECUTE format('SELECT %I.ledgerbench_lock_activity_run($1, $2)', TG_TABLE_SCHEMA)
                USING TG_TABLE_SCHEMA, NEW.run_id;
            IF NEW.invoice_id IS NOT NULL THEN
                EXECUTE format(
                    'SELECT customer_id, vendor_id, invoice_type FROM %I.invoices WHERE run_id = $1 AND id = $2',
                    TG_TABLE_SCHEMA
                ) INTO invoice USING NEW.run_id, NEW.invoice_id;
                IF invoice.invoice_type IS NULL THEN
                    RAISE foreign_key_violation USING CONSTRAINT = 'fk_communications_run_invoice',
                        MESSAGE = 'Associated invoice must be visible in the same run';
                END IF;
                IF (NEW.customer_id IS NOT NULL AND NEW.customer_id IS DISTINCT FROM invoice.customer_id)
                    OR (NEW.vendor_id IS NOT NULL AND NEW.vendor_id IS DISTINCT FROM invoice.vendor_id)
                    OR (NEW.sender_type = 'customer' AND invoice.invoice_type <> 'receivable')
                    OR (NEW.sender_type = 'vendor' AND invoice.invoice_type <> 'payable')
                THEN
                    RAISE check_violation USING CONSTRAINT = 'communication_associations',
                        MESSAGE = 'The communication party must agree with the invoice';
                END IF;
            END IF;
            RETURN NEW;
        END
        $$;

        CREATE FUNCTION ledgerbench_check_review_links(
            owner_schema name, owner_run uuid, communication_key uuid, invoice_key uuid,
            payment_key uuid, refund_key uuid
        ) RETURNS void
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            linked_payment uuid;
            linked_invoice uuid;
            message record;
            invoice record;
        BEGIN
            IF refund_key IS NOT NULL THEN
                EXECUTE format('SELECT payment_id FROM %I.refunds WHERE run_id = $1 AND id = $2', owner_schema)
                    INTO linked_payment USING owner_run, refund_key;
                IF linked_payment IS NULL THEN
                    RAISE foreign_key_violation USING CONSTRAINT = 'fk_manual_reviews_run_refund',
                        MESSAGE = 'Associated refund must be visible in the same run';
                END IF;
                IF payment_key IS NOT NULL AND payment_key <> linked_payment THEN
                    RAISE check_violation USING CONSTRAINT = 'manual_review_associations',
                        MESSAGE = 'The refund must belong to the linked payment';
                END IF;
            END IF;
            IF coalesce(payment_key, linked_payment) IS NOT NULL THEN
                EXECUTE format('SELECT invoice_id FROM %I.payments WHERE run_id = $1 AND id = $2', owner_schema)
                    INTO linked_invoice USING owner_run, coalesce(payment_key, linked_payment);
                IF linked_invoice IS NULL THEN
                    RAISE foreign_key_violation USING CONSTRAINT = 'fk_manual_reviews_run_payment',
                        MESSAGE = 'Associated payment must be visible in the same run';
                END IF;
                IF invoice_key IS NOT NULL AND invoice_key <> linked_invoice THEN
                    RAISE check_violation USING CONSTRAINT = 'manual_review_associations',
                        MESSAGE = 'The payment must belong to the linked invoice';
                END IF;
            END IF;
            IF communication_key IS NOT NULL THEN
                EXECUTE format(
                    'SELECT id, invoice_id, customer_id, vendor_id, sender_type
                     FROM %I.communications WHERE run_id = $1 AND id = $2', owner_schema
                ) INTO message USING owner_run, communication_key;
                IF message.id IS NULL THEN
                    RAISE foreign_key_violation USING CONSTRAINT = 'fk_manual_reviews_run_communication',
                        MESSAGE = 'Associated communication must be visible in the same run';
                END IF;
                linked_invoice := coalesce(invoice_key, linked_invoice);
                IF linked_invoice IS NULL THEN
                    RETURN;
                END IF;
                IF message.invoice_id IS NOT NULL AND message.invoice_id <> linked_invoice THEN
                    RAISE check_violation USING CONSTRAINT = 'manual_review_associations',
                        MESSAGE = 'The communication must agree with the linked invoice';
                END IF;
                EXECUTE format(
                    'SELECT customer_id, vendor_id, invoice_type FROM %I.invoices WHERE run_id = $1 AND id = $2',
                    owner_schema
                ) INTO invoice USING owner_run, linked_invoice;
                IF invoice.invoice_type IS NULL THEN
                    RAISE foreign_key_violation USING CONSTRAINT = 'fk_manual_reviews_run_invoice',
                        MESSAGE = 'Associated invoice must be visible in the same run';
                END IF;
                IF (message.customer_id IS NOT NULL AND message.customer_id IS DISTINCT FROM invoice.customer_id)
                    OR (message.vendor_id IS NOT NULL AND message.vendor_id IS DISTINCT FROM invoice.vendor_id)
                    OR (message.sender_type = 'customer' AND invoice.invoice_type <> 'receivable')
                    OR (message.sender_type = 'vendor' AND invoice.invoice_type <> 'payable')
                THEN
                    RAISE check_violation USING CONSTRAINT = 'manual_review_associations',
                        MESSAGE = 'The communication party must agree with the linked invoice';
                END IF;
            END IF;
        END
        $$;
    """)


def _review_triggers() -> None:
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_review() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            audit_event record;
            lifecycle_fields text[] := ARRAY['status', 'review_started_at', 'resolved_at', 'resolution_reason'];
        BEGIN
            IF TG_OP = 'INSERT' THEN
                EXECUTE format('SELECT %I.ledgerbench_lock_activity_run($1, $2)', TG_TABLE_SCHEMA)
                    USING TG_TABLE_SCHEMA, NEW.run_id;
                IF NEW.status <> 'open' THEN
                    RAISE check_violation USING CONSTRAINT = 'manual_review_transition',
                        MESSAGE = 'Create an open review before transitioning it';
                END IF;
                EXECUTE format('SELECT %I.ledgerbench_check_review_links($1, $2, $3, $4, $5, $6)', TG_TABLE_SCHEMA)
                    USING TG_TABLE_SCHEMA, NEW.run_id, NEW.communication_id, NEW.invoice_id, NEW.payment_id, NEW.refund_id;
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE' THEN
                IF OLD.status IN ('open', 'in_review')
                    AND (to_jsonb(NEW) - lifecycle_fields) = (to_jsonb(OLD) - lifecycle_fields)
                THEN
                    EXECUTE format(
                        'SELECT sequence_number, created_at, reason FROM %I.manual_review_events
                         WHERE run_id = $1 AND review_id = $2 AND previous_status = $3 AND new_status = $4',
                        TG_TABLE_SCHEMA
                    ) INTO audit_event USING OLD.run_id, OLD.id, OLD.status, NEW.status;
                    IF audit_event.sequence_number = 2 AND NEW.review_started_at = audit_event.created_at THEN
                        RETURN NEW;
                    END IF;
                    IF audit_event.sequence_number = 3
                        AND NEW.review_started_at IS NOT DISTINCT FROM OLD.review_started_at
                        AND NEW.resolved_at = audit_event.created_at AND NEW.resolution_reason = audit_event.reason
                    THEN
                        RETURN NEW;
                    END IF;
                END IF;
            END IF;
            RAISE check_violation USING CONSTRAINT = 'manual_review_transition',
                MESSAGE = 'Reviews may change only through the next valid audit event';
        END
        $$;

        CREATE FUNCTION ledgerbench_record_review_creation() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            EXECUTE format(
                'INSERT INTO %I.manual_review_events (id, run_id, review_id, new_status,
                 actor_type, reason, sequence_number, created_at)
                 VALUES (gen_random_uuid(), $1, $2, ''open'', $3, $4, 1, $5)', TG_TABLE_SCHEMA
            ) USING NEW.run_id, NEW.id, NEW.requested_by_actor_type, NEW.reason, NEW.created_at;
            RETURN NEW;
        END
        $$;

        CREATE FUNCTION ledgerbench_guard_review_event() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            review record;
            last_event record;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE check_violation USING CONSTRAINT = 'manual_review_event_immutable',
                    MESSAGE = 'Review audit events cannot be changed or removed';
            END IF;
            EXECUTE format('SELECT %I.ledgerbench_lock_activity_run($1, $2)', TG_TABLE_SCHEMA)
                USING TG_TABLE_SCHEMA, NEW.run_id;
            EXECUTE format(
                'SELECT status, requested_by_actor_type, reason, created_at FROM %I.manual_reviews
                 WHERE run_id = $1 AND id = $2 FOR UPDATE', TG_TABLE_SCHEMA
            ) INTO review USING NEW.run_id, NEW.review_id;
            IF review.status IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_manual_review_events_run_review',
                    MESSAGE = 'The review must be visible in the same run';
            END IF;
            EXECUTE format(
                'SELECT sequence_number, created_at FROM %I.manual_review_events WHERE run_id = $1 AND review_id = $2
                 ORDER BY sequence_number DESC LIMIT 1', TG_TABLE_SCHEMA
            ) INTO last_event USING NEW.run_id, NEW.review_id;
            IF last_event.sequence_number IS NULL THEN
                IF NEW.sequence_number = 1 AND NEW.previous_status IS NULL AND NEW.new_status = 'open'
                    AND review.status = 'open' AND NEW.actor_type = review.requested_by_actor_type
                    AND NEW.reason = review.reason
                THEN
                    NEW.created_at := review.created_at;
                    RETURN NEW;
                END IF;
            ELSIF NEW.sequence_number = last_event.sequence_number + 1 AND NEW.previous_status = review.status THEN
                NEW.created_at := greatest(clock_timestamp(), last_event.created_at);
                RETURN NEW;
            END IF;
            RAISE check_violation USING CONSTRAINT = 'manual_review_event_sequence',
                MESSAGE = 'Audit events must match the review and follow the previous event';
        END
        $$;

        CREATE FUNCTION ledgerbench_apply_review_event() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF NEW.sequence_number = 2 THEN
                EXECUTE format(
                    'UPDATE %I.manual_reviews SET status = $3, review_started_at = $4
                     WHERE run_id = $1 AND id = $2', TG_TABLE_SCHEMA
                ) USING NEW.run_id, NEW.review_id, NEW.new_status, NEW.created_at;
            ELSIF NEW.sequence_number = 3 THEN
                EXECUTE format(
                    'UPDATE %I.manual_reviews SET status = $3, resolved_at = $4, resolution_reason = $5
                     WHERE run_id = $1 AND id = $2', TG_TABLE_SCHEMA
                ) USING NEW.run_id, NEW.review_id, NEW.new_status, NEW.created_at, NEW.reason;
            END IF;
            RETURN NEW;
        END
        $$;
    """)


def upgrade() -> None:
    _create_tables()
    _association_guards()
    _review_triggers()
    for table, guard in (
        ("communications", "ledgerbench_guard_communication"),
        ("manual_reviews", "ledgerbench_guard_review"),
        ("manual_review_events", "ledgerbench_guard_review_event"),
    ):
        op.execute(f"""
            CREATE TRIGGER guard_{table} BEFORE INSERT OR UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION {guard}();
            CREATE TRIGGER guard_{table}_truncate BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION {guard}();
        """)
    op.execute("""
        CREATE TRIGGER record_review_creation AFTER INSERT ON manual_reviews
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_record_review_creation();
        CREATE TRIGGER apply_review_event AFTER INSERT ON manual_review_events
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_apply_review_event();
    """)


def downgrade() -> None:
    op.execute(
        "LOCK TABLE communications, manual_reviews, manual_review_events IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM communications) OR EXISTS (SELECT 1 FROM manual_reviews)
                OR EXISTS (SELECT 1 FROM manual_review_events) THEN
                RAISE check_violation USING MESSAGE = 'Cannot downgrade without losing communication or review history';
            END IF;
        END
        $$;
    """)
    for table in ("manual_review_events", "manual_reviews", "communications"):
        op.drop_table(table)
    for function in (
        "ledgerbench_apply_review_event()",
        "ledgerbench_guard_review_event()",
        "ledgerbench_record_review_creation()",
        "ledgerbench_guard_review()",
        "ledgerbench_check_review_links(name, uuid, uuid, uuid, uuid, uuid)",
        "ledgerbench_guard_communication()",
        "ledgerbench_lock_activity_run(name, uuid)",
    ):
        op.execute(f"DROP FUNCTION {function}")
