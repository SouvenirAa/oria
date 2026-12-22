"""Authenticated unified input. Synchronous until M7 workers are published."""
from uuid import UUID
from fastapi import APIRouter,Depends,Request
from app.presentation.state import Key,owner
from app.domain.turn_routing import TurnInput,TaskAgentInput,ResultCommandInput
from app.domain.result_actions import ResultAction,ReplacementCandidates,ReplacementPreview,ReplacementApply
router=APIRouter(prefix='/v1',tags=['conversation-tasks'])

def result_actions(request):
    from app.application.services.result_actions import ResultActionsService
    return ResultActionsService(request.app.state.turn_routing_service, request.app.state.build_optimizer_service)

@router.post('/tasks/{task_id}/result-actions')
async def result_action(task_id:UUID,data:ResultAction,request:Request,idempotency_key:Key,user=Depends(owner)):
    return await result_actions(request).action(user['id'],task_id,data,idempotency_key)

@router.post('/tasks/{task_id}/replacement-candidates')
async def replacement_candidates(task_id:UUID,data:ReplacementCandidates,request:Request,user=Depends(owner)):
    return await result_actions(request).candidates(user['id'],task_id,data)

@router.post('/tasks/{task_id}/replacement-preview')
async def replacement_preview(task_id:UUID,data:ReplacementPreview,request:Request,user=Depends(owner)):
    return await result_actions(request).preview(user['id'],task_id,data)

@router.post('/tasks/{task_id}/replacement-apply')
async def replacement_apply(task_id:UUID,data:ReplacementApply,request:Request,idempotency_key:Key,user=Depends(owner)):
    return await result_actions(request).apply(user['id'],task_id,data,idempotency_key)

@router.post('/conversations/{conversation_id}/turns')
async def turn(conversation_id:UUID,data:TurnInput,request:Request,idempotency_key:Key,user=Depends(owner)):
    return await request.app.state.turn_routing_service.execute(user['id'],conversation_id,data,idempotency_key)

@router.post('/conversations/{conversation_id}/turns/cancel')
async def cancel_turn(conversation_id:UUID,data:TurnInput,request:Request,user=Depends(owner)):
    return await request.app.state.turn_routing_service.cancel(user['id'],conversation_id,data)

@router.post('/tasks/{task_id}/result-commands')
async def result_command(task_id:UUID,data:ResultCommandInput,request:Request,idempotency_key:Key,user=Depends(owner)):
    return await request.app.state.turn_routing_service.execute_result_command(user['id'],task_id,data,idempotency_key)

@router.post('/tasks/{task_id}/agent-turns',status_code=202)
async def task_turn(task_id:UUID,data:TaskAgentInput,request:Request,idempotency_key:Key,user=Depends(owner)):
    return await request.app.state.turn_routing_service.execute_task(user['id'],task_id,data,idempotency_key,enqueue=True)


@router.post('/conversations/{conversation_id}/turns/stream')
async def stream_turn(conversation_id:UUID,data:TurnInput,request:Request,idempotency_key:Key,user=Depends(owner)):
    """Transient drafts, followed by the ordinary durable/validated turn result."""
    import asyncio,json
    from fastapi.responses import StreamingResponse
    from app.infrastructure.react.public_stream import routing_text_sink
    from app.domain.state_contracts import StateError
    from app.domain.agent_contracts import AgentStop
    queue=asyncio.Queue(maxsize=32);connected=True
    async def send(kind,payload):
        if connected:await queue.put((kind,payload))
    async def delta(text):await send('routing.text.delta',{'delta':text,'tentative':True})
    async def work():
        token=routing_text_sink.set(delta)
        try:
            result=await request.app.state.turn_routing_service.execute(user['id'],conversation_id,data,idempotency_key)
            await send('routing.result',result)
        except (StateError,AgentStop) as error:
            await send('routing.error',{'code':error.code,'message':'本次处理未完成，请重试。'})
        except Exception:
            await send('routing.error',{'code':'ROUTING_DEPENDENCY_FAILED','message':'本次处理未完成，请重试。'})
        finally:
            routing_text_sink.reset(token)
            await send('done',{})
    tasks=getattr(request.app.state,'routing_stream_tasks',None)
    if tasks is None:tasks=set();request.app.state.routing_stream_tasks=tasks
    task=asyncio.create_task(work());tasks.add(task)
    task.add_done_callback(tasks.discard)
    async def events():
        nonlocal connected
        try:
            while True:
                try:kind,payload=await asyncio.wait_for(queue.get(),timeout=10)
                except TimeoutError:
                    yield ': heartbeat\n\n';continue
                if kind=='done':break
                yield 'event: '+kind+'\ndata: '+json.dumps(payload,ensure_ascii=False)+'\n\n'
        finally:
            connected=False
            # Disconnection is not a user cancellation. Unblock an in-flight
            # publisher; the existing idempotent turn may finish durably.
            while not queue.empty():queue.get_nowait()
    return StreamingResponse(events(),media_type='text/event-stream',
        headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
