"""CP-SAT in a frozen candidate scope; final business qualification is independent."""
from dataclasses import asdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from itertools import combinations
import math
from time import monotonic
from uuid import NAMESPACE_URL, uuid5

from ortools.sat.python import cp_model

from app.domain.compatibility import CompatibilityService, memory_form
from app.domain.hardware_checks import CheckContext, InstalledPart
from app.domain.optimizer_contracts import CORE_ROLES, TIERS, Selection, SolverPolicy, capacity_reference, supporting_specs
from app.domain.power import PowerService, one_value


def _positive(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (ValueError, TypeError, InvalidOperation):
        return None


def _part(c, quantity=1):
    return InstalledPart(uuid5(NAMESPACE_URL, 'm5:' + c.key), c.product_id, c.category,
                         c.name, c.specs, quantity, c.acquisition, c.locked_quantity is not None,
                         manufacturer_name=c.manufacturer_name)


def _dimension(c, scale):
    # M4 satisfaction saturates at its reference anchor; that is useful for
    # explaining a baseline, but cannot rank a faster CPU/GPU above that anchor.
    # Use the same qualified components with a strictly monotone bounded map.
    # Raw CPU and GPU scores still never share a comparison axis.
    components = c.utility.get('components', []) if c.category in {'CPU','GPU'} else []
    if components and c.utility.get('utility') is not None:
        values=[]
        for component in components:
            value=_positive(component.get('raw_value'));anchor=_positive(component.get('anchor_value'))
            weight=_positive(component.get('weight'))
            if value is None or anchor is None or weight is None:return None
            values.append((value/(anchor+value),weight))
        fit=sum(value*weight for value,weight in values)/sum(weight for _,weight in values)
        return int((fit*scale).quantize(Decimal(1),rounding=ROUND_HALF_UP))
    value = c.utility.get('utility')
    if value is None: return None
    try:
        d = Decimal(str(value))
        if not d.is_finite() or d < 0 or d > 1: return None
        return int((d * scale).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError): return None


def _capacity_target(snapshot, category, policy):
    return capacity_reference(snapshot.requirement,category,policy)


def _fit_axes(model, snapshot, candidates, n, z, policy, categories):
    """Comparable strategies exclude missing observations only within this solve.

    An explicitly retained unknown item stays retained; its axis is unavailable,
    rather than zero. The separate cost profile still admits unknown candidates.
    """
    axes = {}
    for category in categories:
        group = [c for c in candidates if c.category == category]
        field = {'RAM': 'module_capacity_gb', 'Storage': 'capacity_gb'}.get(category)
        values = {c.key: (_positive(c.specs.get(field)) if field else _dimension(c, policy.utility_scale)) for c in group}
        unknown = [c for c in group if values[c.key] is None]
        known = [c for c in group if values[c.key] is not None]
        if not known or any(c.locked_quantity for c in unknown): continue
        for c in unknown: model.add(z[c.key] == 0)
        if field:
            target = math.ceil(_capacity_target(snapshot, category, policy) * 1000)
            capacity = sum(int(values[c.key] * 1000) * n[c.key] for c in known)
            # Integer division after saturation is monotone in actual installed GB.
            capped = model.new_int_var(0, target, 'capped_capacity:' + category)
            model.add_min_equality(capped, [capacity, target])
            fit = model.new_int_var(0, policy.utility_scale, 'capacity_fit:' + category)
            model.add_division_equality(fit, capped * policy.utility_scale, target)
            axes[category] = fit
            if category=='Storage' and any(snapshot.requirement.usage_weights.get(k,0)>0 for k in ('gaming','editing')):
                ssds=[c for c in known if str(c.specs.get('storage_type') or '').upper()=='SSD']
                if ssds:
                    ssd_capacity=sum(int(values[c.key]*1000)*n[c.key] for c in ssds)
                    ssd_capped=model.new_int_var(0,target,'ssd_capped_capacity')
                    model.add_min_equality(ssd_capped,[ssd_capacity,target])
                    ssd_fit=model.new_int_var(0,policy.utility_scale,'ssd_capacity_fit')
                    model.add_division_equality(ssd_fit,ssd_capped*policy.utility_scale,target)
                    axes['Storage:system_ssd']=ssd_fit
        else:
            axes[category] = sum(values[c.key] * z[c.key] for c in known)
    return axes


def _reference_resource_fit(model, snapshot, candidates, n, policy):
    """Prefer known desktop modules and, for interactive uses, an SSD system disk.

    These tie-breaks cannot trade away attained CPU/GPU/capacity satisfaction or
    bypass a known compatibility failure. Unknown forms/media remain admitted.
    """
    preferred=[]
    matches=[n[c.key] for c in candidates if c.category=='RAM' and memory_form(c.specs.get('form_factor'))==policy.reference_memory_form]
    if matches:
        fit=model.new_int_var(0,1,'reference_resource:RAM')
        model.add_min_equality(fit,[sum(matches),1]);preferred.append(fit*policy.reference_resource_scale)
    if any(snapshot.requirement.usage_weights.get(k,0)>0 for k in ('gaming','editing')):
        matches=[int(_positive(c.specs.get('capacity_gb'))*1000)*n[c.key] for c in candidates
            if c.category=='Storage' and str(c.specs.get('storage_type') or '').upper()==policy.interactive_system_storage_type
            and _positive(c.specs.get('capacity_gb')) is not None]
        if matches:
            target=_capacity_target(snapshot,'Storage',policy)*1000
            capped=model.new_int_var(0,target,'reference_system_storage_capacity')
            model.add_min_equality(capped,[sum(matches),target])
            fit=model.new_int_var(0,policy.reference_resource_scale,'reference_system_storage_fit')
            model.add_division_equality(fit,capped*policy.reference_resource_scale,target);preferred.append(fit)
    return sum(preferred),len(preferred)*policy.reference_resource_scale


def _support_fit(model, snapshot, candidates, n, z, policy):
    """Known DC subtotal versus policy headroom: soft, never a new hard gate.

    Missing power is not zero actual consumption; independent M3 qualification
    retains that uncertainty. This axis only measures the available subtotal.
    """
    terms=[];upper=0
    for c in candidates:
        if c.category in {'PSU','PCCase'}:continue
        if c.category=='CPUCooler' and any(v.parent_key==c.key and v.category=='CaseFan' for v in candidates):continue
        ctx=CheckContext((_part(c),),snapshot.requirement.model_dump(mode='json'),snapshot.facts,options=snapshot.options)
        report=PowerService().check(ctx)
        for item in report['items']:
            value=item.get('unit_w')
            if value is not None:
                units=int(value*1000);terms.append(units*n[c.key]);upper+=units*c.max_installed
    psus=[c for c in candidates if c.category=='PSU']
    known=[c for c in psus if _positive(c.specs.get('wattage_w')) is not None]
    if not terms or not known:return None
    load=model.new_int_var(1,max(upper,1),'support:known_load')
    model.add_max_equality(load,[sum(terms),1])
    rating=sum(int(_positive(c.specs.get('wattage_w'))*1000)*z[c.key] for c in known)
    # Unknown PSU remains selectable with a neutral, explicitly unverified fit.
    numerator=model.new_int_var(0,max(int(_positive(c.specs['wattage_w'])*1000) for c in known)*policy.utility_scale,'support:numerator')
    model.add(numerator==rating*(policy.headroom_load_percent*policy.utility_scale//100))
    raw=model.new_int_var(0,max(1,upper)*policy.utility_scale*1000,'support:ratio')
    model.add_division_equality(raw,numerator,load)
    capped=model.new_int_var(0,policy.utility_scale,'support:capped')
    model.add_min_equality(capped,[raw,policy.utility_scale])
    fit=model.new_int_var(0,policy.utility_scale,'support:headroom')
    model.add(fit==capped).only_enforce_if([z[c.key].Not() for c in psus if c not in known])
    for c in psus:
        if c not in known:model.add(fit==policy.utility_scale//2).only_enforce_if(z[c.key])
    return fit


def _supporting_axes(model, candidates, z, categories):
    groups = {}
    for c in candidates:
        if c.category not in categories:
            continue
        for field, value in supporting_specs(c.category, c.specs).items():
            groups.setdefault((c.category, field), {})[c.key] = value
    axes = []
    for (category, field), values in groups.items():
        if len(set(values.values())) < 2:
            continue
        floor = min(values.values())
        keys = [c.key for c in candidates if c.category == category]
        terms = [values.get(key, floor) * z[key] for key in keys]
        fit = model.new_int_var(0, 100, f'support_fit:{category}:{field}')
        if category == 'RAM':
            active_terms = [term + 100*(1-z[key]) for key,term in zip(keys,terms)]
            model.add_min_equality(fit, active_terms)
        else:
            model.add_max_equality(fit, terms)
        axes.append(fit)
    return axes


def _scope(snapshot, tier, limit):
    groups = {}
    by_key = {c.key: c for c in snapshot.candidates}
    for c in snapshot.candidates:
        if c.tier not in TIERS or TIERS.index(c.tier) > TIERS.index(tier): continue
        if snapshot.replacement_scope and not snapshot.replacement_scope.permits(c, by_key.get(c.parent_key)):continue
        groups.setdefault(c.category, []).append(c)
    result = []
    for category, group in groups.items():
        # Preserve every lock, parent resource, family and evidence tier before
        # filling by the repository's stable price/quality order.
        mandatory = [c for c in group if c.locked_quantity is not None or c.parent_key]
        chosen = {c.key: c for c in mandatory}
        req = snapshot.requirement
        if category in (req.quality_priority_categories or ('Motherboard','PSU','RAM','Storage')) and (
                req.quality_priority_categories or any(req.usage_weights.get(k,0)>0 for k in ('gaming','editing'))):
            ranked = [(sum(supporting_specs(category,c.specs).values()),c) for c in group
                      if c.unit_price_minor is not None and (req.budget_minor is None or c.unit_price_minor <= req.budget_minor//5)]
            ranked.sort(key=lambda item:(-item[0],item[1].unit_price_minor,item[1].key))
            for value, candidate in ranked[:2]:
                if value and len(chosen)<limit:
                    chosen.setdefault(candidate.key,candidate)
        families = {}
        for c in group:
            families.setdefault((c.family or c.key, c.tier), []).append(c)
        for family in families.values():
            if len(chosen) >= limit: break
            chosen.setdefault(family[0].key, family[0])
        for c in group:
            if len(chosen) >= limit: break
            chosen.setdefault(c.key, c)
        result.extend(chosen.values())
    # A selected resource cannot dangle when its parent was clipped.
    for c in tuple(result):
        if c.parent_key and c.parent_key in by_key and c.parent_key not in {v.key for v in result}:
            result.append(by_key[c.parent_key])
    return tuple(sorted(result, key=lambda c:c.key))


def _compile(snapshot, candidates, policy):
    model = cp_model.CpModel()
    q, n, z = {}, {}, {}
    eligible = {}
    missing = []
    for c in candidates:
        reason = None
        if c.acquisition not in {'new', 'owned', 'included'}: reason = 'acquisition'
        elif not isinstance(c.units_per_package, int) or isinstance(c.units_per_package, bool) or c.units_per_package <= 0: reason = 'package_quantity'
        elif c.acquisition == 'new' and (type(c.unit_price_minor) is not int or c.unit_price_minor <= 0): reason = 'price'
        elif c.acquisition == 'included' and (not c.parent_key or c.supplied_per_parent <= 0): reason = 'included_supply'
        elif c.max_installed <= 0 or c.max_purchase < 0: reason = 'quantity_bound'
        if reason:
            missing.append({'candidate_key':c.key, 'field':reason})
            continue
        eligible[c.key] = c
        q[c.key] = model.new_int_var(0, c.max_purchase if c.acquisition == 'new' else 0, 'q:' + c.key)
        n[c.key] = model.new_int_var(0, c.max_installed, 'n:' + c.key)
        z[c.key] = model.new_bool_var('z:' + c.key)
        model.add(n[c.key] >= z[c.key]);model.add(n[c.key] <= c.max_installed*z[c.key])
        if c.acquisition == 'new':
            model.add(n[c.key] <= c.units_per_package*q[c.key])
            model.add(q[c.key] <= c.max_purchase*z[c.key])
            # Buy the least number of whole packages for this installation.
            fixed_purchase = c.source.get('fixed_purchase_quantity')
            baseline = c.source.get('baseline_item')
            if fixed_purchase is None and baseline and c.locked_quantity is not None:
                fixed_purchase = baseline.get('purchase_quantity')
            if fixed_purchase is not None:
                model.add(q[c.key] == fixed_purchase)
            else:
                model.add(n[c.key] >= (q[c.key]-1)*c.units_per_package+1).only_enforce_if(z[c.key])
        elif c.acquisition == 'owned': model.add(n[c.key] <= c.owned_units)
        if c.locked_quantity is not None: model.add(n[c.key] == c.locked_quantity)
    candidates = tuple(eligible.values())
    if snapshot.replacement_scope:
        for key,item in snapshot.replacement_scope.retained.items():
            if key not in eligible:
                model.add(False)  # This tier cannot represent an unchanged baseline slot.
                continue
            model.add(n[key] == item['installed_quantity'])
            model.add(q[key] == item['purchase_quantity'])
            children={c.resource_key:c.key for c in candidates if c.parent_key==key}
            for resource,quantity in item['installed_components'].items():
                if resource not in children:
                    model.add(False)
                else:
                    model.add(n[children[resource]] == quantity)
    by_category = {}
    for c in candidates: by_category.setdefault(c.category, []).append(c)
    for c in candidates:
        if c.acquisition == 'included':
            parent = eligible.get(c.parent_key)
            if parent is None: model.add(z[c.key] == 0)
            else:
                model.add(z[c.key] <= z[parent.key])
                supply = q[parent.key] if parent.acquisition == 'new' else parent.owned_units // parent.units_per_package
                model.add(n[c.key] <= supply*c.supplied_per_parent)
    req = snapshot.requirement
    def count(category): return sum(n[c.key] for c in by_category.get(category, []))
    for role in CORE_ROLES: model.add(count(role) == 1)
    gpu_required = req.allow_discrete_gpu
    model.add(count('GPU') == int(gpu_required))
    model.add(count('RAM') >= 1);model.add(count('Storage') >= 1)
    if req.required_storage_type:
        for c in by_category.get('Storage', []):
            if c.specs.get('storage_type') != req.required_storage_type:
                model.add(z[c.key] == 0)
    for role in set(req.included_categories)-set(CORE_ROLES)-{'GPU','RAM','Storage'}: model.add(count(role) >= 1)
    cost = sum(c.unit_price_minor*q[c.key] for c in candidates if c.acquisition == 'new')
    if req.budget_minor is not None: model.add(cost <= req.budget_minor)
    for pid in req.locked_items:
        matches = [z[c.key] for c in candidates if c.product_id == pid]
        model.add(sum(matches) >= 1)
    for category, minimum in req.minimum_capacities.items():
        field = {'RAM':'module_capacity_gb', 'Storage':'capacity_gb', 'GPU':'vram_gb'}.get(category)
        if field:
            unknown = [c for c in by_category.get(category, []) if _positive(c.specs.get(field)) is None]
            expr = sum(int((_positive(c.specs.get(field)) or 0)*1000)*n[c.key] for c in by_category.get(category, []))
            if unknown:
                all_known=model.new_bool_var('capacity_known:' + category)
                model.add(sum(z[c.key] for c in unknown)==0).only_enforce_if(all_known)
                model.add(sum(z[c.key] for c in unknown)>=1).only_enforce_if(all_known.Not())
                model.add(expr >= math.ceil(minimum*1000)).only_enforce_if(all_known)
            else:model.add(expr >= math.ceil(minimum*1000))
    ram = by_category.get('RAM', [])
    if req.ram_configuration:
        model.add(count('RAM') == req.ram_configuration.module_count)
        for c in ram:
            if _positive(c.specs.get('module_capacity_gb')) != req.ram_configuration.module_capacity_gb:
                model.add(z[c.key] == 0)
    # A bank cannot mix incompatible physical module forms or DDR generations,
    # even when the motherboard's own module-form field is absent.
    for a,b in combinations(ram,2):
        fa,fb=memory_form(a.specs.get('form_factor')),memory_form(b.specs.get('form_factor'))
        ta,tb=a.specs.get('ram_type'),b.specs.get('ram_type')
        if (fa and fb and fa!=fb) or (ta and tb and ta!=tb):model.add(z[a.key]+z[b.key]<=1)
    for subject in by_category.get('Motherboard', []) + by_category.get('CPU', []):
        if subject.category == 'Motherboard' and _positive(subject.specs.get('ram_slots')) is not None:
            model.add(count('RAM') <= int(subject.specs['ram_slots'])).only_enforce_if(z[subject.key])
        capacities = [_positive(c.specs.get('module_capacity_gb')) for c in ram]
        max_ram = _positive(subject.specs.get('max_memory_gb'))
        if max_ram is not None and all(x is not None for x in capacities):
            model.add(sum(int(v*1000)*n[c.key] for c,v in zip(ram,capacities)) <= int(max_ram*1000)).only_enforce_if(z[subject.key])
    # Pair rules come from M3, but aggregate quantity constraints are encoded
    # separately: running a 1-module pair must not decide the final DIMM count.
    pair_excluded = {'ram_slots','ram_capacity','storage_slot_occupancy','slot_sharing','integrated_graphics','display_output','discrete_gpu_permission'}
    pair_categories = {frozenset(x) for x in [('CPU','Motherboard'),('CPU','RAM'),('CPU','CPUCooler'),('Motherboard','RAM'),('PCCase','GPU'),('PCCase','PSU'),('PCCase','CPUCooler'),('PCCase','Motherboard')]}
    for a,b in combinations(candidates,2):
        if frozenset((a.category,b.category)) not in pair_categories: continue
        ctx = CheckContext((_part(a),_part(b)), req.model_dump(mode='json'), snapshot.facts, options=snapshot.options)
        checks = CompatibilityService().check(ctx)
        if any(x.status=='fail' and x.rule_id not in pair_excluded for x in checks): model.add(z[a.key]+z[b.key] <= 1)
    # Reuse M3's own mode-specific unit budgets as a safe known subtotal.
    # Unknown components contribute no bound (never fabricate a known total).
    # Cooler parents whose fans can be represented by children contribute zero
    # here to avoid double counting; independent finalization charges actual use.
    power_terms=[];rail_terms=[]
    for c in candidates:
        if c.category in {'PSU','PCCase'}:continue
        if c.category=='CPUCooler' and any(v.parent_key==c.key and v.category=='CaseFan' for v in candidates):continue
        ctx=CheckContext((_part(c),),req.model_dump(mode='json'),snapshot.facts,options=snapshot.options)
        report=PowerService().check(ctx)
        for item in report['items']:
            value=item.get('unit_w')
            if value is not None:
                power_terms.append(int(value*1000)*n[c.key])
                if c.category in {'CPU','GPU'} and item.get('assumed') is False:
                    rail_terms.append(int(value*1000)*n[c.key])
    for psu in by_category.get('PSU',[]):
        rating=_positive(psu.specs.get('wattage_w'))
        if rating is not None:model.add(sum(power_terms)<=int(rating*1000)).only_enforce_if(z[psu.key])
        ctx=CheckContext((_part(psu),),req.model_dump(mode='json'),snapshot.facts,options=snapshot.options)
        rail,_=one_value(ctx,_part(psu),'12v_output')
        if rail is not None:model.add(sum(rail_terms)<=int(rail*1000)).only_enforce_if(z[psu.key])
    resources={}
    for c in candidates:
        if c.parent_key and c.resource_key:
            resources.setdefault((c.parent_key,c.resource_key),[]).append(c)
    for (parent_key,_),children in resources.items():
        parent=eligible.get(parent_key)
        if parent is not None:
            supply=q[parent.key] if parent.acquisition=='new' else parent.owned_units//parent.units_per_package
            # Divergent source quantities are not a reason to mint more stock.
            model.add(sum(n[c.key] for c in children)<=supply*min(c.supplied_per_parent for c in children))
    # Same SKU represented as owned/new must not create a duplicate singleton.
    for c in candidates:
        if req.require_integrated_graphics or not gpu_required:
            if c.category == 'CPU' and c.specs.get('has_igpu') is False: model.add(z[c.key]==0)
            if not gpu_required and c.category == 'Motherboard' and c.specs.get('display_outputs') == []: model.add(z[c.key]==0)
    return model,candidates,q,n,z,cost,missing


def _pareto(solutions):
    # Missing performance is not zero; compare only exactly equal known axes.
    front=[]
    for a in solutions:
        axes=a['objective_dimensions']
        dominated=False
        for b in solutions:
            other=b['objective_dimensions']
            if a is b or set(axes)!=set(other):continue
            weak=b['total_minor']<=a['total_minor'] and all(other[k]>=axes[k] for k in axes)
            strict=b['total_minor']<a['total_minor'] or any(other[k]>axes[k] for k in axes)
            if weak and strict:dominated=True;break
        if not dominated:front.append(a)
    return front


class BuildOptimizer:
    def __init__(self, policy=None): self.policy=policy or SolverPolicy()

    def solve(self, snapshot, *, verified_only=False, finalize=None):
        policy=self.policy;start=monotonic();deadline=start+policy.time_limit_seconds
        base={'policy_version':policy.version,'scope':'frozen_candidate_snapshot',
              'data_versions':snapshot.data_versions,'solutions':[],'conditional_candidates':[],
              'has_candidate':False,'delivery_kind':'no_candidate','diagnostics':[],
              'checkpoint':{'nogoods':[]},'solver_status_metadata':[]}
        if finalize is None:return base|{'status':'failed','error_code':'FINALIZER_REQUIRED'}
        if len({c.key for c in snapshot.candidates})!=len(snapshot.candidates):return base|{'status':'failed','error_code':'DUPLICATE_CANDIDATE_KEY'}
        accepted=[];seen=set();nogoods=[];finalizations=0;all_missing=[];all_infeasible=True
        # The repository can legitimately return no candidates after current
        # offer/package/identity admission. That is an explicit data gap, not
        # a timeout or a proof that compatible hardware does not exist.
        required=set(CORE_ROLES)|{'RAM','Storage'}|set(snapshot.requirement.included_categories)
        if snapshot.requirement.allow_discrete_gpu:required.add('GPU')
        present={c.category for c in snapshot.candidates}
        data_reasons={'price_unavailable':'price','sales_quantity_missing':'quantity',
                      'identity_unavailable':'identity','identity_missing':'identity'}
        grouped_missing={}
        for row in snapshot.diagnostics.get('unusable',[]):
            role=row.get('category');reason=row.get('reason')
            if role in required-present and reason in data_reasons:
                key=(role,reason)
                grouped_missing.setdefault(key,[]).append(row.get('product_id'))
        for (role,reason),ids in grouped_missing.items():
            all_missing.append({'category':role,'field':data_reasons[reason],
                                'reason':reason,'affected_product_ids':ids,
                                'pricing_mode':snapshot.requirement.pricing_mode})
        tiers=TIERS[:1] if verified_only else TIERS
        # Independent objectives sample a Pareto front; they are not a learned
        # weighted sum or a claim of complete Pareto enumeration.
        profiles=['balanced','CPU','GPU','cost']
        usage=snapshot.requirement.usage_weights
        if usage and max(usage,key=usage.get) in {'gaming','editing'}:profiles=['balanced','GPU','CPU','cost']
        psu_catalog_fit=any(c.source.get('retained_psu_catalog_priority') for c in snapshot.candidates)
        if psu_catalog_fit:profiles.insert(1,'retained_psu_fit')
        priorities = snapshot.requirement.quality_priority_categories
        supporting_categories = priorities or ('Motherboard', 'PSU', 'RAM', 'Storage')
        if priorities or (policy.max_results > 1 and any(usage.get(k,0)>0 for k in ('gaming','editing'))):
            profiles.insert(1, 'support')
        has_soft_fit = any(c.source.get('preference_soft_score') for c in snapshot.candidates)
        if has_soft_fit: profiles.insert(-1,'preference')
        for ti,tier in enumerate(tiers):
            tier_deadline=deadline if verified_only or tier==TIERS[-1] else min(deadline-policy.conditional_reserved_seconds, start+policy.time_limit_seconds*policy.max_verified_fraction*(ti+1))
            if tier_deadline<=monotonic():continue
            tier_finalize_limit = policy.max_finalizations if verified_only or tier==TIERS[-1] else min(policy.max_finalizations,finalizations+max(1,policy.max_finalizations//4))
            for scope_name,limit in [('initial',policy.initial_per_role),('expanded',policy.expanded_per_role)]:
                # Initial clipping and higher-evidence tiers cannot consume the
                # expanded/conditional deadline or all lazy-recheck attempts.
                scope_deadline = monotonic()+max(0,tier_deadline-monotonic())*.55 if scope_name=='initial' else tier_deadline
                scope_finalize_limit = min(tier_finalize_limit,finalizations+max(1,(tier_finalize_limit-finalizations)//2)) if scope_name=='initial' else tier_finalize_limit
                cs=_scope(snapshot,tier,limit)
                if not cs:continue
                original,cs,q,n,z,cost,missing=_compile(snapshot,cs,policy);all_missing.extend(missing)
                keys=[c.key for c in cs];vars_=[q[k] for k in keys]+[n[k] for k in keys]
                for pi,profile in enumerate(profiles):
                    if profile in {'CPU','GPU'} and not any(c.category==profile for c in cs):continue
                    # Independent profiles inherit hard nogoods only. A CPU
                    # extreme must not forbid the GPU extreme's best family.
                    model=original.clone()
                    for ng in nogoods:
                        if set(ng)<=set(keys):model.add_forbidden_assignments(vars_,[[ng.get(k,(0,0))[0] for k in keys]+[ng.get(k,(0,0))[1] for k in keys]])
                    req=snapshot.requirement
                    quality_first=(req.budget_minor is not None and req.budget_minor>=policy.workload_budget_minor
                        and not req.owned_items and not req.locked_items and not req.allowed_change_categories
                        and any(req.usage_weights.get(k,0)>0 for k in ('gaming','editing')))
                    if profile == 'support':
                        supporting = _supporting_axes(model,cs,z,supporting_categories)
                        if not supporting: continue
                        axes = _fit_axes(model,snapshot,cs,n,z,policy,('CPU','GPU','RAM','Storage'))
                        baseline = next((v['objective_dimensions'] for v in reversed(accepted)
                                         if 'balanced' in v['matched_profiles']), {})
                        for category in ('CPU','GPU'):
                            if category in axes and category in baseline:
                                model.add(axes[category] >= baseline[category] * 85 // 100)
                        for axis,dimension in (('RAM','RAM:capacity_fit'),('Storage','Storage:capacity_fit'),
                                               ('Storage:system_ssd','Reference:system_storage')):
                            if axis in axes and dimension in baseline:
                                model.add(axes[axis] >= baseline[dimension])
                        utility = sum(supporting)*(len(axes)*policy.utility_scale+1)+sum(axes.values())
                    elif profile == 'retained_psu_fit':
                        fitting=[c for c in cs if c.source.get('retained_psu_catalog_priority')]
                        if not fitting:continue
                        model.add(sum(z[c.key] for c in fitting)==1)
                        axes=_fit_axes(model,snapshot,cs,n,z,policy,('GPU',))
                        utility=(sum(c.source['retained_psu_catalog_priority']*z[c.key] for c in fitting)
                                 *(policy.utility_scale+1)+axes.get('GPU',0))
                    elif quality_first and profile in {'balanced','CPU','GPU'}:
                        axes=_fit_axes(model,snapshot,cs,n,z,policy,('CPU','GPU','RAM','Storage'))
                        performance=[v for k,v in axes.items() if k in {'CPU','GPU'}]
                        quality=[v for k,v in axes.items() if k not in {'CPU','GPU'}]
                        support=_support_fit(model,snapshot,cs,n,z,policy)
                        if support is not None:quality.append(support)
                        ram=[c for c in cs if c.category=='RAM']
                        if ram:
                            form_sum=sum((policy.utility_scale if memory_form(c.specs.get('form_factor'))=='DIMM'
                                else policy.utility_scale//2 if memory_form(c.specs.get('form_factor')) is None else 0)*z[c.key] for c in ram)
                            form=model.new_int_var(0,policy.utility_scale,'desktop_memory_fit')
                            model.add_min_equality(form,[form_sum,policy.utility_scale]);quality.append(form)
                        if not performance:continue
                        perf_floor=model.new_int_var(0,policy.utility_scale,'workload_performance_floor')
                        model.add_min_equality(perf_floor,performance)
                        quality_floor=model.new_int_var(0,policy.utility_scale,'workload_quality_floor')
                        model.add_min_equality(quality_floor,quality or [policy.utility_scale])
                        quality_units=model.new_int_var(0,100,'workload_quality_units')
                        model.add_division_equality(quality_units,quality_floor,policy.utility_scale//100)
                        quality_sum=model.new_int_var(0,max(len(quality),1)*100,'workload_quality_sum')
                        model.add_division_equality(quality_sum,sum(quality) if quality else policy.utility_scale,policy.utility_scale//100)
                        quality_order=quality_units*(max(len(quality),1)*100+1)+quality_sum
                        focus=axes.get(profile,sum(performance)) if profile!='balanced' else sum(performance)
                        utility=quality_order*(4*policy.utility_scale+1)+perf_floor*2+focus
                    elif profile == 'balanced':
                        axes = _fit_axes(model,snapshot,cs,n,z,policy,('CPU','GPU','RAM','Storage'))
                        if not axes: continue
                        bottleneck = model.new_int_var(0,policy.utility_scale,'balanced_bottleneck')
                        model.add_min_equality(bottleneck,list(axes.values()))
                        utility = bottleneck*(len(axes)*policy.utility_scale+1)+sum(axes.values())
                        reference_fit,reference_count=_reference_resource_fit(model,snapshot,cs,n,policy)
                        utility=utility*(reference_count+1)+reference_fit
                    elif profile in {'CPU','GPU'}:
                        axes = _fit_axes(model,snapshot,cs,n,z,policy,(profile,))
                        if profile not in axes: continue
                        utility = axes[profile]
                    else:
                        utility = sum(int(c.source.get('preference_soft_score',0))*z[c.key] for c in cs) if profile=='preference' else None
                    objective=-cost if profile=='cost' else utility
                    model.maximize(objective)
                    profile_deadline=monotonic()+max(0,scope_deadline-monotonic())/max(1,len(profiles)-pi)
                    while monotonic()<profile_deadline and finalizations<scope_finalize_limit:
                        def new_solver(seconds):
                            solver=cp_model.CpSolver();solver.parameters.max_time_in_seconds=max(.000001,seconds)
                            solver.parameters.num_search_workers=policy.workers;solver.parameters.random_seed=policy.random_seed
                            return solver
                        def stage(solver, status, name):
                            good=status in (cp_model.OPTIMAL,cp_model.FEASIBLE)
                            return {'stage':name,'native_status':solver.status_name(status),'wall_time_seconds':solver.wall_time,
                                    'objective':solver.objective_value if good else None,
                                    'best_bound':solver.best_objective_bound if good else None}
                        remaining=max(0,profile_deadline-monotonic())
                        primary=new_solver(remaining if profile=='cost' else remaining*.55)
                        primary_status=primary.solve(model)
                        stages=[stage(primary,primary_status,'minimize_cost' if profile=='cost' else 'maximize_utility')]
                        solver,st=primary,primary_status
                        if st in (cp_model.OPTIMAL,cp_model.FEASIBLE) and profile!='cost':
                            # Preserve this profile's best attained primary fit,
                            # then avoid buying unrelated premium parts merely
                            # because the primary objective is indifferent.
                            lex_model=model.clone();lex_model.add(utility>=primary.value(utility));lex_model.minimize(cost)
                            secondary=new_solver(profile_deadline-monotonic());second_status=secondary.solve(lex_model)
                            stages.append(stage(secondary,second_status,'minimize_cost_at_attained_utility'))
                            if second_status in (cp_model.OPTIMAL,cp_model.FEASIBLE):solver,st=secondary,second_status
                        complete=all(x['native_status']=='OPTIMAL' for x in stages)
                        native='OPTIMAL' if complete else 'FEASIBLE' if st in (cp_model.OPTIMAL,cp_model.FEASIBLE) else solver.status_name(st)
                        meta={'native_status':native,'solve_tier':tier,'candidate_scope':scope_name,
                              'candidate_count':len(cs),'constraint_scope':'known_constraints_only',
                              'objective_profile':profile,'wall_time_seconds':sum(x['wall_time_seconds'] for x in stages),
                              'objective':stages[0]['objective'],'best_bound':stages[0]['best_bound'],
                              'gap':None,'workers':policy.workers,'seed':policy.random_seed,'stages':stages,
                              'lexicographic_complete':complete,
                              'scope_finalization_limit':scope_finalize_limit,'remaining_scope_seconds':max(0,scope_deadline-monotonic())}
                        if meta['objective'] is not None:meta['gap']=abs(meta['best_bound']-meta['objective'])/max(1,abs(meta['objective']))
                        base['solver_status_metadata'].append(meta)
                        if any(v['native_status']=='MODEL_INVALID' for v in stages):return base|{'status':'failed','error_code':'MODEL_INVALID'}
                        if st not in (cp_model.INFEASIBLE,):all_infeasible=False
                        if st not in (cp_model.OPTIMAL,cp_model.FEASIBLE):break
                        meta['selected_cost_minor']=solver.value(cost)
                        meta['selected_utility_units']=solver.value(utility) if utility is not None else None
                        values=[solver.value(v) for v in vars_]
                        selected=tuple(Selection(k,solver.value(q[k]),solver.value(n[k])) for k in keys if solver.value(n[k]) or solver.value(q[k]))
                        signature=tuple((v.key,v.purchase_quantity,v.installed_quantity) for v in selected)
                        if signature in seen:
                            for old in accepted:
                                if old['_signature']==signature:
                                    old['matched_profiles']=list(dict.fromkeys(old['matched_profiles']+[profile]))
                                    old['profile_metadata'][profile]=dict(meta)
                            break
                        finalizations+=1
                        result=finalize(snapshot,selected)
                        if result.get('known_conflict') or not result.get('valid'):
                            ng={k:(solver.value(q[k]),solver.value(n[k])) for k in keys}
                            nogoods.append(ng);base['checkpoint']['nogoods'].append({'assignment':ng,'reason':'known_hard_conflict' if result.get('known_conflict') else 'invalid_identity_cost_quantity'})
                            # Add to the primary model, not the temporary model
                            # whose utility threshold may now be unattainable.
                            model.add_forbidden_assignments(vars_,[values]);continue
                        seen.add(signature)
                        dims={}
                        for category in ('CPU','GPU'):
                            installed=[c for c in cs if c.category==category and solver.value(n[c.key])]
                            vs=[_dimension(c,policy.utility_scale) for c in installed]
                            if installed and all(v is not None for v in vs):dims[category]=sum(vs)
                        reference_capacity = {}
                        for category,field in (('RAM','module_capacity_gb'),('Storage','capacity_gb')):
                            installed = [c for c in cs if c.category==category and solver.value(n[c.key])]
                            values = [_positive(c.specs.get(field)) for c in installed]
                            if installed and all(v is not None for v in values):
                                capacity = sum(v*solver.value(n[c.key]) for c,v in zip(installed,values))
                                target = _capacity_target(snapshot,category,policy)
                                dims[category+':capacity_fit'] = int(min(capacity/Decimal(str(target)),1)*policy.utility_scale)
                                reference_capacity[category] = {'installed_gb':str(capacity),'reference_target_gb':target,
                                    'target_kind':'reference_soft_target','below_reference':capacity<target}
                        forms=[memory_form(c.specs.get('form_factor')) for c in cs if c.category=='RAM' and solver.value(n[c.key])]
                        if forms and all(forms):
                            dims['Reference:memory_form']=int(all(v==policy.reference_memory_form for v in forms))
                        if any(usage.get(k,0)>0 for k in ('gaming','editing')):
                            media=[str(c.specs.get('storage_type') or '').upper() for c in cs if c.category=='Storage' and solver.value(n[c.key])]
                            if media and all(media):
                                ssd=[c for c in cs if c.category=='Storage' and solver.value(n[c.key]) and
                                    str(c.specs.get('storage_type') or '').upper()==policy.interactive_system_storage_type]
                                capacities=[_positive(c.specs.get('capacity_gb')) for c in ssd]
                                if all(v is not None for v in capacities):
                                    capacity=sum((v*solver.value(n[c.key]) for c,v in zip(ssd,capacities)),Decimal(0))
                                    dims['Reference:system_storage']=int(min(capacity/Decimal(str(_capacity_target(snapshot,'Storage',policy))),1)*policy.utility_scale)
                        storage_groups={}
                        for c in cs:
                            if c.category!='Storage' or not solver.value(n[c.key]):continue
                            components=c.utility.get('components',[])
                            groups=tuple(sorted(str(v.get('comparison_group_id')) for v in components if v.get('comparison_group_id')))
                            value=_dimension(c,policy.utility_scale)
                            if groups and value is not None:
                                axis='Storage:'+str(c.specs.get('storage_type'))+':'+ '|'.join(groups)
                                storage_groups.setdefault(axis,[]).append(value)
                        dims.update({axis:min(values) for axis,values in storage_groups.items()})
                        for category in supporting_categories:
                            specs = [supporting_specs(category,c.specs) for c in cs
                                     if c.category==category and solver.value(n[c.key])]
                            summarize = min if category == 'RAM' else max
                            for field in set.intersection(*(set(value) for value in specs)) if specs else ():
                                dims[f'Support:{category}:{field}'] = summarize(value[field] for value in specs)
                        if has_soft_fit:
                            dims['Preference']=sum(int(c.source.get('preference_soft_score',0)) for c in cs if solver.value(n[c.key]))
                        if psu_catalog_fit:
                            dims['Reference:retained_psu_catalog_fit']=sum(
                                int(c.source.get('retained_psu_catalog_priority',0))*solver.value(z[c.key]) for c in cs)
                        selected_parts=tuple(_part(c,solver.value(n[c.key])) for c in cs if solver.value(n[c.key]))
                        power_review=PowerService().check(CheckContext(selected_parts,snapshot.requirement.model_dump(mode='json'),snapshot.facts,options=snapshot.options))
                        required_rating=power_review.get('required_rating_w')
                        rating=next((_positive(c.specs.get('wattage_w')) for c in cs if c.category=='PSU' and solver.value(n[c.key])),None)
                        if required_rating is not None and rating is not None:
                            dims['Support:headroom']=int(min(rating/required_rating,1)*policy.utility_scale)
                        core_family=tuple(sorted((c.category,c.family or str(c.product_id)) for c in cs if c.category in {'CPU','GPU'} and solver.value(n[c.key])))
                        proposal=result|{'selections':[asdict(v) for v in selected], 'objective_dimensions':dims,
                            'solver_status_metadata':dict(meta),'utility_rounding_error_bound':len(dims)/(2*policy.utility_scale),
                            '_signature':signature,'core_family':core_family,'matched_profiles':[profile],
                            'profile_metadata':{profile:dict(meta)}}
                        proposal['quality_review']={'policy_version':policy.version,'kind':'deterministic_existing_data',
                            'power_complete':power_review.get('dc_budget_w') is not None,
                            'known_dc_w':str(power_review['known_dc_w']),
                            'required_rating_w':str(required_rating) if required_rating is not None else None,
                            'selected_rating_w':str(rating) if rating is not None else None,
                            'known_subtotal_headroom_fit':str(min(rating*Decimal(policy.headroom_load_percent)/100/power_review['known_dc_w'],1)) if rating is not None and power_review['known_dc_w'] else None,
                            'headroom_policy_met':rating>=required_rating if required_rating is not None and rating is not None else None,
                            'unknowns_retained':True,'thermal_capacity_claimed':False}
                        proposal['reference_capacity'] = reference_capacity
                        proposal['solver_status_metadata']['reference_capacity'] = reference_capacity
                        if proposal.get('total_minor')!=solver.value(cost):
                            return base|{'status':'failed','error_code':'FINAL_COST_MISMATCH'}
                        accepted.append(proposal)
                        break
                    if finalizations>=scope_finalize_limit:break
                if len([x for x in accepted if x.get('result_kind')!='needs_verification'])>=policy.max_results:break
            if len([x for x in accepted if x.get('result_kind')!='needs_verification'])>=policy.max_results:break
        confirmed=[v for v in accepted if v.get('result_kind')!='needs_verification']
        conditional=[v for v in accepted if v.get('result_kind')=='needs_verification']
        def choose(values,limit):
            # Cost-only fallbacks are not alternative performance recommendations
            # when an actual performance proposal was found in this same tier.
            performance_profiles = {'balanced','CPU','GPU','support','retained_psu_fit'}
            performance_values=[v for v in values if any(p in performance_profiles for p in v['matched_profiles'])]
            front=_pareto(performance_values or values)
            req=snapshot.requirement
            target=(req.budget_minor*policy.budget_target_percent//100
                if req.budget_minor and not req.owned_items and not req.locked_items
                and not req.allowed_change_categories else None)
            # A budget is a performance envelope, not a requirement to waste
            # money. Prefer a non-dominated in-band performance proposal; cost-
            # only fallbacks never outrank a qualified performance proposal.
            def order(v):
                rank=min(profiles.index(p) for p in v['matched_profiles'])
                performance=any(p in performance_profiles for p in v['matched_profiles'])
                return (not performance, v['quality_review']['headroom_policy_met'] is False,
                        -v['objective_dimensions'].get('Reference:retained_psu_catalog_fit',0),
                        bool(priorities and 'support' not in v['matched_profiles']),
                        bool(target and v['total_minor']<target),rank,v['total_minor'])
            front.sort(key=order)
            result=[];families=set()
            for v in front:
                supporting_signature = tuple(sorted((axis,value) for axis,value in v['objective_dimensions'].items()
                                                    if axis.startswith(tuple(f'Support:{role}:' for role in supporting_categories))))
                family = (v['core_family'], supporting_signature)
                if family in families:continue
                v['budget_fit']={'budget_minor':req.budget_minor,'target_lower_minor':target,
                    'target_kind':'soft_performance_envelope','below_target':bool(target and v['total_minor']<target),
                    'reason':('reuse_or_restricted_change' if target is None and req.budget_minor else
                        'candidate_scope_or_equal_performance' if target and v['total_minor']<target else
                        'within_target' if target else 'no_budget')}
                v['solver_status_metadata']['budget_fit']=v['budget_fit']
                families.add(family);v.pop('_signature',None);result.append(v)
                if len(result)>=limit:break
            return result if limit else []
        base['solutions']=choose(confirmed,policy.max_results)
        base['conditional_candidates']=[] if verified_only else choose(conditional,max(0,policy.max_results-len(base['solutions'])))
        base['has_candidate']=bool(base['solutions'] or base['conditional_candidates'])
        base['missing']=all_missing;base['timing_seconds']=monotonic()-start
        base['finalization_count']=finalizations
        if base['solutions']:
            base['status']='optimal_in_scope' if base['solutions'][0]['solver_status_metadata']['native_status']=='OPTIMAL' else 'feasible_limited'
            base['delivery_kind']='confirmed_configuration'
        elif base['conditional_candidates']:
            base['status']='needs_data';base['delivery_kind']='conditional_configuration'
        elif all_missing or verified_only and snapshot.candidates:
            base['status']='needs_data'
        elif all_infeasible and base['solver_status_metadata']:
            base['status']='infeasible_in_scope'
        else:base['status']='search_incomplete'
        base['diagnostics'].append({'kind':'candidate_scope_not_global_catalog','snapshot_diagnostics':snapshot.diagnostics,
                                   'pareto_kind':'sampled_independent_objectives','performance_missing_is_not_zero':True})
        return base
