"""Authenticated M3 evaluation; specs and approval statuses are never accepted."""
from uuid import UUID
from fastapi import APIRouter, Depends, Request
from app.domain.hardware_checks import HardwareCheckRequest
from app.presentation.state import owner

router = APIRouter(prefix='/v1', tags=['hardware-checks'])


@router.post('/requirements/{requirement_id}/hardware-checks')
async def check_hardware(requirement_id: UUID, data: HardwareCheckRequest, request: Request, user=Depends(owner)):
    return await request.app.state.hardware_check_service.check(user['id'], requirement_id, data)
