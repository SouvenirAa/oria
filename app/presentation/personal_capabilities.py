"""Authenticated method, save-only automation and governance endpoints."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query, Request

from app.domain.personal_capabilities import (SkillCreate,SkillRevise,SkillControl,PublishSubmit,PublicationAction,
    MethodExtraction,MethodBinding,RoleGrant,RoleRevoke,CaseInput,CaseAction,AutomationContent,AutomationCreate,
    AutomationEdit,AutomationControl)
from app.presentation.state import owner,Key


def service(request:Request):return request.app.state.personal_capabilities_service
router=APIRouter(prefix='/v1',tags=['personal-capabilities'])


@router.get('/skills')
async def skills(scope:Literal['personal','platform','community']='personal',domain:str|None=None,capability:str|None=None,
                 q:str|None=Query(default=None,max_length=100),limit:int=Query(default=50,ge=1,le=100),offset:int=Query(default=0,ge=0),user=Depends(owner),s=Depends(service)):
    return await s.directory(user['id'],scope,domain=domain,capability=capability,query=q,limit=limit,offset=offset,with_total=True)


@router.post('/skills',status_code=201)
async def create(data:SkillCreate,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.create_skill(user['id'],data,key)


@router.get('/method-discovery')
async def discover(domain_key:str,capability:str,q:str=Query(default='',max_length=1000),
                   limit:int=Query(default=5,ge=1,le=10),user=Depends(owner),s=Depends(service)):
    return await s.discover_methods(user['id'],domain_key,capability,q,limit)


@router.get('/skills/{skill_id}')
async def detail(skill_id:UUID,user=Depends(owner),s=Depends(service)):
    return await s.get_skill(user['id'],skill_id)


@router.post('/skills/{skill_id}/revisions')
async def revise(skill_id:UUID,data:SkillRevise,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.revise_skill(user['id'],skill_id,data,key)


@router.post('/skills/{skill_id}/control/{command}')
async def control(skill_id:UUID,command:Literal['activate','pause','delete'],data:SkillControl,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.control_skill(user['id'],skill_id,command,data,key)


@router.post('/skill-extractions')
async def extract(data:MethodExtraction,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.extract_method(user['id'],data,key)


@router.post('/runs/{run_id}/method-bindings')
async def bind(run_id:UUID,data:MethodBinding,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.bind_method(user['id'],run_id,data,key)


@router.post('/skills/{skill_id}/publications')
async def submit(skill_id:UUID,data:PublishSubmit,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.submit_publication(user['id'],skill_id,data,key)


@router.post('/skill-publications/{publication_id}/copy')
async def copy(publication_id:UUID,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.copy_publication(user['id'],publication_id,key)


@router.post('/skill-publications/{publication_id}/{command}')
async def publication_control(publication_id:UUID,command:Literal['review','publish','withdraw','block'],data:PublicationAction,
                              key:Key,user=Depends(owner),s=Depends(service)):
    return await s.publication_action(user['id'],publication_id,command,data,key)


@router.post('/admin/platform-skills',status_code=201)
async def platform_create(data:SkillCreate,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.create_skill(user['id'],data,key,platform=True)


@router.get('/admin/role-assignments')
async def roles(user=Depends(owner),s=Depends(service)):return await s.list_roles(user['id'])


@router.post('/admin/role-assignments')
async def grant(data:RoleGrant,key:Key,user=Depends(owner),s=Depends(service)):return await s.grant_role(user['id'],data,key)


@router.post('/admin/role-assignments/{assignment_id}/revoke')
async def revoke(assignment_id:UUID,data:RoleRevoke,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.revoke_role(user['id'],assignment_id,data,key)


@router.post('/governance/cases')
async def open_case(data:CaseInput,key:Key,user=Depends(owner),s=Depends(service)):return await s.open_case(user['id'],data,key)


@router.get('/governance/cases/{case_id}')
async def case(case_id:UUID,user=Depends(owner),s=Depends(service)):return await s.get_case(user['id'],case_id)


@router.post('/governance/cases/{case_id}/actions')
async def case_action(case_id:UUID,data:CaseAction,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.case_action(user['id'],case_id,data,key)


@router.post('/automations/preview')
async def preview(data:AutomationContent,user=Depends(owner),s=Depends(service)):
    return await s.preview_automation(user['id'],data)


@router.post('/automations',status_code=201)
async def automation_create(data:AutomationCreate,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.create_automation(user['id'],data,key)


@router.get('/automations')
async def automations(user=Depends(owner),s=Depends(service)):return await s.list_automations(user['id'])


@router.get('/automations/{definition_id}')
async def automation_detail(definition_id:UUID,user=Depends(owner),s=Depends(service)):
    return await s.get_automation(user['id'],definition_id)


@router.put('/automations/{definition_id}')
async def automation_edit(definition_id:UUID,data:AutomationEdit,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.edit_automation(user['id'],definition_id,data,key)


@router.post('/automations/{definition_id}/{command}')
async def automation_control(definition_id:UUID,command:Literal['enable','pause','delete','run-now'],data:AutomationControl,
                             key:Key,user=Depends(owner),s=Depends(service)):
    if command=='run-now':return await s.run_now(user['id'],definition_id,data,key)
    return await s.control_automation(user['id'],definition_id,command,data,key)


@router.get('/automations/{definition_id}/reports')
async def reports(definition_id:UUID,user=Depends(owner),s=Depends(service)):
    return await s.reports(user['id'],definition_id)


@router.get('/automations/{definition_id}/occurrences')
async def occurrences(definition_id:UUID,user=Depends(owner),s=Depends(service)):
    return await s.occurrences(user['id'],definition_id)


@router.get('/notifications')
async def notifications(user=Depends(owner),s=Depends(service)):return await s.notifications(user['id'])


@router.post('/notifications/{notification_id}/read')
async def read_notification(notification_id:UUID,key:Key,user=Depends(owner),s=Depends(service)):
    return await s.read_notification(user['id'],notification_id,key)
