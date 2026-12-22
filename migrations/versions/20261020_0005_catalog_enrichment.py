"""Separate sourced/estimated prices and ordered product display images.

Revision ID: 20261020_0005
Revises: 20261017_0004
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261020_0005"
down_revision = "20261017_0004"
branch_labels = None
depends_on = None


def identity_columns():
    return [sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))]


def check(table, name, expression):
    return sa.CheckConstraint(expression, name=op.f(f"ck_{table}_{name}"))


def upgrade():
    # Never erase old generated records or invent URLs to force an upgrade.
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM product_reference_prices "
               "WHERE match_kind IN ('synthetic_estimate', 'random_category_proxy') "
               "OR source_url IS NULL OR btrim(source_url) = '') THEN RAISE EXCEPTION "
               "'Cannot upgrade: legacy generated/proxy reference prices require explicit separation'; END IF; END $$")
    op.drop_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices", type_="check")
    op.alter_column("product_reference_prices", "source_url", existing_type=sa.Text(), nullable=False)
    op.create_check_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices",
        "btrim(source) <> '' AND btrim(source_name) <> '' AND btrim(match_kind) <> '' AND btrim(source_url) <> ''")
    op.create_check_constraint(op.f("ck_product_reference_prices_observed_only"), "product_reference_prices",
        "match_kind NOT IN ('synthetic_estimate', 'random_category_proxy')")

    op.create_table("product_price_estimates", *identity_columns(),
        sa.Column("product_id", sa.UUID(), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("estimate_kind", sa.Text(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="CNY"),
        sa.Column("method_version", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column("input_fingerprint", sa.String(64), nullable=False),
        sa.Column("evidence", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.UniqueConstraint("product_id", "estimate_kind", "method_version", "input_fingerprint", name="uq_product_price_estimates_input"),
        check("product_price_estimates", "estimate_kind_valid", "estimate_kind IN ('similar_spec_estimate', 'simulated_spec_price')"),
        check("product_price_estimates", "amount_minor_positive", "amount_minor > 0"),
        check("product_price_estimates", "currency_valid", "currency ~ '^[A-Z]{3}$'"),
        check("product_price_estimates", "method_version_nonempty", "btrim(method_version) <> ''"),
        check("product_price_estimates", "confidence_valid", "confidence IN ('medium', 'low', 'very_low')"),
        check("product_price_estimates", "fingerprint_valid", "input_fingerprint ~ '^[0-9a-f]{64}$'"),
        check("product_price_estimates", "evidence_object", "jsonb_typeof(evidence) = 'object'"))
    op.create_index("ix_product_price_estimates_product_kind_time", "product_price_estimates", ["product_id", "estimate_kind", "created_at"])

    op.create_table("media_assets", *identity_columns(),
        sa.Column("file_key", sa.Text(), nullable=False, unique=True),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("mime_type", sa.Text(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False), sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        check("media_assets", "file_key_valid", "file_key LIKE 'data/media/%' AND file_key !~ '(^|/)\\.\\.?(/|$)' AND position(chr(92) in file_key) = 0 AND length(file_key) > 11"),
        check("media_assets", "hash_valid", "sha256 ~ '^[0-9a-f]{64}$'"),
        check("media_assets", "mime_type_valid", "mime_type LIKE 'image/%' AND length(mime_type) > 6"),
        check("media_assets", "width_positive", "width > 0"),
        check("media_assets", "height_positive", "height > 0"),
        check("media_assets", "byte_size_positive", "byte_size > 0"))

    op.add_column("products", sa.Column("default_price_minor", sa.BigInteger(), nullable=True))
    op.add_column("products", sa.Column("default_price_kind", sa.Text(), nullable=True))
    op.add_column("products", sa.Column("default_price_currency", sa.String(3), nullable=False, server_default="CNY"))
    op.add_column("products", sa.Column("main_image_asset_id", sa.UUID(), nullable=True))
    op.create_foreign_key(op.f("fk_products_main_image_asset_id_media_assets"), "products", "media_assets",
                          ["main_image_asset_id"], ["id"], ondelete="RESTRICT")
    op.create_check_constraint(op.f("ck_products_default_price_complete"), "products", "(default_price_minor IS NULL) = (default_price_kind IS NULL)")
    op.create_check_constraint(op.f("ck_products_default_price_kind_valid"), "products", "default_price_kind IN ('observed_reference', 'similar_spec_estimate', 'simulated_spec_price')")
    op.create_check_constraint(op.f("ck_products_default_price_currency_valid"), "products", "default_price_currency ~ '^[A-Z]{3}$'")
    op.create_check_constraint(op.f("ck_products_default_price_minor_positive"), "products", "default_price_minor > 0")
    op.create_index("ix_products_category_default_price", "products", ["category", "default_price_minor", "id"])

    op.create_table("product_images", *identity_columns(),
        sa.Column("product_id", sa.UUID(), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("asset_id", sa.UUID(), sa.ForeignKey("media_assets.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("role", sa.Text(), nullable=False), sa.Column("sort_order", sa.SmallInteger(), nullable=False),
        sa.Column("image_layer", sa.Text(), nullable=False),
        sa.Column("reference_product_id", sa.UUID(), sa.ForeignKey("products.id", ondelete="RESTRICT")),
        sa.Column("source_metadata", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.UniqueConstraint("product_id", "sort_order", name="uq_product_images_product_order"),
        sa.UniqueConstraint("product_id", "asset_id", name="uq_product_images_product_asset"),
        check("product_images", "role_order_valid", "(role = 'main' AND sort_order = 1) OR (role = 'detail' AND sort_order BETWEEN 2 AND 8)"),
        check("product_images", "image_layer_valid", "image_layer IN ('matched_zol_product', 'comparable_same_brand', 'category_brand_shared', 'category_generic')"),
        check("product_images", "source_metadata_object", "jsonb_typeof(source_metadata) = 'object'"))


def downgrade():
    # The revision removes enrichment fields/tables, so refuse any data loss.
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM product_price_estimates) "
               "OR EXISTS (SELECT 1 FROM product_images) OR EXISTS (SELECT 1 FROM media_assets) "
               "OR EXISTS (SELECT 1 FROM products WHERE default_price_minor IS NOT NULL "
               "OR default_price_kind IS NOT NULL OR main_image_asset_id IS NOT NULL OR default_price_currency <> 'CNY') "
               "THEN RAISE EXCEPTION 'Cannot downgrade while catalog enrichment data exists'; END IF; END $$")
    op.drop_table("product_images")
    op.drop_index("ix_products_category_default_price", table_name="products")
    for name in ("default_price_complete", "default_price_kind_valid", "default_price_currency_valid", "default_price_minor_positive"):
        op.drop_constraint(op.f(f"ck_products_{name}"), "products", type_="check")
    op.drop_constraint(op.f("fk_products_main_image_asset_id_media_assets"), "products", type_="foreignkey")
    for name in ("main_image_asset_id", "default_price_currency", "default_price_kind", "default_price_minor"):
        op.drop_column("products", name)
    op.drop_table("media_assets")
    op.drop_table("product_price_estimates")
    op.drop_constraint(op.f("ck_product_reference_prices_observed_only"), "product_reference_prices", type_="check")
    op.drop_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices", type_="check")
    op.alter_column("product_reference_prices", "source_url", existing_type=sa.Text(), nullable=True)
    op.create_check_constraint(op.f("ck_product_reference_prices_source_nonempty"), "product_reference_prices",
        "btrim(source) <> '' AND btrim(source_name) <> '' AND btrim(match_kind) <> '' AND "
        "((match_kind = 'synthetic_estimate' AND source_url IS NULL) OR "
        "(match_kind <> 'synthetic_estimate' AND source_url IS NOT NULL AND btrim(source_url) <> ''))")
