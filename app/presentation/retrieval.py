"""M4 public read-only retrieval. No client facts or uploaded benchmark scores."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter,Request
from pydantic import Field
from app.domain.state_contracts import Input
from app.domain.product_retrieval import ProductSearchRequest
from app.domain.read_contracts import ReadError
from app.infrastructure.retrieval.observability import tracer

router=APIRouter(prefix='/v1',tags=['retrieval'])


class KnowledgeSearchRequest(Input):
    query:str=Field(min_length=1,max_length=32000)
    limit:int=Field(default=8,strict=True,ge=1,le=20)
    product_ids:list[UUID]=Field(default_factory=list,max_length=64)
    document_ids:list[UUID]=Field(default_factory=list,max_length=64)
    language:str|None=Field(default=None,max_length=30)
    scope:dict[str,str]=Field(default_factory=dict,max_length=10)


class UtilityRequest(Input):
    product_ids:list[UUID]=Field(min_length=1,max_length=64)
    category:Literal['CPU','GPU','Storage']
    policy_id:str|None=Field(default=None,max_length=100)
    storage_type:Literal['SSD','HDD']|None=None


@router.post('/search/products')
async def products(data:ProductSearchRequest,request:Request):
    with tracer().start_as_current_span('retrieval.products') as span:
        result=await request.app.state.product_search_service.search(data)
        span.set_attribute('oria.route',result['route']);span.set_attribute('oria.candidate_count',len(result['candidates']))
        return result


@router.post('/search/knowledge')
async def knowledge(data:KnowledgeSearchRequest,request:Request):
    with tracer().start_as_current_span('retrieval.knowledge') as span:
        result=await request.app.state.knowledge_search_service.search(**data.model_dump())
        span.set_attribute('oria.candidate_count',len(result['items']))
        return result


@router.post('/performance/compare')
async def performance(data:UtilityRequest,request:Request):
    from app.application.services.read_projections import project_performance
    from app.domain.performance_utility import compare_performance
    async with request.app.state.catalog_read_service.repository.snapshot() as session:
        bundles=await session.read_products(data.product_ids)
        if len(bundles)!=len(set(data.product_ids)) or any(b.product['category']!=data.category for b in bundles):
            raise ReadError('INVALID_ARGUMENT','商品身份或比较类别不一致')
        if data.category=='Storage' and (data.storage_type is None or any((b.specs or {}).get('storage_type','').upper()!=data.storage_type for b in bundles)):
            raise ReadError('INVALID_ARGUMENT','存储比较必须使用同一种已确认介质')
        try:
            return compare_performance({str(b.product['id']):project_performance(b) for b in bundles},data.category,data.policy_id,data.storage_type)
        except ValueError as error:raise ReadError('INVALID_ARGUMENT','性能比较策略不适用于当前商品') from error
