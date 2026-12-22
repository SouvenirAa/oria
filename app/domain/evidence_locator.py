"""Bound model context without changing the authoritative source locator."""
import hashlib
import json


def model_locator_text(chunk_id, locator):
    encoded=json.dumps(locator,ensure_ascii=False,sort_keys=True,allow_nan=False)
    if len(encoded)<=4000:return encoded
    # Large locators contain full-page region inventories. The exact chunk
    # endpoint resolves the complete object; do not slice coordinates or rows.
    regions=locator.get('source_regions') if isinstance(locator,dict) else None
    return json.dumps({'full_locator_ref':f'knowledge_chunk:{chunk_id}/locator',
        'locator_sha256':hashlib.sha256(encoded.encode()).hexdigest(),
        'source_region_count':len(regions) if isinstance(regions,list) else None},
        ensure_ascii=False,sort_keys=True)
