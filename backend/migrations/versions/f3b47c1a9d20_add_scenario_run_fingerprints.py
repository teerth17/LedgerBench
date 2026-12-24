"""Persist source and content fingerprints for initialized scenario runs."""

import sqlalchemy as sa
from alembic import op

revision = "f3b47c1a9d20"
down_revision = "eb3a95d42c71"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_benchmark_runs_scenario_fingerprints"


def upgrade() -> None:
    op.add_column("benchmark_runs", sa.Column("scenario_content_sha256", sa.String(64)))
    op.add_column("benchmark_runs", sa.Column("scenario_source_sha256", sa.String(64)))
    op.create_check_constraint(
        CONSTRAINT,
        "benchmark_runs",
        "(scenario_content_sha256 IS NULL AND scenario_source_sha256 IS NULL) OR "
        "(status <> 'queued' AND scenario_content_sha256 IS NOT NULL AND "
        "scenario_source_sha256 IS NOT NULL AND "
        "scenario_content_sha256 COLLATE \"C\" ~ '^[0-9a-f]{64}$' AND "
        "scenario_source_sha256 COLLATE \"C\" ~ '^[0-9a-f]{64}$')",
    )
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_scenario_provenance() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF OLD.scenario_content_sha256 IS NOT NULL
                AND ROW(NEW.scenario_key, NEW.scenario_version,
                        NEW.scenario_content_sha256, NEW.scenario_source_sha256)
                    IS DISTINCT FROM
                    ROW(OLD.scenario_key, OLD.scenario_version,
                        OLD.scenario_content_sha256, OLD.scenario_source_sha256)
            THEN
                RAISE check_violation USING CONSTRAINT = 'scenario_run_provenance_immutable',
                    MESSAGE = 'A run with scenario fingerprints cannot change its scenario provenance';
            END IF;
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER guard_scenario_run_provenance
        BEFORE UPDATE ON benchmark_runs
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_scenario_provenance();
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE benchmark_runs IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM benchmark_runs
                WHERE scenario_content_sha256 IS NOT NULL OR scenario_source_sha256 IS NOT NULL
            ) THEN
                RAISE check_violation USING MESSAGE = 'Cannot downgrade without losing scenario fingerprints';
            END IF;
        END
        $$;
    """)
    op.execute("DROP TRIGGER guard_scenario_run_provenance ON benchmark_runs")
    op.execute("DROP FUNCTION ledgerbench_guard_scenario_provenance()")
    op.drop_constraint(CONSTRAINT, "benchmark_runs", type_="check")
    op.drop_column("benchmark_runs", "scenario_source_sha256")
    op.drop_column("benchmark_runs", "scenario_content_sha256")
