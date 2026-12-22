"""M0—M6 HTTP data operations; no background worker, SSE or provider credentials."""
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request

from app.domain.identity_contracts import (ContinueRequest, ConversationFirstSend,
    PreferenceControl, PreferenceWrite, TitleWrite)
from app.presentation.state import owner


router = APIRouter(prefix='/v1', tags=['identity'])


def service(request: Request):
    return request.app.state.identity_service


@router.post('/conversations', status_code=201)
async def first_send(body: ConversationFirstSend, request: Request,
        idempotency_key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128),
        user=Depends(owner)):
    return await service(request).first_send(user['id'], body, idempotency_key)


@router.patch('/conversations/{conversation_id}/title')
async def title(conversation_id: UUID, body: TitleWrite, request: Request, user=Depends(owner)):
    return await service(request).rename_title(user['id'], conversation_id, body)


@router.post('/conversations/{conversation_id}/continue', status_code=202)
async def continue_run(conversation_id: UUID, body: ContinueRequest, request: Request,
        idempotency_key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128),
        user=Depends(owner)):
    return await service(request).continue_run(user['id'], conversation_id, body, idempotency_key)


@router.get('/me/preferences')
async def preferences(request: Request, state: str = Query('all'), domain_key: str | None = Query(None),
        limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0), user=Depends(owner)):
    result = await service(request).list_preferences(user['id'], state=state, domain_key=domain_key, limit=limit, offset=offset)
    result['preferences'] = [{k: v for k, v in fact.items() if k != 'parser_identity'} for fact in result['preferences']]
    return result


@router.post('/me/preferences', status_code=201)
async def save_preference(body: PreferenceWrite, request: Request,
        idempotency_key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128), user=Depends(owner)):
    return await service(request).save_preference(user['id'], body, idempotency_key)


@router.patch('/me/preferences/{preference_id}')
async def preference_action(preference_id: UUID, body: PreferenceControl | PreferenceWrite, request: Request,
        idempotency_key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128), user=Depends(owner)):
    if isinstance(body, PreferenceWrite):
        if body.replace_preference_id not in (None, preference_id) or body.expected_revision_id is None:
            from app.domain.state_contracts import StateError
            raise StateError('INVALID_ARGUMENT', '修改需指定当前偏好修订，且目标与路径一致', 422)
        return await service(request).save_preference(user['id'],
            body.model_copy(update={'replace_preference_id': preference_id}), idempotency_key)
    return await service(request).control_preference(user['id'], preference_id, body, idempotency_key)


@router.delete('/me/preferences/{preference_id}')
async def delete_preference(preference_id: UUID, body: PreferenceControl, request: Request,
        idempotency_key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128), user=Depends(owner)):
    if body.action != 'delete':
        from app.domain.state_contracts import StateError
        raise StateError('INVALID_ARGUMENT', '删除操作需明确确认', 422)
    return await service(request).control_preference(user['id'], preference_id, body, idempotency_key)
