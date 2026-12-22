"""Persistent synchronous unified intake; M7 background workers are not implied."""
import json
import re
from decimal import Decimal,InvalidOperation
from uuid import UUID,uuid4,uuid5,NAMESPACE_URL
import sqlalchemy as sa
from app.domain.turn_routing import TurnInput,RouteProposal,RouteAction,ResultCommandInput
from app.domain.state_contracts import StateError,RequirementDraft,canonical_hash
from app.infrastructure.persistence.user_state import owned,one,tables,append_revision_locked,outbox
from app.infrastructure.persistence.multitask import _owned as multitask_owned, _idem
from app.infrastructure.persistence.turn_cancellation import cancellation_key,cancelled_on,until_cancelled
from app.domain.identity_contracts import fallback_title


DOMAINS={'pc_tower':('pc_diy',r'主机|电脑|台式|\bpc(?=\W|\d|$)|desktop|パソコン'),
    'headphones':('single_device',r'耳机|耳機|headphones?|headsets?|イヤホン'),
    'speakers':('single_device',r'音箱|音響|speakers?|スピーカー'),
    'monitor':('single_device',r'显示器|顯示器|monitors?|ディスプレイ'),
    'keyboard_custom':('keyboard_custom',r'键盘|鍵盤|keyboards?|キーボード')}


_AMOUNT=r'(?P<number>[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\s*(?P<scale>[kK千万萬]?)'
_MONEY_PATTERNS=(
    r'(?:￥|¥|人民币|人民幣|CNY\b|RMB\b)\s*'+_AMOUNT,
    r'(?<![A-Za-z0-9_.\-−])'+_AMOUNT+r'\s*(?:元|块|塊|CNY\b|RMB\b)',
    r'(?:预算|預算|上限|不超过|不超過|总共|總共|总额|總額|总预算|總預算|budget|total)\s*(?:为|為|是|[:：=])?\s*'+_AMOUNT,
    r'(?<![A-Za-z0-9_.\-−])'+_AMOUNT+r'\s*(?:预算|預算)',
)


def money_mentions(text):
    """Only explicitly denominated money; bare model digits are never amounts."""
    result=[]
    for pattern in _MONEY_PATTERNS:
        for match in re.finditer(pattern,text,re.I):
            try:
                scale={'k':1000,'K':1000,'千':1000,'万':10000,'萬':10000}.get(match['scale'],1)
                value=Decimal(match['number'].replace(',',''))*scale*100
                if value==value.to_integral_value() and 0<=value<=9007199254740991:
                    result.append((match.start(),match.end(),int(value)))
            except InvalidOperation:continue
    return sorted(set(result))


def budget_is_grounded(action,text):
    if action.budget_minor is None:return True
    source=action.source_text
    # In multi-domain clauses, do not swap the two budgets merely because both
    # numbers occur somewhere in the same user message.
    domains=[(m.start(),m.end(),domain) for domain,(_,pattern) in DOMAINS.items()
        for m in re.finditer(pattern,source,re.I)]
    domains.sort()
    if domains and action.domain_key not in {d[2] for d in domains}:return False
    if not domains:
        context=sorted((m.start(),domain) for domain,(_,pattern) in DOMAINS.items()
            for m in re.finditer(pattern,text,re.I))
        if len({d[1] for d in context})>1:
            for location in re.finditer(re.escape(source),text):
                previous=[d for d in context if d[0]<=location.start()]
                owner=previous[-1][1] if previous else context[0][1]
                if owner!=action.domain_key:return False
    if len({d[2] for d in domains})>1:
        own=[i for i,d in enumerate(domains) if d[2]==action.domain_key]
        if len(own)!=1:return False
        i=own[0];start=domains[i][0];end=domains[i+1][0] if i+1<len(domains) else len(source)
        source=source[start:end]
    return action.budget_minor in {m[2] for m in money_mentions(source)}


def source_execution_intent(text):
    """Conservative current-message authority, never inferred from task history.

    A question can be a request ("能帮我配一台吗？"). Negation must concern
    generating a configuration, not constraints such as "不要灯效".
    """
    negative=(r'(?:不要|不用|别|別|先不|暂不|暫不|暂时不|暫時不|暂时不要|暫時不要|不想|不需要|不打算|没打算|沒打算|没让你|沒讓你|并不是让你|並不是讓你|不)\s*(?:(?:再|先|帮我|幫我|给我|給我|替我|现在|現在|直接)\s*){0,4}'
        r'(?:(?:生成|给出|給出|给|給|提供|列出|推荐|推薦|做)[^，。；！？!?\n]{0,12}(?:配置|清单|清單|方案|主机|主機|电脑|電腦)'
        r'|(?:配|组装|組裝)[^，。；！？!?\n]{0,12}(?:主机|主機|电脑|電腦))'
        r'|\b(?:do not want you to|don\x27t want you to|never asked you to|not asking you to|do not need you to|do not|don\x27t)\s+(?:generate|build|recommend|create)\b'
        r'|(?:構成|パソコン).{0,8}(?:作らない|作成しない)')
    if re.search(negative,text,re.I):return 'knowledge','explicit_no_generation'
    if (re.search(r'(?:推荐|推薦)[^，。；！？!?\n]{0,18}(?:考虑|考慮|注意|确认|確認|满足|滿足)[^，。；！？!?\n]{0,6}(?:哪些|什么|什麼|条件|條件|因素)',text)
            and not re.search(r'帮我推荐|幫我推薦|给我推荐|給我推薦|请推荐|請推薦',text)):
        return 'knowledge','recommendation_method_question'
    if re.search(r'(?:如果|假如|假设|假設|例如|比如|是否|为什么|為什麼|如何)[^，。；！？!?\n]{0,20}(?:生成|推荐|推薦|配|组装|組裝)|\b(?:what happens if|how to|why|what does)\b',text,re.I) and not re.search(r'帮我配|幫我配|给我配|給我配|请给出|請給出|请生成|請生成',text):
        return 'knowledge','conditional_or_method_question'
    if re.search(r'(?:请|請)?先(?:确认|確認|问|問|说明|說明|解释|解釋)|只(?:问|問|解释|解釋|说明|說明)|仅(?:解释|解釋)|\b(?:only explain|first clarify)\b',text,re.I):
        return 'knowledge','clarify_or_explain_first'
    if re.search(r'(?:解释|解釋|说明|說明|什么意思|什麼意思|区别|區別|能安装|能安裝|兼容吗|兼容嗎)|\b(?:explain|what is|difference between)\b',text,re.I) and not re.search(r'请给出|請給出|帮我配|幫我配|给我配|給我配|生成.*配置',text):
        return 'knowledge','knowledge_question'
    if re.search(r'(?:换|換|替换|替換|更换|更換|replace|swap)[^，。；！？!?\n]{0,24}(?:显卡|顯卡|主板|内存|內存|CPU|GPU|SSD|电源|電源|配件|part)',text,re.I):
        return 'assist','replacement_requires_exact_baseline'
    pc=r'(?:主机|主機|电脑|電腦|台式|\bPC\b|desktop|パソコン)'
    output=r'(?:完整|一套|一份|具体|具體|参考|參考|可保存)?\s*(?:配置|清单|清單|方案)'
    positive=(r'(?:配|组装|組裝)[^，。；！？!?\n]{0,24}'+pc
        +r'|(?:推荐|推薦)[^，。；！？!?\n]{0,24}'+pc
        +r'|'+pc+r'\s*(?:配置)?\s*(?:推荐|推薦)(?:一下|方案)?\s*(?:[，,。；！？!?]|$)'
        +r'|(?:生成|给出|給出|列出|提供|推荐|推薦)[^，。；！？!?\n]{0,18}'+output
        +r'|\b(?:build me|build a|recommend|create|generate)[^.!?\n]{0,50}(?:\bPC\b|desktop|configuration|parts list)'
        +r'|パソコン.{0,15}(?:構成を|組んで)')
    if re.search(positive,text,re.I):
        # "怎么配主机" asks for a method, unless an explicit request is present.
        if re.search(r'(?:如何|怎么|怎麼|怎样|怎樣)[^，。；！？!?\n]{0,10}(?:配|选|選|组装)',text) and not re.search(r'帮我|幫我|给我|給我|请给|請給|请配|請配',text):
            return 'knowledge','method_question'
        return 'generate','explicit_configuration_request'
    return 'assist','no_explicit_generation'


_SUPPORT_PARTS={
    'Motherboard':r'主板|主機板|motherboard', 'PSU':r'电源|電源|\bPSU\b',
    'RAM':r'内存|內存|\bRAM\b', 'Storage':r'硬盘|硬碟|存储|儲存|\bSSD\b',
    'CPUCooler':r'散热器|散熱器|cooler', 'PCCase':r'机箱|機箱|\bcase\b',
}
_REBALANCE=r'重新(?:配|求解)|调整|調整|改配|更[换換]|换成|換成|倾斜|傾斜|挪给|分配'
_SUPPORT_GROUP=r'(?:其他|其余|其餘)(?:的)?(?:配件|零件)|CPU\s*(?:和|与|、|及|/)?\s*(?:显卡|顯卡|GPU)以外'


def quality_priorities(text):
    """Ground explicit supporting-part upgrades in the user's current wording."""
    if not re.search(r'好一点|好一點|更好|更贵|更貴|档次|檔次|预算.*(?:倾斜|傾斜)|品质|品質|升级|升級',text,re.I):
        return []
    names=[name for name,pattern in _SUPPORT_PARTS.items() if re.search(pattern,text,re.I)]
    return list(_SUPPORT_PARTS) if re.search(_SUPPORT_GROUP,text,re.I) else names


def requests_build_rebalance(text):
    if re.search(r'(?:不要|不用|别|別|先不|不想|无需|無需|暂不)\s*(?:再|帮我|幫我)?\s*(?:'+_REBALANCE+r')'
            r'|(?:只|仅|僅)\s*(?:更[换換]|换|換|替换)|(?:'+_SUPPORT_GROUP+r')[^，。；！？!?\n]{0,8}(?:不变|不變|不要动|不要動)',text,re.I):
        return False
    parts=sum(bool(re.search(pattern,text,re.I)) for pattern in _SUPPORT_PARTS.values())
    return bool(re.search(_REBALANCE,text,re.I) and (parts>=2 or re.search(_SUPPORT_GROUP,text,re.I)))


def exact_ram_configuration(text):
    """Recognize unambiguous module count and per-module capacity in RAM clauses."""
    found=[]
    for clause in re.split(r'[，,。；;！？!?\n]',text):
        if not re.search(_SUPPORT_PARTS['RAM'],clause,re.I) or re.search(r'不要|不用|别|別|不想|不需要|而非|\bnot\b',clause,re.I):
            continue
        for match in re.finditer(r'(?<![\w.])(?:(\d{1,4})\s*(?:Gi?B|G)\s*条?\s*[×xX*＊]\s*(\d{1,2})\s*条?|(\d{1,2})\s*条?\s*[×xX*＊]\s*(\d{1,4})\s*(?:Gi?B|G))(?![A-Za-z0-9.])',clause,re.I|re.ASCII):
            capacity,count=(int(match[1]),int(match[2])) if match[1] else (int(match[4]),int(match[3]))
            if 1<=count<=32 and 1<=capacity<=1024:found.append((capacity,count,clause.strip()))
    if len({(capacity,count) for capacity,count,_ in found})!=1:return None
    capacity,count,span=found[0]
    return {'module_capacity_gb':capacity,'module_count':count},span


def effective_execution_intent(action,text,target=None):
    grounded,reason=source_execution_intent(text)
    if grounded=='knowledge':return grounded,reason
    if (action.intent=='revise_task' and action.execution_intent in {'generate','assist'}
            and action.capability=='pc_diy' and action.domain_key=='pc_tower'
            and target and target.get('build_version_id') and target.get('state')!='archived'
            and requests_build_rebalance(text) and requests_build_rebalance(action.source_text)):
        return 'generate','explicit_existing_build_rebalance'
    if action.execution_intent=='generate':
        if action.capability!='pc_diy' or action.domain_key!='pc_tower':return 'assist','capability_not_open_for_generation'
        if grounded!='generate':return grounded,reason
        scoped,scoped_reason=source_execution_intent(action.source_text)
        if scoped!='generate':return scoped,'action_source_'+scoped_reason
        return 'generate',reason
    return action.execution_intent,'read_only_proposal'


async def task_snapshots(c,uid,cid):
    return [dict(r) for r in (await c.execute(sa.text('''
        SELECT t.*,q.current_revision_id AS requirement_revision_id,q.budget_group_revision_id,
               v.payload AS requirement_payload,r.build_version_id,r.selection_version_id
        FROM conversation_tasks t LEFT JOIN requirements q ON q.id=t.requirement_id
        LEFT JOIN requirement_revisions v ON v.id=q.current_revision_id
        LEFT JOIN recommendation_results r ON r.id=t.current_result_id
        WHERE t.conversation_id=:cid AND t.user_id=:uid ORDER BY t.created_at,t.id
    '''),{'cid':cid,'uid':uid})).mappings()]


class ExplicitRouter:
    """Conservative offline parser, not a claim of general model understanding.

    Shared money and ambiguous references remain unmodified for clarification.
    """
    version='explicit-v2'
    async def propose(self,text,tasks,request):
        domains=[(d,c) for d,(c,p) in DOMAINS.items() if re.search(p,text,re.I)]
        if len(domains)>1 and re.search(r'选一|選一|二选|二選|择一|擇一|alternatives|choose one|either',text,re.I):
            return RouteProposal(uncertainties=['这些是二选一的方案，还是需要同时购买？'])
        if re.search(r'游戏主机|遊戲主機|gaming console',text,re.I):
            return RouteProposal(uncertainties=['你指台式电脑还是家用游戏机？'])
        if len(domains)>1:
            located=sorted([(re.search(DOMAINS[d][1],text,re.I),d,cap) for d,cap in domains],key=lambda v:v[0].start())
            actions=[]
            for index,(match,d,cap) in enumerate(located):
                clause=text[match.end():located[index+1][0].start() if index+1<len(located) else len(text)]
                amount=re.match(r'\s*(?:不超过|不超過|预算|預算|另外|另加|上限|budget)?\s*([0-9]+(?:\.[0-9]{1,2})?)',clause,re.I)
                if amount is None:return RouteProposal(uncertainties=['请分别确认各项预算，以及是否共用一个总预算。'])
                same=[t for t in tasks if t['domain_key']==d and t['state']!='archived']
                if same:return RouteProposal(uncertainties=['已有同类任务，请确认是新增需求还是调整原任务。'])
                actions.append(RouteAction(action_key='a'+str(index+1),intent='create_task',capability=cap,domain_key=d,
                    execution_intent=source_execution_intent(text)[0] if d=='pc_tower' else 'assist',
                    title=text[match.start():match.end()]+'选购',budget_minor=int(Decimal(amount[1])*100),source_text=text))
            total=re.search(r'(?:总共|總共|总预算|總預算|合计|合計|total(?: budget)?)\s*([0-9]+(?:\.[0-9]{1,2})?)',text,re.I)
            if re.search(r'共用|shared|包括|包含|含',text,re.I) and total is None:
                return RouteProposal(uncertainties=['请确认共同预算总额及每项分配。'])
            total_minor=int(Decimal(total[1])*100) if total else None
            if total_minor is not None and sum(a.budget_minor for a in actions)>total_minor:
                return RouteProposal(uncertainties=['各项预算超过总额，请确认调整哪一项。'])
            if total_minor is not None and not re.search(r'都买|都買|都要|一起买|一起買|同时|同時|共同采购|共同採購|含|包括|包含|both|together',text,re.I):
                return RouteProposal(uncertainties=['这些设备是否需要同时购买并共用总预算？'])
            return RouteProposal(actions=actions,shared_total_minor=total_minor,
                budget_purpose='simultaneous_purchase' if total_minor is not None else None)
        target=next((t for t in tasks if str(t['id'])==str(request.target_task_id)),None)
        if request.target_task_id and target is None:raise StateError('NOT_FOUND','任务不存在',404)
        if not domains:
            if target is None and len(tasks)==1:target=tasks[0]
            if target is None:return RouteProposal(uncertainties=['这次希望选择哪类设备，或者调整哪一项已有结果？'])
            domain,capability=target['domain_key'],target['capability']
        else:
            domain,capability=domains[0]
            if target and target['domain_key']!=domain:return RouteProposal(uncertainties=['这次是新增需求，还是调整指定任务？'])
            same=[t for t in tasks if t['domain_key']==domain and t['state']!='archived']
            new=bool(re.search(r'朋友|另一|再配|再买|再買|another|friend',text,re.I))
            if not new and target is None:
                if len(same)>1:return RouteProposal(uncertainties=['希望调整这一类设备中的哪一项任务？'])
                if same:target=same[0]
        if re.search(r'-\s*\d',text):return RouteProposal(uncertainties=['请确认有效的非负预算金额。'])
        amounts=re.findall(r'(?<![0-9.])([0-9]+(?:\.[0-9]{1,2})?)\s*(?:元|块|塊|rmb|cny)',text,re.I)
        if not amounts:amounts=re.findall(r'预算\s*([0-9]+(?:\.[0-9]{1,2})?)',text)
        if len(amounts)>1 or re.search(r'加\s*\d|便宜\s*\d|增加|減少|减少|含.*耳|包括|总共|總共|总预算|shared|total budget',text,re.I):
            return RouteProposal(uncertainties=['请确认调整后的预算上限及资金归属。'])
        amount=int(Decimal(amounts[0])*100) if amounts else None
        if re.fullmatch(r'\s*(?:不要|不用|不买|不買|not |without)\s*(?:耳机|耳機|主机|电脑|headphones?|PC)\s*[。.!]?\s*',text,re.I) and domains:
            return RouteProposal(uncertainties=['请确认希望保留、取消或新增的设备需求。'])
        intent='create_task' if target is None else 'revise_task' if amount is not None or requests_build_rebalance(text) else 'ask'
        return RouteProposal(actions=[RouteAction(action_key='a1',intent=intent,target_task_id=target['id'] if target else None,
            execution_intent=source_execution_intent(text)[0] if domain=='pc_tower' else 'assist',
            capability=capability,domain_key=domain,title=target['title'] if target else text[:100],budget_minor=amount,source_text=text)])


class StructuredModelRouter:
    """Injected gateway must perform grant reservation/accounting before network I/O.

    Keeping the gateway explicit avoids an unmetered second HTTP model client.
    """
    version='structured-model-v1'
    def __init__(self,metered_gateway):self.gateway=metered_gateway
    async def propose(self,text,tasks,request):
        result=await self.gateway({'purpose':'task_routing','text':text,
            'tasks':[{k:str(t[k]) for k in ('id','title','domain_key','capability','version_number')} for t in tasks],
            'target_task_id':str(request.target_task_id) if request.target_task_id else None,
            'response_schema':RouteProposal.model_json_schema(),
            'instructions':'conversation_title提炼8至20字单行主题，最多40字，不复制完整提示词、不虚构条件。普通问候、能力介绍和交流用conversation_answer自然回答且actions/uncertainties为空，不强制创建采购任务或询问预算品类；需要核对资料的硬件问答仍走knowledge。其余输出路由提议，不调用工具。金额为分；歧义填uncertainties。execution_intent区分明确要求生成配置generate、知识问答knowledge、协助澄清assist；仅以本条text判断，不从历史继承生成意图，不生成build或权限身份。'})
        return RouteProposal.model_validate_json(result) if isinstance(result,str) else RouteProposal.model_validate(result)


class TurnRoutingService:
    def __init__(self,engine,*,user_state,multitask,agent=None,router=None):
        self.engine,self.user_state,self.multitask,self.agent=engine,user_state,multitask,agent
        self.router=router or ExplicitRouter()

    async def _result_command_on(self,c,uid,tid,data):
        task=await multitask_owned(c,'conversation_tasks',uid,tid)
        result=await multitask_owned(c,'recommendation_results',uid,data.result_id)
        if (task['state']=='archived' or task['capability']!='pc_diy' or task['domain_key']!='pc_tower'
                or result['task_id']!=tid or result['build_version_id']!=data.expected_build_version_id):
            raise StateError('INVALID_ARGUMENT','该操作不属于指定任务或配置',422)
        requirement=await owned(c,'requirements',uid,task['requirement_id'])
        version=await owned(c,'build_versions',uid,data.expected_build_version_id)
        build=await owned(c,'builds',uid,version['build_id'])
        if (build['conversation_id']!=task['conversation_id'] or build['requirement_id']!=requirement['id']
                or version['requirement_revision_id']!=result['requirement_revision_id']):
            raise StateError('INVALID_ARGUMENT','配置与当前任务的归属不一致',422)
        if (requirement['state']!='active' or requirement['current_revision_id']!=data.expected_requirement_revision_id
                or build['state']!='active' or build['current_version_id']!=data.expected_build_version_id):
            raise StateError('VERSION_CONFLICT','需求或配置已经更新，请核对最新内容后重试')
        item=await one(c,sa.text('SELECT category FROM build_items WHERE build_version_id=:vid AND slot_key=:slot').bindparams(
            vid=version['id'],slot=data.slot_key))
        if item is None:raise StateError('INVALID_ARGUMENT','配置中不存在该配件槽位',422)
        return task,item

    async def execute_result_command(self,uid,tid,data,key,*,replay_only=False):
        """Bind an explicit result action without routing it through a model.

        This only records intent. Existing revision/agent endpoints still own
        lock mutations, solver execution and their final compare-and-swap.
        """
        data=ResultCommandInput.model_validate(data)
        if key!=data.client_message_id:raise StateError('IDEMPOTENCY_CONFLICT','消息键须与幂等键一致')
        fingerprint=canonical_hash({'task_id':str(tid),'result_command':data.model_dump(mode='json')})
        async with self.engine.connect() as c:
            task=await multitask_owned(c,'conversation_tasks',uid,tid)
            cid=task['conversation_id']
            prior=await one(c,sa.text('''SELECT d.proposal FROM routing_decisions d JOIN messages m ON m.id=d.source_message_id
                WHERE d.user_id=:uid AND d.conversation_id=:cid AND m.client_message_id=:key AND d.state='applied' ''').bindparams(uid=uid,cid=cid,key=key))
            if prior:
                if prior['proposal'].get('request_hash')!=fingerprint:raise StateError('IDEMPOTENCY_CONFLICT','操作键对应不同输入')
                return prior['proposal']['response']
            if replay_only:return None
            task,item=await self._result_command_on(c,uid,tid,data)
        category={'CPU':'处理器','GPU':'显卡','Motherboard':'主板','RAM':'内存','Storage':'存储设备',
            'PSU':'电源','CPUCooler':'散热器','PCCase':'机箱','CaseFan':'机箱风扇'}.get(item['category'],item['category'])
        verb={'replace':'更换','lock':'锁定','unlock':'解除锁定'}[data.operation]
        text=f'{verb}这套配置的{category}，沿用当前任务已确认的预算和需求，其他配件保持不变。'
        if data.operation=='replace':text='请助手'+text+'请推荐合适的替代配件。'
        message=await self.user_state.add_message(uid,cid,{'text':text,'client_message_id':key})
        async with self.engine.connect() as c:
            conv=await owned(c,'conversations',uid,cid)
            tasks=await task_snapshots(c,uid,cid)
            snapshot=canonical_hash({'focus':conv.get('focus_version',0),'tasks':tasks})
        turn=TurnInput(client_message_id=key,text=text,expected_focus_version=conv.get('focus_version',0),target_task_id=tid)
        proposal=RouteProposal(actions=[RouteAction(action_key='result-command',intent='ask',target_task_id=tid,
            capability=task['capability'],domain_key=task['domain_key'],title=task['title'],source_text=text)])
        return await self.apply(uid,cid,message,turn,proposal,snapshot,fingerprint,router_mode='structured_command',result_command=data)

    async def execute_task(self,uid,tid,data,key,*,enqueue=False):
        from app.domain.agent_contracts import AgentTurnRequest
        state=await self.multitask.task_state(uid,tid)
        task=state['task']
        if task['capability']!='pc_diy' or task['domain_key']!='pc_tower' or state['requirement'] is None:
            raise StateError('CAPABILITY_UNAVAILABLE','该品类尚未开放推荐',422)
        async with self.engine.connect() as c:
            linked=(await c.execute(sa.text('SELECT 1 FROM message_task_links WHERE message_id=:mid AND task_id=:tid AND user_id=:uid'),
                {'mid':data.source_message_id,'tid':tid,'uid':uid})).first()
            if not linked:raise StateError('TASK_SCOPE_AMBIGUOUS','请先确认消息所属任务')
            payload=data.model_dump()
            if data.mode=='auto':
                proposal=(await c.execute(sa.text('''SELECT d.proposal FROM routing_decisions d
                    JOIN message_task_links l ON l.routing_decision_id=d.id AND l.user_id=d.user_id
                    JOIN messages m ON m.id=d.source_message_id AND m.user_id=d.user_id
                    WHERE d.source_message_id=:mid AND d.user_id=:uid AND d.conversation_id=:cid
                    AND l.message_id=:mid AND l.task_id=:tid AND d.state='applied'
                    AND m.role='user' AND m.redacted_at IS NULL ORDER BY d.created_at DESC LIMIT 1'''),
                    {'mid':data.source_message_id,'tid':tid,'uid':uid,'cid':task['conversation_id']})).scalar_one_or_none()
                items=(proposal or {}).get('response',{}).get('tasks',[])
                item=next((x for x in items if x.get('task_id')==str(tid)),{})
                binding=item.get('execution_binding')
                if binding:
                    if (binding.get('requirement_id')!=str(task['requirement_id'])
                            or binding.get('requirement_revision_id')!=str(data.expected_requirement_revision_id)):
                        raise StateError('TASK_REVISION_CONFLICT','消息对应的需求修订已变化，请重新确认')
                    payload.update(mode=binding['mode'],build_id=binding.get('build_id'),
                        expected_build_version_id=binding.get('expected_build_version_id'))
                else:payload['mode']='assist'  # legacy routes never gain write authority
        request=AgentTurnRequest(requirement_id=task['requirement_id'],**payload)
        if self.agent is None:raise StateError('DEPENDENCY_UNAVAILABLE','推荐执行服务尚未就绪',503)
        # Same authoritative accept/context/grant path as the legacy endpoint.
        return await (self.agent.enqueue(uid,task['conversation_id'],request,key) if enqueue else self.agent.execute(uid,task['conversation_id'],request,key))

    async def _execution_binding(self,c,uid,cid,item,title,mode):
        rid,tid=UUID(item['requirement_id']),UUID(item['task_id'])
        req=await owned(c,'requirements',uid,rid,lock=True)
        if req['conversation_id']!=cid or req.get('task_id')!=tid or req['state']!='active':
            raise StateError('TASK_SCOPE_AMBIGUOUS','任务与需求归属不一致')
        binding={'mode':mode,'requirement_id':str(rid),'requirement_revision_id':str(req['current_revision_id'])}
        if mode!='generate':return binding
        existing=await one(c,sa.text('''SELECT b.* FROM conversation_tasks t
            JOIN recommendation_results r ON r.id=t.current_result_id AND r.user_id=t.user_id AND r.task_id=t.id
            JOIN build_versions v ON v.id=r.build_version_id AND v.user_id=r.user_id
            JOIN builds b ON b.id=v.build_id AND b.user_id=v.user_id
            WHERE t.id=:tid AND t.user_id=:uid''').bindparams(tid=tid,uid=uid))
        if existing is None:
            bid=uuid5(NAMESPACE_URL,'oria:task-build-root:'+str(tid))
            await c.execute(sa.text('''INSERT INTO builds (id,user_id,conversation_id,requirement_id,task_id,title,state)
                VALUES (:bid,:uid,:cid,:rid,:tid,:title,'active') ON CONFLICT (id) DO NOTHING'''),
                {'bid':bid,'uid':uid,'cid':cid,'rid':rid,'tid':tid,'title':title})
            existing=await owned(c,'builds',uid,bid,lock=True)
        if (existing['user_id']!=uid or existing['conversation_id']!=cid or existing['requirement_id']!=rid
                or existing.get('task_id')!=tid or existing['state']!='active'):
            raise StateError('TASK_SCOPE_AMBIGUOUS','方案与当前任务归属不一致')
        return binding|{'build_id':str(existing['id']),
            'expected_build_version_id':str(existing['current_version_id']) if existing['current_version_id'] else None}

    async def cancel(self,uid,cid,data):
        data=TurnInput.model_validate(data)
        message=await self.user_state.add_message(uid,cid,{'text':data.text,'client_message_id':data.client_message_id})
        async with self.engine.begin() as c:
            await owned(c,'conversations',uid,cid,lock=True)
            async def record(_):return self._cancelled_response(message)
            response=await _idem(c,uid,'turn.cancel',cancellation_key(cid,data.client_message_id),
                {'conversation_id':str(cid),'source_message_id':str(message['id']),'client_message_id':data.client_message_id},record,
                operation_context={'conversation_id':cid,'source_message_id':message['id']})
            run_ids=(await c.execute(sa.text('''SELECT r.id FROM runs r JOIN operations o ON o.id=r.operation_id
                WHERE r.user_id=:uid AND r.conversation_id=:cid AND r.state NOT IN ('succeeded','failed','cancelled')
                AND (o.source_message_id=:mid OR o.input_payload->'agent_request'->>'source_message_id'=:text_mid)'''),
                {'uid':uid,'cid':cid,'mid':message['id'],'text_mid':str(message['id'])})).scalars().all()
        # Existing runs retain their original family and cancellation fencing.
        for run_id in run_ids:await self.agent.store.runs.cancel(uid,run_id)
        return response

    @staticmethod
    def _cancelled_response(message):
        return {'state':'cancelled','purpose':'routing_only','source_message_id':str(message['id']),'tasks':[],'questions':[]}

    async def execute(self,uid,cid,data,key):
        data=TurnInput.model_validate(data)
        request_hash=canonical_hash(data)
        if key!=data.client_message_id:raise StateError('IDEMPOTENCY_CONFLICT','消息键须与幂等键一致')
        if data.model_id is not None and not hasattr(self.router,'for_chat_model'):
            raise StateError('MODEL_NOT_AVAILABLE','当前服务未提供模型切换',422)
        message=await self.user_state.add_message(uid,cid,{'text':data.text,'client_message_id':data.client_message_id})
        async with self.engine.begin() as c:
            conv=await owned(c,'conversations',uid,cid)
            if await cancelled_on(c,uid,cid,data.client_message_id):return self._cancelled_response(message)
            decisions=(await c.execute(sa.text('''SELECT state,router_version,proposal FROM routing_decisions
                WHERE source_message_id=:mid AND user_id=:uid AND conversation_id=:cid ORDER BY created_at DESC,id DESC'''),
                {'mid':message['id'],'uid':uid,'cid':cid})).mappings().all()
            for previous in decisions:
                if previous['proposal'].get('request_hash')!=request_hash:raise StateError('IDEMPOTENCY_CONFLICT','消息键对应不同路由输入')
                response=previous['proposal'].get('response')
                if (previous['state'] in {'applied','clarification_required','rejected'} and isinstance(response,dict)
                        and response.get('state')==previous['state'] and response.get('router_mode')!='model_unavailable'):
                    return response
            if any(previous['router_version']!=self.router.version for previous in decisions):
                # A deployment is not permission to re-dispatch an old uncertain
                # physical request. Its existing reservation still owns the cost.
                raise StateError('ROUTING_RESULT_UNCERTAIN','原请求的处理结果尚未确认，请查看原请求状态后重试')
            tasks=await task_snapshots(c,uid,cid)
            recent=(await c.execute(sa.text('''SELECT id,sequence,role,body FROM messages
                WHERE conversation_id=:cid AND user_id=:uid AND redacted_at IS NULL
                ORDER BY sequence DESC LIMIT 40'''),{'cid':cid,'uid':uid})).mappings().all()
            shared=[{'message_id':str(m['id']),'sequence':m['sequence'],'role':m['role'],
                'text':str(m['body'].get('text',''))[:4000],
                'truncated':len(str(m['body'].get('text','')))>4000} for m in reversed(recent)]
            if data.reply_to_message_id:
                reply=await owned(c,'messages',uid,data.reply_to_message_id)
                if reply['conversation_id']!=cid:raise StateError('NOT_FOUND','回复目标不存在',404)
                linked=(await c.execute(sa.text('SELECT DISTINCT task_id FROM message_task_links WHERE message_id=:mid AND user_id=:uid'),{'mid':reply['id'],'uid':uid})).scalars().all()
                if not data.target_task_id and len(linked)==1:data=data.model_copy(update={'target_task_id':linked[0]})
            snapshot=canonical_hash({'focus':conv.get('focus_version',0),'tasks':tasks})
        prepared_id=None;mode='explicit';failure_code=None
        if hasattr(self.router,'route_for'):
            from app.domain.agent_contracts import AgentStop
            from app.infrastructure.persistence.model_workspace import (
                CUSTOM_PREFIX, resolve_chat_model_settings, resolve_chat_model_settings_on, select_chat_model_on)
            from app.infrastructure.react.meter import context_profile
            async with self.engine.begin() as c:
                conv=await owned(c,'conversations',uid,cid,lock=True)
                if await cancelled_on(c,uid,cid,data.client_message_id):return self._cancelled_response(message)
                pub=(await c.execute(sa.text("SELECT id FROM capability_publications WHERE state='active' ORDER BY published_at DESC LIMIT 1"))).scalar_one_or_none()
                if pub is None:raise StateError('DEPENDENCY_UNAVAILABLE','能力发布尚未就绪',503)
                current=await one(c,sa.text('SELECT proposal FROM routing_decisions WHERE source_message_id=:mid AND user_id=:uid AND conversation_id=:cid ORDER BY created_at DESC,id DESC LIMIT 1').bindparams(mid=message['id'],uid=uid,cid=cid))
                settings=getattr(self.router,'settings',None)
                model_id=current['proposal'].get('chat_model_id') if current else conv.get('chat_model_id')
                if data.model_id is not None and current is None:
                    try:
                        selected=await resolve_chat_model_settings_on(c,settings,uid,data.model_id)
                        context_profile(selected)
                    except AgentStop:
                        raise StateError('MODEL_NOT_AVAILABLE','当前服务未提供此模型',422) from None
                    if not selected.chat_api_key or selected.chat_max_retries!=0 or not selected.routing_allow_model_calls:
                        raise StateError('MODEL_NOT_AVAILABLE','当前服务未提供此模型',422)
                    await select_chat_model_on(c,uid,conv,data.model_id,settings.chat_model)
                    model_id=data.model_id
                model_id=model_id or getattr(settings,'chat_model',None)
                identity={'request_hash':request_hash}
                if model_id:identity['chat_model_id']=model_id
                prepared_id=uuid4()
                await c.execute(sa.text('''INSERT INTO routing_decisions (id,user_id,conversation_id,source_message_id,router_version,
                    capability_publication_id,input_fingerprint,state,proposal,proposal_schema_version,uncertainties)
                    VALUES (:id,:uid,:cid,:mid,:router,:pub,:hash,'proposed',CAST(:proposal AS jsonb),'route-v1','[]'::jsonb)
                    ON CONFLICT(source_message_id,router_version,input_fingerprint) DO NOTHING'''),
                    dict(id=prepared_id,uid=uid,cid=cid,mid=message['id'],router=self.router.version,pub=pub,hash=snapshot,
                        proposal=json.dumps(identity)))
                row=await one(c,sa.text('SELECT * FROM routing_decisions WHERE source_message_id=:mid AND router_version=:router AND input_fingerprint=:hash').bindparams(mid=message['id'],router=self.router.version,hash=snapshot))
                if row['proposal'].get('request_hash')!=request_hash:raise StateError('IDEMPOTENCY_CONFLICT','消息键对应不同路由输入')
                if row['proposal'].get('response') is not None:return row['proposal']['response']
                prepared_id=row['id']
                model_id=row['proposal'].get('chat_model_id')
            try:
                async def stopped():
                    async with self.engine.connect() as connection:
                        return await cancelled_on(connection,uid,cid,data.client_message_id)
                if await stopped():return self._cancelled_response(message)
                if model_id and model_id.startswith(CUSTOM_PREFIX):
                    selected_router=self.router.for_chat_model_settings(
                        await resolve_chat_model_settings(self.engine,settings,uid,model_id))
                else:
                    selected_router=self.router.for_chat_model(model_id) if model_id and hasattr(self.router,'for_chat_model') else self.router
                proposal=await until_cancelled(selected_router.route_for(uid,cid,prepared_id,data.text,tasks,data,shared_context=shared),stopped)
                if proposal is None:return self._cancelled_response(message)
                mode='model'
            except AgentStop as error:
                if error.code=='ROUTING_ALREADY_INVOKED':
                    return {'turn_id':str(prepared_id),'state':'proposed','router_mode':'model','execution':'synchronous',
                        'purpose':'routing_only','tasks':[],'questions':[],'reason':'ROUTING_CALL_IN_PROGRESS_OR_UNCERTAIN'}
                else:
                    failure_text=('对话服务返回的内容格式不符合要求，本次未创建或修改任务。请稍后重试。'
                        if error.code=='MODEL_RESPONSE_INVALID' else '当前无法连接对话服务，请稍后重试。你的消息已保留。')
                    proposal=RouteProposal(uncertainties=[failure_text])
                    mode='model_unavailable';failure_code=error.code
        else:proposal=RouteProposal.model_validate(await self.router.propose(data.text,tasks,data))
        return await self.apply(uid,cid,message,data,proposal,snapshot,request_hash,prepared_id,mode,failure_code=failure_code)

    async def apply(self,uid,cid,message,data,proposal,snapshot,request_hash,prepared_id=None,router_mode='explicit',result_command=None,failure_code=None):
        router_version='result-command-v1' if result_command is not None else self.router.version
        async with self.engine.begin() as c:
            conv=await owned(c,'conversations',uid,cid,lock=True)
            if await cancelled_on(c,uid,cid,data.client_message_id):return self._cancelled_response(message)
            old=await one(c,sa.text("SELECT * FROM routing_decisions WHERE source_message_id=:mid AND user_id=:uid AND state='applied'").bindparams(mid=message['id'],uid=uid))
            if old:
                if old['proposal'].get('request_hash')!=request_hash:raise StateError('IDEMPOTENCY_CONFLICT','消息键对应不同路由输入')
                return old['proposal']['response']
            if result_command is not None:
                await self._result_command_on(c,uid,data.target_task_id,result_command)
            if conv.get('focus_version',0)!=data.expected_focus_version:raise StateError('TASK_REVISION_CONFLICT','会话焦点已变化')
            tasks=await task_snapshots(c,uid,cid)
            if canonical_hash({'focus':conv.get('focus_version',0),'tasks':tasks})!=snapshot:raise StateError('TASK_REVISION_CONFLICT','任务状态已变化，请重试')
            pub=(await c.execute(sa.text("SELECT id FROM capability_publications WHERE state='active' ORDER BY published_at DESC LIMIT 1"))).scalar_one_or_none()
            if pub is None:raise StateError('DEPENDENCY_UNAVAILABLE','能力发布尚未就绪',503)
            if prepared_id is not None:
                pinned=(await c.execute(sa.text('SELECT capability_publication_id FROM routing_decisions WHERE id=:id AND user_id=:uid AND conversation_id=:cid'),
                    {'id':prepared_id,'uid':uid,'cid':cid})).scalar_one_or_none()
                if pinned!=pub:raise StateError('TASK_REVISION_CONFLICT','能力发布已变化，请重新确认需求')
            refs={str(t['id']):t for t in tasks}
            if router_mode=='model' and len(proposal.actions)==1 and proposal.shared_total_minor is None:
                action=proposal.actions[0]
                proposed_id=str(action.target_task_id)
                if action.intent=='revise_task' and proposed_id not in refs:
                    eligible=[t for t in tasks if t['state']!='archived'
                        and (t['capability'],t['domain_key'])==(action.capability,action.domain_key)]
                    selected=next((t for t in eligible if t['id']==data.target_task_id),None)
                    if (selected is None and data.target_task_id is None and len(eligible)==1 and eligible[0]['current_result_id']
                            and re.search(r'当前|目前|刚才|剛才|原配置|这套|這套|\bcurrent\b',action.source_text,re.I)
                            and not re.search(r'\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b',data.text,re.I)
                            and sum(a!=b for a,b in zip(proposed_id,str(eligible[0]['id'])))==1):
                        selected=eligible[0]
                    if selected is not None:
                        proposal=proposal.model_copy(update={'actions':[action.model_copy(update={'target_task_id':selected['id']})]})
            # Validate every action before any business mutation.
            for a in proposal.actions:
                if not budget_is_grounded(a,data.text):
                    proposal=proposal.model_copy(update={'uncertainties':proposal.uncertainties+['请确认该设备的预算金额及单位。']})
                registered=(await c.execute(sa.text('SELECT 1 FROM capability_entries WHERE publication_id=:pub AND capability=:cap AND domain_key=:domain'),
                    {'pub':pub,'cap':a.capability,'domain':a.domain_key})).first()
                if not registered:raise StateError('INVALID_ARGUMENT','路由能力与领域不匹配',422)
                if a.source_text not in data.text:raise StateError('INVALID_ARGUMENT','路由来源不属于当前消息',422)
                if a.target_task_id:
                    target=refs.get(str(a.target_task_id))
                    if target is None:
                        if router_mode!='model':raise StateError('NOT_FOUND','任务不存在',404)
                        proposal=proposal.model_copy(update={'uncertainties':proposal.uncertainties+['请确认要调整或查询哪项已有需求。']})
                        continue
                    if (target['capability'],target['domain_key'])!=(a.capability,a.domain_key):raise StateError('TASK_SCOPE_AMBIGUOUS','任务领域不一致')
                if a.intent not in {'create_task','revise_task','ask'}:
                    proposal=proposal.model_copy(update={'uncertainties':proposal.uncertainties+['请使用指定任务的比较、取消或恢复操作确认目标。']})
                if a.intent=='revise_task' and a.budget_minor is not None:
                    shared=(await c.execute(sa.text('SELECT 1 FROM budget_allocations a JOIN budget_groups g ON g.current_revision_id=a.budget_group_revision_id WHERE a.task_id=:tid AND g.state=\'active\''),{'tid':a.target_task_id})).first()
                    if shared:proposal=proposal.model_copy(update={'uncertainties':proposal.uncertainties+['该任务使用共同预算，请确认整体金额及各项分配。']})
            if proposal.shared_total_minor is not None and (re.search(r'选一|選一|二选|二選|alternatives|choose one|either',data.text,re.I)
                    or not re.search(r'都买|都買|都要|一起买|一起買|同时|同時|共同采购|共同採購|含|包括|包含|both|together',data.text,re.I)):
                proposal=proposal.model_copy(update={'uncertainties':proposal.uncertainties+['请确认是同时采购，还是互斥方案比较。']})
            if proposal.shared_total_minor is not None:
                totals=[]
                for match in re.finditer(r'(?:总共|總共|总额|總額|总预算|總預算|total(?: budget)?)\s*(?:为|為|是|[:：=])?\s*'+_AMOUNT,data.text,re.I):
                    totals.extend(m[2] for m in money_mentions(match[0]))
                if proposal.shared_total_minor not in totals:
                    proposal=proposal.model_copy(update={'uncertainties':proposal.uncertainties+['请确认共同采购的总预算金额及单位。']})
            did=prepared_id or uuid4();response={'turn_id':str(did),'source_message_id':str(message['id']),'state':'rejected' if failure_code else 'applied' if proposal.conversation_answer else 'clarification_required' if proposal.uncertainties or not proposal.actions else 'applied',
                'questions':proposal.uncertainties,'tasks':[],'execution':'synchronous','purpose':'routing_only','router_version':router_version}
            response['router_mode']=router_mode
            if failure_code:response['error_code']=failure_code
            if proposal.conversation_answer:response['purpose']='conversation_answer'
            if response['state']=='applied':
                for a in proposal.actions:
                    target=refs.get(str(a.target_task_id))
                    final,reason=effective_execution_intent(a,data.text,target)
                    # A single explicit PC action may span several sentences.
                    specification=data.text if len(proposal.actions)==1 else a.source_text
                    updates={}
                    exact_ram=None
                    if final=='generate' and a.intent in {'create_task','revise_task'}:
                        exact_ram=exact_ram_configuration(specification)
                        priorities=quality_priorities(specification) if requests_build_rebalance(specification) else []
                        if priorities:updates['quality_priority_categories']=priorities
                        if exact_ram:updates['ram_configuration']=exact_ram[0]
                    status=(await c.execute(sa.text('SELECT status FROM capability_entries WHERE publication_id=:pub AND capability=:cap AND domain_key=:domain'),{'pub':pub,'cap':a.capability,'domain':a.domain_key})).scalar_one_or_none()
                    enabled=status=='recommendation_enabled'
                    if a.intent=='create_task':
                        tid,rid=uuid4(),None
                        if enabled and a.capability=='pc_diy':
                            rid=uuid4();await c.execute(tables()['requirements'].insert().values(id=rid,user_id=uid,conversation_id=cid,state='active',task_id=tid))
                            if exact_ram:updates['field_provenance']={'/ram_configuration':{'source_kind':'explicit_user',
                                'source_span':exact_ram[1],'message_id':message['id']}}
                            await append_revision_locked(c,uid,rid,None,RequirementDraft(budget_minor=a.budget_minor,usage_weights=a.usage_weights,**updates),message['id'])
                        await c.execute(sa.text('INSERT INTO conversation_tasks (id,user_id,conversation_id,task_key,title,capability,domain_key,task_kind,requirement_id,state,source_message_id) VALUES (:id,:uid,:cid,:key,:title,:cap,:domain,:kind,:rid,:state,:mid)'),
                            dict(id=tid,uid=uid,cid=cid,key=str(tid),title=a.title,cap=a.capability,domain=a.domain_key,kind='question' if final=='knowledge' else 'new_build' if a.capability=='pc_diy' else 'single_product',rid=rid,state='ready' if enabled else 'unavailable',mid=message['id']))
                        if rid:
                            await c.execute(sa.text('UPDATE requirements SET task_id=:tid WHERE id=:rid'),{'tid':tid,'rid':rid})
                        relation='creates'
                    else:
                        tid=a.target_task_id;target=refs[str(tid)];rid=target['requirement_id'];relation='revises' if a.intent=='revise_task' else 'asks'
                        if enabled and a.intent=='revise_task' and rid and (updates or a.budget_minor is not None or a.usage_weights):
                            req=await owned(c,'requirements',uid,rid,lock=True)
                            rev=await owned(c,'requirement_revisions',uid,req['current_revision_id'])
                            if exact_ram:
                                updates['minimum_capacities']={k:v for k,v in rev['payload'].get('minimum_capacities',{}).items() if k!='RAM'}
                                provenance={k:v for k,v in rev['payload'].get('field_provenance',{}).items()
                                    if k not in {'/minimum_capacities/RAM','/ram_configuration'}}
                                updates['field_provenance']=provenance|{'/ram_configuration':{'source_kind':'explicit_user',
                                    'source_span':exact_ram[1],'message_id':message['id']}}
                            if a.budget_minor is not None:updates['budget_minor']=a.budget_minor
                            if a.usage_weights:updates['usage_weights']=a.usage_weights
                            await append_revision_locked(c,uid,rid,rev['id'],RequirementDraft.model_validate(rev['payload']|updates),message['id'])
                            await c.execute(sa.text('UPDATE conversation_tasks SET version_number=version_number+1,updated_at=now() WHERE id=:id'),{'id':tid})
                    response['tasks'].append({'task_id':str(tid),'requirement_id':str(rid) if rid else None,'capability':a.capability,'domain_key':a.domain_key,'status':'ready' if enabled else 'capability_unavailable','intent':a.intent,
                        'proposed_execution_intent':a.execution_intent,'execution_intent':final,'execution_intent_reason':reason})
                    # Links require the decision FK, deferred until commit.
                    await c.execute(sa.text("INSERT INTO message_task_links (id,user_id,conversation_id,message_id,task_id,routing_decision_id,relation,source_span) VALUES (:id,:uid,:cid,:mid,:tid,:did,:rel,CAST(:span AS jsonb))"),dict(id=uuid4(),uid=uid,cid=cid,mid=message['id'],tid=tid,did=did,rel=relation,span=json.dumps({'text':a.source_text})))
                if proposal.shared_total_minor is not None:
                    from app.domain.multitask_contracts import BudgetCreate
                    allocations=[]
                    for item,action in zip(response['tasks'],proposal.actions):
                        revision=None
                        if item['requirement_id']:
                            req=await owned(c,'requirements',uid,UUID(item['requirement_id']))
                            revision=req['current_revision_id']
                        allocations.append({'task_id':item['task_id'],'expected_requirement_revision_id':revision,
                            'limit_minor':action.budget_minor,'locked_by_user':True})
                    budget=BudgetCreate(conversation_id=cid,source_message_id=message['id'],purpose='simultaneous_purchase',
                        total_limit_minor=proposal.shared_total_minor,unallocated_minor=proposal.shared_total_minor-sum(a.budget_minor for a in proposal.actions),allocations=allocations)
                    group=await self.multitask._budget_on(c,uid,None,budget)
                    response['purchase_budget_group_id']=str(group['group_id'])
                    response['purchase_budget_group_revision_id']=str(group['revision']['id'])
                # Freeze after shared-budget writes, which can advance requirement revisions.
                for item,action in zip(response['tasks'],proposal.actions):
                    if item['status']=='ready' and item['requirement_id']:
                        item['execution_binding']=await self._execution_binding(c,uid,cid,item,action.title,item['execution_intent'])
                await outbox(c,'turn.routed',did,{'conversation_id':str(cid),'routing_decision_id':str(did)})
            text=proposal.conversation_answer or ('；'.join(response['questions']) if response['questions'] else (
                '已保留该设备的需求；目前尚未开放该品类的完整推荐。'
                if response['tasks'] and all(x['status']=='capability_unavailable' for x in response['tasks'])
                else ''))
            knowledge_ready=(response['state']=='applied' and response['tasks']
                and all(item['status']=='ready' and item['execution_intent']=='knowledge' for item in response['tasks']))
            if not text:response['progress']={'label':'已记录本次需求'}
            if result_command is None and not knowledge_ready and text:
                messages=tables()['messages']
                answer_key='route:'+str(message['id'])
                previous_answer=await one(c,sa.select(messages.c.id).where(messages.c.conversation_id==cid,messages.c.client_message_id==answer_key))
                if previous_answer is None:
                    sequence=await c.scalar(sa.select(sa.func.coalesce(sa.func.max(messages.c.sequence),0)+1).where(messages.c.conversation_id==cid))
                    await c.execute(messages.insert().values(id=uuid4(),user_id=uid,conversation_id=cid,sequence=sequence,role='assistant',
                        body={'text':text,'routing_decision_id':str(did)},body_schema_version='message-v1',client_message_id=answer_key))
            payload=proposal.model_dump(mode='json')|{'response':response,'request_hash':request_hash}
            if result_command is not None:
                model_id=conv.get('chat_model_id') or getattr(getattr(self.router,'settings',None),'chat_model',None)
                if model_id:payload['chat_model_id']=model_id
            # Reuse the already-metered route result instead of another model call.
            generic={None,'','新对话','问候','问候与交流','数码交流','了解Oria的功能'}
            if result_command is None and failure_code is None and conv.get('title_source')!='user' and (
                    conv.get('title') in generic or (conv.get('title_source')=='fallback'
                    and conv.get('title_source_message_id')==message['id'])):
                title=proposal.conversation_title if router_mode=='model' and proposal.conversation_title!='新对话' else None
                title=title or fallback_title(data.text)
                ct=tables()['conversations']
                await c.execute(ct.update().where(ct.c.id==cid,ct.c.user_id==uid,
                    ct.c.state=='active',ct.c.title_source!='user',ct.c.title_revision==conv['title_revision']).values(
                        title=title,title_source='model' if title==proposal.conversation_title and router_mode=='model' else 'fallback',
                        title_status='ready',title_source_message_id=message['id'],
                        title_revision=ct.c.title_revision+1))
            if result_command is not None:payload['result_command']=result_command.model_dump(mode='json')
            if prepared_id is not None:
                row=await one(c,sa.text('SELECT state,proposal FROM routing_decisions WHERE id=:id AND user_id=:uid AND conversation_id=:cid FOR UPDATE').bindparams(id=did,uid=uid,cid=cid))
                if row is None or row['state']!='proposed':raise StateError('TASK_REVISION_CONFLICT','路由状态已变化')
                if row['proposal'].get('parse_diagnostics') is not None:
                    payload['parse_diagnostics']=row['proposal']['parse_diagnostics']
                if row['proposal'].get('chat_model_id'):
                    payload['chat_model_id']=row['proposal']['chat_model_id']
                await c.execute(sa.text('UPDATE routing_decisions SET state=:state,proposal=CAST(:p AS jsonb),uncertainties=CAST(:u AS jsonb) WHERE id=:id'),
                    {'state':response['state'],'p':json.dumps(payload),'u':json.dumps(proposal.uncertainties),'id':did})
                return response
            # An unresolved proposal is idempotent for its exact context, and may be
            # superseded after a later clarification without duplicate applied writes.
            result=await c.execute(sa.text('INSERT INTO routing_decisions (id,user_id,conversation_id,source_message_id,router_version,capability_publication_id,input_fingerprint,state,proposal,proposal_schema_version,uncertainties) VALUES (:id,:uid,:cid,:mid,:router,:pub,:hash,:state,CAST(:proposal AS jsonb),\'route-v1\',CAST(:uncertainties AS jsonb)) ON CONFLICT (source_message_id,router_version,input_fingerprint) DO NOTHING RETURNING id'),
                dict(id=did,uid=uid,cid=cid,mid=message['id'],router=router_version,pub=pub,hash=snapshot,state=response['state'],proposal=json.dumps(payload),uncertainties=json.dumps(proposal.uncertainties)))
            if result.scalar_one_or_none() is None:
                old=await one(c,sa.text('SELECT proposal FROM routing_decisions WHERE source_message_id=:mid AND router_version=:router AND input_fingerprint=:hash').bindparams(mid=message['id'],router=router_version,hash=snapshot))
                return old['proposal']['response']
            return response
