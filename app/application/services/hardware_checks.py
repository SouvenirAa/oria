"""M3 checks are independent of ranking and do not generate or publish builds."""
from app.domain.hardware_checks import aggregate_checks, RULE_VERSION, POWER_POLICY_VERSION


def presentation(checks):
    conditions = []
    conflicts = []
    for check in checks:
        if check.applicability != 'applicable': continue
        if check.status == 'fail':
            facts = check.facts
            if facts.get('actual_mm') is not None and facts.get('limit_mm') is not None:
                message = f"所选配件尺寸为{facts['actual_mm']}mm，超过机箱{facts['limit_mm']}mm的限制，请选择尺寸合适的配件。"
            elif check.rule_id == 'cpu_socket':
                message = f"CPU插槽{facts.get('left')}与主板插槽{facts.get('right')}不符，请更换匹配的CPU或主板。"
            else:
                message = '所选配件存在已知规格或供电冲突，请更换对应配件后重新检查。'
            conflicts.append({'condition_id': check.rule_id, 'subject_ids': check.subject_ids,
                              'message': message})
        elif check.status in {'unknown', 'policy_assumed'} and check.severity != 'advisory':
            code = (check.rule_id + ' ' + check.reason_code).lower()
            if 'bios' in code or 'cpu_support' in code:
                message = '请确认主板BIOS支持所选CPU，必要时先更新BIOS。'
            elif any(x in code for x in ('psu', '12v', 'connector', 'cable', 'power')):
                message = '请确认电源具备所需输出能力和供电接口，并使用厂商确认兼容的线材。'
            elif any(x in code for x in ('case', 'length', 'height', 'clearance')):
                message = '购买前请核对所选配件与机箱的安装尺寸。'
            elif any(x in code for x in ('storage', 'm2', 'sata', 'slot')):
                message = '请确认所选存储设备的接口、可用插槽及共享接口限制。'
            elif 'memory' in code or 'ram' in code:
                message = '请确认内存的代际、形态、容量和安装条数符合主板及CPU要求。'
            else:
                message = '安装前请核对对应配件的适用型号和安装条件。'
            conditions.append({'condition_id': check.rule_id, 'subject_ids': check.subject_ids,
                               'message': message, 'required_before': 'installation'})
    unique = {(x['condition_id'], tuple(x['subject_ids'])): x for x in conditions}
    return {'display_title': '参考配置', 'confirmation_section': {'title': '购买或安装前确认',
            'items': list(unique.values())}, 'conflicts': conflicts}


class HardwareCheckService:
    def __init__(self, repository): self.repository = repository

    async def check(self, uid, requirement_id, request):
        from app.domain.compatibility import CompatibilityService
        from app.domain.power import PowerService
        async with self.repository.context(uid, requirement_id, request) as context:
            checks = list(CompatibilityService().check(context))
            power = PowerService().check(context)
            floor = power.get('recommended_rating_w')
            power['catalog_rating_options_w'] = sorted(w for w in context.options.get('available_psu_ratings', []) if floor is not None and w >= floor)
            checks.extend(power['checks'])
            status = aggregate_checks(checks)
            unknown = any(c.status == 'unknown' and c.severity != 'advisory' and c.applicability == 'applicable' for c in checks)
            return {'requirement_revision_id': context.requirement_revision_id,
                'rule_version': RULE_VERSION, 'power_policy_version': POWER_POLICY_VERSION,
                'fact_generation': context.fact_generation,
                'data_versions': context.data_versions, 'status': status,
                'known_conflict': status == 'fail', 'candidate_retained': status != 'fail',
                'verification_complete': status == 'pass',
                'result_kind': None if status == 'fail' else 'needs_verification' if unknown else 'reference_build',
                'candidate_tier': None if status == 'fail' else 'conditional_reference' if unknown else 'verified' if status == 'pass' else 'policy_reference',
                'checks': [c.as_dict() for c in checks],
                'power': {k: v for k, v in power.items() if k != 'checks'},
                'public_presentation': presentation(checks)}
