"""Authenticated M6 action endpoint. The client never supplies trusted run identity."""
from uuid import UUID
from fastapi import APIRouter, Depends, Request, Response
from app.domain.agent_contracts import AgentTurnRequest
from app.presentation.state import Key,owner

router=APIRouter(prefix='/v1',tags=['react-agent'])


@router.post('/conversations/{conversation_id}/agent-turns')
async def agent_turn(conversation_id:UUID,data:AgentTurnRequest,request:Request,response:Response,
                     idempotency_key:Key,user=Depends(owner)):
    result=await request.app.state.agent_turn_service.enqueue(user['id'],conversation_id,data,idempotency_key)
    if result['run_state'] in {'queued','running'}:response.status_code=202
    return result


@router.post('/agent-runs/{run_id}/resume')
async def resume(run_id:UUID,request:Request,user=Depends(owner)):
    await request.app.state.run_state_service.get_run(user['id'],run_id)
    return await request.app.state.agent_turn_service.response(user['id'],run_id)
