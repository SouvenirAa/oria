"""Offline selection of dataset-v1 products and their original reference quotes."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa

from app.infrastructure.db.schema import SPEC_TABLES, metadata
from scripts.m7.seed import add

HERE = Path(__file__).resolve().parent


async def load_catalog(c):
    """Install one snapshot atomically. Keep old product IDs for historical builds."""
    prices = metadata.tables['product_reference_prices']
    products = metadata.tables['products']
    catalog = json.loads((HERE / 'catalog.json').read_text(encoding='utf-8'))
    quote_ids = [entry['reference_price']['id'] for entry in catalog['parts']]
    installed = await c.scalar(sa.select(sa.func.count(prices.c.id)).where(prices.c.id.in_(quote_ids)))
    if installed == len(quote_ids):
        return False
    if installed:
        raise RuntimeError('Incomplete demo reference prices. Refusing to mix catalogs.')

    for brand in catalog['manufacturers']:
        await add(c, 'manufacturers', **brand)

    target = HERE.parents[1] / 'data/media/demo'
    target.mkdir(parents=True, exist_ok=True)
    for asset in catalog['media']:
        filename = asset['sha256'] + '.jpg'
        raw = (HERE / 'images' / filename).read_bytes()
        if hashlib.sha256(raw).hexdigest() != asset['sha256']:
            raise ValueError(f'Demo image checksum mismatch: {filename}')
        (target / filename).write_bytes(raw)
        await add(c, 'media_assets', file_key='data/media/demo/' + filename, **asset)

    for entry in catalog['parts']:
        product, specs = entry['product'], entry['spec']
        pid = product['id']
        price = entry['reference_price']
        price['captured_at'] = datetime.fromisoformat(price['captured_at'])
        await add(c, 'products', **product, default_price_minor=price['reference_price_minor'],
                  default_price_currency=price['currency'], default_price_kind='observed_reference')
        await c.execute(prices.insert().values(product_id=pid, **price))
        await add(c, SPEC_TABLES[product['category']].name, product_id=pid, **specs)
        for identifier in entry['identifiers']:
            await add(c, 'product_identifiers', product_id=pid, **identifier)
        await add(c, 'product_images', product_id=pid, asset_id=product['main_image_asset_id'],
                  role='main', sort_order=1, **entry['image'])

    estimates = metadata.tables['product_price_estimates']
    legacy = sa.select(estimates.c.product_id).where(estimates.c.method_version == 'demo-v1')
    await c.execute(products.update().where(products.c.id.in_(legacy)).values(status='inactive'))
    return True
