"""Keep generated development estimates without inventing product source URLs.

Revision ID: 20261017_0004
Revises: 20261016_0003
"""
from alembic import op
import sqlalchemy as sa

revision = "20261017_0004"
down_revision = "20261016_0003"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices", type_="check")
    op.alter_column("product_reference_prices", "source_url", existing_type=sa.Text(), nullable=True)
    op.create_check_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices",
        "btrim(source) <> '' AND btrim(source_name) <> '' AND btrim(match_kind) <> '' AND "
        "((match_kind = 'synthetic_estimate' AND source_url IS NULL) OR "
        "(match_kind <> 'synthetic_estimate' AND source_url IS NOT NULL AND btrim(source_url) <> ''))")


def downgrade():
    # Refuse to erase generated observations or fabricate their URLs on downgrade.
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM product_reference_prices WHERE source_url IS NULL) "
               "THEN RAISE EXCEPTION 'Cannot downgrade while generated reference prices have no source URL'; END IF; END $$")
    op.drop_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices", type_="check")
    op.alter_column("product_reference_prices", "source_url", existing_type=sa.Text(), nullable=False)
    op.create_check_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices",
        "btrim(source) <> '' AND btrim(source_url) <> '' AND btrim(source_name) <> '' AND btrim(match_kind) <> ''")
