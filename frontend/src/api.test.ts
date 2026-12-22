import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createClient,json,parseEvent,ApiError,progressEventSequence,readConfig} from './api';

test('自动进入仅允许本机integration，生产与外部域名仍须登录',()=>{
 const original=Object.getOwnPropertyDescriptor(globalThis,'window');
 try{for(const [environment,hostname,expected] of [['integration','127.0.0.1','local'],['integration','localhost','local'],['production','127.0.0.1','bearer'],['integration','example.com','bearer']]){
  Object.defineProperty(globalThis,'window',{configurable:true,value:{ORIA_CONFIG:{authMode:'local',environment},location:{hostname}}});assert.equal(readConfig().authMode,expected);
 }}finally{if(original)Object.defineProperty(globalThis,'window',original);else Reflect.deleteProperty(globalThis,'window');}
});
test('本机无浏览器令牌时API/原文/图片/SSE不发送空Bearer干扰代理身份',async()=>{
 const seen:RequestInit[]=[];const id='12345678-1234-1234-1234-123456789abc';
 const client=createClient('/api',()=>'',async(u,o)=>{seen.push(o!);const path=String(u);if(path.includes('/stream'))return new Response('');if(path.includes('/media/'))return new Response('image',{headers:{'Content-Type':'image/png'}});if(path.endsWith('/content'))return new Response('原文',{headers:{'Content-Type':'text/plain'}});return Response.json({id});});
 await client.request('/v1/me');await client.content(`/v1/knowledge/${id}/content`);await client.image(`/v1/build-versions/${id}/products/${id}/media/${id}/content`);await client.stream('/v1/runs/run/stream',0,new AbortController().signal,()=>{});
 assert.equal(seen.length,4);for(const o of seen)assert.equal(new Headers(o.headers).has('Authorization'),false);
});

test('CUSTOM业务、模型活动与终态原因都沿同一SSE回调交付，不按工具事件名丢弃',async()=>{
 const frames=[{id:11,type:'CUSTOM',name:'business.activity',value:{activity_id:'candidate',summary:'正在检索CPU候选',state:'running'}},
  {id:12,type:'CUSTOM',name:'model.activity',value:{activity_id:'attempt:model-1',summary:'正在整理回答',public_note:'先核对接口。',state:'running'}},
  {id:13,type:'CUSTOM',name:'run.finished',value:{state:'failed',error:{code:'MODEL_GRANT_INVALID',public_message:'本次模型使用授权已到期或未开启，暂未生成回答。请重新开启后再试。'}}}];
 const body=frames.map(frame=>`id: ${frame.id}\nevent: run.event\ndata: ${JSON.stringify(frame)}\n\n`).join('');
 const client=createClient('/api',()=>'',async()=>new Response(body,{headers:{'Content-Type':'text/event-stream'}}));
 const delivered:Record<string,unknown>[]=[];await client.stream('/v1/runs/run/stream',0,new AbortController().signal,event=>delivered.push(event.data));
 assert.deepEqual(delivered.map(frame=>frame.name),['business.activity','model.activity','run.finished']);
 assert.equal((delivered[0].value as {summary:string}).summary,'正在检索CPU候选');
 assert.equal((delivered[1].value as {public_note:string}).public_note,'先核对接口。');
 assert.match(((delivered[2].value as {error:{public_message:string}}).error).public_message,/暂未生成回答/);
});
test('纯公开进度只推进本run读取序列，终态/快照/未知事件仍要求完整协调',()=>{
 for(const name of ['model.activity','business.activity','tool.started','tool.completed'])assert.equal(progressEventSequence({id:4,event:'run.event',data:{type:'CUSTOM',name}}),4);
 for(const name of ['run.finished','run.checkpoint','expert.activity','unknown'])assert.equal(progressEventSequence({id:4,event:'run.event',data:{type:'CUSTOM',name}}),null);
 assert.equal(progressEventSequence({id:0,event:'run.event',data:{type:'CUSTOM',name:'model.activity',sequence:6}}),6);
 assert.equal(progressEventSequence({id:4,event:'run.snapshot',data:{type:'CUSTOM',name:'model.activity'}}),null);
 assert.equal(progressEventSequence({id:0,event:'run.event',data:{type:'CUSTOM',name:'model.activity',sequence:'6'}}),null);
});
test('Bearer只放请求头，幂等身份与金额原样发送',async()=>{
 let seen:RequestInit|undefined,url='';const client=createClient('/api',()=> 'test-session',async(u,o)=>{url=String(u);seen=o;return Response.json({id:'one'});});
 await client.request('/v1/conversations',json('POST',{budget_minor:null},'same-key'));
 assert.equal(url,'/api/v1/conversations');assert.equal(new Headers(seen?.headers).get('Authorization'),'Bearer test-session');assert.equal(new Headers(seen?.headers).get('Idempotency-Key'),'same-key');assert.equal(JSON.parse(seen!.body as string).budget_minor,null);assert.ok(!url.includes('test-session'));
});
test('错误保留CAS原因与服务端状态，不伪装空结果',async()=>{
 const client=createClient('/api',()=>'',async()=>Response.json({error:{code:'VERSION_CONFLICT',message:'版本已更新',details:{revision:2}}},{status:409}));
 await assert.rejects(()=>client.request('/v1/conversations'),(e:unknown)=>e instanceof ApiError&&e.status===409&&e.code==='VERSION_CONFLICT'&&e.details.revision===2);
});
test('非本服务路径拒绝，避免向任意来源发送账户凭据',async()=>{
 const client=createClient('/api',()=>'',async()=>{throw new Error('不应发请求');});
 await assert.rejects(()=>client.request('https://invalid.example/'));
});

test('仅显式方法提炼等待完整分段处理，普通请求仍45秒且可手动取消',async()=>{
 const original=AbortSignal.timeout,seen:number[]=[];
 const controller=new AbortController();let requestSignal:AbortSignal|undefined;
 try{
  AbortSignal.timeout=(ms:number)=>{seen.push(ms);return new AbortController().signal;};
  const client=createClient('/api',()=>'',async(_u,options)=>{requestSignal=options?.signal??undefined;return Response.json({});});
  await client.request('/v1/skill-extractions',{...json('POST',{confirm_extract:true},'stable-key'),signal:controller.signal});
  controller.abort();assert.equal(requestSignal?.aborted,true);
  await client.request('/v1/skill-extractions');await client.request('/v1/conversations',json('POST',{}));
  assert.deepEqual(seen,[900000,45000,45000]);
 }finally{AbortSignal.timeout=original;}
});
test('SSE支持注释/多行数据/合法游标与损坏帧',()=>{
 assert.equal(parseEvent(': heartbeat'),null);assert.equal(parseEvent('data: invalid'),null);
 assert.deepEqual(parseEvent('id: 9\nevent: run.event\ndata: {"sequence":9,\ndata: "kind":"run.completed"}'),{id:9,event:'run.event',data:{sequence:9,kind:'run.completed'}});
});
test('SSE分块多字节中文及CRLF跨块不丢事件',async()=>{
 const enc=new TextEncoder(),parts=['id: 1\r','\nevent: run.event\r\ndata: {"phase":"核对"}\r','\n\r\n'];
 const stream=new ReadableStream<Uint8Array>({start(c){for(const p of parts)c.enqueue(enc.encode(p));c.close();}});
 const client=createClient('/api',()=>'',async()=>new Response(stream));const events:unknown[]=[];
 await client.stream('/v1/runs/test/stream',0,new AbortController().signal,e=>events.push(e));assert.equal(events.length,1);assert.equal((events[0] as {data:{phase:string}}).data.phase,'核对');
});
test('文本原件使用受控准确路径，原样显示并拒绝HTML和跨站地址',async()=>{
 let seen:RequestInit|undefined;const client=createClient('/api',()=> 'test-source',async(_u,o)=>{seen=o;return new Response('# 原文\n|容量|单位|',{headers:{'Content-Type':'text/markdown; charset=utf-8'}});});
 assert.equal(await client.content('/v1/evidence/exact-id/content'),'# 原文\n|容量|单位|');
 assert.equal(new Headers(seen?.headers).get('Authorization'),'Bearer test-source');
 await assert.rejects(()=>client.content('https://example.com/private'));
 const changed=createClient('/api',()=>'',async()=>new Response('<script>unsafe()</script>',{headers:{'Content-Type':'text/html'}}));
 await assert.rejects(()=>changed.content('/v1/evidence/exact-id/content'),/格式已变化/);
});
test('历史图片只发同源Bearer请求头，拒绝跨站、query、SVG及重定向',async()=>{
 const id='12345678-1234-1234-1234-123456789abc',path=`/v1/build-versions/${id}/products/${id}/media/${id}/content`;
 let url='',options:RequestInit|undefined;const client=createClient('/api',()=> 'private-test-token',async(u,o)=>{url=String(u);options=o;return new Response(new Uint8Array([137,80,78,71]),{headers:{'Content-Type':'image/png'}});});
 assert.equal((await client.image(path)).type,'image/png');assert.equal(url,'/api'+path);assert.ok(!url.includes('private-test-token'));assert.equal(new Headers(options?.headers).get('Authorization'),'Bearer private-test-token');assert.equal(options?.cache,'no-store');assert.equal(options?.redirect,'error');
 for(const bad of ['https://evil.test'+path,path+'?token=bad','/v1/media/'+id+'/content'])await assert.rejects(()=>client.image(bad),/不支持/);
 await assert.rejects(()=>createClient('https://evil.test',()=>'',async()=>{throw new Error('must not send');}).image(path),/不支持/);
 const svg=createClient('/api',()=>'',async()=>new Response('<svg/>',{headers:{'Content-Type':'image/svg+xml'}}));await assert.rejects(()=>svg.image(path),/不可展示/);
 const denied=createClient('/api',()=>'',async()=>new Response('',{status:404}));await assert.rejects(()=>denied.image(path),(e:unknown)=>e instanceof ApiError&&e.status===404);
});


test('路由POST流在最终回执前交付跨网络分片UTF8正文，不重复发送请求',async()=>{
 let push!:ReadableStreamDefaultController<Uint8Array>;const enc=new TextEncoder();let called=0;
 const client=createClient('/api',()=>'',async()=>{called++;return new Response(new ReadableStream<Uint8Array>({start(c){push=c;}}));});
 const events:string[]=[];let settled=false;
 const pending=client.postStream!<{state:string}>('/v1/conversations/c/turns/stream',json('POST',{client_message_id:'stable'},'stable'),e=>events.push(String(e.data.delta))).then(x=>{settled=true;return x;});
 await new Promise(resolve=>setTimeout(resolve,0));
 const bytes=enc.encode('event: routing.text.delta\ndata: {"delta":"你好","tentative":true}\n\n');
 push.enqueue(bytes.slice(0,bytes.length-6));push.enqueue(bytes.slice(bytes.length-6));
 await new Promise(resolve=>setTimeout(resolve,0));assert.deepEqual(events,['你好']);assert.equal(settled,false);
 push.enqueue(enc.encode('event: routing.result\ndata: {"state":"applied"}\n\n'));push.close();
 assert.equal((await pending).state,'applied');assert.equal(called,1);
});
test('路由流缺少最终回执时不能当作成功，也不自动重发付费请求',async()=>{
 let count=0;const client=createClient('/api',()=>'',async()=>{count++;return new Response('event: routing.text.delta\ndata: {"delta":"草稿","tentative":true}\n\n');});
 await assert.rejects(client.postStream!('/v1/conversations/c/turns/stream',json('POST',{},'key'),()=>{}),/中断/);assert.equal(count,1);
});
