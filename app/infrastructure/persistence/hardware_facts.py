"""Read approved M3 facts; raw files and exact source locators remain authoritative."""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
from uuid import UUID
import sqlalchemy as sa
from app.domain.hardware_checks import RuleFact
from app.infrastructure.db.hardware_schema import register

ROOT=Path(__file__).resolve().parents[3]


def verify_evidence(evidence,root=ROOT,now=None):
    now=now or datetime.now(timezone.utc)
    if evidence['status']!='verified' or evidence['visibility']!='public' or not evidence.get('locator'):
        return False
    if evidence.get('valid_from') and evidence['valid_from']>now:return False
    if evidence.get('valid_to') and evidence['valid_to']<=now:return False
    try:
        ref=Path(evidence['content_ref'])
        if ref.is_absolute():return False
        path=(root/ref).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():return False
        # Only canonical project data can serve as a public archived source.
        if not path.is_relative_to((root/'data').resolve()):return False
        return hashlib.sha256(path.read_bytes()).hexdigest()==evidence['content_sha256']
    except (OSError,ValueError,TypeError):return False


def validate_installation(predicate,value,scope):
    """Validate typed predicates before rule consumption, never interpret free prose."""
    if not isinstance(value,dict) or not isinstance(scope,dict):return False
    if predicate=='dimension_limit':
        return value.get('field') in ('max_gpu_length_mm','max_psu_length_mm','max_cooler_height_mm') and type(value.get('limit_mm')) in (int,float) and value['limit_mm']>0
    if predicate=='slot_sharing':
        return isinstance(value.get('slot_keys'),list) and bool(value['slot_keys']) and all(isinstance(x,str) and x for x in value['slot_keys']) and type(value.get('max_active')) is int and value['max_active']>=0
    if predicate=='bracket_required':return type(value.get('supported')) is bool
    if predicate=='platform_support':return type(value.get('supported')) is bool and any(value.get(k) for k in ('cpu_ids','cpu_generations','chipsets'))
    if predicate=='ram_support':return any(k in value for k in ('form_factor','registered','ecc_modes'))
    if predicate=='psu_connections':
        flags={'original_cables_confirmed','multi_rail','rail_assignment_verified','independent_cables_verified','adapter_verified','transient_verified'}
        return bool(value) and all((type(v) is bool if k in flags else type(v) is int and v>=0) for k,v in value.items())
    if predicate=='gpu_psu_advice':
        refs=scope.get('reference_product_ids')
        try:
            return type(value.get('value_w')) in (int,float) and value['value_w']>0 and value.get('power_mode') in ('stock','eco','pbo','unlocked') and isinstance(refs,list) and bool(refs) and all(UUID(x) for x in refs)
        except (ValueError,TypeError,AttributeError):return False
    if predicate=='power_connectors':
        connectors=value.get('connectors')
        return isinstance(connectors,dict) and bool(connectors) and all(type(n) is int and n>=0 for n in connectors.values())
    if predicate in ('independent_cables_required','adapter_required','transient_requirement','cable_path'):
        return bool(value)  # Presence triggers explicit confirmation, never a positive pass.
    return False


def to_rule_fact(kind,row,evidence):
    ev={k:evidence[k] for k in ('content_ref','content_sha256','locator','source_url','source_version','source_title')}
    if kind=='cpu_support':
        value={k:row[k] for k in ('cpu_id','support_status','minimum_bios','bios_condition')}
        return RuleFact(row['id'],row['motherboard_id'],kind,'cpu_support',value,{'board_revision':row['board_revision'],'cpu_stepping':row['cpu_stepping']},'verified',row['fact_version'],evidence['id'],ev)
    if kind=='power':
        value={k:row[k] for k in ('value_w','lower_w','upper_w','power_mode')}
        return RuleFact(row['id'],row['product_id'],kind,row['fact_type'],value,{'power_mode':row['power_mode']},row['status'],row['fact_version'],evidence['id'],ev)
    if not validate_installation(row['predicate'],row['value'],row['scope']):return None
    return RuleFact(row['id'],row['product_id'],kind,row['predicate'],row['value'],row['scope'],row['status'],row['fact_version'],evidence['id'],ev)


async def load_facts(conn,product_ids,options=None):
    from app.infrastructure.db.schema import metadata
    tables=register(metadata);ev=tables['evidence_records'];result=[];superseded=set()
    if not product_ids:return ()
    now=datetime.now(timezone.utc)
    for kind,name,subject in (('cpu_support','cpu_board_support','motherboard_id'),('power','product_power_facts','product_id'),('installation','product_installation_facts','product_id')):
        t=tables[name]
        stmt=sa.select(t).where(t.c[subject].in_(product_ids))
        if kind=='cpu_support':stmt=stmt.where(sa.or_(t.c.valid_from.is_(None),t.c.valid_from<=now),sa.or_(t.c.valid_to.is_(None),t.c.valid_to>now))
        else:stmt=stmt.where(t.c.status!='revoked')
        rows=(await conn.execute(stmt.order_by(t.c.id))).mappings().all()
        for row in rows:
            evidence=(await conn.execute(sa.select(ev).where(ev.c.id==row['source_evidence_id']))).mappings().first()
            if evidence is None or not verify_evidence(evidence):continue
            fact=to_rule_fact(kind,row,evidence)
            if fact is not None:
                result.append(fact)
                if kind=='cpu_support' and row.get('supersedes_id'):superseded.add(row['supersedes_id'])
    return tuple(f for f in result if f.id not in superseded)
