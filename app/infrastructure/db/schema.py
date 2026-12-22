"""D1：商品身份、分类规格、来源与报价；尚不包含推荐业务表。"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

from app.infrastructure.db.types import MinorUnits

HARDWARE_CATEGORIES = (
    "CPU", "Motherboard", "GPU", "RAM", "Storage", "PSU", "CPUCooler", "PCCase", "CaseFan"
)
metadata = sa.MetaData(naming_convention={
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
})
CATEGORY_SQL = ", ".join(f"'{name}'" for name in HARDWARE_CATEGORIES)


def identity():
    return sa.Column("id", UUID(as_uuid=True), primary_key=True,
                     server_default=sa.text("gen_random_uuid()"))


def created_at():
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                     server_default=sa.func.now())


def json_object(name):
    return sa.Column(name, JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"))


def positive(*names):
    return [sa.CheckConstraint(f"{name} > 0", name=f"{name}_positive") for name in names]


def nullable_json(name):
    return sa.Column(name, JSONB(none_as_null=True))


def json_shape(name, kind):
    return sa.CheckConstraint(f"{name} IS NULL OR jsonb_typeof({name}) = '{kind}'",
                              name=f"{name}_{kind}")


manufacturers = sa.Table(
    "manufacturers", metadata, identity(),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("name_key", sa.Text, nullable=False, unique=True),
    sa.Column("homepage_url", sa.Text), created_at(),
    sa.CheckConstraint("btrim(name) <> ''", name="name_nonempty"),
    sa.CheckConstraint("name_key = lower(btrim(name_key)) AND name_key <> ''", name="name_key_normalized"),
)
manufacturer_aliases = sa.Table(
    "manufacturer_aliases", metadata, identity(),
    sa.Column("manufacturer_id", UUID(as_uuid=True),
              sa.ForeignKey("manufacturers.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("alias", sa.Text, nullable=False),
    sa.Column("alias_key", sa.Text, nullable=False, unique=True), created_at(),
    sa.CheckConstraint("btrim(alias) <> ''", name="alias_nonempty"),
    sa.CheckConstraint("alias_key = lower(btrim(alias_key)) AND alias_key <> ''", name="alias_key_normalized"),
)
products = sa.Table(
    "products", metadata, identity(),
    sa.Column("category", sa.String(32), nullable=False, index=True),
    sa.Column("manufacturer_id", UUID(as_uuid=True),
              sa.ForeignKey("manufacturers.id", ondelete="RESTRICT"), index=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("model", sa.Text), sa.Column("series", sa.Text), sa.Column("variant", sa.Text),
    sa.Column("status", sa.String(20), nullable=False, server_default="catalogued"),
    sa.Column("default_price_minor", MinorUnits()),
    sa.Column("default_price_kind", sa.Text),
    sa.Column("default_price_currency", sa.String(3), nullable=False, server_default="CNY"),
    sa.Column("main_image_asset_id", UUID(as_uuid=True),
              sa.ForeignKey("media_assets.id", ondelete="RESTRICT")),
    sa.Column("benchmark_target_id", UUID(as_uuid=True),
              sa.ForeignKey("benchmark_targets.id", ondelete="RESTRICT")),
    sa.Column("default_benchmark_value_id", UUID(as_uuid=True),
              sa.ForeignKey("benchmark_values.id", ondelete="RESTRICT")),
    sa.Column("default_benchmark_score", sa.Numeric(24, 6)),
    sa.Column("default_benchmark_kind", sa.Text),
    sa.Column("default_benchmark_confidence", sa.Text),
    sa.Column("default_benchmark_eligible", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("spec_revision", sa.Integer, nullable=False, server_default="1"), created_at(),
    sa.UniqueConstraint("id", "category", name="uq_products_id_category"),
    sa.CheckConstraint(f"category IN ({CATEGORY_SQL})", name="category_supported"),
    sa.CheckConstraint("btrim(name) <> ''", name="name_nonempty"),
    sa.CheckConstraint("status IN ('catalogued', 'inactive')", name="status_valid"),
    sa.CheckConstraint("(default_price_minor IS NULL) = (default_price_kind IS NULL)", name="default_price_complete"),
    sa.CheckConstraint("default_price_kind IN ('observed_reference', 'similar_spec_estimate', 'simulated_spec_price')", name="default_price_kind_valid"),
    sa.CheckConstraint("default_price_currency ~ '^[A-Z]{3}$'", name="default_price_currency_valid"),
    sa.CheckConstraint("(default_benchmark_value_id IS NULL AND default_benchmark_score IS NULL AND default_benchmark_kind IS NULL AND default_benchmark_confidence IS NULL AND NOT default_benchmark_eligible) OR (benchmark_target_id IS NOT NULL AND default_benchmark_value_id IS NOT NULL AND default_benchmark_score IS NOT NULL AND default_benchmark_score > 0 AND default_benchmark_kind IS NOT NULL)", name="default_benchmark_complete"),
    sa.CheckConstraint("default_benchmark_kind IN ('source_aggregate', 'user_measured', 'estimated', 'derived_statistic')", name="default_benchmark_kind_valid"),
    sa.CheckConstraint("default_benchmark_confidence IN ('medium', 'low', 'very_low')", name="default_benchmark_confidence_valid"),
    sa.CheckConstraint("default_benchmark_kind IS DISTINCT FROM 'estimated' OR default_benchmark_confidence IS NOT NULL", name="default_benchmark_estimate_labeled"),
    sa.CheckConstraint("NOT default_benchmark_eligible OR default_benchmark_confidence IS DISTINCT FROM 'very_low'", name="default_benchmark_eligible_confidence"),
    *positive("default_price_minor"),
    *positive("spec_revision"),
)
sa.Index("ix_products_category_default_price", products.c.category, products.c.default_price_minor, products.c.id)
sa.Index("ix_products_category_benchmark_score", products.c.category, products.c.default_benchmark_score, products.c.id)
sa.Index("ix_products_benchmark_target_id", products.c.benchmark_target_id)
product_identifiers = sa.Table(
    "product_identifiers", metadata, identity(),
    sa.Column("product_id", UUID(as_uuid=True),
              sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("scheme", sa.String(32), nullable=False),
    sa.Column("value", sa.Text, nullable=False),
    sa.Column("region", sa.String(32), nullable=False, server_default="all"),
    sa.Column("source", sa.Text),
    sa.UniqueConstraint("product_id", "scheme", "value", "region", name="uq_product_identifiers_identity"),
    sa.CheckConstraint("btrim(scheme) <> '' AND btrim(value) <> '' AND btrim(region) <> ''", name="identity_nonempty"),
)
# opendb 使用 category/UUID 来源键；裸 UUID 用 opendb_uuid 保存，允许跨类复用。
sa.Index("uq_product_identifiers_opendb", product_identifiers.c.value, unique=True,
         postgresql_where=product_identifiers.c.scheme == "opendb")
sa.Index("ix_product_identifiers_lookup", product_identifiers.c.scheme, product_identifiers.c.value)

source_imports = sa.Table(
    "source_imports", metadata, identity(),
    sa.Column("source_name", sa.Text, nullable=False),
    sa.Column("source_version", sa.Text, nullable=False),
    sa.Column("snapshot_path", sa.Text, nullable=False),
    sa.Column("snapshot_sha256", sa.String(64), nullable=False),
    sa.Column("schema_sha256", sa.String(64), nullable=False),
    sa.Column("mapping_version", sa.Text, nullable=False),
    sa.Column("status", sa.String(20), nullable=False, server_default="staged"),
    json_object("counts"), created_at(),
    sa.UniqueConstraint("source_name", "snapshot_sha256", "mapping_version", name="uq_source_imports_snapshot_mapping"),
    sa.CheckConstraint("status IN ('staged', 'validated', 'imported', 'failed')", name="status_valid"),
    sa.CheckConstraint("snapshot_sha256 ~ '^[0-9a-f]{64}$' AND schema_sha256 ~ '^[0-9a-f]{64}$'", name="hashes_valid"),
    sa.CheckConstraint("btrim(source_name) <> '' AND btrim(source_version) <> '' AND btrim(snapshot_path) <> '' AND btrim(mapping_version) <> ''", name="source_nonempty"),
    sa.CheckConstraint("jsonb_typeof(counts) = 'object'", name="counts_object"),
)
source_records = sa.Table(
    "source_records", metadata, identity(),
    sa.Column("import_id", UUID(as_uuid=True),
              sa.ForeignKey("source_imports.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("source_record_id", sa.Text, nullable=False),
    sa.Column("category", sa.String(32), nullable=False),
    sa.Column("source_path", sa.Text, nullable=False),
    sa.Column("record_sha256", sa.String(64), nullable=False),
    sa.Column("raw_jsonb", JSONB, nullable=False),
    sa.Column("product_id", UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="SET NULL"), index=True),
    sa.Column("validation_status", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("validation_errors", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")), created_at(),
    sa.UniqueConstraint("import_id", "category", "source_record_id", name="uq_source_records_batch_identity"),
    sa.CheckConstraint(f"category IN ({CATEGORY_SQL})", name="category_supported"),
    sa.CheckConstraint("btrim(source_record_id) <> '' AND btrim(source_path) <> ''", name="identity_nonempty"),
    sa.CheckConstraint("record_sha256 ~ '^[0-9a-f]{64}$'", name="hash_valid"),
    sa.CheckConstraint("jsonb_typeof(validation_errors) = 'array'", name="validation_errors_array"),
    sa.CheckConstraint("validation_status IN ('pending', 'valid', 'invalid', 'quarantined')", name="status_valid"),
)


def spec_table(name, category, *columns, checks=()):
    return sa.Table(
        name, metadata,
        sa.Column("product_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("category", sa.String(32), nullable=False, server_default=category),
        *columns, json_object("extra_specs"),
        sa.ForeignKeyConstraint(["product_id", "category"], ["products.id", "products.category"], ondelete="CASCADE"),
        sa.CheckConstraint(f"category = '{category}'", name="category_fixed"),
        sa.CheckConstraint("jsonb_typeof(extra_specs) = 'object'", name="extra_specs_object"),
        *checks,
    )


cpu_specs = spec_table(
    "cpu_specs", "CPU",
    sa.Column("socket", sa.Text, index=True),
    sa.Column("cores", sa.Integer), sa.Column("threads", sa.Integer),
    sa.Column("memory_types", ARRAY(sa.Text)),
    sa.Column("max_memory_gb", sa.Numeric(16, 6)),
    sa.Column("memory_channels", sa.Integer),
    sa.Column("tdp_w", sa.Numeric(12, 3)), sa.Column("raw_ppt_w", sa.Numeric(12, 3)),
    sa.Column("has_igpu", sa.Boolean, index=True), sa.Column("igpu_model", sa.Text),
    sa.Column("includes_cooler", sa.Boolean), sa.Column("packaging", sa.Text),
    checks=[*positive("cores", "threads", "max_memory_gb", "memory_channels", "tdp_w"),
            sa.CheckConstraint("raw_ppt_w >= 0", name="raw_ppt_nonnegative"),
            sa.CheckConstraint("igpu_model IS NULL OR (has_igpu IS TRUE AND lower(btrim(igpu_model)) NOT IN ('', 'none', 'null'))", name="igpu_consistent")],
)
motherboard_specs = spec_table(
    "motherboard_specs", "Motherboard",
    sa.Column("socket", sa.Text, index=True), sa.Column("chipset", sa.Text),
    sa.Column("form_factor", sa.Text), sa.Column("ram_type", sa.Text, index=True),
    sa.Column("ram_slots", sa.Integer), sa.Column("max_memory_gb", sa.Numeric(16, 6)),
    sa.Column("wireless_networking", sa.Text), nullable_json("pcie_slots"),
    nullable_json("m2_slots"), nullable_json("storage_ports"), nullable_json("display_outputs"),
    sa.Column("back_connect", sa.Boolean),
    checks=[*positive("ram_slots", "max_memory_gb"), json_shape("pcie_slots", "array"),
            json_shape("m2_slots", "array"), json_shape("storage_ports", "object"),
            json_shape("display_outputs", "array")],
)
gpu_specs = spec_table(
    "gpu_specs", "GPU",
    sa.Column("chipset_manufacturer_id", UUID(as_uuid=True), sa.ForeignKey("manufacturers.id", ondelete="RESTRICT"), index=True),
    sa.Column("chipset", sa.Text, index=True), sa.Column("vram_gb", sa.Numeric(16, 6)),
    sa.Column("memory_type", sa.Text), sa.Column("interface", sa.Text),
    sa.Column("tdp_w", sa.Numeric(12, 3)), sa.Column("length_mm", sa.Numeric(12, 3)),
    sa.Column("slot_width", sa.Numeric(8, 3)), nullable_json("power_connectors"),
    nullable_json("display_outputs"),
    checks=[*positive("vram_gb", "tdp_w", "length_mm", "slot_width"),
            json_shape("power_connectors", "object"), json_shape("display_outputs", "array")],
)
ram_specs = spec_table(
    "ram_specs", "RAM",
    sa.Column("ram_type", sa.Text, index=True), sa.Column("form_factor", sa.Text),
    sa.Column("total_capacity_gb", sa.Numeric(16, 6)), sa.Column("module_capacity_gb", sa.Numeric(16, 6)),
    sa.Column("module_count", sa.Integer), sa.Column("speed_mt_s", sa.Integer),
    sa.Column("cas_latency", sa.Numeric(8, 3)), sa.Column("voltage_v", sa.Numeric(8, 4)),
    sa.Column("height_mm", sa.Numeric(12, 3)), sa.Column("ecc", sa.Text),
    sa.Column("registered", sa.Text), sa.Column("profiles", ARRAY(sa.Text)),
    checks=[*positive("total_capacity_gb", "module_capacity_gb", "module_count", "speed_mt_s", "cas_latency", "voltage_v", "height_mm"),
            sa.CheckConstraint("total_capacity_gb = module_capacity_gb * module_count", name="kit_capacity_consistent")],
)
storage_specs = spec_table(
    "storage_specs", "Storage",
    sa.Column("capacity_gb", sa.Numeric(16, 6), index=True), sa.Column("storage_type", sa.Text),
    sa.Column("form_factor", sa.Text), sa.Column("interface", sa.Text), sa.Column("nvme", sa.Boolean),
    sa.Column("bus", sa.Text), sa.Column("pcie_generation", sa.Numeric(5, 2)),
    sa.Column("pcie_lanes", sa.Integer), sa.Column("m2_length_mm", sa.Numeric(12, 3)),
    checks=positive("capacity_gb", "pcie_generation", "pcie_lanes", "m2_length_mm"),
)
psu_specs = spec_table(
    "psu_specs", "PSU",
    sa.Column("wattage_w", sa.Integer, index=True), sa.Column("form_factor", sa.Text),
    sa.Column("length_mm", sa.Numeric(12, 3)), sa.Column("efficiency_rating", sa.Text),
    sa.Column("modular", sa.Text), nullable_json("connectors"),
    checks=[*positive("wattage_w", "length_mm"), json_shape("connectors", "object")],
)
cooler_specs = spec_table(
    "cooler_specs", "CPUCooler",
    sa.Column("sockets", ARRAY(sa.Text)), sa.Column("water_cooled", sa.Boolean),
    sa.Column("height_mm", sa.Numeric(12, 3)), sa.Column("radiator_size_mm", sa.Integer),
    sa.Column("fan_size_mm", sa.Integer), sa.Column("fan_quantity", sa.Integer),
    checks=[*positive("height_mm", "radiator_size_mm", "fan_size_mm"),
            sa.CheckConstraint("fan_quantity >= 0", name="fan_quantity_nonnegative")],
)
case_specs = spec_table(
    "case_specs", "PCCase",
    sa.Column("form_factor", sa.Text), sa.Column("supported_board_forms", ARRAY(sa.Text)),
    sa.Column("supported_psu_forms", ARRAY(sa.Text)),
    sa.Column("max_gpu_length_mm", sa.Numeric(12, 3)),
    sa.Column("max_cooler_height_mm", sa.Numeric(12, 3)),
    sa.Column("max_psu_length_mm", sa.Numeric(12, 3)),
    sa.Column("psu_included", sa.Boolean), sa.Column("special_notes", sa.Text),
    sa.Column("supports_back_connect", sa.Boolean),
    checks=positive("max_gpu_length_mm", "max_cooler_height_mm", "max_psu_length_mm"),
)
fan_specs = spec_table(
    "fan_specs", "CaseFan",
    sa.Column("size_mm", sa.Integer), sa.Column("pack_count", sa.Integer),
    sa.Column("pwm", sa.Boolean), sa.Column("connector", sa.Text),
    sa.Column("lighting", ARRAY(sa.Text)), sa.Column("flow_direction", sa.Text),
    sa.Column("is_oem", sa.Boolean),
    checks=positive("size_mm", "pack_count"),
)
SPEC_TABLES = dict(zip(HARDWARE_CATEGORIES, (
    cpu_specs, motherboard_specs, gpu_specs, ram_specs, storage_specs, psu_specs,
    cooler_specs, case_specs, fan_specs,
), strict=True))

offers = sa.Table(
    "offers", metadata, identity(),
    sa.Column("product_id", UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True),
    sa.Column("platform", sa.String(32), nullable=False),
    sa.Column("channel", sa.String(32), nullable=False, server_default="cn"),
    sa.Column("source_sku", sa.Text, nullable=False), sa.Column("shop_id", sa.Text),
    sa.Column("shop_name", sa.Text), sa.Column("is_self_operated", sa.Boolean), sa.Column("url", sa.Text),
    sa.Column("match_status", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("status", sa.String(20), nullable=False, server_default="unknown"),
    json_object("matching_evidence"), created_at(),
    sa.UniqueConstraint("platform", "channel", "source_sku", name="uq_offers_platform_sku"),
    sa.CheckConstraint("btrim(platform) <> '' AND btrim(channel) <> '' AND btrim(source_sku) <> ''", name="identity_nonempty"),
    sa.CheckConstraint("match_status IN ('pending', 'verified', 'rejected')", name="match_status_valid"),
    sa.CheckConstraint("status IN ('unknown', 'active', 'inactive')", name="status_valid"),
    sa.CheckConstraint("jsonb_typeof(matching_evidence) = 'object'", name="matching_evidence_object"),
)
price_observations = sa.Table(
    "price_observations", metadata, identity(),
    sa.Column("offer_id", UUID(as_uuid=True), sa.ForeignKey("offers.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("original_price_minor", MinorUnits()),
    sa.Column("current_price_minor", MinorUnits()),
    sa.Column("conditional_price_minor", MinorUnits()),
    sa.Column("currency", sa.String(3), nullable=False, server_default="CNY"),
    sa.Column("region", sa.Text), sa.Column("in_stock", sa.Boolean),
    json_object("promotion_conditions"),
    sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("source_channel", sa.Text, nullable=False), sa.Column("source_url", sa.Text),
    sa.Column("evidence_reference", sa.Text), created_at(),
    *positive("original_price_minor", "current_price_minor", "conditional_price_minor"),
    sa.CheckConstraint("original_price_minor IS NOT NULL OR current_price_minor IS NOT NULL OR conditional_price_minor IS NOT NULL", name="has_price"),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_valid"),
    sa.CheckConstraint("btrim(source_channel) <> ''", name="source_channel_nonempty"),
    sa.CheckConstraint("jsonb_typeof(promotion_conditions) = 'object'", name="promotion_conditions_object"),
    sa.CheckConstraint("conditional_price_minor IS NULL OR promotion_conditions <> '{}'::jsonb", name="conditional_price_has_conditions"),
)
sa.Index("ix_price_observations_offer_time", price_observations.c.offer_id, price_observations.c.observed_at.desc())

# D3：宽松候选对应的目录参考价，不代表精确 SKU 的实时零售报价。
product_reference_prices = sa.Table(
    "product_reference_prices", metadata, identity(),
    sa.Column("product_id", UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("reference_price_minor", MinorUnits(), nullable=False),
    sa.Column("currency", sa.String(3), nullable=False, server_default="CNY"),
    sa.Column("source", sa.Text, nullable=False), sa.Column("source_url", sa.Text, nullable=False),
    sa.Column("source_name", sa.Text, nullable=False),
    sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("match_kind", sa.Text, nullable=False), json_object("evidence"), created_at(),
    sa.UniqueConstraint("product_id", "source", "source_url", "captured_at", name="uq_product_reference_prices_observation"),
    *positive("reference_price_minor"),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_valid"),
    sa.CheckConstraint("btrim(source) <> '' AND btrim(source_name) <> '' AND btrim(match_kind) <> '' AND btrim(source_url) <> ''", name="source_nonempty"),
    sa.CheckConstraint("match_kind NOT IN ('synthetic_estimate', 'random_category_proxy')", name="observed_only"),
    sa.CheckConstraint("jsonb_typeof(evidence) = 'object'", name="evidence_object"),
)
sa.Index("ix_product_reference_prices_product_time", product_reference_prices.c.product_id,
         product_reference_prices.c.captured_at.desc())

category_manufacturer_images = sa.Table(
    "category_manufacturer_images", metadata, identity(),
    sa.Column("category", sa.String(32), nullable=False),
    sa.Column("manufacturer_id", UUID(as_uuid=True), sa.ForeignKey("manufacturers.id", ondelete="RESTRICT")),
    sa.Column("file_key", sa.Text, nullable=False), sa.Column("sha256", sa.String(64), nullable=False),
    sa.Column("mime_type", sa.Text, nullable=False),
    sa.Column("width", sa.Integer, nullable=False), sa.Column("height", sa.Integer, nullable=False),
    sa.Column("source", sa.Text, nullable=False), sa.Column("source_url", sa.Text),
    sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    json_object("fallback"), created_at(),
    sa.UniqueConstraint("category", "manufacturer_id", name="uq_category_manufacturer_images_combination"),
    sa.CheckConstraint(f"category IN ({CATEGORY_SQL})", name="category_supported"),
    sa.CheckConstraint("btrim(file_key) <> '' AND btrim(source) <> '' AND mime_type LIKE 'image/%'", name="media_nonempty"),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="hash_valid"),
    sa.CheckConstraint("jsonb_typeof(fallback) = 'object'", name="fallback_object"),
    *positive("width", "height"),
)
# NULL 厂商表示该类别默认图；普通 UNIQUE 仍允许多个 NULL，故单独约束。
sa.Index("uq_category_manufacturer_images_default", category_manufacturer_images.c.category,
         unique=True, postgresql_where=category_manufacturer_images.c.manufacturer_id.is_(None))


product_price_estimates = sa.Table(
    "product_price_estimates", metadata, identity(),
    sa.Column("product_id", UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("estimate_kind", sa.Text, nullable=False),
    sa.Column("amount_minor", MinorUnits(), nullable=False),
    sa.Column("currency", sa.String(3), nullable=False, server_default="CNY"),
    sa.Column("method_version", sa.Text, nullable=False),
    sa.Column("confidence", sa.Text, nullable=False),
    sa.Column("input_fingerprint", sa.String(64), nullable=False),
    json_object("evidence"), created_at(),
    sa.UniqueConstraint("product_id", "estimate_kind", "method_version", "input_fingerprint", name="uq_product_price_estimates_input"),
    sa.CheckConstraint("estimate_kind IN ('similar_spec_estimate', 'simulated_spec_price')", name="estimate_kind_valid"),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_valid"),
    sa.CheckConstraint("btrim(method_version) <> ''", name="method_version_nonempty"),
    sa.CheckConstraint("confidence IN ('medium', 'low', 'very_low')", name="confidence_valid"),
    sa.CheckConstraint("input_fingerprint ~ '^[0-9a-f]{64}$'", name="fingerprint_valid"),
    sa.CheckConstraint("jsonb_typeof(evidence) = 'object'", name="evidence_object"),
    *positive("amount_minor"),
)
sa.Index("ix_product_price_estimates_product_kind_time", product_price_estimates.c.product_id,
         product_price_estimates.c.estimate_kind, product_price_estimates.c.created_at)

media_assets = sa.Table(
    "media_assets", metadata, identity(),
    sa.Column("file_key", sa.Text, nullable=False, unique=True),
    sa.Column("sha256", sa.String(64), nullable=False, unique=True),
    sa.Column("mime_type", sa.Text, nullable=False),
    sa.Column("width", sa.Integer, nullable=False), sa.Column("height", sa.Integer, nullable=False),
    sa.Column("byte_size", sa.BigInteger, nullable=False), created_at(),
    sa.CheckConstraint("file_key LIKE 'data/media/%' AND file_key !~ '(^|/)\\.\\.?(/|$)' AND position(chr(92) in file_key) = 0 AND length(file_key) > 11", name="file_key_valid"),
    sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="hash_valid"),
    sa.CheckConstraint("mime_type LIKE 'image/%' AND length(mime_type) > 6", name="mime_type_valid"),
    *positive("width", "height", "byte_size"),
)

product_images = sa.Table(
    "product_images", metadata, identity(),
    sa.Column("product_id", UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("asset_id", UUID(as_uuid=True), sa.ForeignKey("media_assets.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("role", sa.Text, nullable=False),
    sa.Column("sort_order", sa.SmallInteger, nullable=False),
    sa.Column("image_layer", sa.Text, nullable=False),
    sa.Column("reference_product_id", UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="RESTRICT")),
    json_object("source_metadata"), created_at(),
    sa.UniqueConstraint("product_id", "sort_order", name="uq_product_images_product_order"),
    sa.UniqueConstraint("product_id", "asset_id", name="uq_product_images_product_asset"),
    sa.CheckConstraint("(role = 'main' AND sort_order = 1) OR (role = 'detail' AND sort_order BETWEEN 2 AND 8)", name="role_order_valid"),
    sa.CheckConstraint("image_layer IN ('matched_zol_product', 'comparable_same_brand', 'category_brand_shared', 'category_generic')", name="image_layer_valid"),
    sa.CheckConstraint("jsonb_typeof(source_metadata) = 'object'", name="source_metadata_object"),
)

# D4：保留真实观察、离线估分及派生统计，来源之间不合并量纲。
benchmark_targets = sa.Table(
    "benchmark_targets", metadata, identity(),
    sa.Column("target_key", sa.Text, nullable=False, unique=True),
    sa.Column("category", sa.Text, nullable=False), sa.Column("storage_type", sa.Text),
    sa.Column("name", sa.Text, nullable=False), sa.Column("identity_scope", sa.Text, nullable=False),
    json_object("spec_snapshot"), created_at(),
    sa.CheckConstraint("btrim(target_key) <> '' AND btrim(name) <> '' AND btrim(identity_scope) <> ''", name="identity_nonempty"),
    sa.CheckConstraint("category IN ('CPU', 'GPU', 'Storage')", name="category_valid"),
    sa.CheckConstraint("storage_type IN ('SSD', 'HDD', 'SSHD') AND category = 'Storage' OR storage_type IS NULL", name="storage_type_valid"),
    sa.CheckConstraint("jsonb_typeof(spec_snapshot) = 'object'", name="spec_snapshot_object"),
)
benchmark_suites = sa.Table(
    "benchmark_suites", metadata, identity(),
    sa.Column("provider", sa.Text, nullable=False), sa.Column("suite_code", sa.Text, nullable=False),
    sa.Column("variant", sa.Text, nullable=False, server_default="standard"),
    sa.Column("name", sa.Text, nullable=False), sa.Column("subject_scope", sa.Text, nullable=False),
    sa.Column("description", sa.Text), created_at(),
    sa.UniqueConstraint("provider", "suite_code", "variant", name="uq_benchmark_suites_identity"),
    sa.CheckConstraint("provider IN ('passmark', '3dmark', 'blender')", name="provider_valid"),
    sa.CheckConstraint("btrim(suite_code) <> '' AND btrim(variant) <> '' AND btrim(name) <> '' AND btrim(subject_scope) <> ''", name="identity_nonempty"),
)
benchmark_metrics = sa.Table(
    "benchmark_metrics", metadata, identity(),
    sa.Column("suite_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_suites.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("metric_code", sa.Text, nullable=False), sa.Column("name", sa.Text, nullable=False),
    sa.Column("unit", sa.Text), sa.Column("direction", sa.Text, nullable=False),
    sa.Column("subject_category", sa.Text, nullable=False), sa.Column("metric_role", sa.Text, nullable=False), created_at(),
    sa.UniqueConstraint("suite_id", "metric_code", name="uq_benchmark_metrics_identity"),
    sa.CheckConstraint("btrim(metric_code) <> '' AND btrim(name) <> '' AND btrim(metric_role) <> ''", name="identity_nonempty"),
    sa.CheckConstraint("direction IN ('higher_better', 'lower_better', 'informational')", name="direction_valid"),
    sa.CheckConstraint("subject_category IN ('CPU', 'GPU', 'Storage', 'System', 'Device')", name="subject_category_valid"),
)
benchmark_runs = sa.Table(
    "benchmark_runs", metadata, identity(),
    sa.Column("import_id", UUID(as_uuid=True), sa.ForeignKey("source_imports.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("suite_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_suites.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("record_kind", sa.Text, nullable=False),
    sa.Column("ingest_key", sa.Text, nullable=False, unique=True),
    sa.Column("result_namespace", sa.Text, nullable=False), sa.Column("external_result_id", sa.Text),
    sa.Column("result_part_key", sa.Text), sa.Column("benchmark_version", sa.Text),
    sa.Column("software_version", sa.Text), sa.Column("comparison_group", sa.Text, nullable=False),
    sa.Column("source_url", sa.Text), sa.Column("measured_at", sa.DateTime(timezone=True)),
    sa.Column("submitted_at", sa.DateTime(timezone=True)), sa.Column("retrieved_at", sa.DateTime(timezone=True)),
    sa.Column("render_backend", sa.Text), sa.Column("scene_name", sa.Text), sa.Column("scene_checksum", sa.Text),
    sa.Column("blender_build_hash", sa.Text), sa.Column("benchmark_script_version", sa.Text),
    sa.Column("benchmark_script_checksum", sa.Text), sa.Column("benchmark_launcher_version", sa.Text),
    sa.Column("benchmark_launcher_checksum", sa.Text), sa.Column("source_schema_version", sa.Text),
    json_object("configuration"),
    sa.Column("validity_status", sa.Text, nullable=False, server_default="unverified"),
    sa.Column("detail_state", sa.Text, nullable=False, server_default="not_fetched"),
    json_object("evidence_refs"), json_object("source_metadata"), created_at(),
    sa.CheckConstraint("record_kind IN ('model_aggregate', 'user_run', 'local_estimate', 'derived_aggregate')", name="record_kind_valid"),
    sa.CheckConstraint("btrim(ingest_key) <> '' AND btrim(result_namespace) <> '' AND btrim(comparison_group) <> ''", name="identity_nonempty"),
    sa.CheckConstraint("validity_status IN ('valid', 'invalid', 'unverified')", name="validity_status_valid"),
    sa.CheckConstraint("detail_state IN ('complete', 'partial', 'not_fetched')", name="detail_state_valid"),
    *[sa.CheckConstraint(f"jsonb_typeof({name}) = 'object'", name=f"{name}_object")
      for name in ("configuration", "evidence_refs", "source_metadata")],
)
sa.Index("ix_benchmark_runs_suite_group", benchmark_runs.c.suite_id, benchmark_runs.c.comparison_group)
sa.Index("ix_benchmark_runs_import_id", benchmark_runs.c.import_id)
benchmark_values = sa.Table(
    "benchmark_values", metadata, identity(),
    sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_runs.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("metric_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_metrics.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("subject_key", sa.Text, nullable=False), sa.Column("source_model_id", sa.Text),
    sa.Column("source_model_name", sa.Text), sa.Column("value", sa.Numeric(24, 6)),
    sa.Column("original_unit", sa.Text), sa.Column("raw_value_text", sa.Text),
    sa.Column("value_status", sa.Text, nullable=False), sa.Column("value_kind", sa.Text, nullable=False),
    sa.Column("local_target_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_targets.id", ondelete="RESTRICT")),
    sa.Column("confidence", sa.Text), sa.Column("uncertainty_lower", sa.Numeric(24, 6)),
    sa.Column("uncertainty_upper", sa.Numeric(24, 6)), sa.Column("sample_count", sa.Integer),
    sa.Column("estimator_version", sa.Text), sa.Column("calibration_version", sa.Text),
    json_object("calculation_metadata"),
    sa.Column("validation_status", sa.Text, nullable=False, server_default="pending"), created_at(),
    sa.UniqueConstraint("run_id", "metric_id", "subject_key", name="uq_benchmark_values_observation"),
    sa.UniqueConstraint("id", "metric_id", name="uq_benchmark_values_id_metric"),
    sa.CheckConstraint("btrim(subject_key) <> ''", name="subject_nonempty"),
    sa.CheckConstraint("value_status IN ('valid', 'na', 'missing', 'unsupported', 'conflict', 'invalid')", name="value_status_valid"),
    sa.CheckConstraint("value_kind IN ('source_aggregate', 'user_measured', 'estimated', 'derived_statistic')", name="value_kind_valid"),
    sa.CheckConstraint("value_status <> 'valid' OR (value IS NOT NULL AND value >= 0 AND value::text NOT IN ('NaN', 'Infinity', '-Infinity'))", name="valid_value_present"),
    sa.CheckConstraint("value_status NOT IN ('na', 'missing', 'unsupported') OR value IS NULL", name="missing_value_null"),
    sa.CheckConstraint("confidence IN ('medium', 'low', 'very_low')", name="confidence_valid"),
    sa.CheckConstraint("value_kind = 'estimated' OR (confidence IS NULL AND estimator_version IS NULL AND calibration_version IS NULL AND uncertainty_lower IS NULL AND uncertainty_upper IS NULL)", name="estimate_fields_exclusive"),
    sa.CheckConstraint("value_kind <> 'estimated' OR (local_target_id IS NOT NULL AND value_status = 'valid' AND value > 0 AND confidence IS NOT NULL AND estimator_version IS NOT NULL AND btrim(estimator_version) <> '' AND calibration_version IS NOT NULL AND btrim(calibration_version) <> '' AND uncertainty_lower IS NOT NULL AND uncertainty_upper IS NOT NULL)", name="estimate_traceable"),
    sa.CheckConstraint("uncertainty_lower IS NULL OR (uncertainty_lower >= 0 AND uncertainty_lower <= value AND uncertainty_upper >= value)", name="uncertainty_ordered"),
    sa.CheckConstraint("sample_count > 0", name="sample_count_positive"),
    sa.CheckConstraint("value_kind <> 'derived_statistic' OR (local_target_id IS NOT NULL AND sample_count IS NOT NULL)", name="statistic_traceable"),
    sa.CheckConstraint("validation_status IN ('passed', 'pending', 'quarantined')", name="validation_status_valid"),
    sa.CheckConstraint("jsonb_typeof(calculation_metadata) = 'object'", name="calculation_metadata_object"),
)
sa.Index("ix_benchmark_values_metric_model", benchmark_values.c.metric_id, benchmark_values.c.source_model_id)
sa.Index("ix_benchmark_values_local_target", benchmark_values.c.local_target_id, benchmark_values.c.metric_id)
benchmark_target_matches = sa.Table(
    "benchmark_target_matches", metadata, identity(),
    sa.Column("target_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_targets.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("value_id", UUID(as_uuid=True), nullable=False), sa.Column("metric_id", UUID(as_uuid=True), nullable=False),
    sa.Column("import_id", UUID(as_uuid=True), sa.ForeignKey("source_imports.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("prepared_record_key", sa.Text), sa.Column("match_scope", sa.Text, nullable=False),
    sa.Column("match_status", sa.Text, nullable=False), sa.Column("match_method", sa.Text, nullable=False),
    json_object("match_evidence"), sa.Column("rejection_reason", sa.Text), created_at(),
    sa.ForeignKeyConstraint(["value_id", "metric_id"], ["benchmark_values.id", "benchmark_values.metric_id"], ondelete="RESTRICT"),
    sa.UniqueConstraint("target_id", "value_id", name="uq_benchmark_target_matches_identity"),
    sa.UniqueConstraint("id", "target_id", "metric_id", name="uq_benchmark_target_matches_selection"),
    sa.CheckConstraint("match_status IN ('confirmed', 'unverified', 'rejected')", name="match_status_valid"),
    sa.CheckConstraint("btrim(match_scope) <> '' AND btrim(match_method) <> ''", name="identity_nonempty"),
    sa.CheckConstraint("match_status <> 'rejected' OR (rejection_reason IS NOT NULL AND btrim(rejection_reason) <> '')", name="rejection_reason_present"),
    sa.CheckConstraint("jsonb_typeof(match_evidence) = 'object'", name="match_evidence_object"),
)
sa.Index("ix_benchmark_target_matches_target_metric", benchmark_target_matches.c.target_id, benchmark_target_matches.c.metric_id)
sa.Index("ix_benchmark_target_matches_value_id", benchmark_target_matches.c.value_id)
benchmark_value_references = sa.Table(
    "benchmark_value_references", metadata, identity(),
    sa.Column("derived_value_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_values.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("reference_value_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_values.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("reference_target_id", UUID(as_uuid=True), sa.ForeignKey("benchmark_targets.id", ondelete="RESTRICT")),
    sa.Column("reference_type", sa.Text, nullable=False), sa.Column("source_group_key", sa.Text),
    sa.Column("reference_order", sa.Integer, nullable=False), sa.Column("weight", sa.Numeric(24, 12)),
    sa.Column("spec_factor", sa.Numeric(24, 12)), json_object("calculation_steps"), created_at(),
    sa.UniqueConstraint("derived_value_id", "reference_order", name="uq_benchmark_value_references_order"),
    sa.UniqueConstraint("derived_value_id", "reference_value_id", name="uq_benchmark_value_references_identity"),
    sa.CheckConstraint("derived_value_id <> reference_value_id", name="not_self_referential"),
    sa.CheckConstraint("reference_type IN ('estimate_anchor', 'statistic_sample', 'scene_component')", name="reference_type_valid"),
    *positive("reference_order", "weight", "spec_factor"),
    sa.CheckConstraint("jsonb_typeof(calculation_steps) = 'object'", name="calculation_steps_object"),
)
sa.Index("ix_benchmark_value_references_reference", benchmark_value_references.c.reference_value_id)
benchmark_selections = sa.Table(
    "benchmark_selections", metadata, identity(),
    sa.Column("target_id", UUID(as_uuid=True), nullable=False), sa.Column("metric_id", UUID(as_uuid=True), nullable=False),
    sa.Column("target_match_id", UUID(as_uuid=True), nullable=False),
    sa.Column("usage_role", sa.Text, nullable=False),
    sa.Column("recommendation_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("is_current", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("selection_policy", sa.Text, nullable=False), sa.Column("policy_version", sa.Text, nullable=False),
    sa.Column("selection_reason", sa.Text, nullable=False),
    sa.Column("import_id", UUID(as_uuid=True), sa.ForeignKey("source_imports.id", ondelete="RESTRICT"), nullable=False),
    sa.Column("selected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()), created_at(),
    sa.ForeignKeyConstraint(["target_match_id", "target_id", "metric_id"],
                            ["benchmark_target_matches.id", "benchmark_target_matches.target_id", "benchmark_target_matches.metric_id"], ondelete="RESTRICT"),
    sa.CheckConstraint("usage_role IN ('recommendation_primary', 'recommendation_auxiliary', 'display', 'render_display')", name="usage_role_valid"),
    sa.CheckConstraint("NOT recommendation_enabled OR usage_role IN ('recommendation_primary', 'recommendation_auxiliary')", name="recommendation_role_valid"),
    sa.CheckConstraint("btrim(selection_policy) <> '' AND btrim(policy_version) <> '' AND btrim(selection_reason) <> ''", name="policy_nonempty"),
)
sa.Index("uq_benchmark_selections_current_metric_role", benchmark_selections.c.target_id,
         benchmark_selections.c.metric_id, benchmark_selections.c.usage_role,
         unique=True, postgresql_where=benchmark_selections.c.is_current)
sa.Index("uq_benchmark_selections_current_primary", benchmark_selections.c.target_id,
         unique=True, postgresql_where=sa.and_(benchmark_selections.c.is_current,
                                             benchmark_selections.c.usage_role == "recommendation_primary"))

# K6 public/offline knowledge persistence; registration performs no I/O.
from app.infrastructure.db.knowledge_schema import register as _register_knowledge
knowledge_tables = _register_knowledge(metadata)

# M2 state and online invocation references; no database I/O on registration.
from app.infrastructure.db.state_schema import register as _register_state, extend_invocations as _extend_invocations
state_tables = _register_state(metadata)
_extend_invocations(metadata)

# M3 typed supplemental facts; K6 evidence records remain unchanged.
from app.infrastructure.db.hardware_schema import register as _register_hardware
hardware_tables = _register_hardware(metadata)

# Unified conversations: task/budget/result persistence, no I/O on registration.
from app.infrastructure.db.multitask_schema import register as _register_multitask, extend as _extend_multitask
multitask_tables = _register_multitask(metadata)
_extend_multitask(metadata)

# M0--M6 unified P1 contracts. Registration only; Alembic owns persistence.
from app.infrastructure.db.identity_schema import register_identity as _register_identity
identity_tables = _register_identity(metadata)
from app.infrastructure.db.personal_capabilities_schema import register_personal as _register_personal
personal_tables = _register_personal(metadata)
from app.infrastructure.db.runtime_governance_schema import register_runtime_governance as _register_runtime_governance
runtime_tables = _register_runtime_governance(metadata)

from app.infrastructure.db.saved_schema import register as _register_saved
saved_results = _register_saved(metadata)
