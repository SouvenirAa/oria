"""Deterministic compatibility, independent of candidate retrieval and language models."""
from decimal import Decimal, InvalidOperation
from itertools import product
import re

from app.domain.hardware_checks import CheckContext, RuleCheck


def norm(value):
    return str(value).strip().upper().replace(' ', '').replace('-', '') if value is not None else None


def number(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def memory_form(value):
    key = norm(value)
    if key is not None:
        key = re.sub(r'^\d+PINS?(?=SODIMM|DIMM|UDIMM|RDIMM|LRDIMM)', '', key)
    return 'DIMM' if key in {'UDIMM', 'RDIMM', 'LRDIMM', 'DIMM'} else key


def buffer_mode(value):
    key = norm(value)
    if key in {'FALSE', 'NO', 'UNBUFFERED', 'UNREGISTERED', 'UDIMM'}:
        return 'UNBUFFERED'
    if key in {'TRUE', 'YES', 'REGISTERED', 'RDIMM'}:
        return 'REGISTERED'
    if key in {'LRDIMM', 'LOADREDUCED'}:
        return 'LOADREDUCED'
    return None


def scoped_facts(context, part, kind, predicate=None, related=None):
    """Trust admission and source hash checking belongs to the repository, not the model."""
    result = []
    for fact in context.facts:
        if fact.product_id != part.product_id or fact.kind != kind or fact.status != 'verified':
            continue
        if not fact.evidence_id or fact.evidence.get('status', 'verified') != 'verified':
            continue
        if predicate and fact.predicate != predicate:
            continue
        scope = fact.scope
        if scope.get('installation_mode') not in (None, context.options.get('installation_mode', 'standard')):
            continue
        if scope.get('board_revision') not in (None, context.options.get('board_revision')):
            continue
        if scope.get('cpu_stepping') not in (None, context.options.get('cpu_stepping')):
            continue
        peer = scope.get('related_product_id') or scope.get('cpu_id') or fact.value.get('cpu_id')
        if related is not None and peer is not None and str(peer) != str(related.product_id):
            continue
        result.append(fact)
    return result


class CompatibilityService:
    def check(self, context: CheckContext) -> list[RuleCheck]:
        checks = []
        groups = {}
        for part in context.parts:
            groups.setdefault(part.category, []).append(part)

        def emit(rule, status, reason, parts, facts=None, evidence=(), severity=None):
            checks.append(RuleCheck(rule, status, severity or ('blocking' if status == 'fail' else 'verification'),
                reason, tuple(p.product_id for p in parts), facts or {}, tuple(evidence)))

        def equality(rule, a, av, b, bv):
            status = 'unknown' if av is None or bv is None else 'pass' if norm(av) == norm(bv) else 'fail'
            emit(rule, status, rule.upper() + '_' + status.upper(), (a, b), {'left': av, 'right': bv})

        rams=groups.get('RAM',[])
        for i,a in enumerate(rams):
            for b in rams[i+1:]:
                forms=(memory_form(a.specs.get('form_factor')),memory_form(b.specs.get('form_factor')))
                types=(norm(a.specs.get('ram_type')),norm(b.specs.get('ram_type')))
                if all(forms) and forms[0]!=forms[1]:
                    emit('ram_mixed_form','fail','INCOMPATIBLE_MEMORY_MODULE_FORMS',(a,b),{'forms':forms})
                if all(types) and types[0]!=types[1]:
                    emit('ram_mixed_generation','fail','INCOMPATIBLE_MEMORY_GENERATIONS',(a,b),{'types':types})

        cpus, boards = groups.get('CPU', []), groups.get('Motherboard', [])
        for cpu, board in product(cpus, boards):
            equality('cpu_socket', cpu, cpu.specs.get('socket'), board, board.specs.get('socket'))
            # The LGA1151 split is a versioned, explicit platform rule; no name similarity inference.
            generation = cpu.specs.get('cpu_generation')
            chipset = norm(board.specs.get('chipset'))
            intel100200 = {'H110', 'B150', 'H170', 'Z170', 'Q150', 'Q170', 'B250', 'H270', 'Z270', 'Q250', 'Q270'}
            intel300 = {'H310', 'B360', 'B365', 'H370', 'Z370', 'Z390', 'Q370'}
            platform = None
            if norm(cpu.specs.get('socket')) == 'LGA1151' and generation in (6, 7, 8, 9) and chipset in intel100200 | intel300:
                platform = (generation in (6, 7)) == (chipset in intel100200)
            platform_facts = []
            for f in scoped_facts(context, board, 'installation', 'platform_support', cpu):
                v = f.value
                if v.get('cpu_ids') and str(cpu.product_id) not in {str(x) for x in v['cpu_ids']}:
                    continue
                if v.get('cpu_generations') and generation not in v['cpu_generations']:
                    continue
                if v.get('chipsets') and chipset not in {norm(x) for x in v['chipsets']}:
                    continue
                platform_facts.append(f)
            if platform_facts:
                statuses = {f.value['supported'] for f in platform_facts}
                if statuses == {False} or platform is False:
                    platform = False
                elif statuses == {True}:
                    platform = True
                else:
                    platform = None
            emit('cpu_platform', 'unknown' if platform is None else 'pass' if platform else 'fail',
                'PLATFORM_EVIDENCE_MISSING' if platform is None else 'PLATFORM_MATCH' if platform else 'PLATFORM_CONFLICT',
                (cpu, board), {'cpu_generation': generation, 'chipset': chipset,
                'policy': 'intel-lga1151-6to9-v1', 'source_url': 'https://www.intel.com/content/www/us/en/support/articles/000025694/processors/intel-core-processors.html'})
            supports = scoped_facts(context, board, 'cpu_support', related=cpu)
            # A support row without a CPU relation must never support all CPUs on that board.
            supports = [f for f in supports if str(f.value.get('cpu_id') or f.scope.get('cpu_id') or f.scope.get('related_product_id')) == str(cpu.product_id)]
            statuses = {f.value.get('support_status') for f in supports}
            if 'unsupported' in statuses:
                emit('cpu_support', 'fail', 'CPU_EXPLICITLY_UNSUPPORTED', (cpu, board), evidence=[f.evidence_id for f in supports])
            elif statuses == {'supported'}:
                if platform is None:
                    checks[-1] = RuleCheck('cpu_platform', 'pass', 'verification', 'EXACT_CPU_SUPPORT_COVERS_PLATFORM',
                        (cpu.product_id, board.product_id), evidence_ids=tuple(f.evidence_id for f in supports))
                emit('cpu_support', 'pass', 'CPU_SUPPORTED', (cpu, board), evidence=[f.evidence_id for f in supports])
                for fact in supports:
                    minimum, current = fact.value.get('minimum_bios'), context.options.get('current_bios')
                    order = fact.value.get('bios_condition', {}).get('ordered_versions', [])
                    if minimum is None:
                        emit('cpu_bios', 'unknown', 'MINIMUM_BIOS_MISSING', (cpu, board))
                    elif current == minimum:
                        emit('cpu_bios', 'pass', 'BIOS_MATCH', (cpu, board), evidence=(fact.evidence_id,))
                    elif current in order and minimum in order:
                        enough = order.index(current) >= order.index(minimum)
                        upgrade = context.options.get('allow_bios_upgrade', False)
                        emit('cpu_bios', 'pass' if enough else 'unknown' if upgrade else 'fail',
                            'BIOS_MATCH' if enough else 'BIOS_UPGRADE_REQUIRED' if upgrade else 'BIOS_TOO_OLD', (cpu, board),
                            {'current': current, 'minimum': minimum}, (fact.evidence_id,))
                    else:
                        emit('cpu_bios', 'unknown', 'BIOS_ORDER_OR_CURRENT_MISSING', (cpu, board), {'minimum': minimum})
            else:
                emit('cpu_support', 'unknown', 'SUPPORT_EVIDENCE_MISSING', (cpu, board))

        for board in boards:
            rams = groups.get('RAM', [])
            for ram in rams:
                ram_supports = scoped_facts(context, board, 'installation', 'ram_support', ram)

                def memory_limit(key):
                    values = [f.value[key] for f in ram_supports if key in f.value]
                    if values:
                        return values[0] if all(v == values[0] for v in values) else None
                    return board.specs.get('ram_form_factor' if key == 'form_factor' else key)

                equality('ram_generation', ram, ram.specs.get('ram_type'), board, board.specs.get('ram_type'))
                allowed = memory_limit('form_factor') if ram_supports else board.specs.get('ram_form_factor')
                equality('ram_form', ram, memory_form(ram.specs.get('form_factor')), board, memory_form(allowed))
                equality('ram_buffer', ram, buffer_mode(ram.specs.get('registered')), board, buffer_mode(memory_limit('registered')))
                ecc = memory_limit('ecc_modes')
                actual = ram.specs.get('ecc')
                emit('ram_ecc', 'unknown' if ecc is None or actual is None else 'pass' if norm(actual) in {norm(x) for x in ecc} else 'fail', 'RAM_ECC_MODE', (ram, board))
                for cpu in cpus:
                    types = cpu.specs.get('memory_types')
                    rt = ram.specs.get('ram_type')
                    emit('cpu_ram_generation', 'unknown' if types is None or rt is None else 'pass' if norm(rt) in {norm(x) for x in types} else 'fail', 'CPU_MEMORY_TYPE', (cpu, ram))
                emit('ram_qvl', 'unknown', 'QVL_NOT_REQUIRED_FOR_BASE_COMPATIBILITY', (ram, board), severity='advisory')
            if rams:
                count = sum(r.installed_quantity for r in rams)
                slots = number(board.specs.get('ram_slots'))
                emit('ram_slots', 'unknown' if slots is None else 'pass' if count <= slots else 'fail', 'RAM_MODULE_COUNT', (board, *rams), {'installed_modules': count, 'slots': slots})
                capacities = [number(r.specs.get('module_capacity_gb')) for r in rams]
                total = None if None in capacities else sum(c * r.installed_quantity for c, r in zip(capacities, rams))
                for subject in [board, *cpus]:
                    limit = number(subject.specs.get('max_memory_gb'))
                    emit('ram_capacity', 'unknown' if total is None or limit is None else 'pass' if total <= limit else 'fail', 'RAM_TOTAL_CAPACITY', (subject, *rams), {'capacity_gb': total, 'limit_gb': limit})

            for storage in groups.get('Storage', []):
                form = norm(storage.specs.get('form_factor'))
                if form and form.startswith('M.2') or form and form.startswith('M2'):
                    slots = board.specs.get('m2_slots')
                    slot = next((s for s in slots or [] if isinstance(s, dict) and storage.slot_key in (s.get('id'), s.get('name')) and storage.slot_key is not None), None)
                    if slot is None:
                        emit('storage_slot', 'unknown', 'STORAGE_SLOT_ASSIGNMENT_OR_DETAILS_MISSING', (board, storage))
                        continue
                    bus = norm(storage.specs.get('bus'))
                    protocols = slot.get('protocols') or slot.get('buses')
                    emit('storage_protocol', 'unknown' if bus is None or protocols is None else 'pass' if bus in {norm(x) for x in protocols} else 'fail', 'M2_PROTOCOL', (board, storage))
                    length, lengths = number(storage.specs.get('m2_length_mm')), slot.get('lengths_mm')
                    emit('storage_length', 'unknown' if length is None or lengths is None else 'pass' if length in [number(x) for x in lengths] else 'fail', 'M2_LENGTH', (board, storage))
                else:
                    emit('storage_connection', 'unknown', 'STORAGE_PORT_POWER_MOUNTING_CONFIRMATION', (board, storage))
            assigned = [p.slot_key for p in groups.get('Storage', []) if p.slot_key]
            if len(assigned) != len(set(assigned)) or any(p.slot_key and p.installed_quantity > 1 for p in groups.get('Storage', [])):
                emit('storage_slot_occupancy', 'fail', 'DUPLICATE_STORAGE_SLOT', (board,))
            for f in scoped_facts(context, board, 'installation', 'slot_sharing'):
                keys, maximum = f.value.get('slot_keys'), f.value.get('max_active')
                if isinstance(keys, list) and isinstance(maximum, int):
                    count = sum(p.installed_quantity for p in groups.get('Storage', []) if p.slot_key in keys)
                    emit('slot_sharing', 'pass' if count <= maximum else 'fail', 'SHARED_RESOURCE_LIMIT', (board,), {'active': count, 'max_active': maximum}, (f.evidence_id,))

        for cpu, cooler in product(cpus, groups.get('CPUCooler', [])):
            sockets, socket = cooler.specs.get('sockets'), cpu.specs.get('socket')
            emit('cooler_socket', 'unknown' if sockets is None or socket is None else 'pass' if norm(socket) in {norm(x) for x in sockets} else 'fail', 'COOLER_MOUNT', (cpu, cooler))
            for f in scoped_facts(context, cooler, 'installation', 'bracket_required', cpu):
                emit('cooler_bracket', 'pass' if f.value.get('supported') is True else 'fail', 'COOLER_BRACKET', (cpu, cooler), evidence=(f.evidence_id,))

        for case in groups.get('PCCase', []):
            for category, value_key, limit_key in [('GPU', 'length_mm', 'max_gpu_length_mm'), ('PSU', 'length_mm', 'max_psu_length_mm'), ('CPUCooler', 'height_mm', 'max_cooler_height_mm')]:
                for part in groups.get(category, []):
                    if category == 'CPUCooler' and part.specs.get('water_cooled'):
                        emit('radiator_installation', 'unknown', 'RADIATOR_INSTALLATION_REQUIRED', (case, part))
                        continue
                    value, limit = number(part.specs.get(value_key)), number(case.specs.get(limit_key))
                    overrides = [f for f in scoped_facts(context, case, 'installation', 'dimension_limit', part) if f.value.get('field') == limit_key]
                    if overrides:
                        limits = [number(f.value.get('limit_mm')) for f in overrides]
                        if None in limits or len(set(limits)) != 1:
                            emit('case_' + category.lower() + '_dimension', 'unknown', 'DIMENSION_EVIDENCE_CONFLICT', (case, part), evidence=[f.evidence_id for f in overrides])
                            continue
                        limit = limits[0]
                    special = context.options.get('installation_mode', 'standard') != 'standard'
                    status = 'unknown' if value is None else 'pass' if limit is not None and value <= limit else 'fail' if limit is not None else 'unknown' if special else 'policy_assumed'
                    emit('case_' + category.lower() + '_dimension', status, 'DIMENSION_' + status.upper(), (case, part), {'actual_mm': value, 'limit_mm': limit}, [f.evidence_id for f in overrides])
            for category, support in [('Motherboard', 'supported_board_forms'), ('PSU', 'supported_psu_forms')]:
                for part in groups.get(category, []):
                    forms, actual = case.specs.get(support), part.specs.get('form_factor')
                    emit('case_' + category.lower() + '_form', 'unknown' if forms is None or actual is None else 'pass' if norm(actual) in {norm(x) for x in forms} else 'fail', 'CASE_FORM_FACTOR', (case, part))
            for board in boards:
                back, supported = board.specs.get('back_connect'), case.specs.get('supports_back_connect')
                if back:
                    emit('back_connect', 'unknown' if supported is None else 'pass' if supported else 'fail', 'BACK_CONNECT_INSTALLATION', (board, case))

        if context.requirement.get('allow_discrete_gpu') is False and groups.get('GPU'):
            emit('discrete_gpu_permission', 'fail', 'DISCRETE_GPU_NOT_ALLOWED', groups['GPU'])

        if cpus and boards and (not groups.get('GPU') or context.requirement.get('require_integrated_graphics')):
            for cpu in cpus:
                igpu = cpu.specs.get('has_igpu')
                emit('integrated_graphics', 'unknown' if igpu is None else 'pass' if igpu else 'fail', 'INTEGRATED_GRAPHICS_REQUIRED', (cpu,))
            for board in boards:
                outputs = board.specs.get('display_outputs')
                required = context.options.get('required_display_port')
                if outputs is None:
                    emit('display_output', 'unknown', 'DISPLAY_OUTPUT_MISSING', (board,))
                else:
                    available = {norm(x if isinstance(x, str) else x.get('type')) for x in outputs}
                    ok = norm(required) in available if required else bool(outputs)
                    emit('display_output', 'pass' if ok else 'fail', 'DISPLAY_OUTPUT', (board,))
        return checks
