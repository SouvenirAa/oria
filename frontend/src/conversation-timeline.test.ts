import {test} from 'node:test';
import assert from 'node:assert/strict';
import {conversationTimeline} from './conversation-timeline';
import type {Message,Result,Run} from './model';

const message=(id:string,sequence:number,role='user',run_id?:string)=>({id,sequence,role,run_id,body:{text:id},created_at:`2026-11-07T00:00:0${sequence}Z`}) as Message;
const run=(id:string,source:string,task='task')=>({id,source_message_id:source,task_id:task,state:'succeeded',result_ref:`version-${id}`,created_at:'2026-11-07T00:00:02Z'}) as Run;
const result=(id:string,runId:string,task='task')=>({id,task_id:task,build_version_id:`version-${runId}`,created_at:'2026-11-07T00:00:02Z'}) as Result;

test('结果先保存、回复后保存，仍在对应助手回复之下同轮展示',()=>{
 const rows=conversationTimeline([message('source',1),message('answer',3,'assistant','r1')],[result('card','r1')],[run('r1','source')]);
 assert.equal(rows.length,2);const turn=rows[1];assert.equal(turn.kind,'turn');if(turn.kind!=='turn')return;
 assert.deepEqual(turn.messages.map(x=>x.id),['answer']);assert.deepEqual(turn.results.map(x=>x.id),['card']);
});
test('并发任务、相同时间不能把另一个任务的结果挂错回复',()=>{
 const rows=conversationTimeline([message('a',1),message('b',2),message('reply-b',3,'assistant','b'),message('reply-a',4,'assistant','a')],
  [result('card-b','b','headphones'),result('card-a','a')],[run('a','a'),run('b','b','headphones')]);
 const turns=rows.filter(row=>row.kind==='turn');assert.equal(turns.length,2);
 assert.deepEqual(turns.map(row=>row.kind==='turn'?[row.run!.id,row.messages[0].id,row.results[0].id]:[]),[['a','reply-a','card-a'],['b','reply-b','card-b']]);
});
test('耗时任务完成不会越过后来用户消息，需求确认文字仍排在该轮结果之前',()=>{
 const messages=[message('source',1),message('acknowledged',2,'assistant'),message('later-user',3),message('late-answer',4,'assistant','r')];
 const initial=conversationTimeline(messages.slice(0,3),[],[{...run('r','source'),state:'running'}]);
 const complete=conversationTimeline(messages,[result('card','r')],[run('r','source')]);
 assert.deepEqual(initial.map(row=>row.key),['message:source','message:acknowledged','run:r','message:later-user']);
 assert.deepEqual(complete.map(row=>row.key),initial.map(row=>row.key));
});
test('执行中立即有独立稳定助手轮次，完成后沿同一run身份追加回复与卡片',()=>{
 const initial=conversationTimeline([message('source',1)],[],[{...run('r','source'),state:'running',result_ref:null}]);
 const complete=conversationTimeline([message('source',1),message('reply',2,'assistant','r')],[result('card','r')],[run('r','source')]);
 assert.equal(initial[1].key,complete[1].key);assert.equal(initial[1].kind,'turn');
});

test('结果先于run终态保存时按生成run归属，不产生独立助手卡片',()=>{
 const messages=[message('source',1)],card={...result('card','r'),run_id:'r'};
 const running={...run('r','source'),state:'running',result_ref:null};
 const pending=conversationTimeline(messages,[card],[running]);
 const complete=conversationTimeline([...messages,message('reply',2,'assistant','r')],[card],[run('r','source')]);
 assert.deepEqual(pending.map(row=>row.key),['message:source','run:r']);
 assert.deepEqual(complete.map(row=>row.key),pending.map(row=>row.key));
 for(const rows of [pending,complete]){
  assert.equal(rows.flatMap(row=>row.kind==='turn'?row.results:[]).length,1);
  const turn=rows[1];assert.equal(turn.kind,'turn');if(turn.kind==='turn')assert.equal(turn.results[0].id,'card');
 }
});

test('同任务历史版本与执行中结果分别绑定生成run，显式归属优先于终态引用',()=>{
 const cards=[{...result('old','old'),run_id:'old'},{...result('new','new'),run_id:'new'}];
 const rows=conversationTimeline([message('before',1),message('now',2)],cards,
  [{...run('old','before'),result_ref:'version-new'},{...run('new','now'),state:'running',result_ref:null}]);
 assert.deepEqual(rows.filter(row=>row.kind==='turn').map(row=>row.kind==='turn'?[row.run?.id,row.results.map(x=>x.id)]:[]),[['old',['old']],['new',['new']]]);
});

test('显式归属不明、跨任务或专家的结果不被其他公开运行按引用抢走',()=>{
 const cards=[{...result('unknown','r'),run_id:'missing'},
  {...result('expert-card','r'),run_id:'expert'},
  {...result('wrong-task','r','other'),run_id:'r'}];
 const rows=conversationTimeline([message('source',1)],cards,[run('r','source'),{...run('expert','source'),run_kind:'expert'}]);
 const publicTurn=rows.find(row=>row.kind==='turn'&&row.run?.id==='r');
 assert.ok(publicTurn?.kind==='turn');assert.deepEqual(publicTurn.results,[]);
 assert.deepEqual(rows.filter(row=>row.kind==='turn'&&!row.run).flatMap(row=>row.kind==='turn'?row.results.map(x=>x.id):[]).sort(),cards.map(x=>x.id).sort());
});
test('没有准确关联的旧结果单独保留，不按时间或同品类猜测归属；子执行不重复显示',()=>{
 const rows=conversationTimeline([message('source',1),message('unrelated',2,'assistant'),message('child-answer',3,'assistant','child')],
  [result('orphan','other')],[{...run('child','source'),parent_run_id:'parent',run_kind:'expert'}]);
 assert.equal(rows.filter(row=>row.kind==='turn').length,1);assert.ok(rows.some(row=>row.key==='result:orphan'));
 assert.ok(!rows.some(row=>row.kind==='message'&&row.message.id==='child-answer'));
});

for(const continuation of ['handoff','clarification'])test(`${continuation}子执行仍是主控，最终回复和结果保留在准确源轮次`,()=>{
 const source=message('source',1),answer=message('answer',3,'assistant','child');
 const rows=conversationTimeline([source,message('ack',2,'assistant'),answer],[result('card','child')],
  [{...run('parent','source'),state:'superseded',result_ref:null,run_kind:'coordinator'},
   {...run('child','source'),parent_run_id:'parent',run_kind:'coordinator'}]);
 const child=rows.find(row=>row.kind==='turn'&&row.run?.id==='child');
 assert.ok(child&&child.kind==='turn');assert.deepEqual(child.messages.map(message=>message.id),['answer']);assert.deepEqual(child.results.map(result=>result.id),['card']);
 assert.ok(rows.some(row=>row.kind==='turn'&&row.run?.id==='parent'),'旧执行记录仍保留');
 assert.deepEqual(rows.map(row=>row.key),['message:source','message:ack','run:parent','run:child']);
});

test('运行未提供种类时不能仅凭parent_run_id吞掉公开回复',()=>{
 const rows=conversationTimeline([message('source',1),message('answer',2,'assistant','child')],[result('card','child')],[{...run('child','source'),parent_run_id:'parent'}]);
 assert.equal(rows[1].kind,'turn');if(rows[1].kind==='turn')assert.equal(rows[1].messages[0].id,'answer');
});

test('旧路由固定回执归入准确原轮次一次，普通同文回答仍保留',()=>{
 const receipt={...message('receipt',2,'assistant'),client_message_id:'route:source',body:{text:'已记录本次需求。',routing_decision_id:'decision'}};
 const ordinary={...message('ordinary',3,'assistant'),body:{text:'已记录本次需求。'}};
 const rows=conversationTimeline([message('source',1),receipt,ordinary],[],[
  {...run('parent','source'),state:'cancelled',result_ref:null},
  {...run('child','source'),parent_run_id:'parent',result_ref:null}]);
 assert.equal(rows.some(row=>row.key==='message:receipt'),false);
 assert.equal(rows.some(row=>row.key==='message:ordinary'),true);
 assert.equal(rows.flatMap(row=>row.kind==='turn'?row.receipts??[]:[]).length,1);
});
