"""Validate normalized JSON shapes and RAM kit capacity.

Revision ID: 20261015_0002
Revises: 20261015_0001
"""
from alembic import op

revision = "20261015_0002"
down_revision = "20261015_0001"
branch_labels = None
depends_on = None

# 固定迁移定义，不读取随应用演进的 metadata。
SHAPES = (
    ("motherboard_specs", "pcie_slots", "array"),
    ("motherboard_specs", "m2_slots", "array"),
    ("motherboard_specs", "storage_ports", "object"),
    ("motherboard_specs", "display_outputs", "array"),
    ("gpu_specs", "power_connectors", "object"),
    ("gpu_specs", "display_outputs", "array"),
    ("psu_specs", "connectors", "object"),
)


def upgrade():
    for table, column, kind in SHAPES:
        op.create_check_constraint(op.f(f"ck_{table}_{column}_{kind}"), table,
                                   f"{column} IS NULL OR jsonb_typeof({column}) = '{kind}'")
    op.create_check_constraint(op.f("ck_ram_specs_kit_capacity_consistent"), "ram_specs",
                               "total_capacity_gb = module_capacity_gb * module_count")


def downgrade():
    op.drop_constraint(op.f("ck_ram_specs_kit_capacity_consistent"), "ram_specs", type_="check")
    for table, column, kind in reversed(SHAPES):
        op.drop_constraint(op.f(f"ck_{table}_{column}_{kind}"), table, type_="check")
