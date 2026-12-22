"""Model selection and context metadata for the chat composer."""
import asyncio
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator

from app.domain.agent_contracts import AgentStop
from app.domain.state_contracts import Input, StateError
from app.infrastructure.persistence.model_workspace import (CUSTOM_PREFIX, add_chat_model, credential_cipher,
    custom_chat_gateways, custom_chat_models, existing_gateway_model_ids, gateway_api_key, gateway_duplicate_error,
    read_conversation_workspace, read_custom_chat_gateway, read_model_selection, register_custom_chat_model,
    register_gateway_models, resolve_chat_model_settings, select_chat_model, settings_for_custom_row)
from app.infrastructure.react.context import ContextPolicy, VERSION
from app.infrastructure.react.custom_endpoint import canonical_chat_endpoint, list_gateway_models, verify_custom_chat
from app.infrastructure.react.meter import DEEPSEEK_CHAT_MODELS, chat_model_settings, context_profile
from app.presentation.state import owner, users


class ModelInfo(BaseModel):
    id: str
    label: str
    available: bool
    source: Literal['configured', 'added', 'custom'] = 'configured'
    thinking: Literal['default', 'enabled', 'disabled']
    context_window_tokens: int | None = None
    output_reserve_tokens: int | None = None
    safety_reserve_tokens: int | None = None
    input_budget_tokens: int | None = None
    auto_compact_trigger_tokens: int | None = None


class CustomModelInfo(ModelInfo):
    source: Literal['custom'] = 'custom'
    api_model_id: str
    supports_tools: Literal[True] = True
    gateway_id: UUID | None = None
    gateway_label: str | None = None


class ChatGatewayInfo(BaseModel):
    id: UUID
    label: str


class ModelWorkspace(BaseModel):
    models: list[CustomModelInfo | ModelInfo]
    active_model_id: str | None
    addable_models: list[ModelInfo] = Field(default_factory=list)
    gateways: list[ChatGatewayInfo] = Field(default_factory=list)


class ModelChoice(Input):
    model_id: str = Field(min_length=1, max_length=100)


class CustomModelDefinition(Input):
    label: str = Field(min_length=1, max_length=80)
    model_id: str = Field(min_length=1, max_length=150)
    context_window_tokens: int = Field(default=32768, ge=8192, le=2_000_000)
    output_reserve_tokens: int = Field(default=4096, ge=256, le=393216)
    thinking: Literal['default', 'disabled'] = 'default'

    @field_validator('label', 'model_id', mode='before')
    @classmethod
    def strip_names(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if any(ord(character) < 32 for character in value):
                raise ValueError('invalid model name')
        return value


class CustomModelInput(CustomModelDefinition):
    reuse_gateway: bool = False
    base_url: str | None = Field(default=None, max_length=500)
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=2048)


class NewGatewayConnection(Input):
    base_url: str = Field(min_length=1, max_length=500)
    api_key: SecretStr = Field(min_length=1, max_length=2048)


class NewChatGateway(NewGatewayConnection):
    label: str = Field(min_length=1, max_length=80)
    models: list[CustomModelDefinition] = Field(min_length=1, max_length=8)

    @field_validator('label', mode='before')
    @classmethod
    def strip_label(cls, value):
        return CustomModelDefinition.strip_names(value)


class SavedGatewayReference(Input):
    gateway_id: UUID


class SavedChatGateway(SavedGatewayReference):
    models: list[CustomModelDefinition] = Field(min_length=1, max_length=8)


class GatewayModelCatalog(BaseModel):
    model_ids: list[str]
    existing_model_ids: list[str]


class ContextUsage(BaseModel):
    source: Literal['last_agent_workset'] = 'last_agent_workset'
    count_kind: str
    input_tokens: int
    input_budget_tokens: int
    window_tokens: int
    output_reserve_tokens: int
    safety_reserve_tokens: int
    trigger_tokens: int
    before_tokens: int
    context_epoch: int
    measured_at: datetime | None = None
    run_id: UUID


class ConversationSummary(BaseModel):
    title: str | None
    recent_request: str | None
    active_task_title: str | None


class ContextWorkspace(BaseModel):
    model_id: str | None
    usage: ContextUsage | None
    summary: ConversationSummary
    manual_compaction_available: Literal[False] = False


def configured_model(settings):
    if not settings.chat_model:
        return None
    if settings._custom_chat_id:
        model = CustomModelInfo(id=settings._custom_chat_id, label=settings.chat_model, available=False,
            thinking=settings.chat_thinking, api_model_id=settings.chat_model)
    else:
        model = ModelInfo(id=settings.chat_model, label=settings.chat_model, available=False,
            thinking=settings.chat_thinking)
    try:
        window, reserve = context_profile(settings)
        policy = ContextPolicy(window, reserve)
        budget, trigger = policy.limits()
    except AgentStop:
        return model
    return model.model_copy(update=dict(
        available=bool(settings.chat_api_key) and settings.chat_max_retries == 0 and (
            settings.routing_allow_model_calls or (settings.agent_allow_model_calls and settings.worker_model_calls_enabled)),
        context_window_tokens=window, output_reserve_tokens=reserve,
        safety_reserve_tokens=policy.safety_tokens, input_budget_tokens=budget,
        auto_compact_trigger_tokens=trigger,
    ))


def context_usage(row, model):
    manifest = row['manifest']
    if not model or not isinstance(manifest, dict) or not model.context_window_tokens:
        return None
    if manifest.get('model_id', model.id) != model.id or manifest.get('compression_version') != VERSION:
        return None
    counts = [manifest.get(key) for key in ('input_tokens_after', 'allowed_input_tokens', 'trigger_tokens',
        'input_tokens_before', 'context_epoch')]
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    used, budget, trigger, before, epoch = counts
    window = manifest.get('window_tokens', model.context_window_tokens)
    safety = manifest.get('safety_reserve_tokens', model.safety_reserve_tokens)
    if type(window) is not int or type(safety) is not int:
        return None
    reserve = manifest.get('output_reserve_tokens', window - safety - budget)
    if (type(reserve) is not int or reserve <= 0 or safety < 0 or not 0 < trigger <= budget
        or used > budget or window != budget + reserve + safety):
        return None
    try:
        return ContextUsage(count_kind=manifest.get('count_kind', 'unknown'), input_tokens=used,
            input_budget_tokens=budget, window_tokens=window, output_reserve_tokens=reserve,
            safety_reserve_tokens=safety, trigger_tokens=trigger, before_tokens=before,
            context_epoch=epoch, measured_at=manifest.get('measured_at'), run_id=row['run_id'])
    except ValidationError:
        return None


router = APIRouter(prefix='/v1', tags=['model-workspace'])


def workspace_profile(settings, model_id, *, source='configured'):
    try:
        model = configured_model(chat_model_settings(settings, model_id))
    except AgentStop:
        return None
    return model.model_copy(update={'source':source}) if model else None


async def read_models(settings, engine, user_id, conversation_id=None):
    added, selected = await read_model_selection(engine, user_id, conversation_id)
    default = configured_model(settings)
    models = [default] if default else []
    addable = []
    for model_id in DEEPSEEK_CHAT_MODELS:
        if model_id == settings.chat_model:
            continue
        model = workspace_profile(settings, model_id, source='added')
        if model_id in added and model:
            models.append(model)
        elif model and model.available:
            addable.append(model)
    for row in await custom_chat_models(engine, user_id):
        try:
            model = configured_model(settings_for_custom_row(settings, row))
        except AgentStop:
            model = CustomModelInfo(id=CUSTOM_PREFIX + str(row['id']), label=row['label'], available=False,
                thinking=row['thinking'], api_model_id=row['model_id'],
                context_window_tokens=row['context_window_tokens'], output_reserve_tokens=row['output_reserve_tokens'])
        models.append(model.model_copy(update={'label':row['label'], 'gateway_id':row.get('gateway_id'),
            'gateway_label':row.get('gateway_label')}))
    gateways = await custom_chat_gateways(engine, user_id)
    return ModelWorkspace(models=models, active_model_id=selected or (default.id if default else None),
        addable_models=addable, gateways=[ChatGatewayInfo(**row) for row in gateways])


def available_model(settings, model_id):
    model = workspace_profile(settings, model_id)
    if model is None or not model.available:
        raise StateError('MODEL_NOT_AVAILABLE', '当前服务未提供此模型', 422)
    return model


def registration_error(error, model_index=None):
    messages = {
        'MODEL_ENDPOINT_INVALID': '请输入可公开访问的 HTTPS 模型服务地址',
        'MODEL_CONNECTION_FAILED': '无法验证模型连接。请检查地址、密钥、模型 ID，以及流式回复和工具调用支持。',
        'MODEL_CATALOG_AUTH_FAILED': '网关拒绝读取模型列表。请检查 API Key 和权限。',
        'MODEL_CATALOG_UNSUPPORTED': '此网关未提供模型列表接口。可以手动填写模型 ID。',
        'MODEL_CATALOG_FAILED': '暂时无法读取模型列表。请核对网关地址或手动填写模型 ID。',
        'CUSTOM_MODEL_STORAGE_UNAVAILABLE': '服务端尚未配置自定义模型密钥存储或当前密钥无法解密',
    }
    code = error.code if error.code in messages else 'MODEL_INPUT_INVALID'
    message = messages.get(code, '上下文窗口需要为回复与安全余量留出空间')
    details = {} if model_index is None else {'model_index':model_index}
    if model_index is not None:
        message = f'第 {model_index} 个模型：{message}'
    return StateError(code, message, 503 if code == 'CUSTOM_MODEL_STORAGE_UNAVAILABLE' else 422, **details)


def submitted_gateway_key(secret):
    key = secret.get_secret_value()
    if any(not 33 <= ord(character) <= 126 for character in key):
        raise StateError('MODEL_INPUT_INVALID', 'API Key 格式无效', 422)
    return key


@router.get('/model-workspace')
async def model_workspace(request: Request, response: Response, conversation_id: UUID | None = None,
        user=Depends(owner), service=Depends(users)) -> ModelWorkspace:
    response.headers['Cache-Control'] = 'no-store'
    return await read_models(request.app.state.model_workspace_settings, service.repository.engine, user['id'], conversation_id)


@router.post('/model-workspace/models')
async def add_workspace_model(data: ModelChoice, request: Request, response: Response,
        user=Depends(owner), service=Depends(users)) -> ModelWorkspace:
    response.headers['Cache-Control'] = 'no-store'
    settings = request.app.state.model_workspace_settings
    available_model(settings, data.model_id)
    engine = service.repository.engine
    if data.model_id != settings.chat_model:
        await add_chat_model(engine, user['id'], data.model_id)
    return await read_models(settings, engine, user['id'])


@router.post('/model-workspace/custom-models')
async def add_custom_workspace_model(data: CustomModelInput, request: Request, response: Response,
        user=Depends(owner), service=Depends(users)) -> ModelWorkspace:
    response.headers['Cache-Control'] = 'no-store'
    settings = request.app.state.model_workspace_settings
    engine = service.repository.engine
    key = None
    try:
        ContextPolicy(data.context_window_tokens, data.output_reserve_tokens).limits()
        if data.reuse_gateway:
            if data.base_url or data.api_key:
                raise StateError('MODEL_INPUT_INVALID', '沿用当前网关时无需填写服务地址或密钥', 422)
            approved = available_model(settings, data.model_id)
            base_url = settings.chat_base_url.rstrip('/')
            if (data.context_window_tokens > approved.context_window_tokens or
                    data.output_reserve_tokens > approved.output_reserve_tokens):
                raise StateError('MODEL_INPUT_INVALID', '上下文窗口和回复预留不能超过已配置模型的限制', 422)
        else:
            if not data.base_url or not data.api_key:
                raise StateError('MODEL_INPUT_INVALID', '请填写服务地址和 API Key', 422)
            credential_cipher(settings)
            base_url = canonical_chat_endpoint(data.base_url.strip())
            key = submitted_gateway_key(data.api_key)
            await verify_custom_chat(base_url, key, data.model_id, data.thinking)
        await register_custom_chat_model(engine, settings, user['id'], data, base_url, key)
    except AgentStop as error:
        raise registration_error(error) from None
    return await read_models(settings, engine, user['id'])


@router.post('/model-workspace/custom-gateways/discover')
async def discover_gateway_models(data: NewGatewayConnection | SavedGatewayReference, request: Request,
        response: Response, user=Depends(owner), service=Depends(users)) -> GatewayModelCatalog:
    response.headers['Cache-Control'] = 'no-store'
    engine = service.repository.engine
    user_id = user['id']
    try:
        if isinstance(data, NewGatewayConnection):
            base_url = canonical_chat_endpoint(data.base_url.strip())
            key = submitted_gateway_key(data.api_key)
        else:
            settings = request.app.state.model_workspace_settings
            gateway = await read_custom_chat_gateway(engine, user_id, data.gateway_id)
            if gateway is None:
                raise StateError('NOT_FOUND', '找不到该网关', 404)
            base_url = gateway['base_url']
            key = gateway_api_key(settings, user_id, data.gateway_id, gateway['encrypted_api_key']).get_secret_value()
        model_ids = await list_gateway_models(base_url, key)
    except AgentStop as error:
        raise registration_error(error) from None
    existing = await existing_gateway_model_ids(engine, user_id, base_url, model_ids) if model_ids else set()
    return GatewayModelCatalog(model_ids=model_ids, existing_model_ids=sorted(existing))


@router.post('/model-workspace/custom-gateways')
async def add_gateway_workspace_models(data: NewChatGateway | SavedChatGateway, request: Request, response: Response,
        user=Depends(owner), service=Depends(users)) -> ModelWorkspace:
    response.headers['Cache-Control'] = 'no-store'
    settings = request.app.state.model_workspace_settings
    engine = service.repository.engine
    user_id = user['id']
    seen = set()
    for index, model in enumerate(data.models, 1):
        if model.model_id in seen:
            raise StateError('MODEL_INPUT_INVALID', f'第 {index} 个模型 ID 在本批重复', 422, model_index=index)
        seen.add(model.model_id)
        try:
            ContextPolicy(model.context_window_tokens, model.output_reserve_tokens).limits()
        except AgentStop as error:
            raise registration_error(error, index) from None
    try:
        if isinstance(data, NewChatGateway):
            credential_cipher(settings)
            base_url = canonical_chat_endpoint(data.base_url.strip())
            key = submitted_gateway_key(data.api_key)
            gateway_id, label = None, data.label
        else:
            gateway_id, label = data.gateway_id, None
            gateway = await read_custom_chat_gateway(engine, user_id, gateway_id)
            if gateway is None:
                raise StateError('NOT_FOUND', '找不到该网关', 404)
            base_url = gateway['base_url']
            key = gateway_api_key(settings, user_id, gateway_id, gateway['encrypted_api_key']).get_secret_value()
    except AgentStop as error:
        raise registration_error(error) from None

    existing = await existing_gateway_model_ids(engine, user_id, base_url, seen)
    for index, model in enumerate(data.models, 1):
        if model.model_id in existing:
            raise gateway_duplicate_error(index)
    concurrent = asyncio.Semaphore(4)

    async def verify(model):
        async with concurrent:
            await verify_custom_chat(base_url, key, model.model_id, model.thinking)

    results = await asyncio.gather(*(verify(model) for model in data.models), return_exceptions=True)
    for index, result in enumerate(results, 1):
        if isinstance(result, AgentStop):
            raise registration_error(result, index) from None
        if isinstance(result, BaseException):
            raise result
    await register_gateway_models(engine, settings, user_id, data.models, base_url, gateway_id, label=label,
        api_key=key if gateway_id is None else None)
    return await read_models(settings, engine, user['id'])


@router.put('/conversations/{conversation_id}/model-workspace')
async def select_workspace_model(conversation_id: UUID, data: ModelChoice, request: Request, response: Response,
        user=Depends(owner), service=Depends(users)) -> ModelWorkspace:
    response.headers['Cache-Control'] = 'no-store'
    settings = request.app.state.model_workspace_settings
    engine = service.repository.engine
    if data.model_id.startswith(CUSTOM_PREFIX):
        try:
            model = configured_model(await resolve_chat_model_settings(engine, settings, user['id'], data.model_id))
        except AgentStop:
            model = None
        if model is None or not model.available:
            raise StateError('MODEL_NOT_AVAILABLE', '当前服务未提供此模型', 422)
    else:
        available_model(settings, data.model_id)
    await select_chat_model(engine, user['id'], conversation_id, data.model_id, settings.chat_model)
    return await read_models(settings, engine, user['id'], conversation_id)


@router.get('/conversations/{conversation_id}/context-workspace')
async def conversation_workspace(conversation_id: UUID, request: Request, response: Response,
        user=Depends(owner), service=Depends(users)) -> ContextWorkspace:
    response.headers['Cache-Control'] = 'no-store'
    row = await read_conversation_workspace(service.repository.engine, user['id'], conversation_id)
    model_id = row.get('chat_model_id')
    try:
        model = configured_model(await resolve_chat_model_settings(service.repository.engine,
            request.app.state.model_workspace_settings, user['id'], model_id))
    except AgentStop:
        model = None
    return ContextWorkspace(model_id=model_id or (model.id if model else None), usage=context_usage(row, model),
        summary=ConversationSummary.model_validate(row))
