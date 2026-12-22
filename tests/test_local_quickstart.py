"""Contracts for the disposable, offline bootstrap, independent of the developer's .env."""
import hashlib
import json

import pytest

from app.config import Settings
from app.infrastructure.db.schema import SPEC_TABLES
from scripts.demo.catalog import HERE
from scripts.demo.seed import demo_url


def offline():
    return Settings(runtime_environment='integration', deployment_id='oria-demo',
                    database_url='postgresql+asyncpg://oria_demo@postgres:5432/oria_demo',
                    worker_model_calls_enabled=False, agent_allow_model_calls=False,
                    routing_allow_model_calls=False, retrieval_allow_model_calls=False)


def test_only_demo_target_is_accepted():
    assert demo_url(offline()).database == 'oria_demo'
    for change in [
        {'runtime_environment': 'production'}, {'deployment_id': 'oria-integration'},
        {'database_url': 'postgresql+asyncpg://oria_demo@postgres/oria_integration'},
        {'database_url': 'postgresql+asyncpg://oria_demo@127.0.0.1/oria_demo'},
        {'database_url': 'postgresql+asyncpg://oria@postgres/oria_demo'},
        {'worker_model_calls_enabled': True}, {'agent_allow_model_calls': True},
        {'routing_allow_model_calls': True}, {'retrieval_allow_model_calls': True},
    ]:
        with pytest.raises(RuntimeError, match='offline'):
            demo_url(Settings.model_validate(offline().model_dump() | change))


def test_demo_products_support_readme_swap():
    catalog = json.loads((HERE / 'catalog.json').read_text(encoding='utf-8'))
    parts = catalog['parts']
    assert len({p['product']['id'] for p in parts}) == len(parts) == 56
    assert {p['product']['category'] for p in parts} == set(SPEC_TABLES) - {'CaseFan'}
    gpus = [p['spec'] for p in parts if p['product']['category'] == 'GPU']
    assert len(gpus) == 9 and all(g['chipset'].startswith('GeForce RTX 50') for g in gpus)
    by_name = {p['product']['name']: p['spec'] for p in parts}

    def spec(name):
        result, = [v for k, v in by_name.items() if name in k]
        return result

    assert (spec('Inno3D Twin X2 OC')['length_mm'] <= spec('AX61 ELITE')['max_gpu_length_mm']
            < spec('AMP Extreme INFINITY')['length_mm'] <= spec('FRAME 4000D')['max_gpu_length_mm'])
    assert min(g['length_mm'] for g in gpus if g['vram_gb'] >= 16) > spec('AX61 ELITE')['max_gpu_length_mm']


def test_demo_prices_match_source_records():
    parts = json.loads((HERE / 'catalog.json').read_text(encoding='utf-8'))['parts']
    assert len({p['reference_price']['id'] for p in parts}) == len(parts)
    for entry in parts:
        price = entry['reference_price']
        source = price['evidence']['source_record']
        assert source['product_id'] == entry['product']['id']
        assert price['currency'] == 'CNY' and price['reference_price_minor'] > 0
        if 'currency' in source:
            assert source['currency'] == price['currency']
        for field in ('reference_price_minor', 'source', 'source_url', 'source_name', 'match_kind'):
            assert price[field] == source[field]


def test_demo_images_are_local_and_intact():
    catalog = json.loads((HERE / 'catalog.json').read_text(encoding='utf-8'))
    assert {p['product']['main_image_asset_id'] for p in catalog['parts']} == {a['id'] for a in catalog['media']}
    for asset in catalog['media']:
        data = (HERE / 'images' / (asset['sha256'] + '.jpg')).read_bytes()
        assert len(data) == asset['byte_size']
        assert hashlib.sha256(data).hexdigest() == asset['sha256']
