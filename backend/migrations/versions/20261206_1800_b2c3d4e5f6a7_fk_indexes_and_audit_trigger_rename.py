"""Add missing FK/query indexes and rename PostgreSQL audit trigger function.

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-06 18:00:00
"""

from alembic import op
import sqlalchemy as sa

revision = "b2c3d4e5f6a7"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None

_INDEXES: list[tuple[str, str, list[str]]] = [
    ("ix_wells_project_id", "wells", ["project_id"]),
    ("ix_log_runs_well_id", "log_runs", ["well_id"]),
    ("ix_curve_data_log_run_id", "curve_data", ["log_run_id"]),
    ("ix_curve_data_log_run_mnemonic", "curve_data", ["log_run_id", "mnemonic"]),
    ("ix_formation_tops_well_id", "formation_tops", ["well_id"]),
    ("ix_annotations_well_id", "annotations", ["well_id"]),
    ("ix_dst_tests_well_id", "dst_tests", ["well_id"]),
    ("ix_rft_points_well_id", "rft_points", ["well_id"]),
    ("ix_zones_well_id", "zones", ["well_id"]),
    ("ix_correlation_markers_well_a_id", "correlation_markers", ["well_a_id"]),
    ("ix_correlation_markers_well_b_id", "correlation_markers", ["well_b_id"]),
    ("ix_correlation_profiles_well_a_id", "correlation_profiles", ["well_a_id"]),
    ("ix_correlation_profiles_well_b_id", "correlation_profiles", ["well_b_id"]),
    ("ix_curve_aliases_well_id", "curve_aliases", ["well_id"]),
    ("ix_deviation_surveys_well_id", "deviation_surveys", ["well_id"]),
    ("ix_flow_units_rock_type_id", "flow_units", ["rock_type_id"]),
    ("ix_saturation_height_models_contact_id", "saturation_height_models", ["contact_id"]),
    ("ix_prospects_line_id", "prospects", ["line_id"]),
    ("ix_prospects_surface_id", "prospects", ["surface_id"]),
    ("ix_prospects_base_surface_id", "prospects", ["base_surface_id"]),
    ("ix_fault_surfaces_velocity_model_id", "fault_surfaces", ["velocity_model_id"]),
    ("ix_seismic_surfaces_velocity_model_id", "seismic_surfaces", ["velocity_model_id"]),
    ("ix_audit_log_created_at", "audit_log", ["created_at"]),
]


def _rename_pg_audit_function(new_fn: str, old_fn: str) -> None:
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {new_fn}() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log is append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_no_update ON audit_log")
    op.execute(
        f"""
        CREATE TRIGGER trg_audit_log_no_update
        BEFORE UPDATE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION {new_fn}()
        """
    )
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_no_delete ON audit_log")
    op.execute(
        f"""
        CREATE TRIGGER trg_audit_log_no_delete
        BEFORE DELETE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION {new_fn}()
        """
    )
    op.execute(f"DROP FUNCTION IF EXISTS {old_fn}()")


def upgrade() -> None:
    with op.batch_alter_table("log_runs", schema=None) as batch_op:
        batch_op.alter_column(
            "las_version",
            existing_type=sa.String(length=10),
            type_=sa.String(length=32),
            existing_nullable=True,
        )

    for name, table, cols in _INDEXES:
        op.create_index(name, table, cols, unique=False, if_not_exists=True)

    if op.get_context().dialect.name == "postgresql":
        _rename_pg_audit_function("borelia_audit_log_immutable", "geolog_audit_log_immutable")
        op.execute("ALTER TABLE revoked_tokens DROP CONSTRAINT IF EXISTS revoked_tokens_jti_key")


def downgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint WHERE conname = 'revoked_tokens_jti_key'
                ) THEN
                    ALTER TABLE revoked_tokens ADD CONSTRAINT revoked_tokens_jti_key UNIQUE (jti);
                END IF;
            END $$;
            """
        )
        _rename_pg_audit_function("geolog_audit_log_immutable", "borelia_audit_log_immutable")

    for name, table, _cols in reversed(_INDEXES):
        op.drop_index(name, table_name=table, if_exists=True)

    with op.batch_alter_table("log_runs", schema=None) as batch_op:
        batch_op.alter_column(
            "las_version",
            existing_type=sa.String(length=32),
            type_=sa.String(length=10),
            existing_nullable=True,
        )
