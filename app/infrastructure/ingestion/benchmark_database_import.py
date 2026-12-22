"""Atomic, bounded-memory COPY import of the reviewed benchmark staging database."""
from datetime import datetime, timezone
from decimal import Decimal
import json
import time
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from app.infrastructure.db import schema
from app.infrastructure.ingestion.benchmark_common import TABLES

IMPORT_ORDER = ("source_imports", *TABLES)
CACHE_FIELDS = ("benchmark_target_id", "default_benchmark_value_id", "default_benchmark_score",
                "default_benchmark_kind", "default_benchmark_confidence", "default_benchmark_eligible")


def quote(name):
    # Names come exclusively from the fixed application schema and constants.
    return '"' + name.replace('"', '""') + '"'


def batches(iterator, size):
    batch = []
    for row in iterator:
        batch.append(row)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def convert(column, value):
    if value is None:
        return None
    kind = column.type
    if isinstance(kind, sa.UUID):
        return value if isinstance(value, UUID) else UUID(str(value))
    if isinstance(kind, JSONB):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if isinstance(kind, sa.Numeric):
        if isinstance(value, bool):
            raise ValueError(f"Boolean supplied for numeric {column.name}")
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError(f"Non-finite numeric {column.name}")
        return result
    if isinstance(kind, sa.DateTime):
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError(f"Timezone required for {column.name}: {value}")
        return result
    if isinstance(kind, sa.Boolean):
        if not isinstance(value, bool):
            raise ValueError(f"Boolean required for {column.name}")
        return value
    if isinstance(kind, sa.Integer):
        if isinstance(value, bool) or int(value) != value:
            raise ValueError(f"Integer required for {column.name}")
        return int(value)
    if not isinstance(value, str):
        raise ValueError(f"String required for {column.name}: {type(value).__name__}")
    return value


def default_value(column, now):
    if column.server_default is None:
        if not column.nullable:
            raise ValueError(f"Required staging field absent: {column.table.name}.{column.name}")
        return None
    default = str(column.server_default.arg)
    if default == "now()":
        return now
    if default in ("false", "true"):
        return default == "true"
    if isinstance(column.type, JSONB) and default == "'{}'::jsonb":
        return {}
    if isinstance(column.type, sa.String):
        return default
    raise ValueError(f"Unsupported omitted field: {column.table.name}.{column.name}")


def converted_row(row, columns, now):
    unexpected = set(row) - {c.name for c in columns}
    if unexpected:
        raise ValueError(f"Unexpected fields in {columns[0].table.name}: {sorted(unexpected)}")
    return tuple(convert(c, row[c.name] if c.name in row else default_value(c, now)) for c in columns)


async def _import_table(connection, stage, name, batch_size, now):
    table = schema.metadata.tables[name]
    columns = list(table.c)
    column_names = [c.name for c in columns]
    clocks = [c.name for c in columns if c.name in ("created_at", "selected_at")]
    temp = "benchmark_import_" + name
    await connection.execute(f"CREATE TEMP TABLE {quote(temp)} (LIKE {quote(name)} INCLUDING DEFAULTS) ON COMMIT DROP")
    for name_clock in clocks:
        await connection.execute(f"ALTER TABLE {quote(temp)} ADD COLUMN {quote('_explicit_' + name_clock)} boolean NOT NULL")
    names_sql = ",".join(map(quote, column_names))
    compare = []
    for column in columns:
        mismatch = f"d.{quote(column.name)} IS DISTINCT FROM s.{quote(column.name)}"
        compare.append(f"(s.{quote('_explicit_' + column.name)} AND ({mismatch}))" if column.name in clocks else mismatch)
    mismatch_sql = " OR ".join(compare)
    total, inserted, started, next_progress = 0, 0, time.monotonic(), 100000
    for rows in batches(stage.iter_rows(name), batch_size):
        values = [converted_row(row, columns, now) + tuple(clock in row for clock in clocks) for row in rows]
        await connection.copy_records_to_table(temp, records=values, columns=column_names + ["_explicit_" + n for n in clocks])
        result = await connection.execute(f"INSERT INTO {quote(name)} ({names_sql}) SELECT {names_sql} FROM {quote(temp)} ON CONFLICT DO NOTHING")
        inserted += int(result.rsplit(" ", 1)[1])
        bad = await connection.fetchval(
            f"SELECT s.id::text FROM {quote(temp)} s LEFT JOIN {quote(name)} d ON d.id=s.id "
            f"WHERE d.id IS NULL OR ({mismatch_sql}) LIMIT 1")
        if bad is not None:
            raise ValueError(f"Import conflict or stored value mismatch: {name}:{bad}")
        total += len(rows)
        await connection.execute(f"TRUNCATE {quote(temp)}")
        if total >= next_progress:
            print(f"Benchmark import {name}: {total:,} staged, {inserted:,} inserted, {time.monotonic() - started:.1f}s", flush=True)
            next_progress = (total // 100000 + 1) * 100000
    elapsed = time.monotonic() - started
    print(f"Benchmark import {name} complete: {total:,} staged, {inserted:,} inserted, {elapsed:.1f}s", flush=True)
    return {"staged": total, "inserted": inserted, "already_present": total - inserted,
            "elapsed_seconds": round(elapsed, 3), "copy_insert_verify_rows_per_second": round(total / max(elapsed, .001), 1)}


async def _update_cache(connection, stage, batch_size, now):
    temp = "benchmark_import_product_cache"
    names = ("id", *CACHE_FIELDS)
    columns = [schema.products.c[name] for name in names]
    definitions = ",".join(quote(c.name) + " " + c.type.compile(dialect=sa.dialects.postgresql.dialect()) for c in columns)
    await connection.execute(f"CREATE TEMP TABLE {quote(temp)} ({definitions}) ON COMMIT DROP")
    total, changed = 0, 0
    assignments = ",".join(f"{quote(n)}=s.{quote(n)}" for n in CACHE_FIELDS)
    mismatch = " OR ".join(f"d.{quote(n)} IS DISTINCT FROM s.{quote(n)}" for n in CACHE_FIELDS)
    for rows in batches(stage.iter_rows("product_benchmark_cache"), batch_size):
        await connection.copy_records_to_table(temp, records=[converted_row(row, columns, now) for row in rows], columns=names)
        missing = await connection.fetchval(f"SELECT s.id::text FROM {quote(temp)} s LEFT JOIN products d ON d.id=s.id WHERE d.id IS NULL LIMIT 1")
        if missing is not None:
            raise ValueError("Missing destination product: " + missing)
        result = await connection.execute(f"UPDATE products d SET {assignments} FROM {quote(temp)} s WHERE d.id=s.id AND ({mismatch})")
        changed += int(result.rsplit(" ", 1)[1])
        total += len(rows)
        await connection.execute(f"TRUNCATE {quote(temp)}")
    print(f"Benchmark product cache complete: {total:,} staged, {changed:,} updated", flush=True)
    return {"staged": total, "updated": changed, "already_consistent": total - changed}


async def import_stage(connection, stage, *, batch_size=10000):
    """Import one immutable stage atomically; replay never overwrites conflicting data.

    connection is an asyncpg connection using its standard JSON/UUID codecs.
    The caller owns backup, migration, credentials and business-DB authorization.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    started, now = time.monotonic(), datetime.now(timezone.utc)
    result = {"tables": {}}
    async with connection.transaction():
        for name in IMPORT_ORDER:
            result["tables"][name] = await _import_table(connection, stage, name, batch_size, now)
        result["product_cache"] = await _update_cache(connection, stage, batch_size, now)
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    result["total_inserted"] = sum(row["inserted"] for row in result["tables"].values())
    result["copied_rows"] = sum(row["staged"] for row in result["tables"].values())
    return result


async def _assert_zero(connection, name, sql):
    count = await connection.fetchval(sql)
    if count:
        raise ValueError(f"Benchmark verification failed ({name}): {count}")
    return {"name": name, "violations": 0}


async def verify_import(connection, stage, *, batch_size=20000):
    """Verify staged identities, semantic integrity and product cache; return coverage."""
    started, assertions = time.monotonic(), []
    result = {"tables": {}, "assertions": assertions}
    async with connection.transaction():
        await connection.execute("CREATE TEMP TABLE benchmark_verify_expected (kind text NOT NULL, id uuid NOT NULL, PRIMARY KEY(kind,id)) ON COMMIT DROP")
        for name in (*IMPORT_ORDER, "product_benchmark_cache"):
            total = 0
            for rows in batches(stage.iter_rows(name), batch_size):
                await connection.copy_records_to_table("benchmark_verify_expected", records=[(name, UUID(r["id"])) for r in rows], columns=("kind", "id"))
                total += len(rows)
            actual_table = "products" if name == "product_benchmark_cache" else name
            stored = await connection.fetchval(f"SELECT count(*) FROM {quote(actual_table)} d JOIN benchmark_verify_expected e ON e.id=d.id AND e.kind=$1", name)
            if total != stored:
                raise ValueError(f"Staged row count mismatch: {name}: {total} != {stored}")
            result["tables"][name] = {"expected": total, "present": stored}
            print(f"Benchmark verification {name}: {stored:,}/{total:,} expected rows present", flush=True)
        await connection.execute("ANALYZE benchmark_verify_expected")
        assertions.append(await _assert_zero(connection, "metric_run_same_suite", """
            SELECT count(*) FROM benchmark_values v JOIN benchmark_runs r ON r.id=v.run_id
            JOIN benchmark_metrics m ON m.id=v.metric_id
            JOIN benchmark_verify_expected e ON e.id=v.id AND e.kind='benchmark_values'
            WHERE r.suite_id <> m.suite_id"""))
        assertions.append(await _assert_zero(connection, "display_providers_aggregate_runs_only", """
            SELECT count(*) FROM benchmark_runs r
            JOIN benchmark_verify_expected e ON e.id=r.id AND e.kind='benchmark_runs'
            JOIN benchmark_suites suite ON suite.id=r.suite_id
            WHERE suite.provider IN ('3dmark','blender') AND r.record_kind<>'derived_aggregate'"""))
        assertions.append(await _assert_zero(connection, "display_statistics_positive_sample_count_and_target_match", """
            SELECT count(*) FROM benchmark_values v
            JOIN benchmark_verify_expected e ON e.id=v.id AND e.kind='benchmark_values'
            JOIN benchmark_runs r ON r.id=v.run_id JOIN benchmark_suites suite ON suite.id=r.suite_id
            WHERE suite.provider IN ('3dmark','blender') AND (
                v.value_kind<>'derived_statistic' OR v.sample_count IS NULL OR v.sample_count<=0
                OR v.local_target_id IS NULL OR NOT EXISTS (
                    SELECT 1 FROM benchmark_target_matches m
                    WHERE m.value_id=v.id AND m.target_id=v.local_target_id AND m.match_status='confirmed'
                ) OR EXISTS (
                    SELECT 1 FROM benchmark_target_matches m
                    WHERE m.value_id=v.id AND m.match_status='confirmed' AND m.target_id<>v.local_target_id
                )
            )"""))
        assertions.append(await _assert_zero(connection, "display_providers_no_recommendation_selection", """
            SELECT count(*) FROM benchmark_selections s
            JOIN benchmark_verify_expected e ON e.id=s.id AND e.kind='benchmark_selections'
            JOIN benchmark_target_matches m ON m.id=s.target_match_id JOIN benchmark_values v ON v.id=m.value_id
            JOIN benchmark_runs r ON r.id=v.run_id JOIN benchmark_suites suite ON suite.id=r.suite_id
            WHERE suite.provider IN ('3dmark','blender') AND (
                s.recommendation_enabled OR s.usage_role IN ('recommendation_primary','recommendation_auxiliary')
            )"""))
        assertions.append(await _assert_zero(connection, "selection_identity_and_source_policy", """
            SELECT count(*) FROM benchmark_selections s
            JOIN benchmark_verify_expected e ON e.id=s.id AND e.kind='benchmark_selections'
            JOIN benchmark_target_matches m ON m.id=s.target_match_id JOIN benchmark_values v ON v.id=m.value_id
            JOIN benchmark_runs r ON r.id=v.run_id JOIN benchmark_suites p ON p.id=r.suite_id
            WHERE s.target_id <> m.target_id OR s.metric_id <> m.metric_id
              OR s.is_current AND (m.match_status <> 'confirmed' OR v.validation_status <> 'passed' OR v.value_status <> 'valid' OR r.validity_status <> 'valid')
              OR s.usage_role IN ('recommendation_primary','recommendation_auxiliary') AND p.provider <> 'passmark'
              OR s.recommendation_enabled AND (v.value <= 0 OR v.confidence='very_low')
              OR s.usage_role IN ('display','render_display') AND s.recommendation_enabled"""))
        assertions.append(await _assert_zero(connection, "estimate_anchors_real_same_metric", """
            SELECT count(*) FROM benchmark_value_references ref
            JOIN benchmark_verify_expected e ON e.id=ref.id AND e.kind='benchmark_value_references'
            JOIN benchmark_values d ON d.id=ref.derived_value_id JOIN benchmark_values r ON r.id=ref.reference_value_id
            WHERE r.value_kind NOT IN ('source_aggregate','user_measured') OR r.value_status<>'valid'
              OR r.validation_status<>'passed' OR ref.reference_type='estimate_anchor' AND (d.value_kind<>'estimated' OR d.metric_id<>r.metric_id OR r.value<=0)"""))
        assertions.append(await _assert_zero(connection, "product_cache_matches_current_passmark_primary", """
            SELECT count(*) FROM products p JOIN benchmark_verify_expected e ON e.id=p.id AND e.kind='product_benchmark_cache'
            LEFT JOIN benchmark_selections s ON s.target_id=p.benchmark_target_id AND s.is_current AND s.usage_role='recommendation_primary'
            LEFT JOIN benchmark_target_matches m ON m.id=s.target_match_id LEFT JOIN benchmark_values v ON v.id=m.value_id
            LEFT JOIN benchmark_runs r ON r.id=v.run_id LEFT JOIN benchmark_suites suite ON suite.id=r.suite_id
            WHERE v.id IS NULL OR p.default_benchmark_value_id IS DISTINCT FROM v.id
              OR p.default_benchmark_score IS DISTINCT FROM v.value OR p.default_benchmark_kind IS DISTINCT FROM v.value_kind
              OR p.default_benchmark_confidence IS DISTINCT FROM v.confidence
              OR p.default_benchmark_eligible IS DISTINCT FROM s.recommendation_enabled OR suite.provider IS DISTINCT FROM 'passmark'"""))
        assertions.append(await _assert_zero(connection, "v3_experimental_absent", """
            SELECT count(*) FROM benchmark_runs r JOIN benchmark_verify_expected e ON e.id=r.id AND e.kind='benchmark_runs'
            WHERE r.evidence_refs::text LIKE '%20261022-score-optimization%'
               OR r.evidence_refs::text LIKE '%experimental-candidate-estimates%'"""))
        for (path,) in stage.connection.execute("SELECT path FROM inputs"):
            if "20261022-score-optimization" in path or "experimental-candidate-estimates" in path:
                raise ValueError("Experimental v3 input registered in adopted stage: " + path)
        result["provider_records"] = [dict(r) for r in await connection.fetch("""
            SELECT suite.provider, r.validity_status AS run_validity_status,
                   v.value_kind, v.value_status, v.validation_status, count(*) AS metric_rows,
                   count(DISTINCT r.id) AS runs
            FROM benchmark_values v JOIN benchmark_verify_expected e ON e.id=v.id AND e.kind='benchmark_values'
            JOIN benchmark_runs r ON r.id=v.run_id JOIN benchmark_suites suite ON suite.id=r.suite_id
            GROUP BY suite.provider,r.validity_status,v.value_kind,v.value_status,v.validation_status
            ORDER BY suite.provider,r.validity_status,v.value_kind,v.value_status,v.validation_status""")]
        result["coverage"] = [dict(r) for r in await connection.fetch("""
            WITH usable AS (
                SELECT suite.provider, m.target_id,
                    bool_or(v.value_kind IN ('source_aggregate','user_measured')) AS has_real,
                    bool_or(v.value_kind='estimated') AS has_estimate,
                    bool_or(v.value_kind='derived_statistic') AS has_statistic,
                    bool_or(r.validity_status='valid') AS has_valid_run_state,
                    bool_or(r.validity_status='unverified') AS has_unverified_run_state
                FROM benchmark_target_matches m JOIN benchmark_verify_expected e ON e.id=m.id AND e.kind='benchmark_target_matches'
                JOIN benchmark_values v ON v.id=m.value_id JOIN benchmark_runs r ON r.id=v.run_id
                JOIN benchmark_metrics metric ON metric.id=v.metric_id
                JOIN benchmark_suites suite ON suite.id=r.suite_id
                WHERE m.match_status='confirmed' AND v.value_status='valid' AND v.validation_status='passed'
                    AND v.value>0 AND r.validity_status='valid'
                    AND (suite.provider<>'blender' OR metric.metric_role IN ('render','render_time'))
                GROUP BY suite.provider,m.target_id
            ), products_per_target AS (
                SELECT benchmark_target_id, count(*) AS products FROM products WHERE benchmark_target_id IS NOT NULL GROUP BY benchmark_target_id
            ), denominators AS (
                SELECT t.category,t.storage_type,count(*) AS total_targets,sum(COALESCE(p.products,0))::bigint AS total_products
                FROM benchmark_targets t JOIN benchmark_verify_expected e ON e.id=t.id AND e.kind='benchmark_targets'
                LEFT JOIN products_per_target p ON p.benchmark_target_id=t.id GROUP BY t.category,t.storage_type
            )
            SELECT u.provider,t.category,t.storage_type,d.total_targets,d.total_products,
                count(*) AS covered_targets,count(*) FILTER (WHERE u.has_real) AS real_targets,
                count(*) FILTER (WHERE u.has_estimate AND NOT u.has_real) AS estimate_only_targets,
                count(*) FILTER (WHERE u.has_statistic) AS statistic_targets,
                count(*) FILTER (WHERE u.has_valid_run_state) AS valid_run_state_targets,
                count(*) FILTER (WHERE u.has_unverified_run_state AND NOT u.has_valid_run_state) AS unverified_only_targets,
                sum(COALESCE(p.products,0))::bigint AS covered_products,
                sum(CASE WHEN u.has_real THEN COALESCE(p.products,0) ELSE 0 END)::bigint AS real_products,
                sum(CASE WHEN u.has_statistic THEN COALESCE(p.products,0) ELSE 0 END)::bigint AS statistic_products
            FROM usable u JOIN benchmark_targets t ON t.id=u.target_id
            LEFT JOIN products_per_target p ON p.benchmark_target_id=t.id
            JOIN denominators d ON d.category=t.category AND d.storage_type IS NOT DISTINCT FROM t.storage_type
            GROUP BY u.provider,t.category,t.storage_type,d.total_targets,d.total_products
            ORDER BY u.provider,t.category,t.storage_type""")]
        result["three_dmark_suite_coverage"] = [dict(r) for r in await connection.fetch("""
            WITH target_suite AS (
                SELECT DISTINCT m.target_id,suite.suite_code,suite.variant
                FROM benchmark_target_matches m
                JOIN benchmark_verify_expected e ON e.id=m.id AND e.kind='benchmark_target_matches'
                JOIN benchmark_values v ON v.id=m.value_id JOIN benchmark_runs r ON r.id=v.run_id
                JOIN benchmark_suites suite ON suite.id=r.suite_id
                WHERE suite.provider='3dmark' AND m.match_status='confirmed' AND v.value_status='valid'
                  AND v.validation_status='passed' AND v.value>0 AND r.validity_status='valid'
            ), products_per_target AS (
                SELECT benchmark_target_id,count(*) AS products FROM products
                WHERE benchmark_target_id IS NOT NULL GROUP BY benchmark_target_id
            )
            SELECT s.suite_code,s.variant,t.category,t.storage_type,count(*) AS covered_targets,
                   sum(COALESCE(p.products,0))::bigint AS covered_products
            FROM target_suite s JOIN benchmark_targets t ON t.id=s.target_id
            LEFT JOIN products_per_target p ON p.benchmark_target_id=s.target_id
            GROUP BY s.suite_code,s.variant,t.category,t.storage_type
            ORDER BY s.suite_code,s.variant,t.category,t.storage_type""")]
        result["render_coverage"] = [dict(r) for r in await connection.fetch("""
            WITH target_render AS (
                SELECT DISTINCT m.target_id,r.render_backend,r.software_version,r.benchmark_version,
                       metric.metric_code,metric.metric_role
                FROM benchmark_target_matches m
                JOIN benchmark_verify_expected e ON e.id=m.id AND e.kind='benchmark_target_matches'
                JOIN benchmark_values v ON v.id=m.value_id JOIN benchmark_metrics metric ON metric.id=v.metric_id
                JOIN benchmark_runs r ON r.id=v.run_id JOIN benchmark_suites suite ON suite.id=r.suite_id
                WHERE suite.provider='blender' AND metric.metric_role IN ('render','render_time')
                  AND m.match_status='confirmed' AND v.value_status='valid' AND v.validation_status='passed'
                  AND v.value>0 AND r.validity_status='valid'
            ), products_per_target AS (
                SELECT benchmark_target_id,count(*) AS products FROM products
                WHERE benchmark_target_id IS NOT NULL GROUP BY benchmark_target_id
            )
            SELECT t.category,render.render_backend,render.software_version,render.benchmark_version,
                   render.metric_code,render.metric_role,count(*) AS covered_targets,
                   sum(COALESCE(p.products,0))::bigint AS covered_products
            FROM target_render render JOIN benchmark_targets t ON t.id=render.target_id
            LEFT JOIN products_per_target p ON p.benchmark_target_id=render.target_id
            GROUP BY t.category,render.render_backend,render.software_version,render.benchmark_version,
                     render.metric_code,render.metric_role
            ORDER BY t.category,render.render_backend,render.software_version,render.benchmark_version,render.metric_code""")]
        result["product_primary_scores"] = [dict(r) for r in await connection.fetch("""
            SELECT p.category,p.default_benchmark_kind,p.default_benchmark_confidence,p.default_benchmark_eligible,count(*) AS products
            FROM products p JOIN benchmark_verify_expected e ON e.id=p.id AND e.kind='product_benchmark_cache'
            GROUP BY p.category,p.default_benchmark_kind,p.default_benchmark_confidence,p.default_benchmark_eligible
            ORDER BY p.category,p.default_benchmark_kind,p.default_benchmark_confidence""")]
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    result["coverage_definition"] = (
        "Confirmed positive passed metric matches on validity_status=valid runs. "
        "3DMark and Blender contain only local derived aggregates with positive sample counts and confirmed target bindings. "
        "Their run_validity_status=valid indicates successful statistical computation, not individual source-result or UL validation. "
        "Original UL validity and showInvalidResults=false query filtering evidence remain separate in calculation/source metadata; "
        "public-query filtering is not individual UL result validation. "
        "Real denotes source observations; estimate-only excludes targets also having real metrics. "
        "Statistic targets/products count local summaries of real observations, not model estimates. "
        "three_dmark_suite_coverage deduplicates target sets per suite/variant/category across comparison groups without combining score values. "
        "Blender coverage includes only render/render_time metrics; configuration and memory values do not establish render coverage. "
        "render_coverage separately counts targets/products by category, backend, software/benchmark version and metric, without combining score values. "
        "This is display coverage, not suite completion, recommendation eligibility, or exact board/VRAM confirmation."
    )
    return result
