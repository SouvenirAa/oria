"""Trusted append-only budget floors; never rewrite provider usage or invoices."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from app.domain.state_contracts import StateError, canonical_hash


ACTION='model_cost.exposure_correction'
PRINCIPAL='oria:model-cost-safety'
FORMAT='oria-model-cost-exposure-v1'


def amount(value):
    try:
        result=Decimal(str(value))
        if not result.is_finite() or result<0 or result.as_tuple().exponent < -8:raise ValueError()
        return result
    except (ValueError,ArithmeticError):
        raise StateError('MODEL_EXPOSURE_INVALID','费用暴露修正无效',503) from None


def budget_charge(row,floors=None):
    if row['state']=='released_not_sent':base=Decimal(0)
    elif row['state']=='settled' and row['cost_amount'] is not None:base=amount(row['cost_amount'])
    else:base=amount(row['reserved_amount'])
    return max(base,(floors or {}).get(row['id'],Decimal(0)))


def exposure_floors(rows,events,grants):
    """Validate DB-owned service decisions and bind floors to immutable calls.

    A later genuine settlement may change cost/state; the conservative floor
    stays held. Only the original reservation identity must remain identical.
    Multiple decisions for a call combine with max, never add/refund twice.
    """
    by_id={str(row['id']):row for row in rows}
    by_grant={str(row['id']):row for row in grants}
    floors={}
    try:
        for event in events:
            payload=event['payload'];grant=by_grant[str(event['subject_id'])]
            digest=canonical_hash(payload)
            if (event['action']!=ACTION or event['actor_kind']!='service'
                or event['actor_user_id'] is not None or event['service_principal']!=PRINCIPAL
                or event['actor_key']!='service:'+PRINCIPAL or event['outcome']!='applied'
                or event['subject_type']!='model_cost_authorization'
                or event['owner_user_id']!=grant['user_id']
                or event['snapshot_sha256']!=digest or event['request_sha256']!=digest
                or payload['format']!=FORMAT or payload['authorization_id']!=str(grant['id'])
                or payload['authorized_payload_sha256']!=grant['authorized_payload_sha256']
                or payload['user_id']!=str(grant['user_id'])
                or payload['currency']!=grant['currency'] or payload['currency']!='CNY'
                or len(payload['source_report']['sha256'])!=64
                or any(c not in '0123456789abcdef' for c in payload['source_report']['sha256'])
                or not payload['items']):raise ValueError()
            seen=set()
            for item in payload['items']:
                row=by_id[item['reservation_id']]
                if item['reservation_id'] in seen:raise ValueError()
                seen.add(item['reservation_id'])
                if (str(row['authorization_id'])!=str(grant['id'])
                    or row['user_id']!=grant['user_id'] or row['currency']!=payload['currency']
                    or str(row['call_id'])!=item['call_id']
                    or str(row['invocation_id'])!=item['invocation_id']
                    or row['provider_profile_sha256']!=item['provider_profile_sha256']
                    or row['execution_scope_key']!=item['execution_scope_key']
                    or row['reserved_at']!=datetime.fromisoformat(item['reserved_at'])
                    or amount(row['reserved_amount'])!=amount(item['baseline_reserved_amount'])
                    or item['baseline_state'] not in {'settled','unknown'}):raise ValueError()
                baseline=amount(item['baseline_budget_charge'])
                floor=amount(item['conservative_budget_floor'])
                delta=amount(item['positive_delta'])
                if delta<=0 or floor!=baseline+delta:raise ValueError()
                rid=UUID(item['reservation_id'])
                floors[rid]=max(floors.get(rid,Decimal(0)),floor)
    except (KeyError,TypeError,ValueError,AttributeError):
        raise StateError('MODEL_EXPOSURE_INVALID','费用暴露修正身份或指纹无效',503) from None
    return floors


def budget_totals(rows,floors,*,start,end,scope_key):
    charges=[(row,budget_charge(row,floors)) for row in rows]
    return {
        'lifetime':sum((v for _,v in charges),Decimal(0)),
        'period':sum((v for r,v in charges if start<=r['reserved_at']<end),Decimal(0)),
        'execution':sum((v for r,v in charges if r['execution_scope_key']==scope_key),Decimal(0)),
        'exposure_delta':sum((v-budget_charge(r) for r,v in charges),Decimal(0)),
    }
