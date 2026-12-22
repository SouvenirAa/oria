"""Consume a trusted preference snapshot without changing hardware facts."""
from app.domain.identity_contracts import STORAGE_TYPES, evaluate_preference, restore_ssd_qualifier, scoped_soft_preferences


def preference_attributes(product, specs):
    # Product brand is not the GPU chip vendor. Never infer either from a name.
    media = specs.get('storage_type')
    return {**specs, 'storage_type': media if media in STORAGE_TYPES else None,
            'product_id': str(product.get('id') or product.get('product_id')),
            'manufacturer_id': str(product['manufacturer_id']) if product.get('manufacturer_id') else None,
            'category': product['category']}


def preference_checks(product, specs, snapshot):
    """Unknown required facts remain confirmations, not passes or exclusions."""
    attributes = preference_attributes(product, specs)
    required, soft = [], []
    for kind, target in (('required', required), ('soft', soft)):
        facts = [restore_ssd_qualifier(f) for f in (snapshot or {}).get(kind, ())
                 if not f.get('target_categories') or product['category'] in f['target_categories']]
        media = attributes['storage_type']
        if media is not None:
            facts = [f for f in facts if (f.get('applicability') or {}).get('storage_type') in (None, media)]
        if kind == 'soft': facts = scoped_soft_preferences(facts)
        for fact in facts:
            scope = (fact.get('applicability') or {}).get('storage_type')
            target.append({'preference_id': str(fact.get('id', '')),
                'revision_id': str(fact.get('revision_id', '')),
                'statement': fact.get('statement', ''),
                'status': 'unknown' if scope and media is None else evaluate_preference(fact, attributes)})
    score = sum(1 if item['status'] == 'satisfied' else -1 if item['status'] == 'violated' else 0 for item in soft)
    return {'required': required, 'soft': soft, 'soft_score': score,
            'excluded': any(item['status'] == 'violated' for item in required)}


def qualify_preference_rows(rows, snapshot):
    """Apply all required facts before any lexical/dense Top-K truncation."""
    if not snapshot:
        return rows
    qualified = []
    for row in rows:
        checks = preference_checks(row, row.get('specs', {}), snapshot)
        if checks['excluded']:
            continue
        pending = [v for v in checks['required'] if v['status'] == 'unknown']
        qualified.append({**row, 'preference_checks': checks,
            'tier_eligibility': 'conditional_reference' if pending else row.get('tier_eligibility', 'verified')})
    return qualified
