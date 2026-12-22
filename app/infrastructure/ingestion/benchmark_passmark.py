"""Preserve public PassMark observations and import only adopted v2 estimates."""
from collections import Counter, defaultdict
from pathlib import Path
import re

from app.infrastructure.ingestion.benchmark_common import positive, records, stable_id


def prepare_passmark(root, stage):
    root = Path(root)
    original = root / 'data/benchmarks/passmark/20261022-estimates'
    current = root / 'data/benchmarks/passmark/20261022-confidence-calibration'
    observations = original / 'inputs/all-aggregate-observations.jsonl'
    prepared = current / 'records/prepared-metric-values.jsonl'
    for path in (observations, prepared, current / 'records/product-score-mapping.jsonl'):
        stage.register_input(path)
    aliases = defaultdict(list)
    for key, row in stage.targets_by_key.items():
        category = row['category'] if row['category'] in ('CPU', 'GPU') else 'Storage'
        for source_id in row['selected_source_ids']:
            aliases[(category, str(source_id))].append(key)
    suites = {c: stage.suite('passmark', 'performancetest_' + c.lower(), 'public_aggregate',
                            'PassMark ' + c, c) for c in ('CPU', 'GPU', 'Storage')}
    observation_values, metric_ids, counts = {}, {}, Counter()
    for _, entry in records(observations):
        obs = entry['original_observation']
        category = {'cpu': 'CPU', 'gpu': 'GPU', 'storage': 'Storage'}[entry['hardware_category']]
        code, source_id = obs['metric_key'], str(obs['source_model_id'])
        metric_id = stage.metric(suites[category], code, obs.get('metric_name') or code.replace('_', ' '),
                                  obs.get('unit'), 'higher_better', category,
                                  'primary_score' if code in ('cpu_mark', 'g3d_mark', 'disk_mark') else 'subtest')
        metric_ids[(category, code)] = metric_id
        oid = entry['normalized_observation_id']
        version = obs.get('benchmark_version')
        provenance = entry['provenance']
        run_id = stage.run('passmark', 'observation:' + oid, suite_id=suites[category], record_kind='model_aggregate',
                           result_namespace='model_aggregate', external_result_id=oid,
                           benchmark_version=str(version) if version is not None else None,
                           software_version=None,
                           comparison_group=f'passmark:{category}:{version or "snapshot-unspecified"}',
                           source_url=provenance.get('url'), retrieved_at=provenance.get('time'),
                           configuration={'measurement_scope': obs.get('measurement_scope'), 'cpu_count': obs.get('cpu_count')},
                           validity_status='valid' if positive(obs.get('value')) else 'unverified',
                           detail_state='complete', evidence_refs=[provenance],
                           source_metadata={'original_observation': obs, 'normalized_observation_id': oid,
                                            'version_not_inferred': True})
        value = obs.get('value')
        valid = positive(value)
        status = 'na' if obs.get('availability') == 'source_explicit_NA' else 'valid' if valid else 'missing' if value is None else 'invalid'
        value_id = stage.value(run_id, metric_id, category + ':' + source_id,
                               source_model_id=source_id, source_model_name=obs.get('source_name'),
                               value=value, original_unit=obs.get('unit'), raw_value_text=str(obs.get('source_value_raw', value)),
                               value_status=status, value_kind='source_aggregate',
                               validation_status='passed' if valid else 'pending' if value is None else 'quarantined',
                               calculation_metadata={'normalized_observation_id': oid,
                                                     'source_version_not_explicit': version is None})
        observation_values[oid] = value_id
        for key in aliases[(category, source_id)]:
            target = stage.targets_by_key[key]
            cpu_count = obs.get('cpu_count')
            multi_cpu = category == 'CPU' and (
                (cpu_count is not None and str(cpu_count) not in ('1', '1.0'))
                or 'multi_cpu' in str(obs.get('measurement_scope', '')).lower()
                or re.search(r'\[[2-9]\d*[- ]CPU\]', str(obs.get('source_name', '')), re.I) is not None)
            stage.match('passmark', key, value_id, metric_id, target['identity_scope'],
                         match_status='confirmed' if valid and not multi_cpu else 'rejected',
                         match_method='frozen_verified_source_ID_mapping',
                         match_evidence={'source_model_id': source_id, 'identity_cautions': target['identity_cautions'],
                                         'measurement_scope': obs.get('measurement_scope')},
                         rejection_reason=None if valid and not multi_cpu else 'invalid_or_multiple_CPU_measurement')
        counts['observations'] += 1
    for _, row in records(prepared):
        key, code = row['target_id'], row['metric_key']
        category = row['category'] if row['category'] in ('CPU', 'GPU') else 'Storage'
        metric_id = metric_ids[(category, code)]
        if row['is_estimated']:
            run_id = stage.run('passmark', 'adopted-v2-estimate:' + row['prepared_record_id'],
                               suite_id=suites[category], record_kind='local_estimate', result_namespace='local_estimate',
                               external_result_id=row['prepared_record_id'], benchmark_version=None,
                               comparison_group=f'passmark:{category}:snapshot-unspecified', validity_status='valid',
                               detail_state='complete', evidence_refs=[{'file': prepared.relative_to(root).as_posix(),
                                                                        'prepared_record_id': row['prepared_record_id']}],
                               configuration={'source': 'adopted_v2_not_v3_experimental'})
            value_id = stage.value(run_id, metric_id, 'target:' + key,
                                   value=row['value'], original_unit=row['unit'], raw_value_text=str(row['value']),
                                   value_kind='estimated', local_target_id=stage.target_id(key),
                                   confidence=row['confidence'], uncertainty_lower=row['uncertainty']['lower'],
                                   uncertainty_upper=row['uncertainty']['upper'], estimator_version=row['model_version'],
                                   calibration_version=row['confidence_version'],
                                   calculation_metadata={k: v for k, v in row.items() if k != 'reference_models'})
            for order, ref in enumerate(row['reference_models'], 1):
                anchor_id = observation_values[ref['observation_id']]
                stage.put('benchmark_value_references', {
                    'id': stable_id('reference', value_id, anchor_id), 'derived_value_id': value_id,
                    'reference_value_id': anchor_id, 'reference_target_id': stage.target_id(ref['target_id']),
                    'reference_type': 'estimate_anchor', 'source_group_key': ref['source_group'],
                    'reference_order': order, 'weight': ref['weight'], 'spec_factor': ref['spec_factor'],
                    'calculation_steps': {'adjustments': ref['adjustments'], 'adjusted_score': ref['adjusted_score'],
                                          'source_provenance': ref['source_provenance']}})
            counts['estimated_core_metrics'] += 1
        else:
            value_id = observation_values[row['normalized_observation_id']]
            counts['observed_selected_core_metrics'] += 1
        match_id = stage.match('passmark', key, value_id, metric_id,
                               'local_spec_estimate' if row['is_estimated'] else stage.targets_by_key[key]['identity_scope'],
                               prepared_record_key=row['prepared_record_id'],
                               match_evidence={'is_estimated': row['is_estimated'], 'current_selection_cohort': row['selection_cohort']})
        primary = code in ('cpu_mark', 'g3d_mark', 'disk_mark')
        enabled = not row['is_estimated'] or row['confidence'] != 'very_low'
        stage.put('benchmark_selections', {'id': stable_id('selection', key, code),
                   'target_id': stage.target_id(key), 'metric_id': metric_id, 'target_match_id': match_id,
                   'usage_role': 'recommendation_primary' if primary else 'recommendation_auxiliary',
                   'recommendation_enabled': enabled, 'is_current': True,
                   'selection_policy': 'adopted_v2_real_first_no_v3', 'policy_version': 'benchmark-import-v1',
                   'selection_reason': 'Preserve reviewed v2 selected value; very-low estimates not eligible for recommendation',
                   'import_id': stage.batch_ids['passmark']})
        if primary:
            for product_id in stage.targets_by_key[key]['product_ids']:
                stage.put('product_benchmark_cache', {'id': product_id, 'benchmark_target_id': stage.target_id(key),
                           'default_benchmark_value_id': value_id, 'default_benchmark_score': row['value'],
                           'default_benchmark_kind': 'estimated' if row['is_estimated'] else 'source_aggregate',
                           'default_benchmark_confidence': row.get('confidence') if row['is_estimated'] else None,
                           'default_benchmark_eligible': enabled})
    assert counts['estimated_core_metrics'] == 1486 and counts['observed_selected_core_metrics'] == 3453
    return {'provider': 'passmark', 'counts': dict(counts), 'v3_experimental_included': False,
            'prepared_core_metrics': 4939, 'prepared_products': 8153}
