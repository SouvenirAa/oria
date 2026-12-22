import {test} from 'node:test';
import assert from 'node:assert/strict';
import {currency,canonical,digest,reminderContent,automationContent,preferenceFormFact,methodFields,methodDraftBody,methodHasNewDraft,methodStatus,methodPrimaryCommand,emptyMethod,type ScheduleForm,type Preference,type MethodRoot} from './model';
import {withPendingWrites} from './idempotency';
import type {Client} from '../api';
import {platformSubmission} from './Admin';
import {controlPersonalMethod} from './Methods';
import {createClient} from '../api';
import type {MethodRevision} from './model';

test('未知金额不是零，分金额只折算一次',()=>{assert.equal(currency(null),'暂无价格');assert.equal(currency(12345),'¥123.45');});
test('公开快照签名忽略对象键顺序但保留数组顺序',async()=>{assert.equal(canonical({b:'中文',a:1}),'\u007b"a":1,"b":"中文"\u007d');assert.equal(await digest({b:2,a:1}),await digest({a:1,b:2}));assert.notEqual(await digest({a:[1,2]}),await digest({a:[2,1]}));});
test('方法必填错误落到对应字段',()=>{const e=methodFields({...emptyMethod(),title:'有效名称'});assert.equal(e.title,'');assert.ok(e.summary);assert.ok(e.body_markdown);});
test('保存私人方法只提交草稿，不借confirm_save激活，也不携带旧启用指针',()=>{
 const body=methodDraftBody({...emptyMethod(),title:'静音主机选择'});
 assert.equal(body.confirm_save,false);assert.ok(!('active_revision_id' in body));assert.ok(!('expected_lock_version' in body));
 const root:MethodRoot={id:'s1',state:'active',lock_version:3,latest_revision_id:'r1',active_revision_id:'r1'},before=structuredClone(root);
 const edit=methodDraftBody({...emptyMethod(),title:'静音主机新做法'},root,'r1');
 assert.equal(edit.confirm_save,false);assert.equal(edit.expected_lock_version,3);assert.equal(edit.expected_latest_revision_id,'r1');assert.ok(!('active_revision_id' in edit));assert.deepEqual(root,before);
});
test('编辑启用方法产生的新草稿不会当作已启用，确认入口准确激活最新版本',()=>{
 const root:MethodRoot={id:'s1',state:'active',lock_version:4,latest_revision_id:'r2',active_revision_id:'r1'};
 assert.ok(methodHasNewDraft(root));assert.equal(methodStatus(root),'有未启用的新版本');assert.equal(methodPrimaryCommand(root),'activate');
 const accepted={...root,active_revision_id:'r2'};assert.equal(methodStatus(accepted),'已启用');assert.equal(methodPrimaryCommand(accepted),'pause');
 assert.equal(methodPrimaryCommand({...accepted,state:'paused'}),'activate');
});
test('启停接口仅返回root时详情立即采用新状态与CAS，准确版本仍可使用',async()=>{
 let root:MethodRoot={id:'s1',state:'draft',lock_version:1,latest_revision_id:'r1',active_revision_id:null};
 const revision={...emptyMethod(),id:'r1',revision_number:1,content_sha256:'a'.repeat(64)} as MethodRevision;
 const client=createClient('/api',()=>'',async(url,options)=>{const body=JSON.parse(String(options?.body));
   assert.equal(body.expected_lock_version,root.lock_version);
   if(String(url).endsWith('/activate')){assert.equal(body.revision_id,'r1');assert.equal(body.content_sha256,revision.content_sha256);root={...root,state:'active',active_revision_id:'r1',lock_version:root.lock_version+1};}
   else root={...root,state:'paused',lock_version:root.lock_version+1};
   return Response.json(root);});
 const activated=await controlPersonalMethod(client,{skill:root,revision},'activate');assert.ok(activated);
 assert.equal(methodStatus(activated.skill),'已启用');assert.equal(activated.skill.active_revision_id,activated.revision.id);assert.equal(activated.skill.lock_version,2);
 const paused=await controlPersonalMethod(client,activated,'pause');assert.ok(paused);assert.equal(methodStatus(paused.skill),'已暂停');assert.equal(paused.skill.lock_version,3);assert.equal(paused.revision.id,'r1');
});
test('平台提交冻结准确公开快照与CAS，不夹带私人来源或直接发布动作',async()=>{
 const root:MethodRoot={id:'platform1',state:'draft',lock_version:5,latest_revision_id:'r3',active_revision_id:null};
 const revision={...emptyMethod(),id:'r3',title:'平台方法',summary:'先核对型号',body_markdown:'检查接口与用途。',revision_number:3,content_sha256:'a'.repeat(64),source_refs:[{conversation_id:'private'}],created_by_user_id:'editor'} as MethodRevision;
 const before=structuredClone(revision),body=await platformSubmission({skill:root,revision},' 平台署名 ',' CC BY 4.0 ');
 assert.equal(body.expected_lock_version,5);assert.equal(body.revision_id,'r3');assert.equal(body.snapshot.schema_version,'skill-public-v1');assert.equal(body.snapshot.attribution,'平台署名');
 assert.deepEqual(body.snapshot.public_sources,[]);assert.equal(body.snapshot_sha256,await digest(body.snapshot));assert.equal(body.confirm_public_snapshot,true);
 assert.ok(!('source_refs' in body.snapshot));assert.ok(!('created_by_user_id' in body.snapshot));assert.ok(!('channel' in body));assert.ok(!('publish' in body));assert.deepEqual(revision,before);
 await assert.rejects(()=>platformSubmission({skill:root,revision},'','许可'),/署名/);
});
const schedule=():ScheduleForm=>({kind:'once',timezone:'Asia/Shanghai',date:new Date(Date.now()+86400000).toISOString(),time:'09:00',weekdays:[1],ends:new Date(Date.now()+86400000*30).toISOString()});
test('普通提醒不绑定虚假任务或模型授权，原输入不变',()=>{const s=schedule(),before=structuredClone(s);const c=reminderContent('检查安装空间','购买前核对机箱与显卡',s);assert.deepEqual(s,before);assert.equal(c.intent_kind,'reminder');assert.deepEqual(c.target,{mode:'no_target'});assert.equal(c.model_cost.lifetime_limit,'0');assert.equal(c.schedule.local_time,null);assert.deepEqual(c.schedule.weekdays,[]);});
test('拒绝无时区的绝对时刻与过期提醒',()=>{assert.throws(()=>reminderContent('提醒','内容',{...schedule(),date:'2030-12-01T09:00:00'}),/时区/);assert.throws(()=>reminderContent('提醒','内容',{...schedule(),date:'2020-01-01T09:00:00Z'}),/有效期/);});
test('每周调度保留IANA时区与排序后的ISO星期，不传once_at',()=>{const c=reminderContent('每周检查','核对接口',{...schedule(),kind:'weekly',weekdays:[7,2],timezone:'America/New_York'});assert.equal(c.schedule.once_at,null);assert.equal(c.schedule.local_time,'09:00:00');assert.equal(c.schedule.timezone,'America/New_York');assert.deepEqual(c.schedule.weekdays,[2,7]);});
test('网络响应未知时重试复用幂等键，成功后才允许新的显式请求',async()=>{const keys:string[]=[];let fail=true;const raw:Client={stream:async()=>{},image:async()=>new Blob(),content:async()=>'',request:async<T>(_p:string,o:RequestInit={})=>{keys.push(new Headers(o.headers).get('Idempotency-Key')??'');if(fail){fail=false;throw new TypeError('network');}return {} as T;}};const c=withPendingWrites(raw),write=(key:string)=>({method:'POST',headers:{'Idempotency-Key':key},body:'{"name":"计划"}'});await assert.rejects(c.request('/v1/automations',write('first')));await c.request('/v1/automations',write('second'));await c.request('/v1/automations',write('third'));assert.deepEqual(keys,['first','first','third']);});
test('不同内容或路径不会误命中未知写入，拒绝响应允许修正后重试',async()=>{const keys:string[]=[];const raw:Client={stream:async()=>{},image:async()=>new Blob(),content:async()=>'',request:async<T>(_p:string,o:RequestInit={})=>{keys.push(new Headers(o.headers).get('Idempotency-Key')??'');throw Object.assign(new Error('invalid'),{status:422});}};const c=withPendingWrites(raw);await assert.rejects(c.request('/v1/skills',{method:'POST',headers:{'Idempotency-Key':'a'},body:'{}'}));await assert.rejects(c.request('/v1/skills',{method:'POST',headers:{'Idempotency-Key':'b'},body:'{}'}));assert.deepEqual(keys,['a','b']);});

test('配置检查绑定准确目标且默认零模型权限，跟随模式不夹带固定版本',()=>{
 const selection={intent:'recheck' as const,conversationId:'c1',taskId:'t1',mode:'fixed_version' as const,requirementRevisionId:'req1',buildVersionId:'v1'};
 const fixed=automationContent('检查主机','核对安装条件',schedule(),selection);
 assert.equal(fixed.intent_kind,'recheck');assert.equal('conversation_id' in fixed&&fixed.conversation_id,'c1');
 assert.deepEqual(fixed.target,{mode:'fixed_version',requirement_revision_id:'req1',build_version_id:'v1'});
 assert.equal(fixed.model_cost.lifetime_limit,'0');assert.ok(!('authorization_id' in fixed.model_cost));
 const followed=automationContent('检查主机','整理候选',schedule(),{...selection,intent:'candidate_report',mode:'follow_latest_task'});
 assert.deepEqual(followed.target,{mode:'follow_latest_task'});
 assert.throws(()=>automationContent('检查','内容',schedule(),{...selection,taskId:''}),/任务/);
 assert.throws(()=>automationContent('检查','内容',schedule(),{...selection,buildVersionId:undefined}),/准确/);
});
test('编辑计划保留原目标、方法、费用及调度恢复策略，不隐式升级授权',()=>{
 const base={...reminderContent('原计划','原内容',schedule()),intent_kind:'recheck',conversation_id:'c1',task_id:'t1',target:{mode:'fixed_version',requirement_revision_id:'r1',build_version_id:'v1'},skill:{skill_id:'s1',revision_id:'sr1'},model_cost:{authorization_id:'closed',single_execution_limit:'1',period_limit:'2',lifetime_limit:'3'},schedule:{...reminderContent('原计划','原内容',schedule()).schedule,starts_at:'2025-01-01T00:00:00Z',misfire_policy:'skip',max_catchup_count:0}};
 const before=structuredClone(base),changed=automationContent('新名称','新内容',{...schedule(),kind:'weekly',weekdays:[3]}, {intent:'reminder',conversationId:'',taskId:'',mode:'fixed_version'},base);
 assert.deepEqual(changed.target,base.target);assert.deepEqual(changed.skill,base.skill);assert.deepEqual(changed.model_cost,base.model_cost);
 assert.equal(changed.schedule.starts_at,base.schedule.starts_at);assert.equal(changed.schedule.misfire_policy,'skip');assert.equal(changed.schedule.max_catchup_count,0);assert.deepEqual(base,before);
});
const preference:Preference={id:'p1',preference_id:'p1',revision_id:'r1',source_text:'Only quiet cooling',statement:'Prefer quiet cooling',source_language:'en',scope_kind:'domain',domain_key:'pc_tower',polarity:'like',strength:'required',state:'active',normalized_conditions:[{attribute:'noise_preference',operator:'eq',value:'quiet'}],target_categories:['Cooler'],applicability:{recipient:'other',usages:['office']},normalization_version:'preference-conditions-v1',exception_of_preference_id:'p0',exception_of_revision_id:'r0'};
test('偏好编辑保留复杂属性、用途对象、来源语言及具体配件范围',()=>{
 const before=structuredClone(preference),fact=preferenceFormFact(preference.source_text,'pc_tower','like','required','existing','other',['office'],preference);
 assert.deepEqual(fact.normalized_conditions,preference.normalized_conditions);assert.deepEqual(fact.target_categories,['Cooler']);assert.deepEqual(fact.applicability,{recipient:'other',usages:['office']});
 assert.equal(fact.source_language,'en');assert.equal(fact.statement,preference.statement);assert.equal(fact.exception_of_revision_id,'r0');assert.deepEqual(preference,before);
});
test('原话或领域改变时不能静默保留旧属性，必须显式重核',()=>{
 assert.throws(()=>preferenceFormFact('I like lighting','pc_tower','like','required','existing','self',[],preference),/重新选择/);
 assert.throws(()=>preferenceFormFact(preference.source_text,'headphones','like','required','existing','self',[],preference),/重新识别/);
 assert.throws(()=>preferenceFormFact('喜欢安静','pc_tower','like','required','','self',[],null),/可核对/);
 const fact=preferenceFormFact('耳机尽量安静','headphones','like','soft','quiet','self',[],null);assert.equal(fact.source_language,'und');assert.equal(fact.domain_key,'headphones');
});
