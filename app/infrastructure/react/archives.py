"""Owner/run-scoped immutable public context; no hidden model reasoning."""
import json
from pathlib import Path
from uuid import UUID, uuid4

from app.domain.agent_contracts import AgentStop
from app.infrastructure.react.context import digest
from app.infrastructure.react.history import CHECKPOINT_KEY


ROOT=Path(__file__).resolve().parents[3]


class ContextArchives:
    def __init__(self,store,ctx,state,root=None):
        self.store,self.ctx,self.state=store,ctx,state
        self.root=Path(root or ROOT/'data/agent-runtime').resolve()

    async def archive(self,payload):
        await self.store.guard(self.ctx)
        if payload['owner_id']!=str(self.ctx.user_id) or payload['revision_id']!=str(self.ctx.requirement_revision_id):
            raise AgentStop('ARCHIVE_IDENTITY_MISMATCH')
        key=str(uuid4());folder=self.root/str(self.ctx.user_id)/str(self.ctx.run_id)
        folder.mkdir(parents=True,exist_ok=True)
        path=folder/(key+'.json')
        with path.open('x',encoding='utf-8') as stream:json.dump(payload,stream,ensure_ascii=False,allow_nan=False)
        try:await self.store.guard(self.ctx)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        self.state.data.setdefault('archive_refs',{})[key]={'path':str(path.relative_to(self.root)),
            'sha256':payload['sha256'],'revision_id':payload['revision_id']}
        return {'ref':key,'sha256':payload['sha256'],'owner_id':payload['owner_id'],'revision_id':payload['revision_id']}

    async def activate(self,proposal,*,expected_revision_id,expected_fence):
        if str(expected_revision_id)!=str(self.ctx.requirement_revision_id) or expected_fence!=self.ctx.fencing_token:return False
        await self.store.guard(self.ctx)
        previous=self.state.data.get('context_manifest',{}).get('context_epoch',0)
        if proposal['manifest']['parent_epoch']!=previous:return False
        self.state.data['context_manifest']=proposal['manifest']
        if proposal['summary']:self.state.data['context_summary']=proposal['summary']
        if proposal.get(CHECKPOINT_KEY):
            self.state.data[CHECKPOINT_KEY]=proposal[CHECKPOINT_KEY]
            self.state.data.pop('context_summary',None)
        await self.store.checkpoint(self.ctx,self.state)
        return True

    async def read(self,key):
        await self.store.guard(self.ctx)
        key=str(UUID(str(key)))
        ref=self.state.data.get('archive_refs',{}).get(key)
        if not ref:raise AgentStop('ARCHIVE_NOT_OBSERVED')
        path=(self.root/ref['path']).resolve()
        if not path.is_relative_to(self.root/str(self.ctx.user_id)):
            raise AgentStop('ARCHIVE_IDENTITY_MISMATCH')
        payload=json.loads(path.read_text('utf-8'))
        source_run=UUID(Path(ref['path']).parts[1])
        await self.store.validate_archive_source(self.ctx,source_run,UUID(ref['revision_id']),
            archive_id=key,sha256=ref['sha256'])
        if (payload['owner_id']!=str(self.ctx.user_id) or payload['revision_id']!=ref['revision_id']
                or digest(payload['messages'])!=ref['sha256']):raise AgentStop('ARCHIVE_IDENTITY_MISMATCH')
        return payload['messages']
