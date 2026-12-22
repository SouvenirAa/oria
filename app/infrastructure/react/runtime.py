"""M6 composition; entering M6 never resumes another batch's paid calls."""
from app.domain.evidence_locator import model_locator_text

from app.application.services.agent_turn import AgentTurnService
from app.application.services.hardware_checks import HardwareCheckService
from app.domain.state_contracts import StateError
from app.infrastructure.persistence.agent_actions import PostgresAgentActions
from app.infrastructure.persistence.agent_state import PostgresAgentStore
from app.infrastructure.persistence.hardware_reads import PostgresHardwareReads
from app.infrastructure.persistence.knowledge_search import PostgresKnowledgeSearch
from app.infrastructure.react.meter import PostgresModelMeter,model_profile_sha256 as profile_identity


def create_agent_service(engine,settings,*,catalog,product_search,knowledge_search,user_state,optimizer,
                         model_factory=None,identity_service=None,personal_service=None,scheduler=None,
                         authorization_id=None,provider_profile_sha256=None,summary_factory=None):
    store=PostgresAgentStore(engine,identity_service=identity_service,personal_service=personal_service)
    if scheduler is not None:store.runs.scheduler=scheduler
    if identity_service is not None:
        identity_service.repository.commit_guard=store._guard_on
        identity_service.repository.scheduler=scheduler
    repository=PostgresKnowledgeSearch(engine)
    async def evidence_reader(ctx,chunk_id):
        await store.guard(ctx)
        row=await repository.read_citation(chunk_id)
        if row is None:
            raise StateError('CITATION_RECHECK_FAILED','原文或发布资格已变化',409)
        return {'eligible':True,'evidence_id':str(chunk_id),'content':row['content'],
            'source_language':row['language_tag'],'source_title':row['document']['title'],
            'source_url':row['evidence']['source_url'],'content_ref':row['evidence']['content_ref'],
            'content_sha256':row['evidence']['content_sha256'],
            'locator_text':model_locator_text(chunk_id,row['locator']),
            'conditions':row['conditions'],'usage_constraints':row['usage_constraints'],
            'eligible_for_rule_use':False}
    effective_profile=provider_profile_sha256 or profile_identity(settings)
    def factory(ctx,state,validate_payload,*,purpose='main',model_settings=None):
        from app.infrastructure.react.model import DeepSeekMeteredModel
        selected=model_settings or settings
        profile=profile_identity(selected) if model_settings else effective_profile
        meter=PostgresModelMeter(engine,store,ctx,state,selected,authorization_id=authorization_id,
            provider_profile_sha256=profile,purpose=purpose,require_pg_authorization=True)
        # Validate the grant before even constructing a network client.
        return DeepSeekMeteredModel.from_settings(selected,meter=meter,validate_payload=validate_payload,stream_api=True)
    return AgentTurnService(store,catalog=catalog,product_search=product_search,knowledge_search=knowledge_search,
        user_state=user_state,optimizer=optimizer,actions=PostgresAgentActions(engine),
        evidence_reader=evidence_reader,model_factory=model_factory or factory,settings=settings,
        identity_service=identity_service,personal_service=personal_service,scheduler=scheduler,
        summary_factory=summary_factory,authorization_id=authorization_id,provider_profile_sha256=effective_profile,
        hardware_checks=HardwareCheckService(PostgresHardwareReads(engine)))
