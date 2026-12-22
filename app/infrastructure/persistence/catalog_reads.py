"""Snapshot-consistent public catalog reads. No write or model capability."""
import base64
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import unicodedata
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.domain.read_contracts import CATEGORIES, READ_POLICY_VERSION, ProductBundle, ReadError
from app.domain.price_evidence import price_anchor_ids
from app.infrastructure.db import schema as s
from app.infrastructure.persistence.performance_reviews import PerformanceReviewRegistry

ROOT = Path(__file__).resolve().parents[3]
SCHEMA_REVISION = "20261029_0007"
# Model workspace, custom models and shared gateways preserve the catalog read schema.
SUPPORTED_SCHEMA_REVISIONS = frozenset((
    SCHEMA_REVISION, "20261031_0008", "20261101_0009", "20261101_0010",
    "20261104_0011", "20261105_0012", "20261107_0013", "20261108_0014",
    "20261111_0015", "20261111_0016", "20261112_0017",
))
ALIAS_NORMALIZER = "nfkc-casefold-whitespace-v1"
IDENTIFIER_SCHEMES = frozenset(("mpn", "opendb", "opendb_uuid", "ean", "upc", "gtin"))


def normalized_alias(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _canonical(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_canonical(v) for v in value]
    return value


def _sha(value):
    return hashlib.sha256(json.dumps(_canonical(value), ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def cursor_for(last_id, filters):
    value = {"version": 1, "last_id": str(last_id), "filters_sha256": _sha(filters)}
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")


def cursor_id(cursor, filters):
    try:
        if len(cursor) > 1024:
            raise ValueError()
        data = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
        if (not isinstance(data, dict) or set(data) != {"version", "last_id", "filters_sha256"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["last_id"], str) or not isinstance(data["filters_sha256"], str)
                or data["filters_sha256"] != _sha(filters)):
            raise ValueError()
        return UUID(data["last_id"])
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError) as error:
        raise ReadError("INVALID_ARGUMENT", "分页游标无效或与筛选条件不一致") from error


def _prefixed(table, prefix):
    return [column.label(prefix + column.name) for column in table.c]


def images_statement(product_ids):
    i, a = s.product_images, s.media_assets
    assets = [c.label("asset_" + c.name) for c in a.c if c.name != "id"]
    return (sa.select(i, *assets).join(a, a.c.id == i.c.asset_id)
            .where(i.c.product_id.in_(product_ids)).order_by(i.c.product_id, i.c.sort_order))


def sources_statement(product_ids):
    source = s.source_records
    columns = [c for c in source.c if c.name != "raw_jsonb"]
    return (sa.select(*columns, *_prefixed(s.source_imports, "source_import_")).join(
        s.source_imports, s.source_imports.c.id == source.c.import_id)
        .where(source.c.product_id.in_(product_ids)).order_by(source.c.id))


def performance_statement(product_ids):
    p, t = s.products, s.benchmark_targets
    selection, match, value = s.benchmark_selections, s.benchmark_target_matches, s.benchmark_values
    run, metric, suite = s.benchmark_runs, s.benchmark_metrics, s.benchmark_suites
    return (sa.select(p.c.id.label("product_id"), *_prefixed(t, "target_"),
                      *_prefixed(selection, "selection_"), *_prefixed(match, "match_"),
                      *_prefixed(value, "value_"), *_prefixed(run, "run_"),
                      *_prefixed(metric, "metric_"), *_prefixed(suite, "suite_"))
            .select_from(p.join(t, t.c.id == p.c.benchmark_target_id)
                         .join(match, match.c.target_id == t.c.id)
                         .join(value, value.c.id == match.c.value_id)
                         .join(run, run.c.id == value.c.run_id)
                         .join(metric, metric.c.id == value.c.metric_id)
                         .join(suite, suite.c.id == run.c.suite_id)
                         .outerjoin(selection, sa.and_(selection.c.target_match_id == match.c.id,
                                                       selection.c.is_current.is_(True))))
            .where(p.c.id.in_(product_ids))
            .order_by(p.c.id, suite.c.provider, suite.c.suite_code, metric.c.metric_code, selection.c.id))


def references_statement(value_ids):
    reference, value, run = s.benchmark_value_references, s.benchmark_values, s.benchmark_runs
    metric, suite = s.benchmark_metrics, s.benchmark_suites
    return (sa.select(*_prefixed(reference, "reference_"), *_prefixed(value, "anchor_"),
                      *[c.label("anchor_run_" + c.name) for c in run.c if c.name != "id"],
                      *[c.label("anchor_metric_" + c.name) for c in metric.c if c.name != "id"],
                      *_prefixed(suite, "anchor_suite_"))
            .select_from(reference.join(value, value.c.id == reference.c.reference_value_id)
                         .join(run, run.c.id == value.c.run_id)
                         .join(metric, metric.c.id == value.c.metric_id)
                         .join(suite, suite.c.id == run.c.suite_id))
            .where(reference.c.derived_value_id.in_(value_ids))
            .order_by(reference.c.derived_value_id, reference.c.reference_order))


def product_statement():
    return sa.select(s.products, s.manufacturers.c.name.label("manufacturer_name")).outerjoin(
        s.manufacturers, s.manufacturers.c.id == s.products.c.manufacturer_id)


class PublishedDictionary:
    """Immutable manifest membership, cached per release, not a full PG table scan."""
    def __init__(self, root):
        self.root = root.resolve()
        self._cache = {}

    def entries(self, release):
        path = (self.root / release["manifest_uri"]).resolve()
        if not path.is_relative_to(self.root) or not path.is_file():
            raise ReadError("DATA_INCONSISTENCY", "已发布字典工件不可读取")
        stat = path.stat()
        key = (str(release["id"]), release["manifest_sha256"], str(path))
        stamp = (stat.st_size, stat.st_mtime_ns)
        if key in self._cache:
            previous, entries = self._cache[key]
            if stamp != previous:
                if hashlib.sha256(path.read_bytes()).hexdigest() != release["manifest_sha256"]:
                    raise ReadError("DATA_INCONSISTENCY", "已发布字典工件发生变化")
                self._cache[key] = stamp, entries
            return entries
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != release["manifest_sha256"]:
            raise ReadError("DATA_INCONSISTENCY", "已发布字典工件指纹错误")
        try:
            data = json.loads(raw)
            if data["id"] != str(release["id"]) or not isinstance(data["entries"], list):
                raise ValueError()
            entries = {(e["table"], e["id"]): e for e in data["entries"]}
            if len(entries) != len(data["entries"]):
                raise ValueError()
            if any(not isinstance(e["fields"], list) or not e["fields"] or len(e["row_sha256"]) != 64
                   for e in entries.values()):
                raise ValueError()
        except (ValueError, TypeError, KeyError) as error:
            raise ReadError("DATA_INCONSISTENCY", "已发布字典结构或身份不一致") from error
        self._cache[key] = stamp, entries
        return entries

    def contains(self, entries, table, row):
        expected = entries.get((table, str(row["id"])))
        if expected is None:
            return False
        try:
            valid = row["status"] == "approved" and _sha({k: row[k] for k in expected["fields"]}) == expected["row_sha256"]
        except KeyError:
            valid = False
        if not valid:
            raise ReadError("DATA_INCONSISTENCY", "别名审核或内容与已发布字典不一致")
        return True


class PostgresCatalogReads:
    def __init__(self, engine: AsyncEngine, root: Path = ROOT, *, demo_catalog=False):
        self.engine = engine
        self.demo_catalog = demo_catalog
        self.dictionary = PublishedDictionary(root)
        self.performance_reviews = PerformanceReviewRegistry(root)

    @asynccontextmanager
    async def snapshot(self):
        try:
            async with self.engine.connect() as raw:
                connection = await raw.execution_options(isolation_level="REPEATABLE READ")
                async with connection.begin():
                    await connection.execute(sa.text("SET TRANSACTION READ ONLY"))
                    await connection.execute(sa.text("SET LOCAL statement_timeout='15000ms'"))
                    revision = (await connection.execute(sa.text("SELECT version_num FROM alembic_version"))).scalar_one()
                    if revision not in SUPPORTED_SCHEMA_REVISIONS:
                        raise ReadError("UNSUPPORTED_SCHEMA", "目录读服务数据库版本不匹配")
                    snapshot = (await connection.execute(sa.text("SELECT txid_current_snapshot()::text"))).scalar_one()
                    yield CatalogReadSession(connection, self.dictionary, {
                        "schema_revision": revision, "transaction_snapshot": snapshot,
                        "read_policy_version": READ_POLICY_VERSION, "read_only": True,
                    }, self.performance_reviews, demo_catalog=self.demo_catalog)
        except SQLAlchemyError as error:
            raise ReadError("DEPENDENCY_UNAVAILABLE", "目录数据库读取暂不可用") from error


class CatalogReadSession:
    def __init__(self, connection, dictionary, snapshot_info, performance_reviews=None, *, demo_catalog=False):
        self.connection = connection
        self.demo_catalog = demo_catalog
        self.dictionary = dictionary
        self.snapshot_info = snapshot_info
        self.performance_reviews = performance_reviews

    async def _rows(self, statement):
        result = await self.connection.execute(statement)
        return [dict(row) for row in result.mappings()]

    async def read_product(self, product_id):
        bundles = await self.read_products([product_id])
        if not bundles:
            raise ReadError("PRODUCT_NOT_FOUND", "未找到商品", product_id=str(product_id))
        return bundles[0]

    async def read_products(self, product_ids):
        return await self._read_products(product_ids)

    async def read_historical_product(self, user_id, version_id, product_id):
        """Inactive access requires exact owned version membership in this snapshot."""
        tables = s.metadata.tables
        item, version = tables['build_items'], tables['build_versions']
        build, conversation = tables['builds'], tables['conversations']
        rows = await self._rows(sa.select(item).join(version, version.c.id == item.c.build_version_id)
            .join(build, build.c.id == version.c.build_id)
            .join(conversation, conversation.c.id == build.c.conversation_id)
            .where(version.c.id == version_id, version.c.user_id == user_id,
                   build.c.user_id == user_id, conversation.c.user_id == user_id,
                   conversation.c.state != 'deleted', item.c.product_id == product_id)
            .order_by(item.c.position))
        if not rows:
            from app.domain.state_contracts import StateError
            raise StateError('NOT_FOUND', '资源不存在', 404)
        bundles = await self._read_products([product_id], historical=True)
        if not bundles:
            from app.domain.state_contracts import StateError
            raise StateError('NOT_FOUND', '资源不存在', 404)
        return rows[0], bundles[0]

    async def _read_products(self, product_ids, *, historical=False):
        if not product_ids:
            return []
        if len(product_ids) > 1000 or any(not isinstance(i, UUID) for i in product_ids):
            raise ReadError("INVALID_ARGUMENT", "商品批量读取需要最多1000个UUID")
        product_ids = list(dict.fromkeys(product_ids))
        products = await self._rows(product_statement().where(s.products.c.id.in_(product_ids)).order_by(s.products.c.id))
        by_id = {r["id"]: r for r in products}
        inactive = [r for r in products if r["status"] != "catalogued"]
        if inactive and not historical:
            raise ReadError("PRODUCT_INACTIVE", "商品当前未启用", product_ids=[str(r["id"]) for r in inactive])
        fields = defaultdict(lambda: defaultdict(list))
        for table, target in ((s.product_identifiers, "identifiers"), (s.product_reference_prices, "reference_prices"),
                              (s.product_price_estimates, "price_estimates"), (s.offers, "offers")):
            for row in await self._rows(sa.select(table).where(table.c.product_id.in_(product_ids)).order_by(table.c.product_id, table.c.id)):
                fields[row["product_id"]][target].append(row)
        anchors_by_product={pid:set().union(*(price_anchor_ids(row.get('evidence',{}))
            for row in fields[pid]['price_estimates'])) for pid in product_ids}
        anchor_ids=set().union(*anchors_by_product.values())
        if anchor_ids:
            anchor_rows=await self._rows(sa.select(s.product_reference_prices).where(s.product_reference_prices.c.product_id.in_(anchor_ids)))
            for pid,ids in anchors_by_product.items():
                fields[pid]['price_reference_anchors']=[row for row in anchor_rows if row['product_id'] in ids]
        for row in await self._rows(sources_statement(product_ids)):
            fields[row["product_id"]]["sources"].append(row)
        for row in await self._rows(sa.select(s.offers.c.product_id, s.price_observations).join(
                s.offers, s.offers.c.id == s.price_observations.c.offer_id).where(s.offers.c.product_id.in_(product_ids)).order_by(
                    s.price_observations.c.observed_at.desc(), s.price_observations.c.id)):
            fields[row["product_id"]]["observations"].append(row)
        for row in await self._rows(images_statement(product_ids)):
            fields[row["product_id"]]["images"].append(row)
        performance = await self._rows(performance_statement(product_ids))
        for row in performance:
            if self.performance_reviews and row.get("match_match_evidence", {}).get("identity_review"):
                row["_identity_review_verified"] = self.performance_reviews.verify(row, by_id[row["product_id"]])
            fields[row["product_id"]]["performance"].append(row)
        refs = await self._rows(references_statement(list({row["value_id"] for row in performance}))) if performance else []
        references = defaultdict(list)
        for row in refs:
            references[row["reference_derived_value_id"]].append(row)
        for product in products:
            for value_id in dict.fromkeys(row["value_id"] for row in fields[product["id"]]["performance"]):
                fields[product["id"]]["benchmark_references"].extend(references[value_id])
        specs = {}
        for category in sorted({row["category"] for row in products}):
            ids = [row["id"] for row in products if row["category"] == category]
            table = s.SPEC_TABLES[category]
            specs.update({row["product_id"]: row for row in await self._rows(sa.select(table).where(table.c.product_id.in_(ids)))})
        return [ProductBundle(product=by_id[i], specs=specs.get(i), snapshot=dict(self.snapshot_info), **fields[i])
                for i in product_ids if i in by_id]

    async def list_products(self, *, category=None, manufacturer_id=None, max_price_minor=None,
                            memory_type=None, capacity_gb=None, limit=50, cursor=None):
        if category is not None and category not in CATEGORIES:
            raise ReadError("INVALID_ARGUMENT", "不支持的硬件类别")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ReadError("INVALID_ARGUMENT", "分页大小必须为1至100整数")
        if max_price_minor is not None and (type(max_price_minor) is not int or not 0 <= max_price_minor <= 9007199254740991):
            raise ReadError("INVALID_ARGUMENT", "价格上限必须为安全范围内的非负整数分")
        if manufacturer_id is not None and not isinstance(manufacturer_id, UUID):
            raise ReadError("INVALID_ARGUMENT", "厂商ID必须为UUID")
        if memory_type is not None and (not isinstance(memory_type, str) or not memory_type.strip() or len(memory_type) > 64):
            raise ReadError("INVALID_ARGUMENT", "内存类型无效")
        if capacity_gb is not None:
            try:
                if isinstance(capacity_gb, bool):
                    raise ValueError()
                capacity_gb = Decimal(str(capacity_gb))
                if not capacity_gb.is_finite() or capacity_gb <= 0:
                    raise ValueError()
            except (ValueError, ArithmeticError):
                raise ReadError("INVALID_ARGUMENT", "容量必须为有限正数GB")
        filters = {"category": category, "manufacturer_id": manufacturer_id, "max_price_minor": max_price_minor,
                   "memory_type": memory_type, "capacity_gb": capacity_gb}
        p = s.products
        stmt = product_statement().where(p.c.status == "catalogued")
        if category:
            stmt = stmt.where(p.c.category == category)
        if manufacturer_id:
            stmt = stmt.where(p.c.manufacturer_id == manufacturer_id)
        if max_price_minor is not None:
            stmt = stmt.where(p.c.default_price_minor <= max_price_minor)
        if memory_type is not None:
            memory = sa.or_(sa.and_(p.c.category == "RAM", s.ram_specs.c.ram_type == memory_type),
                            sa.and_(p.c.category == "Motherboard", s.motherboard_specs.c.ram_type == memory_type),
                            sa.and_(p.c.category == "GPU", s.gpu_specs.c.memory_type == memory_type),
                            sa.and_(p.c.category == "CPU", s.cpu_specs.c.memory_types.any(memory_type)))
            for table in (s.ram_specs, s.motherboard_specs, s.gpu_specs, s.cpu_specs):
                stmt = stmt.outerjoin(table, table.c.product_id == p.c.id)
            stmt = stmt.where(memory)
        if capacity_gb is not None:
            if memory_type is None:
                stmt = stmt.outerjoin(s.ram_specs, s.ram_specs.c.product_id == p.c.id).outerjoin(s.gpu_specs, s.gpu_specs.c.product_id == p.c.id)
            stmt = stmt.outerjoin(s.storage_specs, s.storage_specs.c.product_id == p.c.id)
            stmt = stmt.where(sa.or_(sa.and_(p.c.category == "RAM", s.ram_specs.c.total_capacity_gb == capacity_gb),
                                    sa.and_(p.c.category == "GPU", s.gpu_specs.c.vram_gb == capacity_gb),
                                    sa.and_(p.c.category == "Storage", s.storage_specs.c.capacity_gb == capacity_gb)))
        if cursor:
            stmt = stmt.where(p.c.id > cursor_id(cursor, filters))
        records = await self._rows(stmt.order_by(p.c.id).limit(limit + 1))
        selected = records[:limit]
        return {"items": selected, "next_cursor": cursor_for(selected[-1]["id"], filters) if len(records) > limit else None,
                "snapshot": dict(self.snapshot_info), "sort": "product_id_asc", "capacity_semantics": "exact_gb",
                "scope": "catalog_structured_attributes_not_compatibility_approval"}

    def _scope(self, statement, category, manufacturer_id):
        if category is not None and category not in CATEGORIES:
            raise ReadError("INVALID_ARGUMENT", "不支持的硬件类别")
        if manufacturer_id is not None and not isinstance(manufacturer_id, UUID):
            raise ReadError("INVALID_ARGUMENT", "厂商ID必须为UUID")
        if category:
            statement = statement.where(s.products.c.category == category)
        if manufacturer_id:
            statement = statement.where(s.products.c.manufacturer_id == manufacturer_id)
        return statement

    async def _published_dictionary(self):
        index = s.knowledge_tables["index_publications"]
        release = s.knowledge_tables["dictionary_releases"]
        records = await self._rows(sa.select(release).join(index, index.c.alias_release_sha256 == release.c.manifest_sha256).where(
            index.c.index_kind == "knowledge", index.c.scope == "public", index.c.state == "active", release.c.status == "published"))
        if len(records) != 1:
            raise ReadError("DATA_INCONSISTENCY", "准确别名解析需要唯一已发布字典")
        row = records[0]
        return row, self.dictionary.entries(row)

    async def readiness(self):
        """Only PG and immutable release metadata readiness, not model/vector liveness."""
        if self.demo_catalog:
            rows = await self._rows(sa.select(s.products.c.category).distinct().where(
                s.products.c.status == "catalogued", s.products.c.default_price_minor > 0))
            if set(CATEGORIES) - {"CaseFan"} - {r["category"] for r in rows}:
                raise ReadError("DEPENDENCY_UNAVAILABLE", "演示目录未完成初始化")
            return {"schema_revision": self.snapshot_info["schema_revision"], "scope": "demo_catalog_only",
                    "knowledge_index_published": False, "vector_service_probed": False,
                    "model_service_probed": False, "read_only": True}
        release, entries = await self._published_dictionary()
        index, policies = s.knowledge_tables["index_publications"], s.knowledge_tables["policy_versions"]
        rows = await self._rows(sa.select(index).where(index.c.index_kind == "knowledge", index.c.scope == "public",
                                                     index.c.state == "active"))
        if len(rows) != 1 or rows[0]["alias_release_sha256"] != release["manifest_sha256"]:
            raise ReadError("DATA_INCONSISTENCY", "知识索引与字典代际不一致")
        index_row = rows[0]
        policy = await self._rows(sa.select(policies).where(policies.c.policy_kind == "retrieval",
            policies.c.version == index_row["rrf_policy_version"], policies.c.state == "active"))
        if len(policy) != 1:
            raise ReadError("DATA_INCONSISTENCY", "知识索引没有同代已发布检索策略")
        for uri, expected in ((policy[0]["content_ref"], policy[0]["content_sha256"]),):
            path = (self.dictionary.root / uri).resolve()
            if (not path.is_relative_to(self.dictionary.root) or not path.is_file()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
                raise ReadError("DATA_INCONSISTENCY", "已发布策略工件不可读或指纹不符")
        if not index_row["validation_report_ref"]:
            raise ReadError("DATA_INCONSISTENCY", "正式索引缺少发布验收报告")
        validation = (self.dictionary.root / index_row["validation_report_ref"]).resolve()
        try:
            if not validation.is_relative_to(self.dictionary.root):
                raise ValueError()
            report = json.loads(validation.read_text(encoding="utf-8"))
            if report.get("passed") is not True or report.get("index_id") != str(index_row["id"]):
                raise ValueError()
        except (OSError, ValueError, TypeError) as error:
            raise ReadError("DATA_INCONSISTENCY", "正式索引验收身份无效") from error
        chunks, docs, evidence = (s.knowledge_tables[n] for n in ("knowledge_chunks", "knowledge_documents", "evidence_records"))
        invalid = (sa.select(sa.func.count()).select_from(chunks.join(docs, docs.c.id == chunks.c.document_id).join(
            evidence, evidence.c.id == docs.c.evidence_id)).where(chunks.c.eligible_for_online.is_(True), sa.or_(
                docs.c.status != "published", evidence.c.status != "verified", evidence.c.visibility != "public",
                evidence.c.user_id.is_not(None), evidence.c.valid_from > sa.func.now(), evidence.c.valid_to <= sa.func.now())))
        if (await self.connection.execute(invalid)).scalar_one():
            raise ReadError("DATA_INCONSISTENCY", "在线知识包含已撤回或不适用的来源")
        return {"schema_revision": self.snapshot_info["schema_revision"], "dictionary_release_id": str(release["id"]),
                "dictionary_manifest_sha256": release["manifest_sha256"], "dictionary_entries": len(entries),
                "knowledge_index_id": str(index_row["id"]), "vector_collection": index_row["vector_collection"],
                "retrieval_policy_version": policy[0]["version"], "scope": "postgres_and_published_metadata_only",
                "vector_service_probed": False, "model_service_probed": False, "read_only": True}

    async def resolve(self, query, *, category=None, manufacturer_id=None, scheme=None):
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise ReadError("INVALID_ARGUMENT", "准确查询必须为1至512字符")
        if scheme is not None and scheme not in IDENTIFIER_SCHEMES:
            raise ReadError("INVALID_ARGUMENT", "不支持的外部标识类型")
        query = query.strip()
        normalized = normalized_alias(query)
        try:
            uid = UUID(query) if scheme is None else None
        except ValueError:
            uid = None
        if uid is not None:
            matches = await self._rows(self._scope(product_statement().where(s.products.c.id == uid), category, manufacturer_id))
            return self._resolution(query, matches, "internal_uuid")
        identifier = s.product_identifiers
        statement = product_statement().join(identifier, identifier.c.product_id == s.products.c.id).where(
            identifier.c.scheme == (scheme or "mpn"), sa.func.lower(sa.func.btrim(identifier.c.value)) == query.casefold())
        matches = await self._rows(self._scope(statement, category, manufacturer_id).distinct().order_by(s.products.c.id))
        if matches or scheme is not None:
            return self._resolution(query, matches, "identifier:" + (scheme or "mpn"))
        if self.demo_catalog:
            # Demo data has no published alias dictionary. Only literal names and models qualify.
            statement = product_statement().where(sa.or_(
                sa.func.lower(s.products.c.name) == query.lower(), sa.func.lower(s.products.c.model) == query.lower()))
            matches = await self._rows(self._scope(statement, category, manufacturer_id).order_by(s.products.c.id))
            return self._resolution(query, matches, "demo_name_or_model")
        release, entries = await self._published_dictionary()
        aliases = s.knowledge_tables["product_aliases"]
        approved = await self._rows(sa.select(aliases).where(aliases.c.normalized_alias == normalized,
            aliases.c.normalizer_version == ALIAS_NORMALIZER))
        ids = {row["product_id"] for row in approved if self.dictionary.contains(entries, "product_aliases", row)}
        matches = await self._rows(self._scope(product_statement().where(s.products.c.id.in_(ids)), category, manufacturer_id).order_by(s.products.c.id)) if ids else []
        if matches:
            result = self._resolution(query, matches, "published_product_alias")
            result["dictionary_release_id"] = str(release["id"])
            return result
        manufacturers = await self._rows(sa.select(s.manufacturers).where(s.manufacturers.c.name_key == normalized))
        brand_aliases = await self._rows(sa.select(s.manufacturer_aliases).where(s.manufacturer_aliases.c.alias_key == normalized))
        brand_ids = {r["manufacturer_id"] for r in brand_aliases if self.dictionary.contains(entries, "manufacturer_aliases", r)}
        if brand_ids:
            manufacturers.extend(await self._rows(sa.select(s.manufacturers).where(s.manufacturers.c.id.in_(brand_ids))))
        if manufacturers:
            unique = {r["id"]: r for r in manufacturers}
            return {"status": "scope_only", "resolution_route": "manufacturer", "query": query, "candidates": [],
                    "manufacturer_candidates": list(unique.values()), "required_disambiguation": ["完整商品型号"],
                    "snapshot": dict(self.snapshot_info)}
        terminology = s.knowledge_tables["search_terminology"]
        terms = await self._rows(sa.select(terminology).where(terminology.c.normalized_term == normalized,
            terminology.c.normalizer_version == ALIAS_NORMALIZER))
        terms = [r for r in terms if self.dictionary.contains(entries, "search_terminology", r)]
        if terms:
            return {"status": "scope_only", "resolution_route": "published_terminology", "query": query,
                    "candidates": [], "concept_candidates": terms, "required_disambiguation": ["准确商品型号"],
                    "snapshot": dict(self.snapshot_info)}
        return self._resolution(query, [], "no_exact_match")

    def _resolution(self, query, matches, route):
        active = [r for r in matches if r["status"] == "catalogued"]
        return {"status": "resolved" if len(active) == 1 else "ambiguous" if active else "not_found",
                "resolution_route": route, "query": query, "candidates": active,
                "excluded_inactive": len(matches) - len(active),
                "required_disambiguation": ["类别", "成品厂商", "完整型号／容量／修订"] if len(active) > 1 else [],
                "snapshot": dict(self.snapshot_info), "similarity_used": False}
