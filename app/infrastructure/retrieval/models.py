"""Explicit M4 model budget. PG reserves every new request before sending it."""
import hashlib
import gzip
import json
from pathlib import Path
import httpx

from app.infrastructure.knowledge.k5_once_provider import AcceptanceClient
from app.infrastructure.knowledge.k5_providers import ProviderFailure
from app.infrastructure.knowledge.k5_token_pacing import SmoothTokenPacer

ROOT=Path(__file__).resolve().parents[3]
BATCH=ROOT/'data/reports/m4-retrieval-20261101'


def request_key(base,path,payload):
    return hashlib.sha256(json.dumps({'url':base+path,'payload':payload},sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


class M4ModelClient(AcceptanceClient):
    def __init__(self,engine,*,settings,service='embedding',allow_calls=False):
        from app.infrastructure.retrieval.observability import configure
        configure(settings)
        super().__init__(BATCH,settings=settings,service=service)
        self.engine=engine;self.allow_calls=allow_calls
        self.pacer=SmoothTokenPacer(450000)

    async def request(self,path,payload,*,stage,timeout=None,service_base=None):
        from app.infrastructure.retrieval.observability import tracer
        with tracer().start_as_current_span('model.'+self.service,attributes={'gen_ai.request.model':payload['model'],
            'oria.stage':stage,'langfuse.observation.type':'span'},record_exception=False,set_status_on_exception=False):
            return await self._request(path,payload,stage=stage,timeout=timeout,service_base=service_base)

    async def _request(self,path,payload,*,stage,timeout=None,service_base=None):
        from app.domain.state_contracts import canonical_hash,StateError
        from app.infrastructure.retrieval.governance import OnlineDependencies
        base=service_base or self.base_url
        if httpx.URL(base).host!=httpx.URL(self.base_url).host:raise ProviderFailure('model_host_mismatch')
        key=request_key(base,path,payload)
        # Historical artifacts are read-only. Calling the old provider here
        # could reopen its file grant if the cache vanished between two checks.
        try:
            archived=json.loads(gzip.decompress((self.cache/(key+'.json.gz')).read_bytes()))
        except FileNotFoundError:archived=None
        except (OSError,ValueError,TypeError) as exc:raise ProviderFailure('legacy_cache_invalid') from exc
        if archived is not None:
            if (archived.get('request')!={'url':base+path,'payload':payload} or
                not isinstance(archived.get('response'),dict) or archived.get('invocation',{}).get('status')!='succeeded'):
                raise ProviderFailure('legacy_cache_invalid')
            self.cache_hits=getattr(self,'cache_hits',0)+1
            return archived['response'],{'cache_hit':True,'cache_key':key,'request_sent':False,
                'original_request_seconds':archived['invocation'].get('seconds'),'new_usage':None}
        if not self.allow_calls:raise ProviderFailure('M4_new_model_calls_disabled')
        profile=canonical_hash({'endpoint':base+path,'model':payload['model'],'protocol':self.protocol})
        try:
            return await OnlineDependencies(self.engine).model(url=base+path,payload=payload,key_secret=self.api_key,
                profile=profile,purpose=self.service,timeout=timeout or self.timeout,cache_root=ROOT/'data/cache/model-api')
        except StateError as exc:raise ProviderFailure(exc.code) from exc
