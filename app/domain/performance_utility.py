"""Fixed, comparable PassMark reference indices; no FPS or workload-time prediction.

Only server-side M1 qualified projections enter this module. Raw catalog caches,
auxiliary benchmarks and per-candidate weight redistribution are not substitutes.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import MappingProxyType


POLICY_VERSION = 'm4-passmark-reference-20261101-v1'
FORMAL_V2_CALIBRATION = 'family-separated-oof-confidence-v2'


@dataclass(frozen=True)
class PerformancePolicy:
    policy_id: str
    category: str
    required_metrics: tuple[str, ...]
    anchors: tuple[Decimal, ...]
    weights: tuple[Decimal, ...]
    storage_type: str | None = None
    fallback_policy_id: str | None = None


# These anchors define an engineering comparison scale, not population averages
# or learned optimums. CPU dual-metric use is explicit, never silently selected.
POLICIES = MappingProxyType({
    'cpu_mark': PerformancePolicy('cpu_mark', 'CPU', ('cpu_mark',), (Decimal(25000),), (Decimal(1),)),
    'cpu_single': PerformancePolicy('cpu_single', 'CPU', ('single_thread_rating',), (Decimal(3000),), (Decimal(1),)),
    'cpu_dual': PerformancePolicy('cpu_dual', 'CPU', ('cpu_mark', 'single_thread_rating'),
        (Decimal(25000), Decimal(3000)), (Decimal('.5'), Decimal('.5')), fallback_policy_id='cpu_mark'),
    'gpu_graphics': PerformancePolicy('gpu_graphics', 'GPU', ('g3d_mark',), (Decimal(20000),), (Decimal(1),)),
    'ssd_response': PerformancePolicy('ssd_response', 'Storage', ('disk_mark',), (Decimal(20000),), (Decimal(1),), 'SSD'),
    'hdd_response': PerformancePolicy('hdd_response', 'Storage', ('disk_mark',), (Decimal(2000),), (Decimal(1),), 'HDD'),
})


def _mapping(value):
    if hasattr(value, 'model_dump'):
        return value.model_dump()
    return value


def _number(value):
    if value is None or isinstance(value, bool): return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number > 0 else None
    except (InvalidOperation, ValueError, TypeError): return None


def _metric(row):
    """Defence in depth; eligibility/provenance are established by M1, not callers."""
    row = _mapping(row)
    if not isinstance(row, dict): return None
    if (row.get('provider') != 'passmark' or row.get('recommendation_eligible') is not True
            or row.get('is_current_selection') is not True or row.get('selection_id') is None
            or row.get('identity_status') not in {'confirmed', 'confirmed_reference'}
            or row.get('single_device_status') == 'multiple_devices'
            or row.get('direction') != 'higher_better'
            or row.get('value_status') != 'valid' or not row.get('comparison_group_id')):
        return None
    value = _number(row.get('value'))
    if value is None: return None
    if row.get('is_estimated'):
        if (row.get('confidence') not in {'medium', 'low'}
                or row.get('calibration_version') != FORMAL_V2_CALIBRATION
                or not row.get('references')
                or any(r.get('anchor_value_kind') == 'estimated' for r in row['references'])
                or 'not_formal_v2_estimate' in row.get('limitations', [])):
            return None
    return row


def _policy(category, policy_id, storage_type):
    if policy_id is None:
        policy_id = {'CPU': 'cpu_mark', 'GPU': 'gpu_graphics'}.get(category)
        if category == 'Storage': policy_id = {'SSD':'ssd_response', 'HDD':'hdd_response'}.get(storage_type)
    if policy_id is None: return None
    if policy_id not in POLICIES: raise ValueError('Unknown performance policy')
    policy = POLICIES[policy_id]
    if policy.category != category or policy.storage_type and storage_type != policy.storage_type:
        raise ValueError('Policy category or storage medium does not match')
    return policy


def evaluate_performance(performance, category, policy_id=None, storage_type=None):
    """Return normalized components and qualification without mutating projections."""
    policy = _policy(category, policy_id, storage_type)
    base = {'policy_version': POLICY_VERSION, 'policy_id': policy.policy_id if policy else None,
        'status': 'not_applicable' if category not in {'CPU','GPU','Storage'} else 'not_comparable',
        'utility': None, 'components': [], 'missing_metrics': [],
        'hard_threshold_evidence': False,
        'interpretation': 'reference_satisfaction_not_fps_or_measured_workload'}
    if policy is None:
        if category == 'Storage': base['missing_metrics'] = ['storage_type']
        return base
    projection = _mapping(performance) or {}
    rows = [_mapping(r) for r in projection.get('metrics', [])]
    for code, anchor, weight in zip(policy.required_metrics, policy.anchors, policy.weights):
        candidates = [r for r in rows if isinstance(r, dict) and r.get('metric_code') == code and _metric(r)]
        # Duplicate selected rows are an identity inconsistency, never pick higher.
        if len(candidates) != 1:
            base['missing_metrics'].append(code)
            continue
        row = candidates[0];value = _number(row['value']);index = Decimal(100) * value / anchor
        fit = min(index / Decimal(100), Decimal(1))
        base['components'].append({'metric_code': code, 'value_id': row['value_id'],
            'comparison_group_id': row['comparison_group_id'], 'raw_value': value,
            'anchor_value': anchor, 'index': index, 'target_index': Decimal(100),
            'fit': fit, 'weight': weight, 'contribution': fit * weight,
            'is_estimated': bool(row.get('is_estimated')), 'confidence': row.get('confidence'),
            'identity_scope': row.get('identity_scope'),
            'reference_targets': row.get('references', []),
            'hard_threshold_evidence': row.get('hard_threshold_evidence') is True
                and not row.get('is_estimated') and row.get('identity_status') == 'confirmed'
                and row.get('single_device_status') == 'single_confirmed'
                and row.get('identity_scope') != 'approved_storage_model_proxy'})
    if base['missing_metrics']: return base
    base['status'] = 'comparable'
    base['utility'] = sum(c['contribution'] for c in base['components'])
    base['hard_threshold_evidence'] = all(c['hard_threshold_evidence'] for c in base['components'])
    return base


def compare_performance(candidates, category, policy_id=None, storage_type=None):
    """One policy for the entire comparison; never rescale by candidate max.

    Missing metrics can trigger the explicitly published common fallback, while
    version/group mismatches stay incomparable and never silently convert units.
    """
    policy = _policy(category, policy_id, storage_type)
    results = {str(key): evaluate_performance(value, category, policy_id, storage_type)
               for key, value in candidates.items()}
    requested_id = policy.policy_id if policy else None
    fallback = None
    if policy and policy.fallback_policy_id and any(r['missing_metrics'] for r in results.values()):
        fallback = 'required_metric_missing_common_fallback'
        policy = POLICIES[policy.fallback_policy_id]
        results = {str(key): evaluate_performance(value, category, policy.policy_id, storage_type)
                   for key, value in candidates.items()}
    groups = {}
    for r in results.values():
        for component in r['components']:
            groups.setdefault(component['metric_code'], set()).add(component['comparison_group_id'])
    conflicts = sorted(code for code, values in groups.items() if len(values) > 1)
    if conflicts:
        for r in results.values():
            r.update(status='not_comparable', utility=None, hard_threshold_evidence=False)
            r['comparison_group_conflicts'] = conflicts
    ranking = sorted((key for key, r in results.items() if r['utility'] is not None),
                     key=lambda key: (-results[key]['utility'], key))
    return {'policy_version': POLICY_VERSION, 'requested_policy_id': requested_id,
        'policy_id': policy.policy_id if policy else None, 'fallback_reason': fallback,
        'comparison_group_conflicts': conflicts, 'results': results, 'ranking': ranking,
        'hard_constraints_evaluated': False}
