from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.domain.read_contracts import ReadError, READ_POLICY_VERSION


def _uses_demo_catalog(settings):
    return (settings.runtime_environment == "integration" and settings.deployment_id == "oria-demo"
            and not settings.hybrid_recall_enabled and not settings.retrieval_allow_model_calls)


def create_app(catalog_read_service=None, *, user_state_service=None, run_state_service=None, identity_verifier=None, hardware_check_service=None, product_search_service=None, knowledge_search_service=None, build_optimizer_service=None, agent_turn_service=None, agent_model_factory=None, multitask_service=None, turn_routing_service=None, identity_service=None, personal_capabilities_service=None, scheduler_runtime=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        from app.config import load_settings
        from app.infrastructure.retrieval.observability import configure
        model_workspace_settings = load_settings()
        demo_catalog = _uses_demo_catalog(model_workspace_settings)
        app.state.model_workspace_settings = model_workspace_settings
        configure(model_workspace_settings)
        engine = None
        state_engine = None
        retrieval_runtime = None
        optimizer_retrieval_runtime = None
        if catalog_read_service is None:
            from app.infrastructure.db.connection import create_engine
            from app.infrastructure.persistence.catalog_reads import PostgresCatalogReads
            from app.application.services.catalog_reads import CatalogReadService
            engine = create_engine()
            app.state.catalog_read_service = CatalogReadService(PostgresCatalogReads(engine, demo_catalog=demo_catalog))
        else:
            app.state.catalog_read_service = catalog_read_service
        if user_state_service is None or run_state_service is None:
            from app.infrastructure.db.connection import create_engine
            state_engine = engine if engine is not None else create_engine()
        if user_state_service is None:
            from app.application.services.user_state import UserStateService
            from app.infrastructure.persistence.user_state import PostgresUserState
            app.state.user_state_service = UserStateService(PostgresUserState(state_engine))
        else:
            app.state.user_state_service = user_state_service
        if run_state_service is None:
            from app.application.services.run_state import RunStateService
            from app.infrastructure.persistence.run_state import RunStateStore
            app.state.run_state_service = RunStateService(RunStateStore(state_engine))
        else:
            app.state.run_state_service = run_state_service
        if hardware_check_service is None:
            from app.application.services.hardware_checks import HardwareCheckService
            from app.infrastructure.persistence.hardware_reads import PostgresHardwareReads
            hardware_engine = state_engine or engine
            if hardware_engine is None:
                from app.infrastructure.db.connection import create_engine
                state_engine = hardware_engine = create_engine()
            app.state.hardware_check_service = HardwareCheckService(PostgresHardwareReads(hardware_engine))
        else:
            app.state.hardware_check_service = hardware_check_service
        if product_search_service is None or knowledge_search_service is None:
            from app.config import load_settings
            from app.infrastructure.retrieval.runtime import RetrievalRuntime
            from app.domain.product_retrieval import ProductSearchService
            from app.infrastructure.persistence.product_search import PostgresProductSearch
            from app.application.services.knowledge_search import KnowledgeSearchService
            from app.infrastructure.persistence.knowledge_search import PostgresKnowledgeSearch
            settings=load_settings()
            retrieval_engine=state_engine or engine
            if retrieval_engine is None:
                from app.infrastructure.db.connection import create_engine
                state_engine=retrieval_engine=create_engine()
            from app.infrastructure.retrieval.governance import OnlineDependencies
            retrieval_runtime=RetrievalRuntime(retrieval_engine,settings,allow_calls=settings.retrieval_allow_model_calls,governance=OnlineDependencies(retrieval_engine,environment=settings.runtime_environment))
            app.state.product_search_service=product_search_service or ProductSearchService(
                PostgresProductSearch(retrieval_engine, demo_catalog=demo_catalog),
                None if demo_catalog else retrieval_runtime, hybrid_enabled=settings.hybrid_recall_enabled)
            app.state.knowledge_search_service=knowledge_search_service or KnowledgeSearchService(PostgresKnowledgeSearch(retrieval_engine),retrieval_runtime.dense,retrieval_runtime.translate,retrieval_runtime.rerank,hybrid=settings.hybrid_recall_enabled,rerank_budget_seconds=settings.rerank_online_budget_seconds)
        else:
            app.state.product_search_service=product_search_service
            app.state.knowledge_search_service=knowledge_search_service
        from app.infrastructure.persistence.identity import PostgresIdentityStore
        from app.application.services.identity import IdentityService
        from app.infrastructure.persistence.personal_capabilities import PersonalCapabilitiesRepository
        from app.application.services.personal_capabilities import PersonalCapabilitiesService
        from app.infrastructure.persistence.fair_scheduler import SchedulerRuntime
        from app.config import load_settings
        from app.infrastructure.persistence.model_cost import CostRuntime
        from app.infrastructure.retrieval.governance import MetadataModelOperations
        personal_engine=state_engine or engine
        if personal_engine is None:
            from app.infrastructure.db.connection import create_engine
            state_engine=personal_engine=create_engine()
        app.state.identity_service=identity_service or IdentityService(
            PostgresIdentityStore(personal_engine), settings=load_settings())
        if identity_service is None:
            from app.infrastructure.retrieval.governance import MetadataModelOperations
            from app.config import load_settings
            app.state.identity_service.model_operations=MetadataModelOperations(personal_engine,load_settings())
        app.state.scheduler_runtime=scheduler_runtime or SchedulerRuntime(personal_engine,environment=load_settings().runtime_environment)
        app.state.personal_capabilities_service=personal_capabilities_service or PersonalCapabilitiesService(
            PersonalCapabilitiesRepository(personal_engine),cost_runtime=CostRuntime(personal_engine),
            model_operations=MetadataModelOperations(personal_engine,load_settings()))
        if personal_capabilities_service is None:
            from app.application.services.automation_execution import make_automation_run_factory
            app.state.personal_capabilities_service.run_factory=make_automation_run_factory(app.state.scheduler_runtime)
        if run_state_service is None:
            app.state.run_state_service.store.scheduler=app.state.scheduler_runtime
        if build_optimizer_service is None:
            from app.application.services.build_optimizer import BuildOptimizerService
            from app.infrastructure.persistence.build_candidates import PostgresBuildCandidates
            from app.infrastructure.persistence.build_optimizer import PostgresOptimizerWrites
            optimizer_engine = state_engine or engine
            if optimizer_engine is None:
                from app.infrastructure.db.connection import create_engine
                state_engine = optimizer_engine = create_engine()
            from app.config import load_settings
            from app.infrastructure.retrieval.runtime import RetrievalRuntime
            from app.domain.product_retrieval import ProductSearchService
            from app.infrastructure.persistence.product_search import PostgresProductSearch
            optimizer_settings = load_settings()
            # M5 reuses M4 cached vectors/lexical search but never inherits an
            # unrelated endpoint's permission to make a newly billed request.
            from app.infrastructure.retrieval.governance import OnlineDependencies
            optimizer_retrieval_runtime = RetrievalRuntime(optimizer_engine, optimizer_settings, allow_calls=False,governance=OnlineDependencies(optimizer_engine,environment=optimizer_settings.runtime_environment))
            preference_search = ProductSearchService(PostgresProductSearch(optimizer_engine, demo_catalog=demo_catalog),
                None if demo_catalog else optimizer_retrieval_runtime,
                hybrid_enabled=optimizer_settings.hybrid_recall_enabled)
            app.state.build_optimizer_service = BuildOptimizerService(
                PostgresBuildCandidates(optimizer_engine, preference_search=preference_search,identity_service=app.state.identity_service),
                PostgresOptimizerWrites(optimizer_engine,identity_repository=app.state.identity_service.repository))
            app.state.build_optimizer_service.writes.runs.scheduler=app.state.scheduler_runtime
        else:
            app.state.build_optimizer_service = build_optimizer_service
        if agent_turn_service is not None:
            app.state.agent_turn_service=agent_turn_service
        else:
            from app.config import load_settings
            from app.infrastructure.react.runtime import create_agent_service
            agent_engine=state_engine or engine
            if agent_engine is None:
                from app.infrastructure.db.connection import create_engine
                state_engine=agent_engine=create_engine()
            app.state.agent_turn_service=create_agent_service(agent_engine,load_settings(),
                catalog=app.state.catalog_read_service,product_search=app.state.product_search_service,
                knowledge_search=app.state.knowledge_search_service,user_state=app.state.user_state_service,
                optimizer=app.state.build_optimizer_service,model_factory=agent_model_factory,
                identity_service=app.state.identity_service,personal_service=app.state.personal_capabilities_service,
                scheduler=app.state.scheduler_runtime)
        if identity_service is None and hasattr(app.state.agent_turn_service,'store'):
            app.state.identity_service.repository.commit_guard=app.state.agent_turn_service.store._guard_on
        from app.application.services.multitask import MultitaskService
        multitask_engine=state_engine or engine
        if multitask_engine is None and (multitask_service is None or turn_routing_service is None):
            from app.infrastructure.db.connection import create_engine
            state_engine=multitask_engine=create_engine()
        app.state.multitask_service=multitask_service or MultitaskService(multitask_engine)
        # Router construction below performs no external requests. Actual model
        # invocation remains subject to the separate, closed M6 cost grant.
        from app.application.services.turn_routing import TurnRoutingService
        from app.infrastructure.react.turn_router import ConfiguredModelRouter
        from app.config import load_settings
        app.state.turn_routing_service=turn_routing_service or TurnRoutingService(
            multitask_engine,user_state=app.state.user_state_service,
            multitask=app.state.multitask_service,agent=app.state.agent_turn_service,
            router=ConfiguredModelRouter(multitask_engine,load_settings(),environment=load_settings().runtime_environment))
        if identity_verifier is None:
            from app.config import load_settings
            from app.infrastructure.authentication import OIDCVerifier, IntegrationVerifier
            auth_settings=load_settings()
            app.state.identity_verifier = IntegrationVerifier(auth_settings) if auth_settings.integration_auth_enabled else OIDCVerifier(auth_settings)
        else:
            app.state.identity_verifier = identity_verifier
        try:
            yield
        finally:
            if retrieval_runtime is not None:
                await retrieval_runtime.close()
            if optimizer_retrieval_runtime is not None:
                await optimizer_retrieval_runtime.close()
            if engine is not None:
                await engine.dispose()
            if state_engine is not None and state_engine is not engine:
                await state_engine.dispose()

    app = FastAPI(
        title="Oria",
        version="0.1.0",
        description="Oria M6：ReAct主控、严格工具合同与Harness；调用授权独立管理，业务计算由确定性服务负责。",
        lifespan=lifespan,
    )

    def error_response(error):
        return JSONResponse(status_code=error.http_status, content={
            "error": {"code": error.code, "message": error.message,
                      "retryable": error.retryable, "details": jsonable_encoder(error.details)},
            "policy_version": READ_POLICY_VERSION})

    @app.exception_handler(ReadError)
    async def read_error(request: Request, error: ReadError):
        return error_response(error)

    from app.domain.state_contracts import StateError
    from app.infrastructure.authentication import AuthenticationError

    @app.exception_handler(StateError)
    async def state_error(request, error):
        return error_response(error)

    @app.exception_handler(AuthenticationError)
    async def authentication_error(request, error):
        return JSONResponse(status_code=error.http_status,
            content={"error": {"code": error.code, "message": "私有资源需要有效认证", "details": {}, "retryable": error.http_status==503}},
            headers={"WWW-Authenticate": "Bearer"} if error.http_status==401 else {})

    @app.exception_handler(RequestValidationError)
    async def invalid_argument(request: Request, error: RequestValidationError):
        # Do not echo raw request values or validation context into logs/clients.
        return error_response(ReadError("INVALID_ARGUMENT", "请求字段不符合读取合同",
            fields=[{"location": list(e["loc"]), "type": e["type"]} for e in error.errors()]))

    async def dependency_error(request, error):
        return error_response(ReadError("DEPENDENCY_UNAVAILABLE", "权威数据源暂不可用；未返回伪造空结果"))

    for kind in (SQLAlchemyError, OSError, TimeoutError):
        app.add_exception_handler(kind, dependency_error)

    async def inconsistent_data(request, error):
        return error_response(ReadError("DATA_INCONSISTENCY", "权威数据与读取合同不一致，未返回已核实结果"))

    for kind in (ValidationError, ResponseValidationError):
        app.add_exception_handler(kind, inconsistent_data)

    from app.presentation.catalog_reads import router
    app.include_router(router)
    from app.presentation.state import router as state_router
    app.include_router(state_router)
    from app.presentation.model_workspace import router as model_workspace_router
    app.include_router(model_workspace_router)
    from app.presentation.hardware_checks import router as hardware_router
    app.include_router(hardware_router)
    from app.presentation.retrieval import router as retrieval_router
    app.include_router(retrieval_router)
    from app.presentation.optimizer import router as optimizer_router
    app.include_router(optimizer_router)
    from app.presentation.agent_turn import router as agent_router
    app.include_router(agent_router)
    from app.presentation.multitask import router as multitask_router
    from app.presentation.turn_routing import router as turn_routing_router
    app.include_router(multitask_router)
    app.include_router(turn_routing_router)
    from app.presentation.identity import router as identity_router
    from app.presentation.personal_capabilities import router as personal_router
    app.include_router(identity_router)
    app.include_router(personal_router)

    from app.presentation.runtime import router as runtime_router
    app.include_router(runtime_router)
    from app.presentation.saved_results import router as saved_router
    app.include_router(saved_router)

    @app.get("/health/live", tags=["health"])
    async def liveness() -> dict[str, str]:
        """仅表示 API 进程可响应，不代表数据库或推荐业务已就绪。"""
        return {"status": "ok", "service": "oria", "phase": "M7"}

    @app.get("/health/ready", tags=["health"])
    async def readiness(request: Request):
        return await request.app.state.catalog_read_service.ready()

    return app


app = create_app()
