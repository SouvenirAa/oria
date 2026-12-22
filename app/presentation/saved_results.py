"""Bookmarks are owner-scoped user actions, distinct from generated versions."""
from uuid import UUID
import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Request
from app.domain.state_contracts import Input, StateError
from app.presentation.state import owner, Key

router = APIRouter(prefix='/v1/saved-results', tags=['saved-results'])


class SaveResult(Input):
    result_id: UUID


def engine(request):
    return request.app.state.user_state_service.repository.engine


def operations(request):
    return request.app.state.personal_capabilities_service.repository


@router.post('', status_code=201)
async def save_result(body: SaveResult, request: Request, idempotency_key: Key, user=Depends(owner)):
    async def action(c, operation_id):
        row=(await c.execute(sa.text('''SELECT r.id FROM recommendation_results r
            JOIN conversations conv ON conv.id=r.conversation_id AND conv.user_id=r.user_id
            WHERE r.id=:id AND r.user_id=:uid AND conv.state<>'deleted' FOR SHARE OF r'''),
            {'id':body.result_id,'uid':user['id']})).first()
        if row is None:raise StateError('NOT_FOUND','方案不存在',404)
        saved=(await c.execute(sa.text('''INSERT INTO saved_results (user_id,result_id) VALUES (:uid,:rid)
            ON CONFLICT(user_id,result_id) DO UPDATE SET removed_at=NULL
            RETURNING id,result_id,created_at'''),{'uid':user['id'],'rid':body.result_id})).mappings().one()
        return dict(saved)
    return await operations(request).operation(user['id'], 'saved_result.save', idempotency_key,
        {'result_id': str(body.result_id)}, action)


@router.get('')
async def list_saved(request: Request, limit:int=Query(24,ge=1,le=100), offset:int=Query(0,ge=0),
        q:str=Query('',max_length=200), domain_key:str|None=Query(None,max_length=64),user=Depends(owner)):
    async with engine(request).connect() as c:
        params={'uid':user['id'],'limit':limit,'offset':offset,'q':q.casefold(),'domain':domain_key}
        scope='''FROM saved_results s JOIN recommendation_results r ON r.id=s.result_id AND r.user_id=s.user_id
            JOIN conversations c ON c.id=r.conversation_id AND c.user_id=s.user_id
            JOIN conversation_tasks t ON t.id=r.task_id AND t.user_id=s.user_id'''
        where='''WHERE s.user_id=:uid AND s.removed_at IS NULL AND c.state<>'deleted'
            AND (CAST(:domain AS TEXT) IS NULL OR t.domain_key=:domain)
            AND (:q='' OR strpos(lower(r.title||' '||COALESCE(c.title,'')),:q)>0)'''
        total=(await c.execute(sa.text('SELECT COUNT(*) '+scope+' '+where),params)).scalar_one()
        rows=(await c.execute(sa.text('''SELECT s.id,s.result_id,s.created_at,r.title,r.result_type,
            r.purchase_total_minor AS amount_minor,r.currency,r.conversation_id,c.title AS conversation_title,
            COALESCE(b.version_number,v.version_number) AS version_number,t.domain_key
            '''+scope+''' LEFT JOIN build_versions b ON b.id=r.build_version_id
            LEFT JOIN selection_versions v ON v.id=r.selection_version_id
            '''+where+''' ORDER BY s.created_at DESC,s.id
            LIMIT :limit OFFSET :offset'''),params)).mappings().all()
        return {'items':[dict(r) for r in rows],'total':total}


@router.delete('/{saved_id}', status_code=204)
async def delete_saved(saved_id:UUID,request:Request,idempotency_key:Key,user=Depends(owner)):
    async def action(c, operation_id):
        row=(await c.execute(sa.text('''UPDATE saved_results SET removed_at=COALESCE(removed_at,clock_timestamp())
            WHERE id=:id AND user_id=:uid RETURNING id'''),{'id':saved_id,'uid':user['id']})).first()
        if row is None:raise StateError('NOT_FOUND','保存记录不存在',404)
        return {'id': str(row[0])}
    await operations(request).operation(user['id'], 'saved_result.remove', idempotency_key,
        {'saved_id': str(saved_id)}, action)
