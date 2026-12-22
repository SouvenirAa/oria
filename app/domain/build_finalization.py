"""Independent M5 arithmetic, assembly and M3 checks before immutable saving."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from uuid import UUID, NAMESPACE_URL, uuid5

from app.application.services.hardware_checks import presentation
from app.domain.compatibility import CompatibilityService
from app.domain.hardware_checks import CheckContext, InstalledPart, RuleCheck, aggregate_checks, RULE_VERSION, POWER_POLICY_VERSION
from app.domain.performance_utility import POLICY_VERSION as PERFORMANCE_POLICY_VERSION
from app.domain.optimizer_contracts import CORE_ROLES, SOLVER_POLICY_VERSION, SolverPolicy
from app.domain.power import PowerService
from app.domain.state_contracts import BuildItemDraft, ComponentDraft, EvaluationDraft, MAX_SAFE_MINOR


def _positive(value):
    if value is None or isinstance(value, bool): return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (InvalidOperation, ValueError): return None


def _instance(key): return uuid5(NAMESPACE_URL, 'oria:m5:installation:' + key)


def finalize_build(snapshot, selections):
    """Never trusts a solver total, status or score; only the frozen source pool."""
    req = snapshot.requirement
    candidates = {c.key: c for c in snapshot.candidates}
    selected = {s.key: s for s in selections}
    violations, checks, items, parts = [], [], [], []
    total = 0
    if len(candidates) != len(snapshot.candidates): violations.append('DUPLICATE_CANDIDATE_KEY')
    if len(selected) != len(selections): violations.append('DUPLICATE_SELECTION_KEY')
    if set(selected) - set(candidates): violations.append('UNKNOWN_SELECTION')
    scope = snapshot.replacement_scope
    if scope:
        for key, item in scope.retained.items():
            candidate, selection = candidates.get(key), selected.get(key)
            if (candidate is None or selection is None or candidate.product_id != item['product_id']
                    or candidate.category != item['category'] or candidate.acquisition != item['acquisition']
                    or (candidate.source.get('slot_key') or candidate.source.get('baseline_slot_key')) != item['slot_key']
                    or selection.purchase_quantity != item['purchase_quantity']
                    or selection.installed_quantity != item['installed_quantity']):
                violations.append('REPLACEMENT_SCOPE:' + key)
            components = {child.resource_key: selected[child.key].installed_quantity
                          for child in candidates.values() if child.parent_key == key and child.key in selected
                          and selected[child.key].installed_quantity > 0}
            if components != item['installed_components']:
                violations.append('REPLACEMENT_SCOPE_COMPONENTS:' + key)
    for key, c in candidates.items():
        s = selected.get(key)
        n, q = (s.installed_quantity, s.purchase_quantity) if s else (0, 0)
        if any(type(x) is not int or x < 0 for x in (n, q)):
            violations.append('INVALID_QUANTITY:' + key); continue
        if n > c.max_installed or q > c.max_purchase:
            violations.append('QUANTITY_BOUND:' + key)
        if c.locked_quantity is not None and n != c.locked_quantity:
            violations.append('LOCKED_QUANTITY:' + key)
        baseline = c.source.get('baseline_item')
        if baseline and c.locked_quantity is not None and (q != baseline['purchase_quantity'] or n != baseline['installed_quantity']):
            violations.append('REPLACEMENT_SCOPE:' + key)
        if n == q == 0: continue
        if scope and not scope.permits(c, candidates.get(c.parent_key)):
            violations.append('REPLACEMENT_SCOPE:' + key)
        if c.acquisition == 'included':
            parent = candidates.get(c.parent_key)
            ps = selected.get(c.parent_key)
            if not parent or not ps or parent.acquisition == 'included':
                violations.append('INCLUDED_PARENT:' + key); continue
            package_count = ps.purchase_quantity if parent.acquisition == 'new' else (parent.owned_units // (parent.units_per_package or 1))
            if q or c.supplied_per_parent <= 0 or n > package_count * c.supplied_per_parent:
                violations.append('INCLUDED_SUPPLY:' + key)
            source = c.source
            if not c.resource_key or not (source.get('source_evidence_id') or source.get('source_record_id') and source.get('record_sha256')):
                violations.append('INCLUDED_SOURCE:' + key)
        elif c.acquisition == 'owned':
            if q or n > c.owned_units: violations.append('OWNED_SUPPLY:' + key)
        elif c.acquisition == 'new':
            factor = c.units_per_package
            if type(factor) is not int or factor < 1 or n > q * factor or q == 0:
                violations.append('PURCHASE_SUPPLY:' + key)
            amount = c.unit_price_minor
            price = c.price
            allowed_kinds = {'observed_reference', 'similar_spec_estimate', 'simulated_spec_price'} if req.pricing_mode == 'reference' else {'observed_current_offer'}
            try: UUID(str(price.get('selected_record_id')))
            except (ValueError, TypeError): violations.append('PRICE_IDENTITY:' + key)
            if (type(amount) is not int or not 0 < amount <= MAX_SAFE_MINOR
                    or price.get('amount_minor') != amount or price.get('currency') != req.currency
                    or price.get('price_kind') not in allowed_kinds or price.get('pricing_mode') != req.pricing_mode):
                violations.append('PRICE_SOURCE:' + key)
            else: total += amount * q
            if req.pricing_mode == 'current_purchase' and price.get('status') != 'eligible':
                violations.append('CURRENT_PURCHASE_INELIGIBLE:' + key)
        else: violations.append('ACQUISITION:' + key)
        if n:
            parts.append(InstalledPart(_instance(key), c.product_id, c.category, c.name,
                c.specs, n, 'owned' if c.acquisition == 'owned' else 'new', c.locked_quantity is not None,
                slot_key=c.source.get('slot_key') or c.source.get('baseline_slot_key'), parent_instance_id=_instance(c.parent_key) if c.parent_key else None,
                included_resource_key=c.resource_key, manufacturer_name=c.manufacturer_name))

    counts = Counter()
    for part in parts: counts[part.category] += part.installed_quantity
    for role in CORE_ROLES:
        if counts[role] != 1: violations.append('REQUIRED_ROLE:' + role)
    for role in ('RAM', 'Storage'):
        if counts[role] < 1: violations.append('REQUIRED_ROLE:' + role)
    if counts['GPU'] > 1: violations.append('MULTIPLE_GPU')
    locks = set(req.locked_items) | {o.product_id for o in req.owned_items if o.locked}
    if not locks <= {p.product_id for p in parts}: violations.append('LOCKED_PRODUCT_MISSING')
    owned_limits = {o.product_id: o for o in req.owned_items if o.acquisition == 'owned'}
    used_owned = Counter()
    for c in candidates.values():
        if c.acquisition == 'owned' and selected.get(c.key) and selected[c.key].installed_quantity:
            declared = owned_limits.get(c.product_id)
            used_owned[c.product_id] += selected[c.key].installed_quantity
            if not declared or used_owned[c.product_id] > declared.quantity * (c.units_per_package or 1):
                violations.append('UNDECLARED_OWNED:' + c.key)
    for product_id, declared in owned_limits.items():
        pool = [c for c in candidates.values() if c.product_id == product_id and c.acquisition == 'owned']
        if declared.locked and (not pool or used_owned[product_id] != declared.quantity * (pool[0].units_per_package or 1)):
            violations.append('LOCKED_OWNED_COUNT:' + str(product_id))
    if total > MAX_SAFE_MINOR: violations.append('AMOUNT_OVERFLOW')
    if req.budget_minor is not None and total > req.budget_minor: violations.append('BUDGET_EXCEEDED')

    def condition(rule, status, code, subjects=(), facts=None):
        checks.append(RuleCheck(rule, status, 'blocking' if status == 'fail' else 'verification', code,
            tuple(subjects), facts or {}, rule_version=SOLVER_POLICY_VERSION))

    if req.ram_configuration:
        ram = [part for part in parts if part.category == 'RAM']
        exact = req.ram_configuration
        matches = counts['RAM'] == exact.module_count and all(
            _positive(part.specs.get('module_capacity_gb')) == exact.module_capacity_gb for part in ram)
        condition('required_ram_configuration', 'pass' if matches else 'fail',
            'USER_RAM_CONFIGURATION', (part.product_id for part in ram),
            {'module_count': exact.module_count, 'module_capacity_gb': exact.module_capacity_gb,
                'installed_quantity': counts['RAM']})

    if req.required_storage_type:
        for part in parts:
            if part.category != 'Storage':
                continue
            actual = part.specs.get('storage_type')
            condition('required_storage_type', 'pass' if actual == req.required_storage_type else 'fail',
                'USER_STORAGE_TYPE', (part.product_id,), {'actual': actual, 'required': req.required_storage_type})

    for category, minimum in req.minimum_capacities.items():
        matching = [p for p in parts if p.category == category]
        field = {'RAM': 'module_capacity_gb', 'Storage': 'capacity_gb', 'GPU': 'vram_gb'}.get(category)
        if field is None:
            condition('required_capacity', 'unknown', 'CAPACITY_SEMANTICS_UNDEFINED', facts={'category': category}); continue
        values = [_positive(p.specs.get(field)) for p in matching]
        capacity = None if None in values else sum((v * p.installed_quantity for p, v in zip(matching, values)), Decimal(0))
        condition('required_capacity', 'unknown' if capacity is None else 'pass' if capacity >= minimum else 'fail',
            'USER_CAPACITY_MINIMUM', [p.product_id for p in matching], {'category': category, 'actual': capacity, 'minimum': minimum})
    for p in parts:
        c = next(c for c in candidates.values() if _instance(c.key) == p.instance_id)
        if snapshot.preference_snapshot:
            from app.domain.preference_consumption import preference_checks
            pref = preference_checks({'id':c.product_id,'category':c.category,
                'manufacturer_id':c.manufacturer_id},c.specs,snapshot.preference_snapshot)
            for fact in pref['required']:
                condition('user_preference.'+fact['preference_id'],
                    {'satisfied':'pass','violated':'fail','unknown':'unknown'}[fact['status']],
                    'USER_PREFERENCE_CONDITION',(p.product_id,),
                    {'statement':fact['statement'],'revision_id':fact['revision_id']})
        if c.missing_fields:
            condition('candidate_data', 'unknown', 'CANDIDATE_REQUIRED_FIELDS_MISSING', (p.product_id,),
                {'missing_fields': list(c.missing_fields), 'category': c.category})
        if c.manufacturer_id in req.excluded_brands: condition('brand', 'fail', 'EXCLUDED_BRAND', (p.product_id,))
        if req.required_brands and c.manufacturer_id not in req.required_brands:
            condition('brand', 'unknown' if c.manufacturer_id is None else 'fail', 'REQUIRED_BRAND', (p.product_id,))
        for name, limit in req.size_limits.items():
            qualified = name.replace(':', '.')
            if qualified.startswith(p.category + '.') or '.' not in qualified and qualified in p.specs:
                actual = _positive(p.specs.get(qualified.split('.', 1)[-1]))
                condition('required_size', 'unknown' if actual is None else 'pass' if actual <= limit else 'fail',
                    'USER_SIZE_LIMIT', (p.product_id,), {'field': name, 'limit': limit, 'actual': actual})
    for name in snapshot.diagnostics.get('unsupported_size_limits', []):
        condition('required_size', 'unknown', 'SIZE_SEMANTICS_UNDEFINED', facts={'field': name})
    for feature in req.must_have_features:
        # Only explicit facts can fulfill a hard feature. Unmapped intent stays
        # visible as a confirmation, never silently treated as satisfied.
        values = [p.specs.get('features', {}).get(feature) for p in parts if isinstance(p.specs.get('features'), dict)]
        condition('required_feature', 'pass' if True in values else 'unknown' if not values or None in values else 'fail',
            'USER_FEATURE', facts={'feature': feature})
    if req.target_fps is not None:
        condition('target_fps', 'unknown', 'FRAME_RATE_EVIDENCE_REQUIRED',
            facts={'target_fps': req.target_fps, 'resolution': req.resolution})

    context = CheckContext(tuple(parts), req.model_dump(mode='json'), snapshot.facts,
        fact_generation=snapshot.data_versions.get('rule_fact_generation', snapshot.data_versions.get('fact_generation', 'm5-frozen')),
        options=snapshot.options, requirement_revision_id=snapshot.requirement_revision_id,
        data_versions=snapshot.data_versions)
    compatibility = CompatibilityService().check(context)
    power = PowerService().check(context)
    checks.extend(compatibility); checks.extend(power['checks'])
    known_conflict = any(c.status == 'fail' and c.applicability == 'applicable' for c in checks)
    pending = [c for c in checks if c.status == 'unknown' and c.severity != 'advisory' and c.applicability == 'applicable']
    tier = 'conditional_reference' if pending else 'policy_reference' if any(c.status == 'policy_assumed' for c in checks) else 'verified'

    for key, s in selected.items():
        c = candidates.get(key)
        if c is None or c.acquisition == 'included' or not (s.installed_quantity or s.purchase_quantity): continue
        included, seen = [], set()
        for child in candidates.values():
            if child.parent_key != key: continue
            cs = selected.get(child.key)
            if cs is None or not cs.installed_quantity: continue
            if child.resource_key in seen: violations.append('DUPLICATE_INCLUDED_RESOURCE:' + key); continue
            seen.add(child.resource_key)
            supply = (s.purchase_quantity if c.acquisition == 'new' else c.owned_units // (c.units_per_package or 1)) * child.supplied_per_parent
            resource_type = {'CPUCooler': 'included_cooler', 'PSU': 'included_psu', 'CaseFan': 'fan', 'RAM': 'memory_module'}.get(child.category)
            if resource_type is None: violations.append('INCLUDED_TYPE:' + child.key); continue
            included.append(ComponentDraft(resource_key=child.resource_key, resource_type=resource_type,
                resource_unit='fan' if child.category == 'CaseFan' else 'module' if child.category == 'RAM' else 'piece',
                available_quantity=supply, installed_quantity=cs.installed_quantity,
                source_evidence_id=child.source.get('source_evidence_id'), resource_snapshot=child.source | {'specs': child.specs}))
        source = c.price; kind = source.get('price_kind')
        price_keys = {'reference_price_id': source.get('selected_record_id') if kind == 'observed_reference' else None,
            'price_estimate_id': source.get('selected_record_id') if kind in {'similar_spec_estimate', 'simulated_spec_price'} else None,
            'price_observation_id': source.get('selected_record_id') if kind == 'observed_current_offer' else None}
        if violations: continue  # Do not construct a saveable projection from invalid arithmetic.
        primary = c.performance.get('primary') or {}
        item = BuildItemDraft(position=len(items) + 1, slot_key=c.source.get('slot_key') or c.source.get('baseline_slot_key') or c.category.lower() + ':' + key,
            category=c.category, product_id=c.product_id, purchase_quantity=s.purchase_quantity,
            purchase_unit='kit' if c.category == 'RAM' else 'pack' if c.category == 'CaseFan' else 'piece',
            installed_quantity=s.installed_quantity, installed_unit='module' if c.category == 'RAM' else 'fan' if c.category == 'CaseFan' else 'piece',
            units_per_sales_unit=c.units_per_package, acquisition=c.acquisition, locked=c.product_id in locks,
            unit_price_minor=c.unit_price_minor if c.acquisition == 'new' else None,
            purchase_cost_minor=c.unit_price_minor * s.purchase_quantity if c.acquisition == 'new' else 0,
            price_kind=kind if c.acquisition == 'new' else None, **(price_keys if c.acquisition == 'new' else {}),
            benchmark_value_id=primary.get('value_id'), spec_revision=c.spec_revision,
            fact_snapshot={'candidate_key': key, 'source': c.source, 'performance': c.performance, 'utility': c.utility}, components=included)
        items.append(item.model_dump(mode='json'))
    valid = not violations and not known_conflict
    evaluations, grouped = [], defaultdict(list)
    for check in checks:
        is_power = check in power['checks']
        grouped[('power' if is_power else 'compatibility', check.rule_id)].append(check)
    for (kind, rule), members in grouped.items():
        status = next((s for s in ('fail', 'unknown', 'warning', 'policy_assumed', 'pass') if any(c.status == s for c in members)), 'pass')
        if kind == 'power' and status == 'policy_assumed': status = 'warning'
        severity = next(s for s in ('blocking', 'verification', 'advisory') if any(c.severity == s for c in members))
        evaluations.append(EvaluationDraft(evaluation_kind=kind, rule_id=rule, rule_version=members[0].rule_version,
            status=status, severity=severity,
            applicability='applicable' if any(c.applicability == 'applicable' for c in members) else 'not_applicable',
            result={'checks': [c.as_dict() for c in members]},
            evidence_ids=sorted({e for c in members for e in c.evidence_ids if e is not None}, key=str)).model_dump(mode='json'))
    display = presentation(checks)
    for item in display['confirmation_section']['items']:
        check = next(c for c in checks if c.rule_id == item['condition_id'] and c.subject_ids == item['subject_ids'])
        facts = check.facts
        if check.rule_id.startswith('user_preference.'):
            item['message'] = f"购买前请确认所选商品符合您的要求：{facts.get('statement', '')}。"
        elif check.rule_id == 'required_capacity':
            category = {'RAM': '内存', 'Storage': '存储', 'GPU': '显存'}.get(facts.get('category'), '容量')
            item['message'] = f"请核对实际安装的{category}容量达到{facts.get('minimum')}GB；套装按实际安装条数计算。"
        elif check.rule_id == 'required_feature':
            item['message'] = f"购买前请确认所选配置具备“{facts.get('feature')}”功能，并核对需要的接口或附加配件。"
        elif check.rule_id == 'required_size':
            field = str(facts.get('field', '')).replace(':', '.').split('.')[-1]
            label = {'length_mm': '长度', 'height_mm': '高度', 'radiator_size_mm': '冷排尺寸', 'slot_width': '占用槽宽'}.get(field, '外形尺寸')
            unit = '个槽位' if field == 'slot_width' else 'mm'
            item['message'] = (f"购买前请核对配件{label}不超过{facts['limit']:g}{unit}，并按实际安装方式确认机箱空间。"
                if facts.get('limit') is not None else '购买前请核对配件实际尺寸、机箱空间及所选安装方式是否符合尺寸要求。')
        elif check.rule_id == 'candidate_data':
            missing = ' '.join(facts.get('missing_fields', ()))
            if 'included_cooler' in missing:
                item['message'] = '请确认CPU包装实际附带散热器，其扣具及散热能力适用于所选CPU和运行模式；不适用时需另配散热器。'
            elif 'capacity' in missing:
                item['message'] = '请按准确料号核对单件容量和套装数量，再确认实际安装后的总容量。'
            elif 'memory' in missing or 'ram_' in missing:
                item['message'] = '请按准确料号核对内存代际、条数与主板支持规格。'
        elif check.rule_id.startswith('case_'):
            item['message'] = '购买前请按实际安装方式核对机箱与对应配件的安装尺寸。'
        elif check.rule_id.startswith('storage_'):
            item['message'] = '请确认所选存储设备的协议、可用插槽及共享接口限制。'
        elif check.rule_id == 'cpu_platform':
            item['message'] = '请核对主板芯片组、硬件修订及厂商CPU支持说明是否适用于所选CPU。'
        elif check.rule_id == 'target_fps':
            item['message'] = f"请查看所选硬件在目标游戏、分辨率及画质下的实测表现，确认达到您的{facts['target_fps']}FPS目标；PassMark分数不等于游戏帧率。"
    for check in checks:
        if check.rule_id == 'psu_capacity' and check.status == 'warning' and check.reason_code == 'BELOW_RECOMMENDED_HEADROOM':
            display['confirmation_section']['items'].append({'condition_id': 'psu_headroom',
                'subject_ids': check.subject_ids, 'required_before': 'purchase',
                'message': f"所选电源额定{Decimal(str(check.facts['rating_w'])):f}W，建议选择至少{Decimal(str(check.facts['required_rating_w'])):f}W的型号，以预留运行余量。"})
    combined = {}
    for item in display['confirmation_section']['items']:
        key = (item['message'], tuple(item['subject_ids']))
        if key not in combined:
            combined[key] = item | {'condition_ids': [item['condition_id']]}
        else:
            combined[key]['condition_ids'].append(item['condition_id'])
    display['confirmation_section']['items'] = list(combined.values())
    # Recomputed during commit as well as preview, so soft-target trade-offs
    # cannot disappear when the solver proposal is independently finalized.
    policy=SolverPolicy()
    target=(req.budget_minor*policy.budget_target_percent//100 if req.budget_minor
        and not req.owned_items and not req.locked_items and not req.allowed_change_categories else None)
    budget_fit={'budget_minor':req.budget_minor,'target_lower_minor':target,
        'target_kind':'soft_performance_envelope','below_target':bool(target and total is not None and total<target)}
    if budget_fit['below_target']:
        display['budget_notice']=(f'当前参考总价{Decimal(total)/100:,.2f}元，低于预算参考区间下沿{Decimal(target)/100:,.2f}元。'
            '当前候选范围和约束下尚未形成该价位的更优配置；未为凑满预算增加无关配件。可以继续查找更多候选，或调整品牌、复用与锁定条件。')
    for category,field,reference in (('RAM','module_capacity_gb',policy.reference_ram_gb),
                                    ('Storage','capacity_gb',policy.reference_storage_gb)):
        matching=[p for p in parts if p.category==category]
        values=[_positive(p.specs.get(field)) for p in matching]
        if not matching or any(v is None for v in values):continue
        capacity=sum(v*p.installed_quantity for p,v in zip(matching,values))
        target=max(reference,req.minimum_capacities.get(category,0))
        if capacity>=target:continue
        label='内存' if category=='RAM' else '存储'
        display['confirmation_section']['items'].append({'condition_id':'reference_capacity:'+category,
            'condition_ids':['reference_capacity:'+category],'subject_ids':[p.product_id for p in matching],
            'required_before':'purchase','message':f'当前配置{label}为{capacity.normalize():g}GB，低于本次参考目标{target:g}GB；购买前请确认实际用途能否接受，或调整预算／复用与锁定条件。'})
    if any(req.usage_weights.get(k,0)>0 for k in ('gaming','editing')):
        storage=[p for p in parts if p.category=='Storage']
        media=[str(p.specs.get('storage_type') or '').upper() for p in storage]
        ssd=[p for p in storage if str(p.specs.get('storage_type') or '').upper()==policy.interactive_system_storage_type]
        capacities=[_positive(p.specs.get('capacity_gb')) for p in ssd]
        if media and all(media) and all(v is not None for v in capacities) and sum((v*p.installed_quantity for p,v in zip(ssd,capacities)),Decimal(0))<policy.reference_storage_gb:
            display['confirmation_section']['items'].append({'condition_id':'reference_system_storage',
                'condition_ids':['reference_system_storage'],'subject_ids':[p.product_id for p in storage],
                'required_before':'purchase','message':f'当前配置SSD容量低于{policy.reference_storage_gb}GB参考目标；购买前请确认系统、游戏与素材的存放空间，或调整预算／复用与锁定条件以加入容量合适的SSD。'})
    return {'valid': valid, 'known_conflict': known_conflict, 'violations': violations,
        'result_kind': ('needs_verification' if pending else 'reference_build') if valid else None,
        'candidate_tier': tier if valid else None, 'verification_complete': valid and not pending,
        'checks': [c.as_dict() for c in checks], 'power': {k: v for k, v in power.items() if k != 'checks'},
        'public_presentation': display, 'budget_fit':budget_fit, 'total_minor': total, 'items': items, 'evaluations': evaluations,
        'data_versions': snapshot.data_versions | {'solver_policy': SOLVER_POLICY_VERSION,
            'compatibility_policy': RULE_VERSION, 'power_policy': POWER_POLICY_VERSION,
            'performance_policy': PERFORMANCE_POLICY_VERSION},
        'metrics': {c.key: c.utility for c in snapshot.candidates if c.key in selected and selected[c.key].installed_quantity},
        'unresolved_constraint_ids': sorted({c.rule_id for c in pending})}
