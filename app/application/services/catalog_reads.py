"""M1 use cases keep each aggregate within one repository snapshot."""
from datetime import datetime, timezone
from uuid import UUID

from app.domain.read_contracts import ReadError, READ_POLICY_VERSION
from app.application.services.read_projections import project_media, project_performance, project_price
from app.application.ports.catalog_reads import CatalogReads
from app.domain.read_projections import PriceRead


class CatalogReadService:
    def __init__(self, repository: CatalogReads):
        self.repository = repository

    async def ready(self):
        async with self.repository.snapshot() as session:
            components = await session.readiness()
            return {"status": "ready", "phase": "M1", "scope": "public_catalog_read_only",
                    "components": components, "snapshot": session.snapshot_info, "policy_version": READ_POLICY_VERSION}

    async def list_products(self, **filters):
        async with self.repository.snapshot() as session:
            page = await session.list_products(**filters)
            # Cached summaries do not bypass authoritative adoption checks.
            bundles = await session.read_products([item["id"] for item in page["items"]])
            prices={}
            for bundle in bundles:
                prices[bundle.product['id']]=project_price(bundle)
                project_media(bundle)
                project_performance(bundle)
            page['items']=[dict(item,default_price_minor=prices[item['id']].amount_minor,
                default_price_kind=prices[item['id']].price_kind,default_price_currency=prices[item['id']].currency)
                for item in page['items'] if item['id'] in prices and (filters.get('max_price_minor') is None or
                    prices[item['id']].amount_minor is not None and prices[item['id']].amount_minor<=filters['max_price_minor'])]
            page["scope"] = "validated_reference_catalog_not_compatibility_or_current_purchase"
            return page

    async def resolve(self, query, **scope):
        async with self.repository.snapshot() as session:
            return await session.resolve(query, **scope)

    async def historical_product(self, user_id, version_id, product_id, *, asset_id=None):
        async with self.repository.snapshot() as session:
            frozen, bundle = await session.read_historical_product(user_id, version_id, product_id)
            media = project_media(bundle, historical_read=True)
            if asset_id is not None:
                image = next((image for image in media.images if image.asset_id == asset_id), None)
                if image is None:
                    from app.domain.state_contracts import StateError
                    raise StateError('NOT_FOUND', '资源不存在', 404)
                return image
            try:
                price = project_price(bundle, pricing_mode='reference', now=datetime.now(timezone.utc), historical_read=True)
            except ReadError as error:
                if (error.code != 'DATA_INCONSISTENCY'
                        or error.details.get('reason') != 'ambiguous_price_adoption'
                        or error.details.get('price_kind') != 'observed_reference'):
                    raise
                price = PriceRead(product_id=product_id, status='needs_verification', pricing_mode='reference',
                    limitations=['current_reference_price_unavailable_in_historical_context'],
                    evidence={'unavailability_reason': 'ambiguous_price_adoption'})
            performance = project_performance(bundle, historical_read=True)
            current = {'product': bundle.product, 'specs': bundle.specs,
                'identifiers': bundle.identifiers, 'sources': bundle.sources,
                'price': price, 'media': media, 'performance': performance,
                'qualification': {'catalog': 'historical_read_only', 'price': price.status,
                    'performance': performance.status, 'compatibility': 'needs_verification',
                    'limitations': ['current_catalog_does_not_replace_frozen_build_values']},
                'snapshot': bundle.snapshot, 'policy_version': READ_POLICY_VERSION}
            return {'scope': 'historical_version_context', 'build_version_id': version_id,
                    'frozen_item': frozen, 'current_catalog': current}

    async def product(self, product_id: UUID, *, pricing_mode="reference", component=None):
        if not isinstance(product_id, UUID):
            raise ReadError("INVALID_ARGUMENT", "product_id必须为内部UUID")
        if pricing_mode not in ("reference", "current_purchase"):
            raise ReadError("INVALID_ARGUMENT", "不支持的价格模式")
        async with self.repository.snapshot() as session:
            bundle = await session.read_product(product_id)
            if bundle.product["status"] != "catalogued":
                raise ReadError("PRODUCT_INACTIVE", "商品已停用，不具备当前候选资格", product_id=str(product_id))
            if component == "price":
                return project_price(bundle, pricing_mode=pricing_mode, now=datetime.now(timezone.utc))
            if component == "media":
                return project_media(bundle)
            if component == "performance":
                return project_performance(bundle)
            if component is not None:
                raise ReadError("INVALID_ARGUMENT", "不支持的读取类型")
            price = project_price(bundle, pricing_mode=pricing_mode, now=datetime.now(timezone.utc))
            media = project_media(bundle)
            performance = project_performance(bundle)
            reference=price if pricing_mode=='reference' else project_price(bundle)
            public_product=dict(bundle.product,default_price_minor=reference.amount_minor,
                default_price_kind=reference.price_kind,default_price_currency=reference.currency)
            return {"product": public_product, "specs": bundle.specs, "identifiers": bundle.identifiers,
                    "sources": bundle.sources, "price": price, "media": media, "performance": performance,
                    "qualification": {"catalog": "eligible", "price": price.status,
                        "performance": performance.status, "compatibility": "needs_verification",
                        "limitations": ["M1不执行整机兼容、供电或用途效用计算；由M3—M5另行核验"]},
                    "snapshot": bundle.snapshot, "policy_version": READ_POLICY_VERSION}
