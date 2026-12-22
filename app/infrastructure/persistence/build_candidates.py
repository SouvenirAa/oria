"""M5 authenticated, immutable catalog candidate snapshot; never calls models."""
import asyncio
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal, InvalidOperation
import math
from datetime import date
from uuid import UUID

import sqlalchemy as sa

from app.application.services.read_projections import project_price, project_performance
from app.domain.optimizer_contracts import Candidate, CandidateSnapshot, ReplacementScope, SolverPolicy, capacity_reference, supporting_specs
from app.domain.compatibility import memory_form
from app.domain.price_evidence import PRICE_EVIDENCE_POLICY_VERSION
from app.domain.performance_utility import evaluate_performance, compare_performance
from app.domain.product_retrieval import ProductFilters, ProductSearchRequest
from app.domain.read_contracts import ReadError
from app.domain.state_contracts import RequirementDraft, StateError, canonical_hash
from app.infrastructure.db import schema as s
from app.infrastructure.persistence.catalog_reads import PostgresCatalogReads, product_statement
from app.infrastructure.persistence.hardware_facts import load_facts
from app.infrastructure.persistence.user_state import owned, version_read


SINGLE = {'CPU', 'Motherboard', 'GPU', 'PSU', 'PCCase', 'CPUCooler'}
ESSENTIAL = {'CPU': ('socket',), 'Motherboard': ('socket', 'ram_type'),
             'RAM': ('ram_type', 'module_capacity_gb', 'module_count'),
             'Storage': ('capacity_gb', 'interface'), 'GPU': ('chipset', 'vram_gb'),
             'PSU': ('wattage_w',), 'PCCase': ('supported_board_forms',), 'CPUCooler': ('sockets',)}


def family(product, specs):
    category = product['category']
    if category == 'GPU': return str((specs.get('chipset'), str(specs.get('vram_gb'))))
    if category in {'CPU', 'Motherboard'}: return str((specs.get('socket'), specs.get('ram_type')))
    if category == 'RAM': return str((specs.get('ram_type'), memory_form(specs.get('form_factor')), specs.get('module_capacity_gb'), specs.get('module_count')))
    if category == 'Storage': return str((specs.get('storage_type'), specs.get('interface'), specs.get('capacity_gb')))
    if category=='PSU':return str((specs.get('form_factor'),specs.get('wattage_w'),specs.get('efficiency_rating')))
    if category=='CPUCooler':return str((specs.get('water_cooled'),specs.get('fan_size_mm'),specs.get('radiator_size_mm')))
    return str(specs.get('form_factor') or category)


def filter_product(product, specs, requirement):
    """Return exclusion or missing hard facts. Unknown does not become true."""
    category = product['category']; missing = []
    if product.get('manufacturer_id') in requirement.excluded_brands: return 'excluded_brand', ()
    if requirement.required_brands and product.get('manufacturer_id') not in requirement.required_brands:
        return 'required_brand', ()
    if category == 'Storage' and requirement.required_storage_type and specs.get('storage_type') != requirement.required_storage_type:
        return 'required_storage_type', ()
    if category == 'GPU' and not requirement.allow_discrete_gpu: return 'discrete_gpu_disabled', ()
    if category == 'CPU' and requirement.require_integrated_graphics:
        if specs.get('has_igpu') is False: return 'integrated_graphics_required', ()
        if specs.get('has_igpu') is None: missing.append('has_igpu')
    # GPU's requested memory is a per-device floor. RAM/storage floors are
    # aggregate installed resources, compiled by CP-SAT, not per-package filters.
    if (category == 'RAM' and requirement.ram_configuration
            and specs.get('module_capacity_gb') != requirement.ram_configuration.module_capacity_gb):
        return 'required_ram_module_capacity', ()
    if category == 'GPU' and category in requirement.minimum_capacities:
        cap = specs.get('vram_gb')
        if cap is None: missing.append('vram_gb')
        elif cap < requirement.minimum_capacities[category]: return 'minimum_vram', ()
    for key, limit in requirement.size_limits.items():
        if ':' in key:
            role, field = key.split(':', 1)
            if role != category: continue
        else: field = key
        if field not in {'length_mm', 'height_mm', 'radiator_size_mm', 'slot_width'}: continue
        if field not in specs: continue
        actual = specs.get(field)
        if actual is None: missing.append(field)
        elif actual > limit: return 'size_limit', ()
    for key in ESSENTIAL.get(category, ()):
        if specs.get(key) is None: missing.append(key)
    return None, tuple(sorted(set(missing)))


def retained_baseline_items(base,request,requirement):
    """Only an explicit replace operation freezes non-released old slots."""
    if not request.replace_slot_keys:return []
    if not base:
        raise StateError('INVALID_ARGUMENT','换件须绑定已有方案基线',422)
    slots={i['slot_key']:i for i in base['items']}
    if not set(request.replace_slot_keys)<=set(slots):
        raise StateError('INVALID_ARGUMENT','换件槽位不属于当前配置',422)
    changed_categories={slots[key]['category'] for key in request.replace_slot_keys}
    if requirement.allowed_change_categories and not changed_categories<=set(requirement.allowed_change_categories):
        raise StateError('REPLACEMENT_NOT_AUTHORIZED','换件类别超出当前需求授权范围',422)
    retained=[i for i in base['items'] if i['slot_key'] not in request.replace_slot_keys]
    if len({(i['product_id'],i['acquisition']) for i in retained})!=len(retained):
        raise StateError('CAPABILITY_UNAVAILABLE','当前基线同商品跨槽位，需保留实例映射后再换件',409)
    return retained


def baseline_projection(item):
    """No nested historical snapshots: each version freezes current facts once."""
    fields=('product_id','category','slot_key','position','purchase_quantity','installed_quantity',
        'acquisition','locked','purchase_unit','installed_unit','units_per_sales_unit','spec_revision',
        'unit_price_minor','purchase_cost_minor','price_kind','reference_price_id','price_estimate_id',
        'price_observation_id')
    return {key:item.get(key) for key in fields}


def replacement_original_products(base,request,requirement):
    """An explicit replacement must select another product, not reselect itself."""
    if not base or not request.replace_slot_keys:return set()
    targets=[i for i in base['items'] if i['slot_key'] in request.replace_slot_keys]
    locked=set(requirement.locked_items)|{i.product_id for i in requirement.owned_items if i.locked}
    if any(i.get('locked') or i['product_id'] in locked for i in targets):
        raise StateError('LOCKED_ITEM_CONFLICT','请先解锁需要更换的配件',422)
    return {i['product_id'] for i in targets}


def platform_seeds(pools,specs,requirement,mandatory_ids,limit):
    """Reserve multiple CPU/board *common* sockets before independent rank cuts.

    Raw prices/scores only order retrieval candidates. M1 and M3 still establish
    adoption and compatibility; common socket is not a compatibility assertion.
    """
    grouped={role:defaultdict(list) for role in ('CPU','Motherboard')}
    for role in grouped:
        for p in pools.get(role,[]):
            socket=str(specs.get(p['id'],{}).get('socket') or '').strip().casefold()
            if socket:grouped[role][socket].append(p)
    common=set(grouped['CPU'])&set(grouped['Motherboard'])
    def price(p):return p.get('default_price_minor') if p.get('default_price_minor') is not None else 10**18
    ranks=[]
    for socket in common:
        cpus=grouped['CPU'][socket];boards=grouped['Motherboard'][socket]
        cost=min(map(price,cpus))+min(map(price,boards))
        locked=any(p['id'] in mandatory_ids for p in cpus+boards)
        if requirement.budget_minor is not None and cost>requirement.budget_minor and not locked:continue
        score=max((p.get('default_benchmark_score') or 0 for p in cpus if p.get('default_benchmark_eligible')),default=0)
        ranks.append((not locked,-score,cost,socket))
    sockets=[x[-1] for x in sorted(ranks)[:max(1,min(6,limit//4))]]
    seeds=defaultdict(list)
    for socket in sockets:
        for role in grouped:
            values=grouped[role][socket]
            cheap=sorted(values,key=lambda p:(price(p),str(p['id'])))
            fast=sorted(values,key=lambda p:(not p.get('default_benchmark_eligible'),-(p.get('default_benchmark_score') or 0),price(p),str(p['id'])))
            for p in [cheap[0],fast[0]]:
                if p not in seeds[role]:seeds[role].append(p)
    # Keep meaningful GPU alternatives at several affordable whole-build tiers,
    # rather than six expensive variants of one chip plus only obsolete cards.
    if requirement.budget_minor is not None and pools.get('GPU'):
        other_roles=('CPU','Motherboard','RAM','Storage','PSU','CPUCooler','PCCase')
        lower=sum(min((p['default_price_minor'] for p in pools.get(role,[])
            if p.get('default_price_minor') is not None),default=0) for role in other_roles)
        allowance=max(0,requirement.budget_minor-lower)
        gpu=pools['GPU']; seen_families=set()
        for fraction in (Decimal('.2'),Decimal('.35'),Decimal('.5'),Decimal('.65'),Decimal('.8'),Decimal('1')):
            cap=int(allowance*fraction)
            available=[p for p in gpu if p.get('default_price_minor') is not None and p['default_price_minor']<=cap
                and p.get('default_benchmark_eligible') and p.get('default_benchmark_score') is not None]
            ranked=sorted(available,key=lambda p:(-p['default_benchmark_score'],price(p),str(p['id'])))
            for p in ranked:
                fam=family(p,specs.get(p['id'],{}))
                if fam not in seen_families:
                    seen_families.add(fam);seeds['GPU'].append(p);break
    return seeds,sockets


async def preference_hints(search,requirement,preference_snapshot=None):
    """M4 contributes IDs only; relevance never establishes quietness or fit."""
    preferences=[str(v) for v in (requirement.color,requirement.appearance,
        requirement.noise_preference,requirement.upgrade_preference) if v]
    preferences += [p['statement'] for p in (preference_snapshot or {}).get('soft', []) if p.get('statement')]
    budget_seconds=8
    diagnostic={'soft_route':'disabled_no_preferences' if not preferences else 'unavailable',
        'hints':[],'routes':[], 'budget_seconds':budget_seconds,
        'qualification_no_claim':'soft_relevance_only_not_measured_noise_or_hard_qualification'}
    if not preferences or search is None:return (),diagnostic

    async def route(category):
        request=ProductSearchRequest(query=' '.join(preferences)[:2000],query_mode='semantic',
            filters=ProductFilters(category=category,max_price_minor=requirement.budget_minor),limit=5)
        try:
            result=await asyncio.wait_for(search.search(request),timeout=budget_seconds)
            return result,{'category':category,'route':result.get('route'),
                'degraded':result.get('degraded',[]),'budget_seconds':budget_seconds}
        except (ReadError,OSError,TimeoutError,ValueError,sa.exc.SQLAlchemyError) as error:
            return {},{'category':category,'route':'preference_fallback',
                'fallback_reason':error.code if isinstance(error,ReadError) else type(error).__name__,
                'budget_seconds':budget_seconds}

    categories=['PCCase']+(['GPU'] if requirement.allow_discrete_gpu else [])
    results=await asyncio.gather(*(route(category) for category in categories))
    hints=[]
    for result,metadata in results:
        diagnostic['routes'].append(metadata)
        for row in result.get('candidates',[]):
            try:pid=UUID(str(row.get('id')))
            except (ValueError,TypeError,AttributeError):continue
            if pid not in hints:hints.append(pid)
    diagnostic['soft_route']='available' if hints else 'fallback'
    diagnostic['hints']=[str(i) for i in hints]
    return tuple(hints),diagnostic


def _catalog_gpu_connectors_fit(gpu, psu):
    """Compare explicit catalog connector counts as a retrieval hint only."""
    if not isinstance(gpu,dict) or not isinstance(psu,dict):return False
    if any(type(v) is not int or v<0 for v in gpu.values()):return False
    need={key.casefold():value for key,value in gpu.items() if value}
    if not need or not set(need)<={'pcie_6_pin','pcie_8_pin','pcie_12vhpwr','pcie_12v_2x6'}:return False
    supply={key.casefold():value for key,value in psu.items() if type(value) is int and value>=0}
    shared=sum(max(need.get(key,0)-supply.get(key,0),0) for key in ('pcie_6_pin','pcie_8_pin'))
    return shared<=supply.get('pcie_6_plus_2_pin',0) and all(
        need.get(key,0)<=supply.get(key,0) for key in ('pcie_12vhpwr','pcie_12v_2x6'))


def _retained_psu_gpu_priority(rows,specs,requirement,base,retained,targets,policy):
    if {item['category'] for item in targets}!={'GPU'}:return {}
    psus=[item for item in retained if item['category']=='PSU' and item['installed_quantity']==1]
    if len(psus)!=1:return {}
    psu=specs.get(psus[0]['product_id'],{})
    costs=[item.get('purchase_cost_minor') for item in retained]
    allowance=(requirement.budget_minor-sum(costs)
               if requirement.budget_minor is not None and all(type(c) is int for c in costs) else None)
    case_limits=[specs.get(item['product_id'],{}).get('max_gpu_length_mm') for item in retained
                 if item['category']=='PCCase']
    length_limit=min((value for value in case_limits if value is not None),default=None)
    matched=[]
    for row in rows:
        if row['category']!='GPU' or not row.get('default_benchmark_eligible'):continue
        price,score=row.get('default_price_minor'),row.get('default_benchmark_score')
        gpu=specs.get(row['id'],{})
        length=gpu.get('length_mm')
        if (price is None or score is None or allowance is not None and price>allowance
                or length is not None and length_limit is not None and length>length_limit
                or filter_product(row,gpu,requirement)[0]):continue
        if _catalog_gpu_connectors_fit(gpu.get('power_connectors'),psu.get('connectors')):
            matched.append((-score,price,str(row['id']),row['id'],gpu.get('tdp_w')))
    if not matched:return {}
    ranked=sorted(matched)
    priority={ranked[0][3]:1}
    # This is the old plan's known subtotal with its replaced GPU removed.
    # Unknown load, rails and cables still require independent verification.
    old_ids={str(item['product_id']) for item in targets}
    power_items=(base.get('result_summary') or {}).get('power',{}).get('items',())
    known_other=sum(Decimal(str(item['total_w'])) for item in power_items
                    if item.get('total_w') is not None and str(item.get('product_id')) not in old_ids)
    if power_items and psu.get('wattage_w') is not None:
        headroom=Decimal(str(psu['wattage_w']))*policy.headroom_load_percent/100-known_other
        within=next((entry[3] for entry in ranked if entry[4] is not None and 0<entry[4]<=headroom),None)
        if within is not None:priority[within]=2
    return priority


def bounded_pool(rows, specs, requirement, mandatory_ids=(), limit=30, preference_ids=(), policy=None,
                 retained_psu_gpu_priority=None):
    """Cheap and performance/varied-family retrieval; not safe dominance proof."""
    pools = defaultdict(list); exclusions = Counter(); pending = {}
    for product in rows:
        reason, missing = filter_product(product, specs.get(product['id'], {}), requirement)
        if (reason or requirement.budget_minor is not None and product.get('default_price_minor') is not None
                and product['default_price_minor']>requirement.budget_minor) and product['id'] not in mandatory_ids:
            exclusions[reason or 'item_exceeds_total_budget'] += 1; continue
        pending[product['id']] = missing
        pools[product['category']].append(product)
    chosen=[]; counts={}
    policy=policy or SolverPolicy()
    seeds,common_sockets=platform_seeds(pools,specs,requirement,mandatory_ids,limit)
    supporting_categories = requirement.quality_priority_categories
    if not supporting_categories and any(requirement.usage_weights.get(k,0)>0 for k in ('gaming','editing')):
        supporting_categories = ('Motherboard','PSU','RAM','Storage')
    for category in supporting_categories:
        alternatives = defaultdict(list)
        for product in pools.get(category, []):
            spec = specs.get(product['id'], {})
            price = product.get('default_price_minor')
            if price is None or requirement.budget_minor is not None and price > requirement.budget_minor // 5:
                continue
            socket = str(spec.get('socket') or '').strip().casefold() if category == 'Motherboard' else ''
            if category == 'Motherboard' and socket not in common_sockets:
                continue
            for field, value in supporting_specs(category, spec).items():
                alternatives[socket, field].append((-value, price, str(product['id']), product))
        for options in alternatives.values():
            seeds[category].append(min(options)[-1])
    # Reserve whole-package capacity alternatives before price-only family
    # rotation fills the scope with obsolete 1 GB DIMMs and tiny boot devices.
    # These are retrieval hints, not new capacity admission requirements.
    for category,field,reference,group_field in (
        ('RAM','module_capacity_gb',policy.reference_ram_gb,'ram_type'),
        ('Storage','capacity_gb',policy.reference_storage_gb,'storage_type')):
        target=capacity_reference(requirement,category,policy)
        groups=defaultdict(list)
        for p in pools.get(category,[]):
            spec=specs.get(p['id'],{})
            try:capacity=Decimal(str(spec.get(field)))
            except (ValueError,TypeError,InvalidOperation):continue
            if not capacity.is_finite() or capacity<=0:continue
            factor=spec.get('module_count') if category=='RAM' else 1
            if type(factor) is not int or factor<=0 or p.get('default_price_minor') is None:continue
            packages=math.ceil(Decimal(str(target))/(capacity*factor))
            if packages*factor>(8 if category=='RAM' else 4):continue
            group=(str(spec.get(group_field) or ''),memory_form(spec.get('form_factor')) or '') if category=='RAM' else (str(spec.get(group_field) or ''),'')
            groups[group].append((packages*p['default_price_minor'],p))
        for group in sorted(groups):
            best=min(groups[group],key=lambda v:(v[0],str(v[1]['id'])))[1]
            seeds[category].append(best)
    for category, values in sorted(pools.items()):
        counts[category] = len(values)
        # No missing-price candidate can establish a low-cost bound.
        cheap=sorted(values,key=lambda p:(p.get('default_price_minor') is None,p.get('default_price_minor') or 0,str(p['id'])))
        fast=sorted(values,key=lambda p:(not p.get('default_benchmark_eligible',False),-(p.get('default_benchmark_score') or 0),str(p['id'])))
        queues=defaultdict(list)
        for p in cheap: queues[family(p,specs.get(p['id'],{}))].append(p)
        seen=set(); selected=[]
        def add(p):
            if p['id'] not in seen: seen.add(p['id']);selected.append(p)
        if category=='GPU' and retained_psu_gpu_priority:
            for p in sorted((p for p in values if p['id'] in retained_psu_gpu_priority),
                            key=lambda p:-retained_psu_gpu_priority[p['id']]):add(p)
        for p in seeds.get(category,[]): add(p)
        # At most two same-snapshot, hard-qualified preference hints. Platform
        # and GPU budget-family reservations remain ahead of these hints.
        hints={pid:i for i,pid in enumerate(preference_ids)} if category in {'PCCase','GPU'} else {}
        for p in sorted((p for p in values if p['id'] in hints),key=lambda p:hints[p['id']])[:2]:add(p)
        # Preserve dated, recent families without excluding undated products.
        recent=sorted((p for p in values if p.get('_release_year') is not None),
            key=lambda p:(-p['_release_year'],p.get('default_price_minor') or 10**18,str(p['id'])))
        for p in recent[:2]:add(p)
        if category in {'PSU','CPUCooler','Motherboard','PCCase'}:
            supported=sorted(values,key=lambda p:(-sum(v is not None for k,v in specs.get(p['id'],{}).items() if k not in {'id','product_id','updated_at','created_at'}),p.get('default_price_minor') or 10**18,str(p['id'])))
            for p in supported[:2]:add(p)
        for p in cheap[:max(2,limit//5)]: add(p)
        for p in fast[:max(2,limit//5)]: add(p)
        # Rotate accurately identified families instead of keeping only one GPU.
        for depth in range(limit):
            for queue in queues.values():
                if len(selected)>=limit: break
                if depth<len(queue): add(queue[depth])
            if len(selected)>=limit: break
        for p in values:
            if p['id'] in mandatory_ids: add(p)
        chosen.extend(selected)
    return chosen, {'eligible_pool_counts':counts,'exclusions':dict(exclusions),'candidate_limit_per_role':limit,
        'scope':'bounded_catalog_candidates','common_socket_reservations':common_sockets,'selection':'price_performance_and_family_round_robin_not_dominance_proof'}, pending


def make_candidate(bundle, requirement, *, owned_item=None, locked=False, missing=()):
    p=bundle.product;spec=bundle.specs or {};category=p['category']
    factor=spec.get('module_count') if category=='RAM' else spec.get('pack_count') if category=='CaseFan' else 1
    if type(factor) is not int or factor<1: return None, 'sales_quantity_missing'
    acquisition='owned' if owned_item is not None and owned_item.acquisition=='owned' else 'new'
    price=project_price(bundle,pricing_mode=requirement.pricing_mode)
    if acquisition=='new' and (price.amount_minor is None or requirement.pricing_mode=='current_purchase' and price.status!='eligible'):
        return None,'price_unavailable'
    performance=project_performance(bundle)
    utility=evaluate_performance(performance,category,storage_type=spec.get('storage_type'))
    count=owned_item.quantity*factor if acquisition=='owned' else 0
    lock_count=owned_item.quantity*factor if owned_item is not None and (locked or owned_item.locked) else factor if locked else None
    max_installed=1 if category in SINGLE else max(count,lock_count or 0,8 if category=='RAM' else 12 if category=='CaseFan' else 4)
    extra_missing=tuple(sorted(set(missing)|set(utility.get('missing_metrics',[]) if category in {'CPU','GPU'} else [])))
    sources=[{k:r.get(k) for k in ('id','record_sha256','source_path','import_id')} for r in bundle.sources]
    return Candidate(key=str(p['id'])+':'+acquisition,product_id=p['id'],category=category,name=p['name'],specs=spec,
        spec_revision=p['spec_revision'],acquisition=acquisition,unit_price_minor=price.amount_minor if acquisition=='new' else None,
        units_per_package=factor,owned_units=count,max_purchase=0 if acquisition=='owned' else max(1 if category in SINGLE else 8,owned_item.quantity if owned_item is not None and (locked or owned_item.locked) else 0),
        max_installed=max_installed,locked_quantity=lock_count,tier='conditional_reference' if extra_missing else 'verified',
        family=family(p,spec),price=price.model_dump(mode='json'),performance=performance.model_dump(mode='json'),utility=utility,
        missing_fields=extra_missing,manufacturer_id=p.get('manufacturer_id'),manufacturer_name=p.get('manufacturer_name'),
        source={'catalog_sources':sources,'qualification_scope':'candidate_fields_only'}),None


def candidate_variants(bundle,requirement,*,owned_item=None,locked=False,missing=()):
    """Owned inventory and replenishment are separate supply paths, not copies."""
    candidates=[];reasons=[]
    candidate,reason=make_candidate(bundle,requirement,owned_item=owned_item,locked=locked,missing=missing)
    if candidate is not None:candidates.append(candidate)
    elif reason:reasons.append(reason)
    if owned_item is not None and owned_item.acquisition=='owned':
        # The user's existing lock applies to the retained physical inventory.
        # It must not force a second purchase when replenishment is optional.
        candidate,reason=make_candidate(bundle,requirement,missing=missing)
        if candidate is not None:candidates.append(candidate)
        elif reason:reasons.append(reason)
    return candidates,reasons


def qualify_utilities(candidates):
    """One comparable CPU/GPU axis per frozen solve, not per-item validity."""
    results={};conflicts={}
    for category in ('CPU','GPU'):
        group={c.key:c.performance for c in candidates if c.category==category}
        if not group:continue
        comparison=compare_performance(group,category)
        results.update(comparison['results'])
        if comparison['comparison_group_conflicts']:
            conflicts[category]=comparison['comparison_group_conflicts']
    return [replace(c,utility=results[c.key]) if c.key in results else c for c in candidates],conflicts


def included_candidates(candidate):
    """Only an explicit source-backed boxed CPU cooler is currently resolvable.

    A bare psu_included boolean has no capacity/identity. It is retained as a
    pending resource notice; it cannot manufacture a zero-price known PSU.
    """
    if candidate.category!='CPU' or candidate.specs.get('includes_cooler') is not True: return []
    records=candidate.source.get('catalog_sources',[])
    if not records: return []
    record=next((r for r in records if r.get('record_sha256')),None)
    if record is None: return []
    return [Candidate(key=candidate.key+':boxed_cooler',product_id=candidate.product_id,category='CPUCooler',
        name=candidate.name+' 附带散热器',specs={'sockets':[candidate.specs['socket']] if candidate.specs.get('socket') else None,
        'included_cooler':True},spec_revision=candidate.spec_revision,acquisition='included',max_purchase=0,max_installed=1,
        tier='conditional_reference',parent_key=candidate.key,resource_key='boxed_cooler',supplied_per_parent=1,
        source={'source_record_id':str(record['id']),'record_sha256':record['record_sha256'],
                'source_path':record['source_path'],'source_field':'cpu_specs.includes_cooler'},
        missing_fields=('included_cooler_thermal_capacity',))]


class PostgresBuildCandidates:
    def __init__(self,engine,policy=None,preference_search=None,identity_service=None):
        self.catalog=PostgresCatalogReads(engine);self.policy=policy or SolverPolicy()
        self.preference_search=preference_search
        self.identity_service=identity_service

    @asynccontextmanager
    async def snapshot(self,uid,requirement_id,request,*,trusted_run_id=None,progress=None):
        async with self.catalog.snapshot() as session:
            c=session.connection
            from app.infrastructure.persistence.solver_policy import load_solver_policy
            solver_identity=await load_solver_policy(c)
            root=await owned(c,'requirements',uid,requirement_id)
            historical=None
            if trusted_run_id is not None:
                from app.infrastructure.persistence.automation_context import validate_save_only_context_on
                run=await owned(c,'runs',uid,trusted_run_id)
                operation=await owned(c,'operations',uid,run['operation_id'])
                historical=await validate_save_only_context_on(c,uid,run,operation,
                    expected_requirement_revision_id=request.expected_requirement_revision_id,
                    expected_build_version_id=request.expected_build_version_id)
            if root['state']!='active' or historical is None and root['current_revision_id']!=request.expected_requirement_revision_id:
                raise StateError('VERSION_CONFLICT','需求已经更新或不可用')
            rev=await owned(c,'requirement_revisions',uid,request.expected_requirement_revision_id)
            req=RequirementDraft.model_validate(rev['payload'])
            preference_snapshot = (await self.identity_service.snapshot_preferences(uid,
                domain_key=root.get('domain_key') or 'pc_tower',
                recipient=req.recipient,exceptions=req.preference_exceptions,
                usage=[key for key,value in req.usage_weights.items() if value] or None)
                if self.identity_service is not None else {})
            base=None
            if request.build_id is not None:
                build=await owned(c,'builds',uid,request.build_id)
                if build['requirement_id']!=requirement_id or historical is None and build['current_version_id']!=request.expected_build_version_id:
                    raise StateError('VERSION_CONFLICT','换件基线或当前方案已经改变')
                if request.expected_build_version_id is not None:
                    base=await version_read(c,uid,request.expected_build_version_id)
                    if base['build_id']!=request.build_id: raise StateError('VERSION_CONFLICT','换件基线不匹配')
            retained=retained_baseline_items(base,request,req)
            replacement_originals=replacement_original_products(base,request,req)
            targets=[item for item in base['items'] if item['slot_key'] in request.replace_slot_keys] if base else []
            replacement_scope=(ReplacementScope(frozenset(item['category'] for item in targets),{
                f"{item['product_id']}:{item['acquisition']}":baseline_projection(item)|{
                    'installed_components':{c['resource_key']:c['installed_quantity'] for c in item.get('components',())
                                            if c['installed_quantity']}}
                for item in retained}) if targets else None)
            if progress is not None:await progress('catalog_load','running')
            rows=await session._rows(product_statement().where(s.products.c.status=='catalogued').order_by(s.products.c.id))
            # Read only existing source years; no inferred dates or data writes.
            year_rows=await session._rows(sa.select(s.source_records.c.product_id,
                sa.func.jsonb_path_query_array(s.source_records.c.raw_jsonb,sa.literal_column("'$.**.releaseYear'::jsonpath")).label('years'),
                s.source_records.c.id,s.source_records.c.record_sha256))
            year_values=defaultdict(set);year_evidence=defaultdict(list)
            for row in year_rows:
                for value in row['years'] or []:
                    if str(value).isdigit() and 1900<=int(value)<=date.today().year:
                        year_values[row['product_id']].add(int(value))
                        year_evidence[row['product_id']].append({'source_record_id':str(row['id']),'sha256':row['record_sha256']})
            release_years={pid:next(iter(values)) for pid,values in year_values.items() if len(values)==1}
            rows=[dict(p,**({'_release_year':release_years[p['id']]} if p['id'] in release_years else {})) for p in rows]
            specs={}
            for category in {p['category'] for p in rows}:
                table=s.SPEC_TABLES[category]
                specs.update({r['product_id']:r for r in await session._rows(sa.select(table))})
            if progress is not None:await progress('catalog_load','succeeded',counts={'products':len(rows)})
            owned_by={i.product_id:i for i in req.owned_items}
            mandatory=set(owned_by)|set(req.locked_items)
            mandatory|={i['product_id'] for i in retained}
            retained_ids={i['product_id'] for i in retained}
            mandatory-=replacement_originals-retained_ids
            if not mandatory<={p['id'] for p in rows}: raise StateError('PRODUCT_NOT_FOUND','锁件、已有件或换件基线存在不可用商品',404)
            from app.domain.preference_consumption import preference_checks
            preference_results={p['id']:preference_checks(p,specs.get(p['id'],{}),preference_snapshot) for p in rows}
            eligible_rows=[p for p in rows if (p['id'] not in replacement_originals or p['id'] in retained_ids)
                and (not replacement_scope or p['id'] in retained_ids or p['category'] in replacement_scope.categories)
                and (p['id'] in mandatory or not preference_results[p['id']]['excluded'])]
            gpu_priority=_retained_psu_gpu_priority(eligible_rows,specs,req,base,retained,targets,self.policy)
            hints,soft_diagnostic=await preference_hints(self.preference_search,req,preference_snapshot)
            selected,diag,pending=bounded_pool(eligible_rows,specs,req,mandatory,self.policy.expanded_per_role,hints,
                policy=self.policy,retained_psu_gpu_priority=gpu_priority)
            diag['release_year_policy']={'as_of':date.today().isoformat(),'existing_unambiguous_products':len(release_years),
                'conflicting_products':sum(len(values)>1 for values in year_values.values()),
                'basis':'source_metadata_soft_hint_not_verified_launch_date','unknown_retained':True}
            diag['preference_excluded_count']=sum(p['id'] not in mandatory and preference_results[p['id']]['excluded'] for p in rows)
            diag['replacement_original_product_ids']=sorted(str(pid) for pid in replacement_originals)
            if targets:
                diag['replacement_targets']=[{'slot_key':item['slot_key'],'category':item['category'],
                    'product_id':str(item['product_id']),'product_name':(item.get('fact_snapshot') or {}).get('product_name')}
                    for item in targets]
            diag.update(soft_diagnostic)
            ids=[p['id'] for p in selected];bundles=[]
            for start in range(0,len(ids),200): bundles.extend(await session.read_products(ids[start:start+200]))
            candidates=[];unusable=[]
            baseline={(i['product_id'],i['acquisition']):i for i in retained}
            activity_remaining=Counter(bundle.product['category'] for bundle in bundles)
            activity_products={}
            for bundle in bundles:
                category=bundle.product['category']
                if progress is not None and category not in activity_products:
                    activity_products[category]=set()
                    await progress('candidates','running',category=category)
                pid=bundle.product['id'];owned_item=owned_by.get(pid)
                variants,reasons=candidate_variants(bundle,req,owned_item=owned_item,locked=pid in req.locked_items,missing=pending.get(pid,()))
                if progress is not None and variants:activity_products[category].add(pid)
                for reason in reasons:
                    unusable.append({'product_id':str(pid),'category':bundle.product['category'],'reason':reason})
                if (pid,'owned') in baseline and not any(v.acquisition=='owned' for v in variants):
                    raise StateError('OWNED_BASELINE_MISSING','未授权换件槽位的已有商品须在需求中声明持有',422)
                for candidate in variants:
                    identity=(pid,candidate.acquisition)
                    if pid in replacement_originals and identity not in baseline:continue
                    if replacement_scope and not replacement_scope.permits(candidate):continue
                    if identity in baseline:
                        item=baseline[identity]
                        if item['spec_revision']!=candidate.spec_revision: raise StateError('VERSION_CONFLICT','未授权换件槽位的规格已变更')
                        candidate=replace(candidate,acquisition=item['acquisition'],key=str(pid)+':'+item['acquisition'],
                            locked_quantity=item['installed_quantity'],max_purchase=item['purchase_quantity'],
                            source={**candidate.source,'baseline_item':baseline_projection(item),'fixed_purchase_quantity':item['purchase_quantity'],
                                    'baseline_slot_key':item['slot_key']})
                    candidates.append(candidate)
                    for child in included_candidates(candidate):
                        if replacement_scope and not replacement_scope.permits(child,candidate):continue
                        if identity in baseline:
                            quantity=replacement_scope.retained[candidate.key]['installed_components'][child.resource_key]
                            child=replace(child,locked_quantity=quantity)
                        candidates.append(child)
                activity_remaining[category]-=1
                if progress is not None and activity_remaining[category]==0:
                    await progress('candidates','succeeded',category=category,
                        counts={'products':len(activity_products[category])})
            candidates=[replace(candidate,source={**candidate.source,
                **({'retained_psu_catalog_priority':gpu_priority[candidate.product_id]} if candidate.product_id in gpu_priority else {}),
                'release_year':release_years.get(candidate.product_id),
                'release_year_as_of':date.today().isoformat(),
                'release_year_basis':'unverified_source_metadata_soft_hint',
                'release_year_sources':year_evidence.get(candidate.product_id,[]),
                'preference_soft_score':preference_checks({'id':candidate.product_id,'category':candidate.category,
                    'manufacturer_id':candidate.manufacturer_id},candidate.specs,preference_snapshot)['soft_score']})
                for candidate in candidates]
            candidates,group_conflicts=qualify_utilities(candidates)
            diag['performance_comparison_group_conflicts']=group_conflicts
            if progress is not None:await progress('load_facts','running')
            facts=tuple(await load_facts(c,list({p.product_id for p in candidates})))
            if progress is not None:await progress('load_facts','succeeded',counts={'facts':len(facts)})
            diag.update(unusable=unusable,unresolved_features=list(req.must_have_features),
                unsupported_size_limits=[k for k in req.size_limits if k.split(':')[-1] not in {'length_mm','height_mm','radiator_size_mm','slot_width'}],
                full_catalog_counts=dict(Counter(p['category'] for p in rows)),selected_counts=dict(Counter(p.category for p in candidates)),
                base_version_id=str(request.expected_build_version_id) if base else None,
                replace_slot_keys=list(request.replace_slot_keys),no_model_calls=True)
            versions={str(k):str(v) for k,v in session.snapshot_info.items()}
            versions.update(solver_identity)
            versions['price_evidence_policy']=PRICE_EVIDENCE_POLICY_VERSION
            if preference_snapshot:
                versions['preference_profile_revision']=str(preference_snapshot['profile_revision'])
                versions['preference_snapshot_sha256']=canonical_hash(preference_snapshot)
            versions['candidate_snapshot_sha256']=canonical_hash([(p.key,p.spec_revision,p.unit_price_minor,p.units_per_package,p.owned_units,p.locked_quantity,p.specs,p.price,
                p.performance|{'metrics':sorted(p.performance.get('metrics',[]),key=canonical_hash)},p.source) for p in candidates])
            versions['rule_fact_generation']=canonical_hash(sorted((str(f.id),f.fact_version,f.evidence.get('content_sha256')) for f in facts))
            if base: versions['base_build_version_id']=str(base['id'])
            yield CandidateSnapshot(req,tuple(candidates),facts,request.options.model_dump(),versions,diag,rev['id'],
                preference_snapshot,replacement_scope)
