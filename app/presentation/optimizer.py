"""Authenticated M5 APIs accept identities and version expectations, never facts."""
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.domain.optimizer_contracts import OptimizeRequest
from app.presentation.state import Key, owner


router = APIRouter(prefix='/v1', tags=['build-optimizer'])


@router.post('/requirements/{requirement_id}/build-candidates')
async def preview(requirement_id: UUID, data: OptimizeRequest, request: Request, user=Depends(owner)):
    result, _ = await request.app.state.build_optimizer_service.preview(user['id'], requirement_id, data)
    return result


@router.post('/builds/{build_id}/optimize')
async def optimize(build_id: UUID, data: OptimizeRequest, request: Request, response: Response,
                   idempotency_key: Key, user=Depends(owner)):
    result = await request.app.state.build_optimizer_service.execute(user['id'], build_id, data, idempotency_key)
    if result['run_state'] in {'queued', 'running'}:
        response.status_code = 202
    return result
