"""Add ON DELETE cascades/set-nulls, LogRun.updated_at, and decouple audit_log FKs.

Revision ID: a1b2c3d4e5f6
Revises: f0a1b2c3d4e5
Create Date: 2026-12-06 12:00:00
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, None] = "f0a1b2c3d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Naming convention allows SQLite batch_alter_table to drop previously unnamed FKs.
_SQLITE_NAMING_CONVENTION = {
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
}

# (table, col, ref_table, ondelete, explicit_prior_name_if_any)
_FK_UPDATES: list[tuple[str, str, str, str, str | None]] = [
    ("wells", "project_id", "projects", "CASCADE", None),
    ("log_runs", "well_id", "wells", "CASCADE", None),
    ("depth_control_points", "log_run_id", "log_runs", "CASCADE", None),
    ("nmr_inversions", "well_id", "wells", "CASCADE", None),
    ("nmr_inversions", "log_run_id", "log_runs", "CASCADE", None),
    ("nmr_distributions", "inversion_id", "nmr_inversions", "CASCADE", None),
    ("curve_data", "log_run_id", "log_runs", "CASCADE", None),
    ("formation_tops", "well_id", "wells", "CASCADE", None),
    ("annotations", "well_id", "wells", "CASCADE", None),
    ("dst_tests", "well_id", "wells", "CASCADE", None),
    ("rft_points", "well_id", "wells", "CASCADE", None),
    ("completion_data", "well_id", "wells", "CASCADE", None),
    ("production_data", "well_id", "wells", "CASCADE", None),
    ("zones", "well_id", "wells", "CASCADE", None),
    ("correlation_markers", "well_a_id", "wells", "CASCADE", None),
    ("correlation_markers", "well_b_id", "wells", "CASCADE", None),
    ("correlation_profiles", "well_a_id", "wells", "CASCADE", None),
    ("correlation_profiles", "well_b_id", "wells", "CASCADE", None),
    ("petro_params", "well_id", "wells", "CASCADE", None),
    ("log_run_depth_shifts", "log_run_id", "log_runs", "CASCADE", None),
    ("curve_aliases", "well_id", "wells", "CASCADE", None),
    ("deviation_surveys", "well_id", "wells", "CASCADE", None),
    ("core_datasets", "well_id", "wells", "CASCADE", None),
    ("core_plugs", "dataset_id", "core_datasets", "CASCADE", None),
    ("core_plugs", "well_id", "wells", "CASCADE", None),
    ("core_plugs", "rock_type_id", "rock_types", "SET NULL", None),
    ("core_measurements", "plug_id", "core_plugs", "CASCADE", None),
    ("capillary_pressure", "plug_id", "core_plugs", "CASCADE", None),
    ("relative_perm", "plug_id", "core_plugs", "CASCADE", None),
    ("core_photos", "plug_id", "core_plugs", "CASCADE", None),
    ("thin_sections", "plug_id", "core_plugs", "CASCADE", None),
    ("rock_types", "well_id", "wells", "CASCADE", None),
    ("flow_units", "well_id", "wells", "CASCADE", None),
    ("flow_units", "rock_type_id", "rock_types", "SET NULL", None),
    ("contacts", "well_id", "wells", "CASCADE", None),
    ("contacts", "zone_id", "zones", "SET NULL", None),
    ("saturation_height_models", "well_id", "wells", "CASCADE", None),
    ("saturation_height_models", "rock_type_id", "rock_types", "SET NULL", None),
    ("saturation_height_models", "contact_id", "contacts", "SET NULL", None),
    ("geomechanics_models", "well_id", "wells", "CASCADE", None),
    ("geomechanics_models", "zone_id", "zones", "SET NULL", None),
    ("geomechanics_runs", "model_id", "geomechanics_models", "CASCADE", None),
    ("geomechanics_runs", "log_run_id", "log_runs", "CASCADE", None),
    ("image_assets", "well_id", "wells", "CASCADE", None),
    ("image_assets", "log_run_id", "log_runs", "SET NULL", None),
    ("dip_picks", "asset_id", "image_assets", "CASCADE", None),
    ("core_depth_matches", "well_id", "wells", "CASCADE", None),
    ("core_depth_matches", "plug_id", "core_plugs", "CASCADE", None),
    ("core_depth_matches", "log_run_id", "log_runs", "CASCADE", None),
    ("seismic_lines", "project_id", "projects", "CASCADE", None),
    ("seismic_horizons", "line_id", "seismic_lines", "CASCADE", None),
    ("seismic_faults", "line_id", "seismic_lines", "CASCADE", None),
    ("prospects", "project_id", "projects", "CASCADE", None),
    ("prospects", "line_id", "seismic_lines", "SET NULL", None),
    ("prospects", "surface_id", "seismic_surfaces", "SET NULL", None),
    ("prospects", "base_surface_id", "seismic_surfaces", "SET NULL", "fk_prospects_base_surface_id"),
    ("seismic_migrations", "line_id", "seismic_lines", "CASCADE", None),
    ("prospect_portfolios", "project_id", "projects", "CASCADE", None),
    ("well_seismic_ties", "well_id", "wells", "CASCADE", None),
    ("well_seismic_ties", "line_id", "seismic_lines", "CASCADE", None),
    ("fault_surfaces", "line_id", "seismic_lines", "CASCADE", None),
    ("fault_surfaces", "link_id", "seismic_fault_links", "CASCADE", None),
    ("fault_surfaces", "velocity_model_id", "velocity_models", "SET NULL", None),
    ("velocity_models", "project_id", "projects", "CASCADE", None),
    ("seismic_surfaces", "line_id", "seismic_lines", "CASCADE", None),
    ("seismic_surfaces", "velocity_model_id", "velocity_models", "SET NULL", "fk_seismic_surfaces_velocity_model_id"),
    ("seismic_fault_links", "line_id", "seismic_lines", "CASCADE", None),
    ("source_rock_analyses", "well_id", "wells", "CASCADE", None),
    ("source_rock_analyses", "log_run_id", "log_runs", "CASCADE", None),
    ("well_members", "well_id", "wells", "CASCADE", None),
    ("project_members", "project_id", "projects", "CASCADE", None),
]


def _recreate_sqlite_audit_triggers() -> None:
    op.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_update
        BEFORE UPDATE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'audit_log is immutable');
        END;
    """)
    op.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_delete
        BEFORE DELETE ON audit_log
        BEGIN
            SELECT RAISE(ABORT, 'audit_log is immutable');
        END;
    """)


def _find_fk_name(inspector, table: str, col: str, ref_table: str, explicit_name: str | None, dialect: str) -> str:
    if inspector is not None:
        for fk in inspector.get_foreign_keys(table):
            if fk.get("constrained_columns") == [col] and fk.get("referred_table") == ref_table:
                if fk.get("name"):
                    return fk["name"]
    if explicit_name:
        return explicit_name
    if dialect == "postgresql":
        return f"{table}_{col}_fkey"
    return f"fk_{table}_{col}_{ref_table}"


def _group_by_table(specs: list[tuple[str, str, str, str, str | None]]) -> dict[str, list[tuple[str, str, str, str | None]]]:
    grouped: dict[str, list[tuple[str, str, str, str | None]]] = {}
    for table, col, ref_table, ondelete, explicit_name in specs:
        grouped.setdefault(table, []).append((col, ref_table, ondelete, explicit_name))
    return grouped


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(bind)

    # 1. LogRun.updated_at for HTTP cache invalidation on curve mutations.
    op.add_column("log_runs", sa.Column("updated_at", sa.DateTime(), nullable=True))

    # 2. Decouple audit_log.project_id and audit_log.well_id from blocking FKs.
    if dialect == "sqlite":
        with op.batch_alter_table(
            "audit_log", schema=None, recreate="always", naming_convention=_SQLITE_NAMING_CONVENTION
        ) as batch_op:
            batch_op.drop_constraint("fk_audit_log_project_id_projects", type_="foreignkey")
            batch_op.drop_constraint("fk_audit_log_well_id_wells", type_="foreignkey")
            batch_op.create_index("ix_audit_log_project_id", ["project_id"], unique=False)
            batch_op.create_index("ix_audit_log_well_id", ["well_id"], unique=False)
        _recreate_sqlite_audit_triggers()
    else:
        for col, ref in (("project_id", "projects"), ("well_id", "wells")):
            fk_name = _find_fk_name(inspector, "audit_log", col, ref, None, dialect)
            op.drop_constraint(fk_name, "audit_log", type_="foreignkey")
        op.create_index("ix_audit_log_project_id", "audit_log", ["project_id"], unique=False)
        op.create_index("ix_audit_log_well_id", "audit_log", ["well_id"], unique=False)

    # 3. Recreate child FKs with explicit ON DELETE CASCADE / SET NULL behavior.
    for table, entries in _group_by_table(_FK_UPDATES).items():
        if dialect == "sqlite":
            with op.batch_alter_table(
                table, schema=None, recreate="always", naming_convention=_SQLITE_NAMING_CONVENTION
            ) as batch_op:
                for col, ref_table, ondelete, explicit_name in entries:
                    drop_name = explicit_name or f"fk_{table}_{col}_{ref_table}"
                    batch_op.drop_constraint(drop_name, type_="foreignkey")
                    batch_op.create_foreign_key(
                        f"fk_{table}_{col}_{ref_table}",
                        ref_table,
                        [col],
                        ["id"],
                        ondelete=ondelete,
                    )
        else:
            for col, ref_table, ondelete, explicit_name in entries:
                drop_name = _find_fk_name(inspector, table, col, ref_table, explicit_name, dialect)
                op.drop_constraint(drop_name, table, type_="foreignkey")
                op.create_foreign_key(
                    f"fk_{table}_{col}_{ref_table}",
                    table,
                    ref_table,
                    [col],
                    ["id"],
                    ondelete=ondelete,
                )


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(bind)

    for table, entries in reversed(list(_group_by_table(_FK_UPDATES).items())):
        if dialect == "sqlite":
            with op.batch_alter_table(
                table, schema=None, recreate="always", naming_convention=_SQLITE_NAMING_CONVENTION
            ) as batch_op:
                for col, ref_table, _ondelete, explicit_name in entries:
                    batch_op.drop_constraint(f"fk_{table}_{col}_{ref_table}", type_="foreignkey")
                    restore_name = explicit_name or f"fk_{table}_{col}_{ref_table}"
                    batch_op.create_foreign_key(restore_name, ref_table, [col], ["id"])
        else:
            for col, ref_table, _ondelete, explicit_name in entries:
                curr_name = _find_fk_name(inspector, table, col, ref_table, f"fk_{table}_{col}_{ref_table}", dialect)
                op.drop_constraint(curr_name, table, type_="foreignkey")
                restore_name = explicit_name or f"{table}_{col}_fkey"
                op.create_foreign_key(restore_name, table, ref_table, [col], ["id"])

    if dialect == "sqlite":
        with op.batch_alter_table(
            "audit_log", schema=None, recreate="always", naming_convention=_SQLITE_NAMING_CONVENTION
        ) as batch_op:
            batch_op.drop_index("ix_audit_log_well_id")
            batch_op.drop_index("ix_audit_log_project_id")
            batch_op.create_foreign_key("fk_audit_log_project_id_projects", "projects", ["project_id"], ["id"])
            batch_op.create_foreign_key("fk_audit_log_well_id_wells", "wells", ["well_id"], ["id"])
        _recreate_sqlite_audit_triggers()
    else:
        op.drop_index("ix_audit_log_well_id", table_name="audit_log")
        op.drop_index("ix_audit_log_project_id", table_name="audit_log")
        op.create_foreign_key("audit_log_project_id_fkey", "audit_log", "projects", ["project_id"], ["id"])
        op.create_foreign_key("audit_log_well_id_fkey", "audit_log", "wells", ["well_id"], ["id"])

    op.drop_column("log_runs", "updated_at")
