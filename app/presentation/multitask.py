"""Authenticated task/budget/result APIs. Prices are never accepted from clients."""
from uuid import UUID
from fastapi import APIRouter,Depends,Request
from app.presentation.state import Key,owner
from app.domain.multitask_contracts import TaskCreate,FocusInput,BudgetCreate,BudgetRevise,GroupResultCreate,TaskRequirementRevise

router=APIRouter(prefix='/v1',tags=['multitask'])

def service(request:Request):return request.app.state.multitask_service

@router.post('/conversations/{cid}/tasks',status_code=201)
async def create_task(cid:UUID,data:TaskCreate,idempotency_key:Key,user=Depends(owner),svc=Depends(service)):
    return await svc.create_task(user['id'],cid,data,idempotency_key)

@router.get('/conversations/{cid}/tasks')
async def tasks(cid:UUID,user=Depends(owner),svc=Depends(service)):
    return await svc.tasks(user['id'],cid)

@router.put('/conversations/{cid}/focus')
async def focus(cid:UUID,data:FocusInput,user=Depends(owner),svc=Depends(service)):
    return await svc.focus(user['id'],cid,data)

@router.get('/tasks/{tid}/state')
async def task_state(tid:UUID,user=Depends(owner),svc=Depends(service)):
    return await svc.task_state(user['id'],tid)

@router.post('/budget-groups',status_code=201)
async def budget(data:BudgetCreate,idempotency_key:Key,user=Depends(owner),svc=Depends(service)):
    return await svc.budget(user['id'],data,idempotency_key)

@router.post('/budget-groups/{gid}/revisions',status_code=201)
async def revise_budget(gid:UUID,data:BudgetRevise,idempotency_key:Key,user=Depends(owner),svc=Depends(service)):
    return await svc.revise_budget(user['id'],gid,data,idempotency_key)

@router.get('/conversations/{cid}/results')
async def results(cid:UUID,user=Depends(owner),svc=Depends(service)):
    return await svc.results(user['id'],cid)

@router.get('/recommendation-results/{rid}')
async def result(rid:UUID,user=Depends(owner),svc=Depends(service)):
    return await svc.result(user['id'],rid)

@router.post('/group-results',status_code=201)
async def group_result(data:GroupResultCreate,idempotency_key:Key,user=Depends(owner),svc=Depends(service)):
    return await svc.group_result(user['id'],data,idempotency_key)

@router.post('/tasks/{tid}/requirement-revisions',status_code=201)
async def revise_requirement(tid:UUID,data:TaskRequirementRevise,idempotency_key:Key,user=Depends(owner),svc=Depends(service)):
    return await svc.revise_task_requirement(user['id'],tid,data,idempotency_key)
