"""P1 user methods, public snapshots and bounded automation contracts.

These objects contain reference data, never tool grants or executable code.
"""
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from app.domain.state_contracts import Input, StateError, canonical_hash

UTC = timezone.utc
REGISTRY_VERSION = 'personal-permissions-v1'
ROLES = {
    'platform_editor': {'skill.platform.edit'},
    'skill_reviewer': {'skill.publication.review'},
    'community_publisher': {'skill.publication.publish'},
    'governance_operator': {'governance.case.manage'},
    'security_operator': {'skill.safety.block'},
    'access_administrator': {'access.role.grant', 'access.role.revoke'},
}
DOMAINS = {'pc_tower', 'headphones', 'speakers', 'monitor', 'keyboard_custom', 'general_digital'}
SHA = r'^[0-9a-f]{64}$'


class MethodContent(Input):
    schema_version: Literal['skill-v1'] = 'skill-v1'
    title: str = Field(min_length=1, max_length=80)
    summary: str = Field(min_length=1, max_length=500)
    body_markdown: str = Field(min_length=1, max_length=12000)
    domain_keys: list[str] = Field(min_length=1, max_length=12)
    capability_keys: list[str] = Field(min_length=1, max_length=12)
    tags: list[str] = Field(default_factory=list, max_length=20)
    keywords: list[str] = Field(default_factory=list, max_length=30)
    applicability: dict = Field(default_factory=dict)
    evidence_requirements: dict = Field(default_factory=dict)
    stop_conditions: dict = Field(default_factory=dict)

    @field_validator('domain_keys')
    @classmethod
    def domains(cls, value):
        if len(set(value)) != len(value) or not set(value) <= DOMAINS:
            raise ValueError('无效或重复领域')
        return value

    @field_validator('capability_keys', 'tags', 'keywords')
    @classmethod
    def keys(cls, value):
        if len(set(value)) != len(value) or any(not x.strip() or len(x) > 100 for x in value):
            raise ValueError('无效或重复名称')
        return value


class PublicSnapshot(MethodContent):
    schema_version: Literal['skill-public-v1'] = 'skill-public-v1'
    public_sources: list[str] = Field(default_factory=list, max_length=20)
    attribution: str = Field(min_length=1, max_length=300)
    license: str = Field(min_length=1, max_length=200)

    @field_validator('public_sources')
    @classmethod
    def sources(cls, value):
        from urllib.parse import urlsplit
        for source in value:
            parsed = urlsplit(source)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('公开来源仅允许无凭据HTTPS地址')
            if parsed.hostname.lower() in ('localhost','127.0.0.1','::1'):
                raise ValueError('公开来源不可指向本地文件或服务')
            from urllib.parse import parse_qsl
            if any(k.lower() in ('token','key','api_key','access_token','signature','authorization') for k,_ in parse_qsl(parsed.query)):
                raise ValueError('公开来源不可带凭据参数')
        return value

    @model_validator(mode='after')
    def public_content(self):
        import re
        values=self.model_dump(mode='json')
        reject_private_public_fields(values)
        def check(value):
            if isinstance(value,dict):
                for child in value.values():check(child)
            elif isinstance(value,list):
                for child in value:check(child)
            elif isinstance(value,str) and (re.search(r'(?i)(?:file://|(?<![a-z])[a-z]:[\\/]|https?://(?:localhost|127\.0\.0\.1)(?:[:/]|$))',value)
                                           or re.search(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}',value)):
                raise ValueError('公开快照须先移除私人地址或联系方式')
        check(values)
        return self


class SkillCreate(Input):
    content: MethodContent
    source_message_ids: list[UUID] = Field(default_factory=list, max_length=40)
    confirm_save: bool = Field(default=False, strict=True)


class SkillRevise(SkillCreate):
    expected_lock_version: int = Field(strict=True, ge=1)
    expected_latest_revision_id: UUID


class SkillControl(Input):
    expected_lock_version: int = Field(strict=True, ge=1)
    revision_id: UUID | None = None
    content_sha256: str | None = Field(default=None, pattern=SHA)


class MethodExtraction(Input):
    conversation_id: UUID
    # Omitted means the complete, accepted conversation snapshot, not its first page.
    source_message_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=40)
    instruction: str = Field(default='提炼可复用的选购步骤，移除本次预算、个人信息和临时型号限制。',min_length=1,max_length=1000)
    authorization_id: UUID | None = None
    confirm_extract: Literal[True]


class MethodBinding(Input):
    ref: 'SkillRef'
    source_message_id: UUID
    origin: Literal['explicit_personal','explicit_platform','explicit_community']


class PublishSubmit(Input):
    expected_lock_version: int = Field(strict=True, ge=1)
    revision_id: UUID
    snapshot: PublicSnapshot
    snapshot_sha256: str = Field(pattern=SHA)
    confirm_public_snapshot: Literal[True]
    evaluation_manifest: dict

    @model_validator(mode='after')
    def digest(self):
        if canonical_hash(self.snapshot.model_dump(mode='json')) != self.snapshot_sha256:
            raise ValueError('公开快照SHA不一致')
        # Private references cannot be smuggled into nested free-form metadata.
        reject_private_public_fields(self.snapshot.model_dump(mode='json'))
        return self


def reject_private_public_fields(value):
    private = {'source_refs', 'source_message_ids', 'source_message_id', 'conversation_id',
               'user_id', 'owner_user_id', 'attachments', 'private_evidence_refs', 'authorization',
               'tool_allowlist', 'system_prompt', 'api_key', 'cookie', 'input_payload'}
    if isinstance(value, dict):
        if private & {str(k).lower() for k in value}:
            raise ValueError('PUBLIC_SNAPSHOT_PRIVATE_REFERENCE')
        for child in value.values(): reject_private_public_fields(child)
    elif isinstance(value, list):
        for child in value: reject_private_public_fields(child)


class PublicationAction(Input):
    expected_lock_version: int = Field(strict=True, ge=1)
    snapshot_sha256: str = Field(pattern=SHA)
    review_event_id: UUID | None = None
    decision: Literal['approve', 'reject'] | None = None
    reason_code: str = Field(default='policy_pass', min_length=1, max_length=100)


class RoleGrant(Input):
    user_id: UUID
    role_key: str
    expires_at: datetime | None = None
    permission_registry_version: Literal['personal-permissions-v1'] = REGISTRY_VERSION

    @field_validator('role_key')
    @classmethod
    def role(cls, v):
        if v not in ROLES: raise ValueError('未知角色')
        return v


class RoleRevoke(Input):
    expected_version: int = Field(strict=True, ge=1)
    reason_code: str = Field(min_length=1, max_length=100)


class CaseInput(Input):
    publication_id: UUID
    reason_code: str = Field(min_length=1, max_length=100)
    description: str = Field(default='', max_length=500)


class CaseAction(Input):
    expected_case_version: int = Field(strict=True, ge=1)
    action: Literal['triage', 'request_changes', 'dismiss', 'resolve', 'appeal']
    reason_code: str = Field(min_length=1, max_length=100)
    disposition_event_id: UUID | None = None


class Schedule(Input):
    kind: Literal['once', 'daily', 'weekly']
    timezone: str
    once_at: datetime | None = None
    local_time: time | None = None
    weekdays: list[int] = Field(default_factory=list, max_length=7)
    starts_at: datetime
    ends_at: datetime
    dst_gap_policy: Literal['skip'] = 'skip'
    dst_fold_policy: Literal['earlier_only'] = 'earlier_only'
    misfire_policy: Literal['skip', 'latest_only'] = 'latest_only'
    catchup_window_seconds: int = Field(default=3600, strict=True, ge=0, le=86400)
    max_catchup_count: Literal[0, 1] = 1

    @model_validator(mode='after')
    def valid(self):
        try: ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as e: raise ValueError('必须使用有效IANA时区') from e
        for d in [self.starts_at, self.ends_at, self.once_at]:
            if d is not None and (d.tzinfo is None or d.utcoffset() is None):
                raise ValueError('必须提供有时区的时间')
        if self.ends_at <= self.starts_at: raise ValueError('有效期须为非空半开区间')
        if self.local_time is not None and (self.local_time.tzinfo or self.local_time.microsecond):
            raise ValueError('墙钟时间不含时区或小数秒')
        if self.kind == 'once':
            if self.once_at is None or self.local_time is not None or self.weekdays: raise ValueError('once字段冲突')
            if not self.starts_at <= self.once_at < self.ends_at: raise ValueError('once超出有效期')
        elif self.local_time is None or self.once_at:
            raise ValueError('重复调度字段冲突')
        if self.kind == 'daily' and self.weekdays: raise ValueError('daily不能指定星期')
        if self.kind == 'weekly' and (not self.weekdays or self.weekdays != sorted(set(self.weekdays))
                                     or any(type(x) is not int or not 1 <= x <= 7 for x in self.weekdays)):
            raise ValueError('ISO星期必须唯一升序1—7')
        return self


def wall_clock_utc(day, local_time, zone):
    """Round-trip detects gaps; min(UTC) implements earlier-only folds."""
    naive = datetime.combine(day, local_time)
    candidates = []
    for fold in (0, 1):
        aware = naive.replace(tzinfo=zone, fold=fold)
        utc = aware.astimezone(UTC)
        if utc.astimezone(zone).replace(tzinfo=None) == naive: candidates.append(utc)
    return min(candidates) if candidates else None


def scheduled_slots(schedule, after, *, until=None, limit=5):
    schedule = Schedule.model_validate(schedule)
    if not 1 <= limit <= 100: raise ValueError('调度展开上限1—100')
    until = min(until or schedule.ends_at, schedule.ends_at)
    if schedule.kind == 'once':
        return [schedule.once_at.astimezone(UTC)] if after < schedule.once_at < until else []
    zone = ZoneInfo(schedule.timezone)
    start = max(after, schedule.starts_at).astimezone(zone).date()
    end = until.astimezone(zone).date()
    out = []
    # Bounded future preview; scheduling recovery calls latest_due instead.
    for offset in range(min((end-start).days+1, 740)):
        day = start + timedelta(days=offset)
        if schedule.kind == 'weekly' and day.isoweekday() not in schedule.weekdays: continue
        stamp = wall_clock_utc(day, schedule.local_time, zone)
        if stamp and after < stamp < until and schedule.starts_at <= stamp:
            out.append(stamp)
            if len(out) == limit: break
    return out


def latest_due(schedule, evaluated_through, now):
    """At most one catch-up; bounded work even after multi-year downtime."""
    schedule = Schedule.model_validate(schedule)
    if schedule.kind == 'once':
        due = schedule.once_at.astimezone(UTC)
    else:
        stop = min(now, schedule.ends_at-timedelta(microseconds=1))
        after = max(evaluated_through, stop-timedelta(days=8), schedule.starts_at-timedelta(microseconds=1))
        slots = scheduled_slots(schedule, after, until=stop+timedelta(microseconds=1), limit=10)
        due = slots[-1] if slots else None
    if due is None or not evaluated_through < due <= now: return None
    if schedule.misfire_policy == 'skip' and due < now-timedelta(seconds=1): return None
    if schedule.max_catchup_count == 0 or now-due > timedelta(seconds=schedule.catchup_window_seconds): return None
    return due


class ModelCost(Input):
    authorization_id: UUID | None = None
    currency: Literal['CNY'] = 'CNY'
    single_execution_limit: Decimal = Field(default=Decimal(0), ge=0)
    period_limit: Decimal = Field(default=Decimal(0), ge=0)
    lifetime_limit: Decimal = Field(default=Decimal(0), ge=0)

    @model_validator(mode='after')
    def limits(self):
        if self.single_execution_limit > self.period_limit or self.period_limit > self.lifetime_limit:
            raise ValueError('费用上限顺序错误')
        if self.lifetime_limit and not self.authorization_id: raise ValueError('需明确模型费用授权')
        return self


class SkillRef(Input):
    skill_id: UUID
    revision_id: UUID
    publication_id: UUID | None = None
    content_sha256: str = Field(pattern=SHA)


class AutomationTarget(Input):
    mode: Literal['no_target', 'fixed_version', 'follow_latest_task']
    requirement_revision_id: UUID | None = None
    build_version_id: UUID | None = None
    product_id: UUID | None = None
    quote_source_id: UUID | None = None


class PriceRule(Input):
    currency: Literal['CNY'] = 'CNY'
    threshold_minor: int = Field(strict=True, ge=1)
    direction: Literal['cross_below'] = 'cross_below'
    minimum_drop_minor: int = Field(default=0, strict=True, ge=0)
    cooldown_seconds: int = Field(default=86400, strict=True, ge=0, le=31536000)
    stale_after_seconds: int = Field(default=7200, strict=True, ge=1, le=86400)
    notify_first_hit: bool = Field(default=False, strict=True)


class AutomationContent(Input):
    name: str = Field(min_length=1, max_length=80)
    intent_kind: Literal['reminder', 'price_watch', 'recheck', 'candidate_report']
    instructions: str = Field(default='', max_length=4000)
    conversation_id: UUID | None = None
    task_id: UUID | None = None
    target: AutomationTarget
    schedule: Schedule
    skill: SkillRef | None = None
    model_cost: ModelCost = Field(default_factory=ModelCost)
    price_rule: PriceRule | None = None
    execution_timeout_seconds: int = Field(default=90, strict=True, ge=1, le=90)
    max_attempts: int = Field(default=3, strict=True, ge=1, le=3)
    notification_policy: dict = Field(default_factory=lambda: {'channel':'in_app','quiet_if_unchanged':True})

    @model_validator(mode='after')
    def valid(self):
        if self.intent_kind == 'reminder':
            if self.target.mode != 'no_target' or self.model_cost.lifetime_limit or self.skill:
                raise ValueError('普通提醒无模型、方法或业务目标')
        elif not self.task_id or not self.conversation_id or self.target.mode == 'no_target':
            raise ValueError('检查必须绑定准确任务及会话')
        if self.target.mode == 'fixed_version' and not (self.target.requirement_revision_id and self.target.build_version_id):
            raise ValueError('固定目标须准确需求及配置版本')
        if self.target.mode == 'follow_latest_task' and (self.target.requirement_revision_id or self.target.build_version_id):
            raise ValueError('跟随模式不能伪装固定版本')
        if self.intent_kind == 'price_watch' and (not self.price_rule or not self.target.product_id or not self.target.quote_source_id):
            raise ValueError('降价检查需真实更新源及阈值')
        if self.notification_policy.get('channel') != 'in_app': raise ValueError('仅支持站内通知')
        return self


class AutomationCreate(Input):
    content: AutomationContent
    preview_sha256: str = Field(pattern=SHA)
    preview_generated_at: datetime


class AutomationEdit(AutomationCreate):
    expected_row_version: int = Field(strict=True, ge=1)


class AutomationControl(Input):
    expected_row_version: int = Field(strict=True, ge=1)
    preview_sha256: str | None = Field(default=None, pattern=SHA)
    preview_generated_at: datetime | None = None
    confirm_this_execution: bool = Field(default=False, strict=True)


class QuoteObservation(Input):
    observation_id: str = Field(min_length=1,max_length=200)
    product_id: UUID
    seller: str = Field(min_length=1,max_length=200)
    package_key: str = Field(min_length=1,max_length=200)
    currency: Literal['CNY'] = 'CNY'
    amount_minor: int = Field(strict=True,ge=1)
    observed_at: datetime
    price_kind: Literal['current_offer']
    current_updates_supported: Literal[True]
    approved: Literal[True]


def price_crossing(rule, previous, current, now, *, last_notified_at=None, already_seen=()):
    rule = PriceRule.model_validate(rule)
    current = QuoteObservation.model_validate(current)
    if current.observed_at.tzinfo is None or current.observed_at > now or now-current.observed_at > timedelta(seconds=rule.stale_after_seconds):
        raise StateError('QUOTE_UNAVAILABLE','未获取有效当前报价',409)
    if current.observation_id in already_seen: return False
    if previous is None: return rule.notify_first_hit and current.amount_minor <= rule.threshold_minor
    previous = QuoteObservation.model_validate(previous)
    for key in ('product_id','seller','package_key','currency'):
        if getattr(previous,key) != getattr(current,key): raise StateError('QUOTE_NOT_COMPARABLE','报价口径不同',409)
    if last_notified_at and now-last_notified_at < timedelta(seconds=rule.cooldown_seconds): return False
    return (previous.amount_minor > rule.threshold_minor >= current.amount_minor
            and previous.amount_minor-current.amount_minor >= rule.minimum_drop_minor)
