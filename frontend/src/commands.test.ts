import {test} from 'node:test';
import assert from 'node:assert/strict';
import {ApiError,type Client} from './api';
import {withMutationJournal,MutationJournal,mutate} from './mutations';
import {answerQuestion,toggleLock,replacePart,continueCommand,reviseBudget,isPartLocked} from './commands';
import type {BuildItem,Result,Run,TaskState} from './model';

class MemoryStorage {
 private values=new Map<string,string>();
 getItem(key:string){return this.values.get(key)??null;}
 setItem(key:string,value:string){this.values.set(key,value);}
 removeItem(key:string){this.values.delete(key);}
}
const item:BuildItem={id:'item',product_id:'product',slot_key:'gpu',category:'显卡',fact_snapshot:{product_name:'显卡样本'},purchase_quantity:1,installed_quantity:1,locked:false,acquisition:'new',unit_price_minor:10000,purchase_cost_minor:10000};
const result={id:'result',task_id:'task',conversation_id:'conversation',detail:{id:'version',build_id:'build'}} as Result;
const state={revision:{id:'revision-1',payload:{locked_items:[],budget_minor:800000}}} as unknown as TaskState;
const run={id:'run',task_id:'task',requirement_revision_id:'revision-1'} as Run;

test('统一入口turns的header与源消息同键，丢响应后保留同一请求',async()=>{
 const storage=new MemoryStorage(),seen:{key:string;body:unknown}[]=[];let lost=false;
 const client={request:async(_path:string,options:RequestInit)=>{
  const body=JSON.parse(String(options.body)),key=new Headers(options.headers).get('Idempotency-Key')!;
  assert.equal(key,body.client_message_id,'real /turns contract');seen.push({key,body});
  if(!lost){lost=true;throw new TypeError('response lost');}return {state:'applied'};
 }} as Client;
 const send=(c:Client)=>mutate(c,'source-message',{text:'配主机'},op=>op.write('route','/v1/conversations/conversation/turns',
  {client_message_id:'source-message',text:'配主机',expected_focus_version:0}));
 await assert.rejects(send(withMutationJournal(client,'user',storage)),/response lost/);
 await send(withMutationJournal(client,'user',storage));
 assert.equal(seen.length,2);assert.deepEqual(seen[0],seen[1]);
});
function server(dropPath:string){
 const receipts=new Map<string,unknown>(),effects:Record<string,number>={},requests:{path:string;key:string;body:unknown}[]=[];
 let lost=false,revision='revision-1';
 const client:Client={image:async()=>new Blob(),content:async()=>'',stream:async()=>{},request:async<T>(path:string,options?:RequestInit)=>{
  if(!options?.method){if(path==='/v1/runs/run')return {conversation_id:'conversation'} as T;
   if(path.includes('/state'))return {...state,revision:{...state.revision,id:revision}} as T;
   return {focus_version:0} as T;}
  const key=new Headers(options.headers).get('Idempotency-Key')??'',body=JSON.parse(String(options.body));requests.push({path,key,body});
  assert.ok(key,'every stage carries a durable idempotency identity');
  if(receipts.has(key))return receipts.get(key) as T;
  effects[path]=(effects[path]??0)+1;
  const value=(path.endsWith('/turns')||path.endsWith('/result-commands'))?{state:'applied',source_message_id:'message',questions:[]}:path.endsWith('/messages')?{id:'message'}:{id:'accepted'};
  receipts.set(key,value);
  if(path===dropPath&&!lost){lost=true;revision='revision-2';throw new TypeError('response lost after durable commit');}
  return value as T;
 }};
 return {client,effects,requests};
}
for(const [name,path,command] of [
 ['澄清','/v1/runs/run/clarifications/question/answer',(c:Client)=>answerQuestion(c,run,{id:'question',reason:'预算是多少'},800000,'8000元')],
 ['锁定','/v1/tasks/task/result-actions',(c:Client)=>toggleLock(c,result,item)],
 ['换件','/v1/tasks/task/result-actions',(c:Client)=>replacePart(c,result,item)],
 ['继续','/v1/conversations/conversation/continue',(c:Client)=>continueCommand(c,'conversation',run,state)],
 ['预算','/v1/tasks/task/requirement-revisions',(c:Client)=>reviseBudget(c,'conversation','task',state.revision!,900000,'预算改为9000元')],
] as const){test(`${name}在服务端已提交但响应丢失后，重载仍复用原绑定与各阶段回执`,async()=>{
 const s=server(path),storage=new MemoryStorage();
 await assert.rejects(command(withMutationJournal(s.client,'user',storage)),/response lost/);
 const first=s.requests.find(r=>r.path===path)!;
 await command(withMutationJournal(s.client,'user',storage));
 const matching=s.requests.filter(r=>r.path===path);assert.equal(matching.length,2);
 assert.equal(matching[1].key,first.key);assert.deepEqual(matching[1].body,first.body);
 assert.equal((matching[1].body as {expected_requirement_revision_id?:string}).expected_requirement_revision_id,'revision-1');
 for(const count of Object.values(s.effects))assert.equal(count,1);
 assert.equal(JSON.stringify(storage.getItem('oria.frontend.commands.user')).includes('Bearer'),false);
 });}
test('429保留原请求，409不自动覆盖新版本，后续显式操作获得新身份',async()=>{
 const seen:string[]=[],journal=new MutationJournal();let failure=429;
 const client={request:async(_p:string,o:RequestInit)=>{seen.push(new Headers(o.headers).get('Idempotency-Key')!);if(failure)throw new ApiError(failure,'LIMIT','retry');return {ok:true};}} as Client;
 const send=()=>journal.run(client,'scope',{amount:1},op=>op.write('submit','/v1/demo',{amount:1,revision:'old'}));
 await assert.rejects(send());await assert.rejects(send());assert.equal(seen[0],seen[1]);
 failure=409;await assert.rejects(send());assert.equal(seen[0],seen[2]);
 failure=0;await send();assert.notEqual(seen[2],seen[3]);
});
test('多阶段操作失联后拒绝悄悄改变原输入，连续点击只发送一次',async()=>{
 const journal=new MutationJournal();let release!:()=>void,calls=0;
 const gate=new Promise<void>(resolve=>{release=resolve;});
 const client={request:async()=>{calls++;await gate;return {ok:true};}} as unknown as Client;
 const work=()=>journal.run(client,'scope',{amount:1},op=>op.write('submit','/v1/demo',{amount:1}));
 const a=work(),b=work();await assert.rejects(journal.run(client,'scope',{amount:2},async()=>{}),/原内容重试/);
 release();await Promise.all([a,b]);assert.equal(calls,1);
});

test('助手换件由结构化入口记录请求并绑定任务、槽位和版本，不再次自然语言路由',async()=>{
 const s=server('unused');await replacePart(s.client,result,item);
 assert.equal(s.requests.length,1);
 assert.equal(s.requests[0].path,'/v1/tasks/task/result-actions');
 assert.deepEqual(s.requests[0].body,{result_id:'result',expected_requirement_revision_id:'revision-1',expected_build_version_id:'version',slot_key:'gpu',operation:'replace_assistant'});
});
test('锁定和解锁只调用结构事务，当前权威需求决定切换方向',async()=>{
 for(const locked of [false,true]){
  const s=server('unused'),base=s.client.request;
  s.client.request=async<T>(path:string,options?:RequestInit)=>!options?.method&&path.endsWith('/state')?{...state,revision:{...state.revision,payload:{locked_items:locked?['product']:[]}}} as T:base<T>(path,options);
  await toggleLock(s.client,result,item);assert.equal(s.requests.length,1);
  assert.equal((s.requests[0].body as {operation:string}).operation,locked?'unlock':'lock');
  assert.equal(s.requests[0].path,'/v1/tasks/task/result-actions');
 }
});
test('已有件的locked要求同样约束当前按钮状态，不依赖历史build锁态',()=>{
 assert.equal(isPartLocked({id:'revision',budget_minor:null,payload:{owned_items:[{product_id:'product',locked:true}]}},item),true);
 assert.equal(isPartLocked({id:'revision',budget_minor:null,payload:{locked_items:[],owned_items:[{product_id:'other',locked:true}]}},{...item,locked:true}),false);
});


test('流式回执丢失后重建journal，仍按原turn身份及原正文恢复',async()=>{
 const storage=new MemoryStorage(),seen:{path:string;key:string;body:string}[]=[];let lost=true;
 const client={postStream:async(path:string,options:RequestInit,onEvent:(e:{id:number;event:string;data:Record<string,unknown>})=>void)=>{
  seen.push({path,key:new Headers(options.headers).get('Idempotency-Key')!,body:String(options.body)});
  onEvent({id:0,event:'routing.text.delta',data:{delta:'草稿',tentative:true}});
  if(lost){lost=false;throw new ApiError(503,'STREAM_INTERRUPTED','断线');}return {state:'applied'};
 },request:async()=>{throw new Error('不应走普通请求');}} as unknown as Client;
 const input={client_message_id:'stable-user-message',text:'你好'},events:string[]=[];
 const execute=(journal:MutationJournal)=>journal.run(client,'turn',input,op=>op.write('route','/v1/conversations/c/turns',input,'POST',e=>events.push(String(e.data.delta))));
 await assert.rejects(execute(new MutationJournal(storage,'stream-journal')),/断线/);
 assert.deepEqual(await execute(new MutationJournal(storage,'stream-journal')),{state:'applied'});
 assert.equal(seen.length,2);assert.deepEqual(seen[0],seen[1]);assert.equal(seen[0].path,'/v1/conversations/c/turns/stream');assert.equal(seen[0].key,input.client_message_id);
});
