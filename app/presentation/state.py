"""Authenticated M2 state APIs; a client cannot supply its own owner identity."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import Field

from app.domain.state_contracts import (Input, TrustedPrincipal, MessageInput, PreferenceInput,
    RequirementCreate, RequirementRevise, BuildCreate, VersionPointer)
from app.presentation.catalog_reads import HistoricalProductRead


class RunCreate(Input):
    conversation_id: UUID
    requirement_revision_id: UUID
    operation_type: Literal["generate", "replace"] = "generate"
    base_build_version_id: UUID | None = None
    replace_slot_keys: list[str] = Field(default_factory=list, max_length=32)
    requested_result_limit: int = Field(default=3, strict=True, ge=1, le=3)


class ClarificationAnswer(Input):
    expected_requirement_revision_id: UUID
    source_message_id: UUID
    answer: dict


Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")]


async def owner(request: Request, authorization: Annotated[str | None, Header()] = None):
    identity = await request.app.state.identity_verifier.verify(authorization)
    return await request.app.state.user_state_service.bind_identity(
        TrustedPrincipal(identity.issuer, identity.subject, identity.display_name))


def users(request: Request):
    return request.app.state.user_state_service


def runs(request: Request):
    return request.app.state.run_state_service


router = APIRouter(prefix="/v1", tags=["authenticated-state"])


@router.get("/me")
async def me(request: Request,user=Depends(owner)):
    from app.presentation.runtime import my_roles
    return user | {'roles':await my_roles(request,user['id'])}


@router.get("/conversations")
async def list_conversations(state: Literal["active","archived"] = Query("active"), user=Depends(owner), service=Depends(users)):
    return await service.list_conversations(user["id"], state=state)


class ConversationArchive(Input):
    archived: bool


class ConversationDelete(Input):
    confirm: Literal[True]


@router.post('/conversations/{conversation_id}/archive')
async def archive_conversation(conversation_id: UUID, body: ConversationArchive,
        user=Depends(owner), service=Depends(users)):
    from app.infrastructure.persistence.conversation_lifecycle import archive
    return await archive(service.repository.engine,user['id'],conversation_id,body.archived)


@router.delete('/conversations/{conversation_id}')
async def delete_conversation(conversation_id: UUID, body: ConversationDelete,
        idempotency_key: Key, user=Depends(owner), service=Depends(users)):
    from app.infrastructure.persistence.conversation_lifecycle import erase
    return await erase(service.repository.engine,user['id'],conversation_id,body.confirm)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: UUID, user=Depends(owner), service=Depends(users)):
    return await service.get_conversation(user["id"], conversation_id)


@router.post("/conversations/{conversation_id}/messages", status_code=201)
async def add_message(conversation_id: UUID, data: MessageInput, user=Depends(owner), service=Depends(users)):
    return await service.add_message(user["id"], conversation_id, data)


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(conversation_id: UUID, user=Depends(owner), service=Depends(users)):
    return await service.list_messages(user["id"], conversation_id)


@router.get("/preferences")
async def preferences(user=Depends(owner), service=Depends(users)):
    return await service.list_preferences(user["id"])


@router.put("/preferences/{key}")
async def put_preference(key: str, data: PreferenceInput, user=Depends(owner), service=Depends(users)):
    return await service.put_preference(user["id"], key, data)


@router.post("/requirements", status_code=201)
async def create_requirement(data: RequirementCreate, idempotency_key: Key, user=Depends(owner), service=Depends(users)):
    return await service.create_requirement(user["id"], data, idempotency_key=idempotency_key)


@router.get("/requirements/{requirement_id}")
async def get_requirement(requirement_id: UUID, user=Depends(owner), service=Depends(users)):
    return await service.get_requirement(user["id"], requirement_id)


@router.post("/requirements/{requirement_id}/revisions", status_code=201)
async def revise_requirement(requirement_id: UUID, data: RequirementRevise, idempotency_key: Key, user=Depends(owner), service=Depends(users)):
    return await service.revise_requirement(user["id"], requirement_id, data, idempotency_key=idempotency_key)


@router.post("/builds", status_code=201)
async def create_build(data: BuildCreate, user=Depends(owner), service=Depends(users)):
    return await service.create_build(user["id"], data)


@router.get("/builds/{build_id}")
async def get_build(build_id: UUID, user=Depends(owner), service=Depends(users)):
    result = await service.get_build(user["id"], build_id)
    return result | {"versions": [{k:v for k,v in version.items() if k != "creation_transaction_id"} for version in result["versions"]]}


@router.get("/build-versions/{version_id}")
async def get_version(version_id: UUID, user=Depends(owner), service=Depends(users)):
    return {k:v for k,v in (await service.get_version(user["id"], version_id)).items() if k != "creation_transaction_id"}


@router.get('/build-versions/{version_id}/products/{product_id}', response_model=HistoricalProductRead)
async def historical_product(version_id: UUID, product_id: UUID, request: Request, response: Response, user=Depends(owner)):
    from app.presentation.performance_display import performance_display
    response.headers['Cache-Control'] = 'private, no-store'
    result = await request.app.state.catalog_read_service.historical_product(user['id'], version_id, product_id)
    current = result['current_catalog']
    display = performance_display(current['performance'])
    availability = 'not_applicable' if current['performance'].metric_applicability == 'not_applicable' else 'available' if display.visible else 'unavailable'
    current['performance'] = display
    current['qualification']['performance'] = availability
    return result


@router.get('/build-versions/{version_id}/products/{product_id}/media/{asset_id}/content')
async def historical_product_media(version_id: UUID, product_id: UUID, asset_id: UUID, request: Request, user=Depends(owner)):
    from app.presentation.runtime import content_response
    image = await request.app.state.catalog_read_service.historical_product(user['id'], version_id, product_id, asset_id=asset_id)
    response = content_response(image.file_key, image.sha256, image.mime_type)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@router.get("/builds/{build_id}/compare")
async def compare(build_id: UUID, left: UUID, right: UUID, user=Depends(owner), service=Depends(users)):
    return await service.compare_versions(user["id"], build_id, left, right)


@router.get("/build-version-comparisons")
async def compare_task_versions(left: UUID, right: UUID, user=Depends(owner), service=Depends(users)):
    return await service.compare_task_versions(user["id"], left, right)


@router.put("/builds/{build_id}/current-version")
async def current_version(build_id: UUID, data: VersionPointer, user=Depends(owner), service=Depends(users)):
    return await service.set_current_version(user["id"], build_id, data)


@router.post("/runs", status_code=202)
async def start_run(data: RunCreate, idempotency_key: Key, user=Depends(owner), service=Depends(runs)):
    return await service.accept(user["id"], data.conversation_id, data.requirement_revision_id,
        data.operation_type, idempotency_key,
        {"replace_slot_keys": data.replace_slot_keys, "requested_result_limit": data.requested_result_limit},
        base_build_version_id=data.base_build_version_id)


@router.get("/runs/{run_id}")
async def get_run(run_id: UUID, user=Depends(owner), service=Depends(runs)):
    from app.presentation.runtime import public_run
    result=public_run(await service.get_run(user['id'],run_id))
    store=service.store
    import sqlalchemy as sa
    from app.infrastructure.persistence.run_state import tables
    async with store.engine.connect() as c:
        q=tables()['clarifications']
        rows=(await c.execute(sa.select(q).where(q.c.run_id==run_id,q.c.user_id==user['id'],q.c.state=='open'))).mappings()
        result['clarifications']=[{k:r[k] for k in ('id','question_key','question_schema','reason','requirement_revision_id')} for r in rows]
    return result


@router.get("/runs/{run_id}/events")
async def events(run_id: UUID, after: Annotated[int, Query(ge=0)] = 0, user=Depends(owner), service=Depends(runs)):
    from app.presentation.runtime import public_event
    return [public_event(row) for row in await service.events(user["id"], run_id, after=after)]


@router.get("/runs/{run_id}/snapshot")
async def snapshot(run_id: UUID, user=Depends(owner), service=Depends(runs)):
    return await service.snapshot(user["id"], run_id)


@router.post("/runs/{run_id}/cancel")
async def cancel(run_id: UUID, user=Depends(owner), service=Depends(runs)):
    return await service.cancel(user["id"], run_id)


@router.post("/runs/{run_id}/clarifications/{clarification_id}/answer", status_code=202)
async def answer(run_id: UUID, clarification_id: UUID, data: ClarificationAnswer, idempotency_key: Key, user=Depends(owner), service=Depends(runs)):
    return await service.answer_clarification(user["id"], run_id, clarification_id,
        data.expected_requirement_revision_id, data.source_message_id, idempotency_key, data.answer)


@router.get("/runs/{run_id}/usage")
async def usage(run_id: UUID, user=Depends(owner), service=Depends(runs)):
    return await service.usage_summary(user["id"], run_id)
