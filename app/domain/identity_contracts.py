"""Owned preference facts, first-send and explicit continuation contracts."""
from __future__ import annotations

import re
import math
from typing import Annotated, Literal, get_args
from uuid import UUID

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator, model_validator

from app.domain.state_contracts import Input, StateError, StorageType, canonical_hash


Scalar = Annotated[StrictStr,Field(max_length=256)] | StrictBool | StrictInt | StrictFloat
ATTRIBUTES = {
    'manufacturer_id', 'chip_manufacturer_id', 'color', 'rgb', 'noise_preference',
    'upgrade_preference', 'features', 'layout', 'connection', 'capacity_gb',
    'height_mm', 'length_mm', 'weight_g', 'appearance', 'storage_type',
}
NUMERIC_UNITS = {'capacity_gb': 'GB', 'height_mm': 'mm', 'length_mm': 'mm', 'weight_g': 'g'}
STORAGE_TYPES = get_args(StorageType)


class PreferenceCondition(Input):
    attribute: str = Field(min_length=1, max_length=64)
    operator: Literal['eq', 'ne', 'in', 'not_in', 'gte', 'lte', 'contains'] = 'eq'
    value: Scalar | Annotated[list[Scalar],Field(max_length=64)]
    unit: str | None = None

    @model_validator(mode='after')
    def registered(self):
        if self.attribute not in ATTRIBUTES:
            raise ValueError('Unsupported preference attribute')
        if self.operator in {'in', 'not_in'} and (not isinstance(self.value, list) or not self.value):
            raise ValueError('Membership requires a nonempty list')
        if self.operator not in {'in', 'not_in'} and isinstance(self.value, list):
            raise ValueError('This operator requires a scalar')
        if self.operator in {'gte', 'lte'} and (type(self.value) not in (int, float) or self.attribute not in NUMERIC_UNITS):
            raise ValueError('Numeric operator requires a registered numeric attribute')
        if self.attribute in NUMERIC_UNITS and self.unit != NUMERIC_UNITS[self.attribute]:
            raise ValueError('Explicit canonical unit required')
        values=self.value if isinstance(self.value,list) else [self.value]
        if self.attribute in NUMERIC_UNITS and any(type(v) not in (int,float) or not math.isfinite(v) for v in values):
            raise ValueError('Numeric attributes require finite numeric values')
        if self.attribute=='rgb' and any(type(v) is not bool for v in values):
            raise ValueError('RGB requires a boolean')
        if self.attribute=='noise_preference' and any(v not in {'quiet','balanced','performance'} for v in values):
            raise ValueError('Unsupported noise tendency')
        if self.attribute == 'storage_type' and (
                self.operator not in {'eq', 'ne', 'in', 'not_in'} or self.unit is not None
                or any(v not in STORAGE_TYPES for v in values)):
            raise ValueError('Storage type must be SSD, HDD or SSHD')
        if self.attribute.endswith('manufacturer_id'):
            for v in self.value if isinstance(self.value, list) else [self.value]:
                UUID(str(v))
        return self


class Applicability(Input):
    recipient: Literal['self', 'other', 'any'] = 'self'
    usages: list[Annotated[str,Field(min_length=1,max_length=64)]] = Field(default_factory=list, max_length=32)
    storage_type: StorageType | None = Field(default=None, exclude_if=lambda value: value is None)


def restore_ssd_qualifier(fact):
    """Recover a clear qualifier from the original span of a partially compiled Storage fact."""
    conditions = fact.get('normalized_conditions') or []
    applicability = fact.get('applicability') or {}
    if fact.get('target_categories') != ['Storage'] or len(conditions) != 1 or applicability.get('storage_type'):
        return fact
    condition = conditions[0]
    source = fact.get('source_text') or ''
    like = fact['polarity'] == 'like'
    if like and condition['attribute'] == 'capacity_gb' and condition['operator'] == 'gte' and re.search(
            r'每(?:一)?[块张条个]\s*(?:固态(?:硬盘)?|SSD\b)\s*都?\s*(?:至少|最少|不小于|不得低于)', source, re.I):
        return {**fact, 'applicability': {**applicability, 'storage_type': 'SSD'}}
    brand_clause = r'(?<![不非])只(?:能)?(?:选|买|用)' if like else r'(?<![非是否])(?:不要|不买|不用|排除)'
    if condition['attribute'] == 'manufacturer_id' and condition['operator'] in {'eq', 'in'} and re.search(
            brand_clause + r'[^，。；！？\n]{1,80}(?:固态(?:硬盘)?|SSD\b)\s*[。！？.!?]?\s*$', source, re.I):
        return {**fact, 'normalized_conditions': [*conditions, {'attribute': 'storage_type', 'operator': 'eq',
                                                               'value': 'SSD', 'unit': None}]}
    return fact


class PreferenceFact(Input):
    source_text: str = Field(min_length=1, max_length=4000)
    statement: str = Field(min_length=1, max_length=2000)
    source_language: str = Field(default='und', pattern=r'^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$')
    scope_kind: Literal['global', 'domain']
    domain_key: str | None = Field(default=None, max_length=64)
    target_categories: list[Annotated[str,Field(min_length=1,max_length=64)]] | None = Field(default=None, min_length=1, max_length=32)
    applicability: Applicability = Field(default_factory=Applicability)
    polarity: Literal['like', 'avoid']
    strength: Literal['soft', 'required']
    normalized_conditions: list[PreferenceCondition] | None = Field(default=None, min_length=1, max_length=16)
    normalization_version: Literal['preference-conditions-v1'] = 'preference-conditions-v1'
    parser_identity: dict[str, str] = Field(default_factory=lambda: {'kind': 'explicit_form'})
    exception_of_preference_id: UUID | None = None
    exception_of_revision_id: UUID | None = None

    @field_validator('source_text','statement')
    @classmethod
    def nonblank_content(cls,value):
        if not value.strip():raise ValueError('Preference content must not be blank')
        return value

    @model_validator(mode='after')
    def scope_and_proof(self):
        if (self.scope_kind == 'global') != (self.domain_key is None):
            raise ValueError('Domain scope needs a domain; global scope must not have one')
        if (self.exception_of_preference_id is None) != (self.exception_of_revision_id is None):
            raise ValueError('Exception must identify an exact preference revision')
        if self.target_categories is not None and len(set(self.target_categories)) != len(self.target_categories):
            raise ValueError('Duplicate categories')
        if any(k.lower() in {'api_key', 'secret', 'token', 'authorization'} for k in self.parser_identity):
            raise ValueError('Parser identity must not contain credentials')
        supplied = self.model_dump()
        compiled = restore_ssd_qualifier(supplied)
        if compiled is not supplied:
            self.applicability = Applicability.model_validate(compiled['applicability'])
            self.normalized_conditions = [PreferenceCondition.model_validate(c) for c in compiled['normalized_conditions']]
        typed_storage = self.applicability.storage_type or any(
            c.attribute == 'storage_type' for c in self.normalized_conditions or [])
        if typed_storage and self.target_categories != ['Storage']:
            raise ValueError('Storage type requires a Storage-only preference')
        return self


class PreferenceWrite(Input):
    source_text: str = Field(min_length=1, max_length=4000)
    source_message_id: UUID | None = None
    explicit_save: Literal[True]
    expected_profile_revision: int = Field(strict=True, ge=0)
    fact: PreferenceFact | None = None
    facts: list[PreferenceFact] | None = Field(default=None, min_length=1, max_length=16)
    domain_hint: str | None = Field(default=None, max_length=64)
    expected_revision_id: UUID | None = None
    replace_preference_id: UUID | None = None

    @field_validator('source_text')
    @classmethod
    def nonblank_source(cls,value):
        if not value.strip():raise ValueError('Preference source must not be blank')
        return value

    @model_validator(mode='after')
    def continuous_source(self):
        if self.fact is not None and self.facts is not None:
            raise ValueError('Use one fact or a list, not both')
        if self.fact and self.fact.source_text not in self.source_text:
            raise ValueError('Extracted source must be a continuous original span')
        if self.facts and any(f.source_text not in self.source_text for f in self.facts):
            raise ValueError('Every fact must retain a continuous original span')
        if self.facts and self.replace_preference_id:
            raise ValueError('A replacement targets one exact preference')
        return self


class PreferenceControl(Input):
    expected_profile_revision: int = Field(strict=True, ge=0)
    expected_revision_id: UUID
    action: Literal['pause', 'resume', 'revoke', 'delete']


class FirstMessage(Input):
    client_message_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=32000)
    attachments: list[dict[str, str]] = Field(default_factory=list, max_length=0)

    @field_validator('text')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Message must not be blank')
        return value


class ConversationFirstSend(Input):
    first_message: FirstMessage


class TitleWrite(Input):
    title: str = Field(min_length=1, max_length=40)
    expected_title_revision: int = Field(strict=True, ge=1)

    @field_validator('title')
    @classmethod
    def plain_title(cls, value):
        return validate_title(value)


class ContinueRequest(Input):
    task_id: UUID
    from_run_id: UUID | None = None
    source_message_id: UUID
    expected_requirement_revision_id: UUID


def validate_title(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 40 or re.search(r'[\x00-\x1f<>]', value):
        raise StateError('INVALID_ARGUMENT', '标题应为40字以内的单行文本', 422)
    return value.strip()


def fallback_title(text):
    amount = re.search(r'(\d+(?:\.\d+)?)\s*(元|块|人民币)', text)
    domain = next((title for pattern, title in [('耳机', '耳机选购'), ('音箱', '音箱选购'), ('显示器', '显示器选购'), ('键盘', '键盘选购'), ('升级', '电脑升级'), ('主机|电脑|装机', '主机配置')] if re.search(pattern, text)), None)
    if domain:
        return (amount.group(1) + '元' if amount else '') + domain
    if re.fullmatch(r'\s*(你好|您好|嗨|在吗|早上好|hello|hi|こんにちは)[！!。，,.?？\s]*',text,re.I):
        return '问候与交流'
    if re.search(r'你.*(能.*(做|干)|会什么)|功能|能力|what can you',text,re.I):
        return '了解Oria的功能'
    return '数码交流'


def applicable_preference(fact, *, domain_key, category=None, recipient='self', usage=None):
    if fact.get('scope_kind') == 'domain' and fact.get('domain_key') != domain_key:
        return False
    if category and fact.get('target_categories') and category not in fact['target_categories']:
        return False
    app = fact.get('applicability') or {}
    if app.get('recipient', 'self') not in ('any', recipient):
        return False
    if not app.get('usages'):
        return True
    return bool(set(usage) & set(app['usages'])) if isinstance(usage, (list, tuple, set)) else usage in app['usages']


def evaluate_preference(fact, attributes):
    conditions = fact.get('normalized_conditions')
    if not conditions:
        return 'unknown'
    results = []
    for raw in conditions:
        c = PreferenceCondition.model_validate(raw)
        value = attributes.get(c.attribute)
        if value is None:
            results.append(None)
            continue
        expected = c.value
        try:
            result = {'eq': lambda: value == expected, 'ne': lambda: value != expected,
                'in': lambda: value in expected, 'not_in': lambda: value not in expected,
                'gte': lambda: value >= expected, 'lte': lambda: value <= expected,
                'contains': lambda: expected in value}[c.operator]()
        except TypeError:
            result = None
        results.append(result)
    matched = False if False in results else None if None in results else True
    if matched is None:
        return 'unknown'
    satisfied = not matched if fact['polarity'] == 'avoid' else matched
    return 'satisfied' if satisfied else 'violated'


def scoped_soft_preferences(facts):
    """A domain-specific soft default wins only for its compiled attributes; required is separate."""
    specific = {c['attribute'] for f in facts if f.get('scope_kind') == 'domain'
        for c in f.get('normalized_conditions') or []}
    result = []
    for fact in facts:
        if fact.get('scope_kind') == 'global' and fact.get('normalized_conditions'):
            kept = [c for c in fact['normalized_conditions'] if c['attribute'] not in specific]
            if not kept:
                continue
            result.append(dict(fact, normalized_conditions=kept))
        else:
            result.append(fact)
    return result


def _storage_selector(fact):
    scoped = (fact.get('applicability') or {}).get('storage_type')
    if scoped:
        return scoped
    return next((c['value'] for c in fact.get('normalized_conditions') or []
                 if c['attribute'] == 'storage_type' and c['operator'] == 'eq'), None)


def preference_conflicts(new, existing):
    """Conservative exact-condition conflicts; free text is checked by the injected extractor."""
    conflicts = []
    for old in existing:
        if old.get('id') == str(new.get('replace_preference_id')):
            continue
        if old['scope_kind'] == new['scope_kind'] == 'domain' and old['domain_key'] != new['domain_key']:
            continue
        a, b = old.get('target_categories'), new.get('target_categories')
        if a and b and not set(a) & set(b):
            continue
        oa, na = old.get('applicability') or {}, new.get('applicability') or {}
        if oa.get('recipient', 'self') != na.get('recipient', 'self') and 'any' not in {oa.get('recipient'), na.get('recipient')}:
            continue
        if oa.get('usages') and na.get('usages') and not set(oa['usages']) & set(na['usages']):
            continue
        if old.get('strength') == new.get('strength') == 'soft' and old['scope_kind'] != new['scope_kind']:
            continue
        if new.get('exception_of_preference_id') == str(old.get('id')) and new.get('exception_of_revision_id') == str(old.get('revision_id')):
            continue
        old_conditions = old.get('normalized_conditions') or []
        new_conditions = new.get('normalized_conditions') or []
        old_media, new_media = _storage_selector(old), _storage_selector(new)
        scoped_media = oa.get('storage_type') or na.get('storage_type')
        opposite_polarity = old['polarity'] != new['polarity']
        if old_media and new_media and old_media != new_media and (scoped_media or opposite_polarity):
            continue
        for oc in old_conditions:
            for nc in new_conditions:
                if oc['attribute'] != nc['attribute']:
                    continue
                same = canonical_hash(oc) == canonical_hash(nc)
                opposite = same and opposite_polarity
                if opposite and oc['attribute'] == 'storage_type':
                    avoided = old_conditions if old['polarity'] == 'avoid' else new_conditions
                    if len(avoided) > 1:
                        opposite = False
                different = oc['operator'] == nc['operator'] == 'eq' and oc['value'] != nc['value'] and old['polarity'] == new['polarity'] == 'like'
                if opposite or different:
                    conflicts.append({'preference_id': str(old['id']), 'revision_id': str(old['revision_id']), 'statement': old['statement']})
                    break
    return list({c['preference_id']: c for c in conflicts}.values())
