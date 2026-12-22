"""Store directory reference prices and shared category-brand media.

Revision ID: 20261016_0003
Revises: 20261015_0002
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261016_0003"
down_revision = "20261015_0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "product_reference_prices",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("product_id", sa.UUID(), nullable=False),
        sa.Column("reference_price_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), server_default="CNY", nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("match_kind", sa.Text(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product_reference_prices")),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT", name=op.f("fk_product_reference_prices_product_id_products")),
        sa.UniqueConstraint("product_id", "source", "source_url", "captured_at", name="uq_product_reference_prices_observation"),
        sa.CheckConstraint("reference_price_minor > 0", name=op.f("ck_product_reference_prices_reference_price_minor_positive")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_product_reference_prices_currency_valid")),
        sa.CheckConstraint("btrim(source) <> '' AND btrim(source_url) <> '' AND btrim(source_name) <> '' AND btrim(match_kind) <> ''", name=op.f("ck_product_reference_prices_source_nonempty")),
        sa.CheckConstraint("jsonb_typeof(evidence) = 'object'", name=op.f("ck_product_reference_prices_evidence_object")),
    )
    op.create_index("ix_product_reference_prices_product_time", "product_reference_prices", ["product_id", sa.text("captured_at DESC")])
    op.create_table(
        "category_manufacturer_images",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("manufacturer_id", sa.UUID(), nullable=True),
        sa.Column("file_key", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("mime_type", sa.Text(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fallback", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_category_manufacturer_images")),
        sa.ForeignKeyConstraint(["manufacturer_id"], ["manufacturers.id"], ondelete="RESTRICT", name=op.f("fk_category_manufacturer_images_manufacturer_id_manufacturers")),
        sa.UniqueConstraint("category", "manufacturer_id", name="uq_category_manufacturer_images_combination"),
        sa.CheckConstraint("category IN ('CPU', 'Motherboard', 'GPU', 'RAM', 'Storage', 'PSU', 'CPUCooler', 'PCCase', 'CaseFan')", name=op.f("ck_category_manufacturer_images_category_supported")),
        sa.CheckConstraint("btrim(file_key) <> '' AND btrim(source) <> '' AND mime_type LIKE 'image/%'", name=op.f("ck_category_manufacturer_images_media_nonempty")),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_category_manufacturer_images_hash_valid")),
        sa.CheckConstraint("jsonb_typeof(fallback) = 'object'", name=op.f("ck_category_manufacturer_images_fallback_object")),
        sa.CheckConstraint("width > 0", name=op.f("ck_category_manufacturer_images_width_positive")),
        sa.CheckConstraint("height > 0", name=op.f("ck_category_manufacturer_images_height_positive")),
    )
    op.create_index("uq_category_manufacturer_images_default", "category_manufacturer_images", ["category"], unique=True,
                    postgresql_where=sa.text("manufacturer_id IS NULL"))


def downgrade():
    op.drop_table("category_manufacturer_images")
    op.drop_table("product_reference_prices")
