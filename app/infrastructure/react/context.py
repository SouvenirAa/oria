"""Protected message worksets; compression never becomes execution authority."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import hmac
import json

from app.domain.agent_contracts import AgentStop

VERSION = 'm6-context-v1'
SUMMARY_FIELDS = ('task_overview', 'current_state', 'important_discoveries', 'next_steps')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value): return hashlib.sha256(encoded(value)).hexdigest()


class Utf8BoundCounter:
    """Text-only conservative BPE bound, not the provider's measured usage.

    Each UTF-8 byte can require at most one byte-fallback token. Additional
    framing allowance covers the supported text chat/tool envelope. Multimodal
    requests are rejected by this builder; callers may inject a verified exact
    tokenizer instead. A known model window/output reserve is still mandatory.
    """
    kind = 'conservative_upper_bound'

    def __call__(self, messages, tools):
        return len(encoded({'messages':messages,'tools':tools})) + 256*(len(messages)+len(tools)+1)


@dataclass(frozen=True)
class ContextPolicy:
    window_tokens: int | None
    output_reserve: int | None
    safety_tokens: int = 2048
    trigger_fraction: float = .75
    input_fraction: float = .90
    keep_recent_groups: int = 2

    def limits(self):
        if any(type(v) is not int or v < 0 for v in (self.window_tokens,self.output_reserve,self.safety_tokens)):
            raise AgentStop('CONTEXT_PROFILE_UNVERIFIED')
        budget=self.window_tokens-self.output_reserve-self.safety_tokens
        if budget<=0 or self.output_reserve==0 or not 0<self.trigger_fraction<=1 or not 0<self.input_fraction<=1 or self.keep_recent_groups<1:
            raise AgentStop('CONTEXT_PROFILE_UNVERIFIED')
        return budget, min(int(self.window_tokens*self.trigger_fraction),int(budget*self.input_fraction))


@dataclass(frozen=True)
class ContextWorkset:
    messages: list[dict]
    tools: list[dict]
    manifest: dict


def closed_groups(history, unread_call_ids=()):
    """Protocol pairs close only after every parallel result arrives once."""
    groups=[];pending={};seen=set();current=[]
    for original in history:
        if not isinstance(original,dict):raise AgentStop('INVALID_CONTEXT_MESSAGE')
        m=deepcopy(original)
        if m.get('role') not in {'user','assistant','tool'}:
            raise AgentStop('INVALID_CONTEXT_ROLE')
        if m.get('content') is not None and not isinstance(m['content'],str):
            raise AgentStop('UNSUPPORTED_CONTEXT_CONTENT')
        calls=m.get('tool_calls') or []
        if not isinstance(calls,list) or any(not isinstance(c,dict) for c in calls):raise AgentStop('INVALID_TOOL_GROUP')
        if 'tool_call_id' in m and m['role']!='tool':raise AgentStop('INVALID_TOOL_GROUP')
        if m.get('content') is None and not (m['role']=='assistant' and calls):raise AgentStop('INVALID_CONTEXT_CONTENT')
        if calls and m['role']!='assistant': raise AgentStop('INVALID_TOOL_GROUP')
        if pending:
            if m['role']!='tool':raise AgentStop('INCOMPLETE_TOOL_GROUP')
            cid=m.get('tool_call_id')
            if cid not in pending:raise AgentStop('ORPHAN_TOOL_RESULT')
            pending.pop(cid);current.append(m)
            if not pending:groups.append(current);current=[]
        elif m['role']=='tool':raise AgentStop('ORPHAN_TOOL_RESULT')
        elif calls:
            ids=[c.get('id') for c in calls]
            if any(not isinstance(i,str) or not i for i in ids) or len(set(ids))!=len(ids) or seen.intersection(ids):
                raise AgentStop('DUPLICATE_TOOL_CALL_ID')
            if any(not isinstance(c.get('function'),dict) or not isinstance(c['function'].get('arguments'),str) for c in calls):
                raise AgentStop('INVALID_TOOL_GROUP')
            seen.update(ids);pending=dict.fromkeys(ids);current=[m]
        else:groups.append([m])
    if pending:raise AgentStop('INCOMPLETE_TOOL_GROUP',{'missing_call_ids':sorted(pending)})
    unread=set(unread_call_ids)
    for group in groups:
        ids={c['id'] for m in group for c in m.get('tool_calls',[])}
        if ids.intersection(unread):
            for m in group:m['_protected']=True
    return groups


def outgoing(message):
    # Hidden reasoning is deliberately not archived/exported by this module.
    allowed={'role','content','tool_calls','tool_call_id','name'}
    return {k:deepcopy(v) for k,v in message.items() if k in allowed}


def prefix_diagnostic(previous, current, *, key):
    """Only diagnoses local layout; never proves provider KV cache reuse."""
    if not isinstance(key,bytes) or len(key)<16:raise ValueError('HMAC key must be private and at least 16 bytes')
    a=[hmac.new(key,encoded(v),hashlib.sha256).hexdigest() for v in previous]
    b=[hmac.new(key,encoded(v),hashlib.sha256).hexdigest() for v in current]
    first=next((i for i,(x,y) in enumerate(zip(a,b)) if x!=y),min(len(a),len(b)))
    relation='identical' if a==b else 'append' if a==b[:len(a)] else 'rewrite'
    return {'relation':relation,'first_changed_block':None if relation=='identical' else first,
            'block_hmacs':b,'runtime_hit_confirmed':False,'cache_read_tokens':None,'hit_denominator_eligible':False}


class ContextBuilder:
    def __init__(self,policy,*,token_counter=None,archive=None,summarize=None,activate=None):
        self.policy=policy;self.counter=token_counter or Utf8BoundCounter()
        self.archive=archive;self.summarize=summarize;self.activate=activate
        self._archive_markers=set()
        self._summary_attempts=set()
        self._active_summary=None

    async def build(self,history,*,system_prompt,tools,authoritative_state,owner_id,revision_id,
                    epoch=0,unread_call_ids=(),protected=None,expected_fence=None,conversation=None):
        budget,trigger=self.policy.limits()
        if not owner_id or not revision_id:raise AgentStop('CONTEXT_IDENTITY_REQUIRED')
        owner,revision=str(owner_id),str(revision_id)
        protected=deepcopy(protected or {})
        state=deepcopy(authoritative_state)
        if 'requirement_revision_id' in state and str(state['requirement_revision_id'])!=revision:
            raise AgentStop('STALE_REQUIREMENT')
        raw=deepcopy(history)
        if raw and raw[0].get('role')=='system':
            if raw[0].get('content')!=system_prompt:raise AgentStop('CONTEXT_PREFIX_MISMATCH')
            raw.pop(0)
        ids=[str(m.get('id') or m.get('_id') or 'message-'+str(i)) for i,m in enumerate(raw)]
        if len(ids)!=len(set(ids)):raise AgentStop('DUPLICATE_CONTEXT_MESSAGE_ID')
        for m,mid in zip(raw,ids):m['_id']=mid
        groups=closed_groups(raw,unread_call_ids)
        scope=(owner,revision)
        active_ref=None
        if conversation is not None and groups and conversation.contains_marker(groups[0]):
            groups[0][0]['_protected']=True
            active_ref=conversation.saved['summary_id']
        if self._active_summary is not None:
            summary_scope,summary_ref,summary_text=self._active_summary
            for group in groups:
                if (scope==summary_scope and len(group)==1 and group[0]['role']=='user'
                        and group[0]['content']==summary_text):
                    group[0]['_protected']=True
                    active_ref=summary_ref
        names=[t.get('function',t).get('name') for t in tools]
        if any(not isinstance(n,str) or not n for n in names) or len(set(names))!=len(names):raise AgentStop('INVALID_TOOLSET')
        ordered=sorted(deepcopy(tools),key=lambda t:t.get('function',t)['name'])
        tail={'role':'user','content':encoded({'oria_authoritative_state':{'requirement_revision_id':revision,'state':state}}).decode()}
        def assemble(work,summary_text=None):
            middle=[outgoing(m) for group in work for m in group]
            if summary_text is not None:
                middle.insert(0,{'role':'user','content':summary_text})
            return [{'role':'system','content':system_prompt}]+middle+[tail]
        def count(messages):
            result=self.counter(messages,ordered)
            if type(result) is not int or result<0:raise AgentStop('INVALID_TOKEN_COUNT')
            return result
        before=count(assemble(groups));current=before;working=list(groups);archives=[];summary=None;summary_text=None
        checkpoint,through=None,0
        archived_indices={}
        eligible=[index for index,group in enumerate(groups[:-self.policy.keep_recent_groups])
            if all(m.get('consumed') is True and not m.get('_protected') and not m.get('protected') for m in group)]

        def archived_group(group,archive_id):
            result=deepcopy(group)
            for index,message in enumerate(result):
                if message['role']!='tool' or not message.get('content'):
                    continue
                replacement=encoded({'archive_id':archive_id,'message_index':index}).decode()
                if count([outgoing(message)|{'content':replacement}])<count([outgoing(message)]):
                    message['content']=replacement
            return result

        if before>trigger and self.archive is not None and self.activate is not None:
            for index in eligible:
                if current<=trigger:break
                group=groups[index]
                if not group[0].get('tool_calls'):continue
                if any((scope,m.get('tool_call_id'),m.get('content')) in self._archive_markers for m in group):
                    continue
                trial=archived_group(group,'00000000-0000-0000-0000-000000000000')
                if trial==group:continue
                candidate=list(working);candidate[index]=trial
                if count(assemble(candidate))>=current:continue
                body=[outgoing(m) for m in group]
                payload={'owner_id':owner,'revision_id':revision,'messages':body,'message_ids':[m['_id'] for m in group],
                    'sha256':digest(body),'compression_version':VERSION}
                ref=await self.archive(deepcopy(payload))
                if (not isinstance(ref,dict) or not isinstance(ref.get('ref'),str) or not ref['ref'] or
                        any(str(ref.get(k))!=str(payload[k]) for k in ('owner_id','revision_id','sha256'))):
                    raise AgentStop('ARCHIVE_IDENTITY_MISMATCH')
                replacement=archived_group(group,ref['ref'])
                candidate[index]=replacement
                reduced=count(assemble(candidate))
                if reduced>=current:continue
                working,current=candidate,reduced
                archives.append(ref)
                archived_indices[index]=ref['ref']
        summary_trigger=int(budget*self.policy.input_fraction)
        if (current>summary_trigger and self.summarize is not None and self.activate is not None
                and scope not in self._summary_attempts):
            # Current archives still have their originals in groups. Exclude
            # references created by previous calls, which the summarizer cannot read.
            source=[index for index in eligible if not any(
                (scope,m.get('tool_call_id'),m.get('content')) in self._archive_markers for m in groups[index])]
            if conversation is not None:
                through,positions=conversation.covered_prefix(groups,set(source))
                if through and count(assemble(working[positions:]))<budget:
                    source=list(range(positions))
                else:
                    through=0
            covered=(conversation.covered_ids(through) if through else
                     [m['_id'] for index in source for m in groups[index]])
            if covered:
                payload={'owner_id':owner,'base_requirement_revision_id':revision,'covered_message_ids':covered,
                    'messages':[outgoing(m) for index in source for m in groups[index]],
                    'context_to_preserve':({'historical_only':True} if through else
                                           {'authoritative_state':state,'protected':protected}),
                    'evidence_refs':conversation.evidence_refs(through) if through else protected.get('evidence_refs',[]),
                    'compression_version':VERSION,'summary_mode':'conversation_checkpoint' if through else 'bounded_fallback'}
                # Use the full main envelope for a conservative pre-check.
                summary_request=[{'role':'system','content':system_prompt},{'role':'user','content':encoded(payload).decode()}]
                if count(summary_request)<=budget:
                    self._summary_attempts.add(scope)
                    try: proposed=await self.summarize(deepcopy(payload))
                    except AgentStop:raise
                    except Exception:proposed=None
                    if self._valid_summary(proposed,payload):
                        if through:
                            candidate=conversation.new_checkpoint(through,proposed)
                            text=conversation.render_checkpoint(candidate)
                        else:
                            candidate=None
                            body={'historical_summary':{key:proposed[key] for key in SUMMARY_FIELDS},
                                  'evidence_refs':proposed['evidence_refs']}
                            archive_ids=[archived_indices[index] for index in source if index in archived_indices]
                            if archive_ids:body['archive_ids']=archive_ids
                            text=encoded(body).decode()
                        summarized=set(source)
                        replaced=[group for index,group in enumerate(working) if index not in summarized]
                        if count(assemble(replaced,text))<current:
                            summary,summary_text,working=proposed,text,replaced
                            checkpoint=candidate
        messages=assemble(working,summary_text)
        after=count(messages)
        if after>budget:raise AgentStop('CONTEXT_LIMIT',{'input_tokens':after,'allowed_input_tokens':budget,'count_kind':getattr(self.counter,'kind','injected_counter')})
        changed=bool(archives or summary)
        manifest={'context_epoch':epoch+int(changed),'parent_epoch':epoch if changed else None,
            'requirement_revision_id':revision,'owner_id':owner,'compression_version':VERSION,
            'input_tokens_before':before,'input_tokens_after':after,'allowed_input_tokens':budget,'trigger_tokens':trigger,
            'count_kind':getattr(self.counter,'kind','injected_counter'),'archives':archives,
            'summary_ref':summary['summary_id'] if summary else active_ref,
            'covered_message_ids':summary.get('covered_message_ids',[]) if summary and not checkpoint else [],
            'retained_message_ids':[m['_id'] for g in working for m in g],
            'runtime_hit_confirmed':False,'cache_read_tokens':None}
        manifest.update(static_prompt_sha256=hashlib.sha256(system_prompt.encode('utf-8')).hexdigest(),toolset_sha256=digest(ordered))
        if checkpoint or (conversation is not None and active_ref and conversation.saved):
            recorded=checkpoint or conversation.saved
            manifest['conversation_summary_through']=recorded['through_message_id']
        if changed:
            proposal={'manifest':manifest,'summary':summary if not checkpoint else None,'archives':archives}
            if checkpoint is not None:proposal['conversation_summary_checkpoint']=checkpoint
            if not await self.activate(proposal,expected_revision_id=revision,expected_fence=expected_fence):
                raise AgentStop('CONTEXT_ACTIVATION_CONFLICT')
            if checkpoint is not None:
                conversation.set_checkpoint(checkpoint,through)
            elif summary is not None:
                self._active_summary=(scope,summary['summary_id'],summary_text)
            if archives:
                original_tools={m['tool_call_id']:m['content'] for group in groups for m in group if m['role']=='tool'}
                self._archive_markers.update((scope,m['tool_call_id'],m['content']) for group in working for m in group
                    if m['role']=='tool' and m['content']!=original_tools[m['tool_call_id']])
        # Validate again after replacement; no tool pairs or unread results disappear.
        closed_groups([m for m in messages if m['role']!='system'])
        return ContextWorkset(messages,ordered,manifest)

    @staticmethod
    def _valid_summary(value,payload):
        if not isinstance(value,dict):return False
        if any(not isinstance(value.get(k),str) or not value[k] or len(value[k])>4096 for k in SUMMARY_FIELDS):return False
        if not isinstance(value.get('summary_id'),str) or not value['summary_id']:return False
        if any(value.get(k)!=payload[k] for k in ('owner_id','base_requirement_revision_id','covered_message_ids','context_to_preserve','evidence_refs','compression_version')):return False
        return len(set(value['covered_message_ids']))==len(value['covered_message_ids'])
