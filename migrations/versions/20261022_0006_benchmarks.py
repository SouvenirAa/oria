"""Traceable benchmark observations, estimates and display statistics.

Revision ID: 20261022_0006
Revises: 20261020_0005
"""
from alembic import op

revision = "20261022_0006"
down_revision = "20261020_0005"
branch_labels = None
depends_on = None

# Frozen PostgreSQL DDL; this revision never imports the evolving application schema.
TABLE_DDL = {
    'benchmark_targets': """
CREATE TABLE benchmark_targets (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	target_key TEXT NOT NULL, 
	category TEXT NOT NULL, 
	storage_type TEXT, 
	name TEXT NOT NULL, 
	identity_scope TEXT NOT NULL, 
	spec_snapshot JSONB DEFAULT '{}'::jsonb NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_targets PRIMARY KEY (id), 
	CONSTRAINT ck_benchmark_targets_identity_nonempty CHECK (btrim(target_key) <> '' AND btrim(name) <> '' AND btrim(identity_scope) <> ''), 
	CONSTRAINT ck_benchmark_targets_category_valid CHECK (category IN ('CPU', 'GPU', 'Storage')), 
	CONSTRAINT ck_benchmark_targets_storage_type_valid CHECK (storage_type IN ('SSD', 'HDD', 'SSHD') AND category = 'Storage' OR storage_type IS NULL), 
	CONSTRAINT ck_benchmark_targets_spec_snapshot_object CHECK (jsonb_typeof(spec_snapshot) = 'object'), 
	CONSTRAINT uq_benchmark_targets_target_key UNIQUE (target_key)
)
""",
    'benchmark_suites': """
CREATE TABLE benchmark_suites (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	provider TEXT NOT NULL, 
	suite_code TEXT NOT NULL, 
	variant TEXT DEFAULT 'standard' NOT NULL, 
	name TEXT NOT NULL, 
	subject_scope TEXT NOT NULL, 
	description TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_suites PRIMARY KEY (id), 
	CONSTRAINT uq_benchmark_suites_identity UNIQUE (provider, suite_code, variant), 
	CONSTRAINT ck_benchmark_suites_provider_valid CHECK (provider IN ('passmark', '3dmark', 'blender')), 
	CONSTRAINT ck_benchmark_suites_identity_nonempty CHECK (btrim(suite_code) <> '' AND btrim(variant) <> '' AND btrim(name) <> '' AND btrim(subject_scope) <> '')
)
""",
    'benchmark_metrics': """
CREATE TABLE benchmark_metrics (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	suite_id UUID NOT NULL, 
	metric_code TEXT NOT NULL, 
	name TEXT NOT NULL, 
	unit TEXT, 
	direction TEXT NOT NULL, 
	subject_category TEXT NOT NULL, 
	metric_role TEXT NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_metrics PRIMARY KEY (id), 
	CONSTRAINT uq_benchmark_metrics_identity UNIQUE (suite_id, metric_code), 
	CONSTRAINT ck_benchmark_metrics_identity_nonempty CHECK (btrim(metric_code) <> '' AND btrim(name) <> '' AND btrim(metric_role) <> ''), 
	CONSTRAINT ck_benchmark_metrics_direction_valid CHECK (direction IN ('higher_better', 'lower_better', 'informational')), 
	CONSTRAINT ck_benchmark_metrics_subject_category_valid CHECK (subject_category IN ('CPU', 'GPU', 'Storage', 'System', 'Device')), 
	CONSTRAINT fk_benchmark_metrics_suite_id_benchmark_suites FOREIGN KEY(suite_id) REFERENCES benchmark_suites (id) ON DELETE RESTRICT
)
""",
    'benchmark_runs': """
CREATE TABLE benchmark_runs (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	import_id UUID NOT NULL, 
	suite_id UUID NOT NULL, 
	record_kind TEXT NOT NULL, 
	ingest_key TEXT NOT NULL, 
	result_namespace TEXT NOT NULL, 
	external_result_id TEXT, 
	result_part_key TEXT, 
	benchmark_version TEXT, 
	software_version TEXT, 
	comparison_group TEXT NOT NULL, 
	source_url TEXT, 
	measured_at TIMESTAMP WITH TIME ZONE, 
	submitted_at TIMESTAMP WITH TIME ZONE, 
	retrieved_at TIMESTAMP WITH TIME ZONE, 
	render_backend TEXT, 
	scene_name TEXT, 
	scene_checksum TEXT, 
	blender_build_hash TEXT, 
	benchmark_script_version TEXT, 
	benchmark_script_checksum TEXT, 
	benchmark_launcher_version TEXT, 
	benchmark_launcher_checksum TEXT, 
	source_schema_version TEXT, 
	configuration JSONB DEFAULT '{}'::jsonb NOT NULL, 
	validity_status TEXT DEFAULT 'unverified' NOT NULL, 
	detail_state TEXT DEFAULT 'not_fetched' NOT NULL, 
	evidence_refs JSONB DEFAULT '{}'::jsonb NOT NULL, 
	source_metadata JSONB DEFAULT '{}'::jsonb NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_runs PRIMARY KEY (id), 
	CONSTRAINT ck_benchmark_runs_record_kind_valid CHECK (record_kind IN ('model_aggregate', 'user_run', 'local_estimate', 'derived_aggregate')), 
	CONSTRAINT ck_benchmark_runs_identity_nonempty CHECK (btrim(ingest_key) <> '' AND btrim(result_namespace) <> '' AND btrim(comparison_group) <> ''), 
	CONSTRAINT ck_benchmark_runs_validity_status_valid CHECK (validity_status IN ('valid', 'invalid', 'unverified')), 
	CONSTRAINT ck_benchmark_runs_detail_state_valid CHECK (detail_state IN ('complete', 'partial', 'not_fetched')), 
	CONSTRAINT ck_benchmark_runs_configuration_object CHECK (jsonb_typeof(configuration) = 'object'), 
	CONSTRAINT ck_benchmark_runs_evidence_refs_object CHECK (jsonb_typeof(evidence_refs) = 'object'), 
	CONSTRAINT ck_benchmark_runs_source_metadata_object CHECK (jsonb_typeof(source_metadata) = 'object'), 
	CONSTRAINT fk_benchmark_runs_import_id_source_imports FOREIGN KEY(import_id) REFERENCES source_imports (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_benchmark_runs_suite_id_benchmark_suites FOREIGN KEY(suite_id) REFERENCES benchmark_suites (id) ON DELETE RESTRICT, 
	CONSTRAINT uq_benchmark_runs_ingest_key UNIQUE (ingest_key)
)
""",
    'benchmark_values': """
CREATE TABLE benchmark_values (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	run_id UUID NOT NULL, 
	metric_id UUID NOT NULL, 
	subject_key TEXT NOT NULL, 
	source_model_id TEXT, 
	source_model_name TEXT, 
	value NUMERIC(24, 6), 
	original_unit TEXT, 
	raw_value_text TEXT, 
	value_status TEXT NOT NULL, 
	value_kind TEXT NOT NULL, 
	local_target_id UUID, 
	confidence TEXT, 
	uncertainty_lower NUMERIC(24, 6), 
	uncertainty_upper NUMERIC(24, 6), 
	sample_count INTEGER, 
	estimator_version TEXT, 
	calibration_version TEXT, 
	calculation_metadata JSONB DEFAULT '{}'::jsonb NOT NULL, 
	validation_status TEXT DEFAULT 'pending' NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_values PRIMARY KEY (id), 
	CONSTRAINT uq_benchmark_values_observation UNIQUE (run_id, metric_id, subject_key), 
	CONSTRAINT uq_benchmark_values_id_metric UNIQUE (id, metric_id), 
	CONSTRAINT ck_benchmark_values_subject_nonempty CHECK (btrim(subject_key) <> ''), 
	CONSTRAINT ck_benchmark_values_value_status_valid CHECK (value_status IN ('valid', 'na', 'missing', 'unsupported', 'conflict', 'invalid')), 
	CONSTRAINT ck_benchmark_values_value_kind_valid CHECK (value_kind IN ('source_aggregate', 'user_measured', 'estimated', 'derived_statistic')), 
	CONSTRAINT ck_benchmark_values_valid_value_present CHECK (value_status <> 'valid' OR (value IS NOT NULL AND value >= 0 AND value::text NOT IN ('NaN', 'Infinity', '-Infinity'))), 
	CONSTRAINT ck_benchmark_values_missing_value_null CHECK (value_status NOT IN ('na', 'missing', 'unsupported') OR value IS NULL), 
	CONSTRAINT ck_benchmark_values_confidence_valid CHECK (confidence IN ('medium', 'low', 'very_low')), 
	CONSTRAINT ck_benchmark_values_estimate_fields_exclusive CHECK (value_kind = 'estimated' OR (confidence IS NULL AND estimator_version IS NULL AND calibration_version IS NULL AND uncertainty_lower IS NULL AND uncertainty_upper IS NULL)), 
	CONSTRAINT ck_benchmark_values_estimate_traceable CHECK (value_kind <> 'estimated' OR (local_target_id IS NOT NULL AND value_status = 'valid' AND value > 0 AND confidence IS NOT NULL AND estimator_version IS NOT NULL AND btrim(estimator_version) <> '' AND calibration_version IS NOT NULL AND btrim(calibration_version) <> '' AND uncertainty_lower IS NOT NULL AND uncertainty_upper IS NOT NULL)), 
	CONSTRAINT ck_benchmark_values_uncertainty_ordered CHECK (uncertainty_lower IS NULL OR (uncertainty_lower >= 0 AND uncertainty_lower <= value AND uncertainty_upper >= value)), 
	CONSTRAINT ck_benchmark_values_sample_count_positive CHECK (sample_count > 0), 
	CONSTRAINT ck_benchmark_values_statistic_traceable CHECK (value_kind <> 'derived_statistic' OR (local_target_id IS NOT NULL AND sample_count IS NOT NULL)), 
	CONSTRAINT ck_benchmark_values_validation_status_valid CHECK (validation_status IN ('passed', 'pending', 'quarantined')), 
	CONSTRAINT ck_benchmark_values_calculation_metadata_object CHECK (jsonb_typeof(calculation_metadata) = 'object'), 
	CONSTRAINT fk_benchmark_values_run_id_benchmark_runs FOREIGN KEY(run_id) REFERENCES benchmark_runs (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_benchmark_values_metric_id_benchmark_metrics FOREIGN KEY(metric_id) REFERENCES benchmark_metrics (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_benchmark_values_local_target_id_benchmark_targets FOREIGN KEY(local_target_id) REFERENCES benchmark_targets (id) ON DELETE RESTRICT
)
""",
    'benchmark_target_matches': """
CREATE TABLE benchmark_target_matches (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	target_id UUID NOT NULL, 
	value_id UUID NOT NULL, 
	metric_id UUID NOT NULL, 
	import_id UUID NOT NULL, 
	prepared_record_key TEXT, 
	match_scope TEXT NOT NULL, 
	match_status TEXT NOT NULL, 
	match_method TEXT NOT NULL, 
	match_evidence JSONB DEFAULT '{}'::jsonb NOT NULL, 
	rejection_reason TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_target_matches PRIMARY KEY (id), 
	CONSTRAINT fk_benchmark_target_matches_value_id_benchmark_values FOREIGN KEY(value_id, metric_id) REFERENCES benchmark_values (id, metric_id) ON DELETE RESTRICT, 
	CONSTRAINT uq_benchmark_target_matches_identity UNIQUE (target_id, value_id), 
	CONSTRAINT uq_benchmark_target_matches_selection UNIQUE (id, target_id, metric_id), 
	CONSTRAINT ck_benchmark_target_matches_match_status_valid CHECK (match_status IN ('confirmed', 'unverified', 'rejected')), 
	CONSTRAINT ck_benchmark_target_matches_identity_nonempty CHECK (btrim(match_scope) <> '' AND btrim(match_method) <> ''), 
	CONSTRAINT ck_benchmark_target_matches_rejection_reason_present CHECK (match_status <> 'rejected' OR (rejection_reason IS NOT NULL AND btrim(rejection_reason) <> '')), 
	CONSTRAINT ck_benchmark_target_matches_match_evidence_object CHECK (jsonb_typeof(match_evidence) = 'object'), 
	CONSTRAINT fk_benchmark_target_matches_target_id_benchmark_targets FOREIGN KEY(target_id) REFERENCES benchmark_targets (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_benchmark_target_matches_import_id_source_imports FOREIGN KEY(import_id) REFERENCES source_imports (id) ON DELETE RESTRICT
)
""",
    'benchmark_value_references': """
CREATE TABLE benchmark_value_references (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	derived_value_id UUID NOT NULL, 
	reference_value_id UUID NOT NULL, 
	reference_target_id UUID, 
	reference_type TEXT NOT NULL, 
	source_group_key TEXT, 
	reference_order INTEGER NOT NULL, 
	weight NUMERIC(24, 12), 
	spec_factor NUMERIC(24, 12), 
	calculation_steps JSONB DEFAULT '{}'::jsonb NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_value_references PRIMARY KEY (id), 
	CONSTRAINT uq_benchmark_value_references_order UNIQUE (derived_value_id, reference_order), 
	CONSTRAINT uq_benchmark_value_references_identity UNIQUE (derived_value_id, reference_value_id), 
	CONSTRAINT ck_benchmark_value_references_not_self_referential CHECK (derived_value_id <> reference_value_id), 
	CONSTRAINT ck_benchmark_value_references_reference_type_valid CHECK (reference_type IN ('estimate_anchor', 'statistic_sample', 'scene_component')), 
	CONSTRAINT ck_benchmark_value_references_reference_order_positive CHECK (reference_order > 0), 
	CONSTRAINT ck_benchmark_value_references_weight_positive CHECK (weight > 0), 
	CONSTRAINT ck_benchmark_value_references_spec_factor_positive CHECK (spec_factor > 0), 
	CONSTRAINT ck_benchmark_value_references_calculation_steps_object CHECK (jsonb_typeof(calculation_steps) = 'object'), 
	CONSTRAINT fk_benchmark_value_references_derived_value_id_benchmark_values FOREIGN KEY(derived_value_id) REFERENCES benchmark_values (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_benchmark_value_references_reference_value_id_benchm_68b4 FOREIGN KEY(reference_value_id) REFERENCES benchmark_values (id) ON DELETE RESTRICT, 
	CONSTRAINT fk_benchmark_value_references_reference_target_id_bench_2f8d FOREIGN KEY(reference_target_id) REFERENCES benchmark_targets (id) ON DELETE RESTRICT
)
""",
    'benchmark_selections': """
CREATE TABLE benchmark_selections (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	target_id UUID NOT NULL, 
	metric_id UUID NOT NULL, 
	target_match_id UUID NOT NULL, 
	usage_role TEXT NOT NULL, 
	recommendation_enabled BOOLEAN DEFAULT false NOT NULL, 
	is_current BOOLEAN DEFAULT true NOT NULL, 
	selection_policy TEXT NOT NULL, 
	policy_version TEXT NOT NULL, 
	selection_reason TEXT NOT NULL, 
	import_id UUID NOT NULL, 
	selected_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_benchmark_selections PRIMARY KEY (id), 
	CONSTRAINT fk_benchmark_selections_target_match_id_benchmark_targe_4777 FOREIGN KEY(target_match_id, target_id, metric_id) REFERENCES benchmark_target_matches (id, target_id, metric_id) ON DELETE RESTRICT, 
	CONSTRAINT ck_benchmark_selections_usage_role_valid CHECK (usage_role IN ('recommendation_primary', 'recommendation_auxiliary', 'display', 'render_display')), 
	CONSTRAINT ck_benchmark_selections_recommendation_role_valid CHECK (NOT recommendation_enabled OR usage_role IN ('recommendation_primary', 'recommendation_auxiliary')), 
	CONSTRAINT ck_benchmark_selections_policy_nonempty CHECK (btrim(selection_policy) <> '' AND btrim(policy_version) <> '' AND btrim(selection_reason) <> ''), 
	CONSTRAINT fk_benchmark_selections_import_id_source_imports FOREIGN KEY(import_id) REFERENCES source_imports (id) ON DELETE RESTRICT
)
""",
}

INDEX_DDL = (
    'CREATE INDEX ix_benchmark_runs_import_id ON benchmark_runs (import_id)',
    'CREATE INDEX ix_benchmark_runs_suite_group ON benchmark_runs (suite_id, comparison_group)',
    'CREATE INDEX ix_benchmark_values_local_target ON benchmark_values (local_target_id, metric_id)',
    'CREATE INDEX ix_benchmark_values_metric_model ON benchmark_values (metric_id, source_model_id)',
    'CREATE INDEX ix_benchmark_target_matches_target_metric ON benchmark_target_matches (target_id, metric_id)',
    'CREATE INDEX ix_benchmark_target_matches_value_id ON benchmark_target_matches (value_id)',
    'CREATE INDEX ix_benchmark_value_references_reference ON benchmark_value_references (reference_value_id)',
    'CREATE UNIQUE INDEX uq_benchmark_selections_current_metric_role ON benchmark_selections (target_id, metric_id, usage_role) WHERE is_current',
    "CREATE UNIQUE INDEX uq_benchmark_selections_current_primary ON benchmark_selections (target_id) WHERE is_current AND usage_role = 'recommendation_primary'",
)

PRODUCT_DDL = (
    'ALTER TABLE products ADD COLUMN benchmark_target_id UUID',
    'ALTER TABLE products ADD COLUMN default_benchmark_value_id UUID',
    'ALTER TABLE products ADD COLUMN default_benchmark_score NUMERIC(24, 6)',
    'ALTER TABLE products ADD COLUMN default_benchmark_kind TEXT',
    'ALTER TABLE products ADD COLUMN default_benchmark_confidence TEXT',
    'ALTER TABLE products ADD COLUMN default_benchmark_eligible BOOLEAN DEFAULT false NOT NULL',
    'ALTER TABLE products ADD CONSTRAINT ck_products_default_benchmark_complete CHECK ((default_benchmark_value_id IS NULL AND default_benchmark_score IS NULL AND default_benchmark_kind IS NULL AND default_benchmark_confidence IS NULL AND NOT default_benchmark_eligible) OR (benchmark_target_id IS NOT NULL AND default_benchmark_value_id IS NOT NULL AND default_benchmark_score IS NOT NULL AND default_benchmark_score > 0 AND default_benchmark_kind IS NOT NULL))',
    "ALTER TABLE products ADD CONSTRAINT ck_products_default_benchmark_confidence_valid CHECK (default_benchmark_confidence IN ('medium', 'low', 'very_low'))",
    "ALTER TABLE products ADD CONSTRAINT ck_products_default_benchmark_eligible_confidence CHECK (NOT default_benchmark_eligible OR default_benchmark_confidence IS DISTINCT FROM 'very_low')",
    "ALTER TABLE products ADD CONSTRAINT ck_products_default_benchmark_estimate_labeled CHECK (default_benchmark_kind IS DISTINCT FROM 'estimated' OR default_benchmark_confidence IS NOT NULL)",
    "ALTER TABLE products ADD CONSTRAINT ck_products_default_benchmark_kind_valid CHECK (default_benchmark_kind IN ('source_aggregate', 'user_measured', 'estimated', 'derived_statistic'))",
    'ALTER TABLE products ADD CONSTRAINT fk_products_benchmark_target_id_benchmark_targets FOREIGN KEY(benchmark_target_id) REFERENCES benchmark_targets (id) ON DELETE RESTRICT',
    'ALTER TABLE products ADD CONSTRAINT fk_products_default_benchmark_value_id_benchmark_values FOREIGN KEY(default_benchmark_value_id) REFERENCES benchmark_values (id) ON DELETE RESTRICT',
    'CREATE INDEX ix_products_benchmark_target_id ON products (benchmark_target_id)',
    'CREATE INDEX ix_products_category_benchmark_score ON products (category, default_benchmark_score, id)',
)

# Cross-table semantic guards complement the composite foreign keys.
GUARD_DDL = (
    """
CREATE FUNCTION benchmark_value_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE actual_suite uuid; actual_kind text; metric_suite uuid;
BEGIN
    SELECT suite_id, record_kind INTO actual_suite, actual_kind FROM benchmark_runs WHERE id = NEW.run_id;
    SELECT suite_id INTO metric_suite FROM benchmark_metrics WHERE id = NEW.metric_id;
    IF actual_suite IS DISTINCT FROM metric_suite THEN
        RAISE EXCEPTION 'Benchmark metric and run must belong to the same suite' USING ERRCODE = '23514';
    END IF;
    IF (actual_kind = 'model_aggregate' AND NEW.value_kind <> 'source_aggregate')
       OR (actual_kind = 'user_run' AND NEW.value_kind <> 'user_measured')
       OR (actual_kind = 'local_estimate' AND NEW.value_kind <> 'estimated')
       OR (actual_kind = 'derived_aggregate' AND NEW.value_kind <> 'derived_statistic') THEN
        RAISE EXCEPTION 'Benchmark value kind disagrees with its run' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$
""",
    "CREATE TRIGGER benchmark_value_semantics BEFORE INSERT OR UPDATE ON benchmark_values FOR EACH ROW EXECUTE FUNCTION benchmark_value_guard()",
    """
CREATE FUNCTION benchmark_match_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE assigned_target uuid; target_category text; metric_category text;
BEGIN
    SELECT local_target_id INTO assigned_target FROM benchmark_values WHERE id = NEW.value_id;
    IF assigned_target IS NOT NULL AND assigned_target <> NEW.target_id THEN
        RAISE EXCEPTION 'Locally derived value cannot match another target' USING ERRCODE = '23514';
    END IF;
    SELECT category INTO target_category FROM benchmark_targets WHERE id = NEW.target_id;
    SELECT subject_category INTO metric_category FROM benchmark_metrics WHERE id = NEW.metric_id;
    IF metric_category NOT IN ('Device', 'System') AND target_category IS DISTINCT FROM metric_category THEN
        RAISE EXCEPTION 'Benchmark target and metric categories disagree' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$
""",
    "CREATE TRIGGER benchmark_match_semantics BEFORE INSERT OR UPDATE ON benchmark_target_matches FOR EACH ROW EXECUTE FUNCTION benchmark_match_guard()",
    """
CREATE FUNCTION benchmark_reference_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE derived benchmark_values%ROWTYPE; reference benchmark_values%ROWTYPE;
BEGIN
    SELECT * INTO derived FROM benchmark_values WHERE id = NEW.derived_value_id;
    SELECT * INTO reference FROM benchmark_values WHERE id = NEW.reference_value_id;
    IF derived.value_kind NOT IN ('estimated', 'derived_statistic')
       OR reference.value_kind NOT IN ('source_aggregate', 'user_measured')
       OR reference.value_status <> 'valid' OR reference.validation_status <> 'passed'
       OR reference.value IS NULL THEN
        RAISE EXCEPTION 'Derived benchmark references require validated real observations' USING ERRCODE = '23514';
    END IF;
    IF NEW.reference_type = 'estimate_anchor' AND
       (derived.value_kind <> 'estimated' OR derived.metric_id <> reference.metric_id OR reference.value <= 0
        OR NEW.reference_target_id IS NULL OR NEW.weight IS NULL OR NEW.spec_factor IS NULL) THEN
        RAISE EXCEPTION 'Estimate anchors must be positive real values of the same metric with correction evidence' USING ERRCODE = '23514';
    END IF;
    IF NEW.reference_type <> 'estimate_anchor' AND derived.value_kind <> 'derived_statistic' THEN
        RAISE EXCEPTION 'Statistic references require a derived statistic' USING ERRCODE = '23514';
    END IF;
    IF NEW.reference_type = 'statistic_sample' AND derived.metric_id <> reference.metric_id THEN
        RAISE EXCEPTION 'Statistic samples must use the same metric' USING ERRCODE = '23514';
    END IF;
    IF NEW.reference_target_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM benchmark_target_matches WHERE target_id = NEW.reference_target_id
            AND value_id = NEW.reference_value_id AND match_status = 'confirmed'
    ) THEN
        RAISE EXCEPTION 'Reference target must have a confirmed match to the reference value' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$
""",
    "CREATE TRIGGER benchmark_reference_semantics BEFORE INSERT OR UPDATE ON benchmark_value_references FOR EACH ROW EXECUTE FUNCTION benchmark_reference_guard()",
    """
CREATE FUNCTION benchmark_selection_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE selected record;
BEGIN
    SELECT m.target_id, m.metric_id, m.match_status, v.value, v.value_status, v.validation_status,
           v.confidence, s.provider, r.validity_status
      INTO selected FROM benchmark_target_matches m JOIN benchmark_values v ON v.id = m.value_id
      JOIN benchmark_runs r ON r.id = v.run_id JOIN benchmark_suites s ON s.id = r.suite_id
      WHERE m.id = NEW.target_match_id;
    IF NEW.is_current AND (selected.match_status IS DISTINCT FROM 'confirmed'
       OR selected.validation_status IS DISTINCT FROM 'passed' OR selected.value_status IS DISTINCT FROM 'valid'
       OR selected.validity_status IS DISTINCT FROM 'valid' OR selected.value IS NULL) THEN
        RAISE EXCEPTION 'Current benchmark selections require confirmed validated observations' USING ERRCODE = '23514';
    END IF;
    IF NEW.usage_role IN ('recommendation_primary', 'recommendation_auxiliary') AND selected.provider IS DISTINCT FROM 'passmark' THEN
        RAISE EXCEPTION 'Only PassMark may be selected for recommendation' USING ERRCODE = '23514';
    END IF;
    IF NEW.recommendation_enabled AND (selected.confidence = 'very_low' OR selected.value <= 0) THEN
        RAISE EXCEPTION 'Very-low-confidence or nonpositive scores cannot enable recommendation' USING ERRCODE = '23514';
    END IF;
    IF NEW.usage_role = 'render_display' AND selected.provider IS DISTINCT FROM 'blender' THEN
        RAISE EXCEPTION 'Render display selections must use Blender' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$
""",
    "CREATE TRIGGER benchmark_selection_semantics BEFORE INSERT OR UPDATE ON benchmark_selections FOR EACH ROW EXECUTE FUNCTION benchmark_selection_guard()",
    """
CREATE FUNCTION product_benchmark_cache_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target_category text;
BEGIN
    IF NEW.benchmark_target_id IS NOT NULL THEN
        SELECT category INTO target_category FROM benchmark_targets WHERE id = NEW.benchmark_target_id;
        IF target_category IS NOT NULL AND target_category <> NEW.category THEN
            RAISE EXCEPTION 'Product and benchmark target categories disagree' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF NEW.default_benchmark_value_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM benchmark_selections s
        JOIN benchmark_target_matches m ON m.id = s.target_match_id
        JOIN benchmark_values v ON v.id = m.value_id
        WHERE s.target_id = NEW.benchmark_target_id AND s.is_current
          AND s.usage_role = 'recommendation_primary' AND m.value_id = NEW.default_benchmark_value_id
          AND v.value IS NOT DISTINCT FROM NEW.default_benchmark_score
          AND v.value_kind IS NOT DISTINCT FROM NEW.default_benchmark_kind
          AND v.confidence IS NOT DISTINCT FROM NEW.default_benchmark_confidence
          AND s.recommendation_enabled = NEW.default_benchmark_eligible
    ) THEN
        RAISE EXCEPTION 'Product benchmark cache must agree with the current primary selection' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END $$
""",
    "CREATE TRIGGER product_benchmark_cache_semantics BEFORE INSERT OR UPDATE OF category, benchmark_target_id, default_benchmark_value_id, default_benchmark_score, default_benchmark_kind, default_benchmark_confidence, default_benchmark_eligible ON products FOR EACH ROW EXECUTE FUNCTION product_benchmark_cache_guard()",
)


def upgrade():
    for statement in TABLE_DDL.values():
        op.execute(statement)
    for statement in INDEX_DDL + PRODUCT_DDL + GUARD_DDL:
        op.execute(statement)


def downgrade():
    # Refuse destructive downgrade, even if only a source result was imported.
    checks = " OR ".join(f"EXISTS (SELECT 1 FROM {name})" for name in TABLE_DDL)
    checks += " OR EXISTS (SELECT 1 FROM products WHERE benchmark_target_id IS NOT NULL OR default_benchmark_value_id IS NOT NULL OR default_benchmark_score IS NOT NULL OR default_benchmark_kind IS NOT NULL OR default_benchmark_confidence IS NOT NULL OR default_benchmark_eligible)"
    op.execute("DO $$ BEGIN IF " + checks + " THEN RAISE EXCEPTION 'Cannot downgrade while benchmark data exists'; END IF; END $$")
    for trigger, table in (
        ("product_benchmark_cache_semantics", "products"),
        ("benchmark_selection_semantics", "benchmark_selections"),
        ("benchmark_reference_semantics", "benchmark_value_references"),
        ("benchmark_match_semantics", "benchmark_target_matches"),
        ("benchmark_value_semantics", "benchmark_values"),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for function in ("product_benchmark_cache_guard", "benchmark_selection_guard", "benchmark_reference_guard", "benchmark_match_guard", "benchmark_value_guard"):
        op.execute(f"DROP FUNCTION {function}()")
    op.drop_index("ix_products_category_benchmark_score", table_name="products")
    op.drop_index("ix_products_benchmark_target_id", table_name="products")
    for name in ("default_benchmark_complete", "default_benchmark_kind_valid", "default_benchmark_confidence_valid", "default_benchmark_estimate_labeled", "default_benchmark_eligible_confidence"):
        op.drop_constraint(op.f(f"ck_products_{name}"), "products", type_="check")
    op.drop_constraint(op.f("fk_products_default_benchmark_value_id_benchmark_values"), "products", type_="foreignkey")
    op.drop_constraint(op.f("fk_products_benchmark_target_id_benchmark_targets"), "products", type_="foreignkey")
    for name in ("default_benchmark_eligible", "default_benchmark_confidence", "default_benchmark_kind", "default_benchmark_score", "default_benchmark_value_id", "benchmark_target_id"):
        op.drop_column("products", name)
    for name in reversed(TABLE_DDL):
        op.drop_table(name)
