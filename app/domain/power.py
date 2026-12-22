"""Deterministic DC budgets. Values are budgets, never measured wall power."""
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from app.domain.hardware_checks import CheckContext, RuleCheck, POWER_POLICY_VERSION, aggregate_checks


def watts(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number > 0 else None
    except (InvalidOperation, ValueError):
        return None


def count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def facts_for(context, part, predicate, mode=None):
    """Only trusted, reviewed facts in the selected mode can supply a value."""
    return [f for f in context.facts if f.product_id == part.product_id
            and f.predicate == predicate and f.status == 'verified'
            and f.evidence_id is not None and f.evidence.get('status', 'verified') == 'verified'
            and (mode is None or f.value.get('power_mode', f.scope.get('power_mode', 'stock')) == mode)
            and (not f.scope.get('installation_mode') or f.scope['installation_mode'] == context.options.get('installation_mode', 'standard'))]


def one_value(context, part, predicate, mode=None):
    facts = facts_for(context, part, predicate, mode)
    if not facts:
        return None, ()
    values = {str(f.value.get('value_w')) for f in facts}
    if len(values) != 1:
        return None, ()
    return watts(facts[0].value.get('value_w')), tuple(f.evidence_id for f in facts)


class PowerService:
    target_load_fraction = Decimal('0.75')

    def check(self, context: CheckContext):
        mode = context.requirement.get('power_mode', 'stock')
        checks, items, missing = [], [], []
        seen_instances, seen_resources = set(), set()
        known = Decimal(0)
        known_12v = Decimal(0)
        psus = []

        def check(rule, status, code, subjects=(), facts=None, evidence=(), severity='verification', assumptions=()):
            checks.append(RuleCheck(rule, status, severity if status != 'fail' else 'blocking', code,
                subjects, facts or {}, evidence, assumptions, rule_version=POWER_POLICY_VERSION))

        for part in context.parts:
            if part.instance_id in seen_instances:
                check('power_instances', 'fail', 'DUPLICATE_INSTALLATION_INSTANCE', (part.product_id,))
                continue
            seen_instances.add(part.instance_id)
            if part.included_resource_key:
                resource = (part.parent_instance_id, part.included_resource_key)
                if resource in seen_resources:
                    continue
                seen_resources.add(resource)
            if type(part.installed_quantity) is not int or part.installed_quantity < 1:
                check('power_quantity', 'fail', 'INVALID_INSTALLED_QUANTITY', (part.product_id,))
                continue
            if part.category == 'PSU':
                psus.append(part)
                continue
            if part.category == 'PCCase':
                continue  # Active included components must be separate installation instances.
            value, evidence, basis, assumption = None, (), None, False
            predicates = (['amd_ppt', 'intel_mtp', 'intel_pl2'] if part.category == 'CPU'
                          else ['board_power'] if part.category == 'GPU' else ['component_power'])
            for predicate in predicates:
                value, evidence = one_value(context, part, predicate, mode)
                if value is not None:
                    basis = predicate
                    break
            disputed = any(len({str(f.value.get('value_w')) for f in facts_for(context, part, pred, mode)}) > 1
                           for pred in predicates)
            if disputed:
                value, basis, evidence = None, None, ()
            if value is None and not disputed and (mode == 'stock' or part.category not in {'CPU', 'GPU'}):
                if part.category == 'CPU':
                    vendor = (part.manufacturer_name or '').casefold()
                    # raw PPT has AMD semantics, never a generic cross-vendor field.
                    if 'amd' in vendor:
                        value = watts(part.specs.get('raw_ppt_w'))
                        basis = 'catalog_amd_ppt'
                    if value is None:
                        value = watts(part.specs.get('tdp_w'))
                        basis, assumption = 'tdp_fallback', True
                elif part.category == 'GPU':
                    value, basis, assumption = watts(part.specs.get('tdp_w')), 'catalog_board_budget', True
                elif part.category == 'Motherboard':
                    value, basis, assumption = Decimal(60), 'board_including_vrm_policy', True
                elif part.category == 'RAM':
                    value, basis, assumption = Decimal(6), 'per_installed_dimm_policy', True
                elif part.category == 'Storage':
                    kind = (part.specs.get('storage_type') or '').upper()
                    if kind in {'SSD', 'HDD'}:
                        value = Decimal(10 if kind == 'SSD' else 12)
                        basis, assumption = 'storage_running_policy', True
                elif part.category == 'CaseFan':
                    value, basis, assumption = Decimal(3), 'per_installed_fan_policy', True
                elif part.category == 'CPUCooler':
                    fans = count(part.specs.get('fan_quantity'))
                    if fans is not None and part.specs.get('water_cooled') is not None:
                        # If children describe the fans, do not charge the parent again.
                        children = [p for p in context.parts if p.parent_instance_id == part.instance_id and p.category == 'CaseFan']
                        value = Decimal(0 if children else fans * 3)
                        if part.specs['water_cooled']:
                            value += Decimal(6)
                        basis, assumption = 'cooler_fans_and_pump_policy', True
            quantity = part.installed_quantity
            item = {'instance_id': part.instance_id, 'product_id': part.product_id,
                    'installed_quantity': quantity, 'acquisition': part.acquisition,
                    'unit_w': value, 'total_w': value * quantity if value is not None else None,
                    'basis': basis, 'assumed': assumption, 'evidence_ids': evidence}
            items.append(item)
            if value is None:
                missing.append({'product_id': part.product_id, 'field': 'mode_specific_power_w', 'power_mode': mode})
                check('component_power', 'unknown', 'POWER_DATA_MISSING', (part.product_id,))
            else:
                known += value * quantity
                if part.category in {'CPU', 'GPU'} and not assumption:
                    known_12v += value * quantity
                check('component_power', 'policy_assumed' if assumption else 'pass',
                      'CATEGORY_BUDGET' if assumption else 'MODE_POWER_KNOWN', (part.product_id,),
                      {'unit_w': value, 'quantity': quantity, 'basis': basis}, evidence,
                      severity='advisory' if assumption else 'verification',
                      assumptions=(basis,) if assumption else ())

        budget = None if missing else known
        floor = budget / self.target_load_fraction if budget is not None else None
        advice = {'status': 'not_applicable', 'value_w': None}
        gpu_parts = [p for p in context.parts if p.category == 'GPU']
        if gpu_parts:
            advice = {'status': 'unknown', 'value_w': None}
            values = []
            for gpu in gpu_parts:
                fs = facts_for(context, gpu, 'gpu_psu_advice', mode)
                for fact in fs:
                    required = set(fact.scope.get('reference_product_ids', []))
                    installed = {str(p.product_id) for p in context.parts}
                    if required and required <= installed:
                        v = watts(fact.value.get('value_w'))
                        if v is not None:
                            values.append(v)
            if values:
                advice = {'status': 'known_applicable', 'value_w': max(values)}
                if floor is not None:
                    floor = max(floor, advice['value_w'])
            else:
                check('gpu_psu_advice', 'unknown', 'GPU_ADVICE_SCOPE_UNCONFIRMED', severity='advisory')

        # The policy never invents an actual SKU. This is only a numerical floor;
        # the application chooses among real catalog ratings.
        recommended = floor.to_integral_value(rounding=ROUND_CEILING) if floor is not None else None
        psu_start = len(checks)
        if len(psus) != 1:
            check('psu_identity', 'unknown' if not psus else 'fail', 'PSU_MISSING' if not psus else 'MULTIPLE_PSUS')
        else:
            psu = psus[0]
            rating = watts(psu.specs.get('wattage_w'))
            if psu.installed_quantity != 1:
                check('psu_identity', 'fail', 'MULTIPLE_PSUS', (psu.product_id,))
            if rating is None:
                check('psu_capacity', 'unknown', 'PSU_RATING_UNKNOWN', (psu.product_id,))
            elif known > rating:
                check('psu_capacity', 'fail', 'SUSTAINED_CAPACITY_INSUFFICIENT', (psu.product_id,), {'known_dc_w': known, 'rating_w': rating})
            elif budget is None:
                check('psu_capacity', 'unknown', 'TOTAL_POWER_INCOMPLETE', (psu.product_id,))
            elif floor is not None and rating < floor:
                check('psu_capacity', 'warning', 'BELOW_RECOMMENDED_HEADROOM', (psu.product_id,), {'rating_w': rating, 'required_rating_w': floor}, severity='advisory')
            else:
                check('psu_capacity', 'pass', 'SUSTAINED_CAPACITY_MET', (psu.product_id,))
            rail, rail_evidence = one_value(context, psu, '12v_output')
            if rail is None:
                check('psu_12v', 'unknown', 'PSU_12V_UNKNOWN', (psu.product_id,))
            elif known_12v > rail:
                check('psu_12v', 'fail', 'PSU_12V_INSUFFICIENT', (psu.product_id,), {'known_12v_w': known_12v, 'available_w': rail}, rail_evidence)
            elif budget is None or rail < known:
                check('psu_12v', 'unknown', 'RAIL_ALLOCATION_REQUIRED', (psu.product_id,))
            else:
                check('psu_12v', 'pass', 'CONSERVATIVE_12V_BUDGET_MET', (psu.product_id,), {'conservative_all_dc_w': known, 'available_w': rail}, rail_evidence)
            self._connections(context, psu, check)
        psu_checks = checks[psu_start:]
        psu_status = aggregate_checks(psu_checks)
        if psu_status == 'warning' and any(c.status == 'unknown' and c.severity != 'advisory' for c in psu_checks):
            psu_status = 'unknown'
        status = aggregate_checks(checks)
        return {'status': status, 'checks': checks, 'power_mode': mode,
                'known_dc_w': known, 'dc_budget_w': budget, 'required_rating_w': floor,
                'recommended_rating_w': recommended, 'gpu_advice': advice,
                'items': items, 'missing': missing,
                'selected_psu_check': {'status': psu_status, 'checks': psu_checks,
                    'product_id': psus[0].product_id if len(psus) == 1 else None},
                'policy_version': POWER_POLICY_VERSION, 'fact_generation': context.fact_generation}

    def _connections(self, context, psu, check):
        verified = facts_for(context, psu, 'psu_connections')
        if len(verified) != 1:
            check('psu_connections', 'unknown', 'PSU_CABLES_UNKNOWN', (psu.product_id,))
            return
        wiring = verified[0].value
        if wiring.get('original_cables_confirmed') is not True:
            check('psu_connections', 'unknown', 'MODULAR_CABLE_COMPATIBILITY_UNCONFIRMED', (psu.product_id,))
        cumulative = {}
        for part in context.parts:
            if part.category == 'Storage' and facts_for(context, part, 'hdd_startup'):
                if wiring.get('hdd_startup_verified') is not True:
                    check('psu_startup', 'unknown', 'HDD_STARTUP_UNCONFIRMED', (part.product_id,))
            if part.category not in {'GPU', 'Motherboard'}:
                continue
            need = part.specs.get('power_connectors')
            if need is None:
                records = facts_for(context, part, 'power_connectors')
                need = records[0].value.get('connectors') if len(records) == 1 else None
            if not isinstance(need, dict):
                check('psu_connections', 'unknown', 'DEVICE_CONNECTORS_UNKNOWN', (part.product_id,))
                continue
            for key, quantity in need.items():
                # Connector namespaces deliberately do not alias EPS and PCIe.
                requested = count(quantity)
                provided = count(wiring.get(key))
                if requested is None or provided is None:
                    check('psu_connections', 'unknown', 'CONNECTOR_COUNT_UNKNOWN', (part.product_id,))
                elif provided < cumulative.get(key, 0) + requested * part.installed_quantity:
                    cumulative[key] = cumulative.get(key, 0) + requested * part.installed_quantity
                    check('psu_connections', 'fail', 'NECESSARY_CONNECTOR_INSUFFICIENT', (psu.product_id, part.product_id), {'connector': key, 'required': cumulative[key], 'provided': provided})
                else:
                    cumulative[key] = cumulative.get(key, 0) + requested * part.installed_quantity
                    check('psu_connections', 'pass', 'NECESSARY_CONNECTOR_MET', (psu.product_id, part.product_id), {'connector': key})
            for predicate, flag, code in (
                ('independent_cables_required', 'independent_cables_verified', 'INDEPENDENT_CABLES_UNCONFIRMED'),
                ('adapter_required', 'adapter_verified', 'ADAPTER_UNCONFIRMED'),
                ('transient_requirement', 'transient_verified', 'TRANSIENT_UNCONFIRMED'),
                ('hdd_startup', 'hdd_startup_verified', 'HDD_STARTUP_UNCONFIRMED')):
                if facts_for(context, part, predicate) and wiring.get(flag) is not True:
                    check('psu_connections', 'unknown', code, (part.product_id,))
        if wiring.get('multi_rail') is True and wiring.get('rail_assignment_verified') is not True:
            check('psu_rails', 'unknown', 'MULTI_RAIL_ASSIGNMENT_UNCONFIRMED', (psu.product_id,))
