"""Owned model selection and context projections for the chat composer."""
from uuid import UUID, uuid4

import sqlalchemy as sa
from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy.dialects.postgresql import insert

from app.domain.agent_contracts import AgentStop
from app.domain.state_contracts import StateError
from app.infrastructure.db import schema
from app.infrastructure.persistence.user_state import one, owned
from app.infrastructure.react.meter import chat_model_settings, context_profile


CUSTOM_PREFIX = 'custom:'


def credential_cipher(settings):
    try:
        if settings.custom_model_encryption_key is not None:
            return Fernet(settings.custom_model_encryption_key.get_secret_value().encode('ascii'))
    except (ValueError, UnicodeError):
        pass
    raise AgentStop('CUSTOM_MODEL_STORAGE_UNAVAILABLE')


def decrypt_api_key(settings, encrypted_api_key, prefix):
    try:
        decoded = credential_cipher(settings).decrypt(encrypted_api_key.encode()).decode()
    except (InvalidToken, UnicodeError):
        raise AgentStop('CUSTOM_MODEL_STORAGE_UNAVAILABLE') from None
    if not decoded.startswith(prefix):
        raise AgentStop('CUSTOM_MODEL_STORAGE_UNAVAILABLE')
    return SecretStr(decoded[len(prefix):])


def gateway_api_key(settings, user_id, gateway_id, encrypted_api_key):
    return decrypt_api_key(settings, encrypted_api_key, f'gateway:{user_id}:{gateway_id}:')


def settings_for_custom_row(settings, row):
    gateway_id = row.get('gateway_id')
    own_key = gateway_id is not None or row['encrypted_api_key'] is not None
    base = settings
    if gateway_id is not None:
        if not row.get('gateway_encrypted_api_key'):
            raise AgentStop('CUSTOM_MODEL_STORAGE_UNAVAILABLE')
        key = gateway_api_key(settings, row['user_id'], gateway_id, row['gateway_encrypted_api_key'])
    elif own_key:
        key = decrypt_api_key(settings, row['encrypted_api_key'], f"{row['user_id']}:{row['id']}:")
    else:
        base = chat_model_settings(settings, row['model_id'])
        context_profile(base)
        if base.chat_base_url.rstrip('/') != row['base_url'] or not base.chat_api_key:
            raise AgentStop('MODEL_NOT_CONFIGURED')
        key = base.chat_api_key
    settings = base.model_copy(update={
        'chat_api_key':key, 'chat_model':row['model_id'], 'chat_base_url':row['base_url'],
        'chat_thinking':row['thinking'], 'chat_max_output_tokens':row['output_reserve_tokens']})
    if own_key:
        settings.chat_temperature = 'default'
    settings._custom_chat_id = CUSTOM_PREFIX + str(row['id'])
    settings._custom_chat_window = row['context_window_tokens']
    settings._custom_chat_own_key = own_key
    return settings


def custom_model_query(table):
    gateways = schema.state_tables['user_chat_gateways']
    return sa.select(table, gateways.c.label.label('gateway_label'),
        gateways.c.encrypted_api_key.label('gateway_encrypted_api_key')).outerjoin(gateways,
        sa.and_(gateways.c.id == table.c.gateway_id, gateways.c.user_id == table.c.user_id,
            gateways.c.base_url == table.c.base_url))


async def custom_chat_models(engine, user_id):
    table = schema.state_tables['user_chat_models']
    async with engine.connect() as connection:
        return (await connection.execute(custom_model_query(table).where(table.c.user_id == user_id)
            .order_by(table.c.created_at, table.c.id))).mappings().all()


async def custom_chat_gateways(engine, user_id):
    table = schema.state_tables['user_chat_gateways']
    async with engine.connect() as connection:
        return (await connection.execute(sa.select(table.c.id, table.c.label).where(table.c.user_id == user_id)
            .order_by(table.c.created_at, table.c.id))).mappings().all()


async def read_custom_chat_gateway(engine, user_id, gateway_id):
    table = schema.state_tables['user_chat_gateways']
    async with engine.connect() as connection:
        return await one(connection, sa.select(table).where(table.c.id == gateway_id, table.c.user_id == user_id))


async def existing_gateway_model_ids(engine, user_id, base_url, model_ids):
    table = schema.state_tables['user_chat_models']
    async with engine.connect() as connection:
        return set((await connection.execute(sa.select(table.c.model_id).where(table.c.user_id == user_id,
            table.c.base_url == base_url, table.c.model_id.in_(model_ids)))).scalars())


async def read_custom_chat_model_on(connection, user_id, model_id):
    try:
        row_id = UUID(model_id.removeprefix(CUSTOM_PREFIX))
    except (AttributeError, ValueError):
        return None
    table = schema.state_tables['user_chat_models']
    return await one(connection, custom_model_query(table).where(table.c.id == row_id, table.c.user_id == user_id))


async def resolve_chat_model_settings_on(connection, settings, user_id, model_id):
    if not model_id or not model_id.startswith(CUSTOM_PREFIX):
        return chat_model_settings(settings, model_id)
    row = await read_custom_chat_model_on(connection, user_id, model_id)
    if row is None:
        raise AgentStop('MODEL_NOT_CONFIGURED')
    return settings_for_custom_row(settings, row)


async def resolve_chat_model_settings(engine, settings, user_id, model_id):
    if not model_id or not model_id.startswith(CUSTOM_PREFIX):
        return chat_model_settings(settings, model_id)
    if engine is None:
        raise AgentStop('MODEL_NOT_CONFIGURED')
    async with engine.connect() as connection:
        return await resolve_chat_model_settings_on(connection, settings, user_id, model_id)


async def register_custom_chat_model(engine, settings, user_id, data, base_url, api_key=None):
    table = schema.state_tables['user_chat_models']
    row_id = uuid4()
    encrypted = (credential_cipher(settings).encrypt(f'{user_id}:{row_id}:{api_key}'.encode()).decode()
        if api_key is not None else None)
    async with engine.begin() as connection:
        result = await connection.execute(insert(table).values(
            id=row_id, user_id=user_id, label=data.label, model_id=data.model_id,
            base_url=base_url, encrypted_api_key=encrypted,
            context_window_tokens=data.context_window_tokens, output_reserve_tokens=data.output_reserve_tokens,
            thinking=data.thinking).on_conflict_do_nothing(
                index_elements=[table.c.user_id, table.c.base_url, table.c.model_id]).returning(table.c.id))
        if result.scalar_one_or_none() is None:
            raise StateError('MODEL_ALREADY_ADDED', '这个服务地址下的模型已经添加', 409)


async def register_gateway_models(engine, settings, user_id, models, base_url, gateway_id=None, *, label=None,
        api_key=None):
    gateways = schema.state_tables['user_chat_gateways']
    table = schema.state_tables['user_chat_models']
    new_gateway = gateway_id is None
    if new_gateway:
        gateway_id = uuid4()
        encrypted = credential_cipher(settings).encrypt(f'gateway:{user_id}:{gateway_id}:{api_key}'.encode()).decode()
    async with engine.begin() as connection:
        if new_gateway:
            await connection.execute(gateways.insert().values(id=gateway_id, user_id=user_id,
                label=label, base_url=base_url, encrypted_api_key=encrypted))
        rows = [dict(user_id=user_id, label=model.label, model_id=model.model_id, base_url=base_url,
            gateway_id=gateway_id, context_window_tokens=model.context_window_tokens,
            output_reserve_tokens=model.output_reserve_tokens, thinking=model.thinking)
            for model in sorted(models, key=lambda model: model.model_id)]
        result = await connection.execute(insert(table).values(rows).on_conflict_do_nothing(
            index_elements=[table.c.user_id, table.c.base_url, table.c.model_id]).returning(table.c.model_id))
        saved = set(result.scalars())
        for index, model in enumerate(models, 1):
            if model.model_id not in saved:
                raise gateway_duplicate_error(index)


def gateway_duplicate_error(index):
    return StateError('MODEL_ALREADY_ADDED', f'第 {index} 个模型已在此服务地址下添加', 409, model_index=index)


async def read_model_selection(engine, user_id, conversation_id=None):
    users = schema.state_tables['users']
    async with engine.connect() as connection:
        result = await connection.execute(sa.select(users.c.chat_added_model_ids).where(users.c.id == user_id))
        added = result.scalar_one_or_none() or []
        conversation = await owned(connection, 'conversations', user_id, conversation_id) if conversation_id else None
    return added, conversation['chat_model_id'] if conversation else None


async def add_chat_model(engine, user_id, model_id):
    users = schema.state_tables['users']
    async with engine.begin() as connection:
        result = await connection.execute(sa.select(users.c.chat_added_model_ids).where(
            users.c.id == user_id, users.c.status == 'active').with_for_update())
        added = result.scalar_one_or_none()
        if added is None:
            raise StateError('NOT_FOUND', '资源不存在', 404)
        if model_id not in added:
            await connection.execute(users.update().where(users.c.id == user_id).values(
                chat_added_model_ids=[*added, model_id]))


async def select_chat_model_on(connection, user_id, conversation, model_id, default_model_id):
    if conversation['state'] != 'active':
        raise StateError('CONVERSATION_INACTIVE', '请先恢复此会话再切换模型', 409)
    if model_id.startswith(CUSTOM_PREFIX):
        if await read_custom_chat_model_on(connection, user_id, model_id) is None:
            raise StateError('MODEL_NOT_AVAILABLE', '当前服务未提供此模型', 422)
    elif model_id != default_model_id:
        users = schema.state_tables['users']
        result = await connection.execute(sa.select(users.c.chat_added_model_ids).where(users.c.id == user_id))
        if model_id not in (result.scalar_one_or_none() or []):
            raise StateError('MODEL_NOT_AVAILABLE', '请先添加此模型', 422)
    table = schema.state_tables['conversations']
    await connection.execute(table.update().where(table.c.id == conversation['id'], table.c.user_id == user_id)
        .values(chat_model_id=model_id))


async def select_chat_model(engine, user_id, conversation_id, model_id, default_model_id):
    async with engine.begin() as connection:
        conversation = await owned(connection, 'conversations', user_id, conversation_id, lock=True)
        await select_chat_model_on(connection, user_id, conversation, model_id, default_model_id)


async def read_conversation_workspace(engine, user_id, conversation_id):
    conversations = schema.state_tables['conversations']
    messages = schema.state_tables['messages']
    runs = schema.state_tables['runs']
    tasks = schema.multitask_tables['conversation_tasks']

    recent_request = sa.select(sa.func.left(messages.c.body['text'].astext, 600)).where(
        messages.c.conversation_id == conversations.c.id,
        messages.c.user_id == conversations.c.user_id,
        messages.c.role == 'user',
        messages.c.redacted_at.is_(None),
    ).order_by(messages.c.sequence.desc()).limit(1).correlate(conversations).scalar_subquery()

    manifest = runs.c.checkpoint['data']['context_manifest']
    workset = sa.select(runs.c.id.label('run_id'), manifest.label('manifest')).where(
        runs.c.conversation_id == conversations.c.id,
        runs.c.user_id == conversations.c.user_id,
        runs.c.run_kind == 'coordinator',
        sa.func.jsonb_typeof(manifest) == 'object',
    ).order_by(runs.c.created_at.desc(), runs.c.id.desc()).limit(1).correlate(conversations).lateral()

    statement = sa.select(conversations.c.title, conversations.c.chat_model_id, recent_request.label('recent_request'),
        tasks.c.title.label('active_task_title'), workset.c.run_id, workset.c.manifest).select_from(
        conversations.outerjoin(tasks, sa.and_(tasks.c.id == conversations.c.focused_task_id,
            tasks.c.user_id == conversations.c.user_id, tasks.c.conversation_id == conversations.c.id,
            tasks.c.state != 'archived')).outerjoin(workset, sa.true())
    ).where(conversations.c.id == conversation_id, conversations.c.user_id == user_id,
        conversations.c.state != 'deleted')
    async with engine.connect() as connection:
        workspace = await one(connection, statement)
    if workspace is None:
        raise StateError('NOT_FOUND', '资源不存在', 404)
    return workspace
