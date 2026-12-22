"""Protected complete-query translation with one shared PG money ceiling."""
from app.infrastructure.knowledge.k5_chat import ChatClient
from app.infrastructure.knowledge.k5_providers import ProviderFailure
from app.infrastructure.knowledge.k5_translation import build_translation_request,parse_translation
from app.infrastructure.knowledge.k5_translation_semantics import semantic_pivot_guard
from app.infrastructure.retrieval.models import BATCH,ROOT


class ProtectedTranslation:
    def __init__(self,engine,settings,allow_calls=False):
        self.engine=engine;self.settings=settings;self.allow_calls=allow_calls
        self.client=ChatClient(BATCH/'translation',service='query_translation',settings=settings.model_copy(update={'query_translation_max_retries':0}))

    async def close(self):await self.client.close()

    async def translate(self,query,publication):
        if not self.allow_calls or not self.settings.query_translation_enabled:
            return None
        if self.settings.query_translation_base_url.rstrip('/')!='https://api.deepseek.com' or self.settings.query_translation_model!='deepseek-flash':
            raise ProviderFailure('translation_price_profile_not_approved')
        language='ja' if any('\u3040'<=c<='\u30ff' for c in query) else 'zh-Hans' if any('\u3400'<=c<='\u9fff' for c in query) else 'en'
        package=build_translation_request(query,language,glossary_identity=publication['alias_release_sha256'],context_identity=str(publication['id']))
        if not package['needs_translation']:return None
        from app.domain.state_contracts import canonical_hash,StateError
        from app.infrastructure.retrieval.governance import OnlineDependencies
        profile_identity=canonical_hash({'endpoint':self.client.url,'model':self.settings.query_translation_model,
            'protocol':'openai-compatible/query-translation-v1'})
        payload=self.client._payload(package['messages'])
        try:
            result,_=await OnlineDependencies(self.engine).model(url=self.client.url,payload=payload,
                key_secret=self.settings.query_translation_api_key,profile=profile_identity,purpose='translation',
                timeout=self.client.timeout,cache_root=ROOT/'data/cache/model-api',cache_context=package['cache_context'])
        except StateError as exc:raise ProviderFailure(exc.code) from exc
        parsed=parse_translation(package,result)
        guard=semantic_pivot_guard(package,parsed.get('pivot')) if parsed['accepted'] else {'accepted':False}
        if not parsed['accepted'] or not guard['accepted']:raise ProviderFailure('translation_protection_rejected')
        # Runtime requests (including anonymous requests under SERVICE_USER)
        # have no consent to join a shared public query corpus. The model gate
        # already retains the exact response in its owner-partitioned cache.
        return parsed['pivot']
