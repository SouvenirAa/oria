import {test} from 'node:test';
import assert from 'node:assert/strict';
import {Bookmarks,readBookmarks} from './bookmarks';
import {ApiError,type Client} from './api';

function deferred<T>(){let resolve!:(value:T)=>void,reject!:(error:unknown)=>void;const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};}
const client=(request:Client['request'])=>({request} as Client);

test('收藏分页读取全部准确版本，不能只以第一页推断未保存',async()=>{
 const c=client(async<T>(path:string)=>{const offset=Number(path.split('offset=')[1]);return {items:Array.from({length:offset?1:100},(_,i)=>({id:`saved-${offset+i}`,result_id:`version-${offset+i}`})),total:101} as T;});
 const data=await readBookmarks(c);assert.equal(data.total,101);assert.equal(Object.keys(data.items).length,101);assert.equal(data.items['version-100'].id,'saved-100');
});

test('请求中不伪装成功，连击只发一次，服务端成功后准确版本及总数立即协调',async()=>{
 const receipt=deferred<{id:string;result_id:string}>();let posts=0,saved=false;
 const c=client(async<T>(_path:string,options?:RequestInit)=>{if(options?.method==='POST'){posts++;const value=await receipt.promise;saved=true;return value as T;}
  return {items:saved?[{id:'saved',result_id:'result-v1'}]:[],total:saved?1:0} as T;});
 const store=new Bookmarks(c);await store.refresh();const a=store.save('result-v1'),b=store.save('result-v1');
 assert.equal(a,b);assert.equal(posts,1);assert.equal(store.snapshot().items['result-v1'],undefined);assert.deepEqual(store.snapshot().saving,['result-v1']);
 receipt.resolve({id:'saved',result_id:'result-v1'});await a;
 assert.equal(store.snapshot().items['result-v1'].id,'saved');assert.equal(store.snapshot().items['result-v2'],undefined);assert.equal(store.snapshot().total,1);
 await store.save('result-v1');assert.equal(posts,1);assert.deepEqual(store.snapshot().saving,[]);
});

test('保存失败保持未收藏且提供真实错误，不把失败当成功',async()=>{
 const c=client(async<T>(_path:string,options?:RequestInit)=>{if(options?.method==='POST')throw new ApiError(403,'DENIED','当前没有保存权限');return {items:[],total:0} as T;});
 const store=new Bookmarks(c);await store.refresh();await assert.rejects(store.save('result'),/没有保存权限/);
 assert.equal(store.snapshot().items.result,undefined);assert.equal(store.snapshot().total,0);assert.deepEqual(store.snapshot().saving,[]);assert.match(store.snapshot().error,/没有保存权限/);
});

test('迟到的旧读取不能覆盖已收到服务器成功回执的收藏状态',async()=>{
 const stale=deferred<{items:never[];total:number}>();let reads=0;
 const c=client(async<T>(_path:string,options?:RequestInit)=>{if(options?.method==='POST')return {id:'saved',result_id:'result'} as T;
  if(reads++===0)return await stale.promise as T;return {items:[{id:'saved',result_id:'result'}],total:1} as T;});
 const store=new Bookmarks(c);const read=store.refresh();await store.save('result');stale.resolve({items:[],total:0});await read;
 assert.equal(store.snapshot().items.result.id,'saved');assert.equal(store.snapshot().total,1);
});

test('服务器已确认保存但后续刷新失败时仍保留回执，不声称原保存失败',async()=>{
 const c=client(async<T>(_path:string,options?:RequestInit)=>{if(options?.method==='POST')return {id:'saved',result_id:'result'} as T;throw new TypeError('网络暂不可用');});
 const store=new Bookmarks(c);await store.save('result');assert.equal(store.snapshot().items.result.id,'saved');assert.match(store.snapshot().error,/网络暂不可用/);
});

test('移除收藏后重新读取会同时清除卡片和面板使用的状态',async()=>{
 let saved=true;const c=client(async<T>()=>({items:saved?[{id:'saved',result_id:'result'}]:[],total:saved?1:0}) as T);
 const store=new Bookmarks(c);await store.refresh();assert.ok(store.snapshot().items.result);saved=false;await store.refresh();assert.equal(store.snapshot().items.result,undefined);assert.equal(store.snapshot().total,0);
});

test('保存回执丢失后重试沿原幂等身份，不重复新增收藏',async()=>{
 const keys:string[]=[];let saved=false,lost=true,created=0;
 const c=client(async<T>(_path:string,options?:RequestInit)=>{if(options?.method==='POST'){
  keys.push(new Headers(options.headers).get('Idempotency-Key')!);if(!saved){saved=true;created++;}
  if(lost){lost=false;throw new TypeError('回执丢失');}return {id:'saved',result_id:'result'} as T;
 }return {items:saved?[{id:'saved',result_id:'result'}]:[],total:saved?1:0} as T;});
 const store=new Bookmarks(c);await store.refresh();await assert.rejects(store.save('result'),/回执丢失/);await store.save('result');
 assert.equal(keys[0],keys[1]);assert.equal(created,1);assert.equal(store.snapshot().total,1);assert.ok(store.snapshot().items.result);
});

test('取消收藏等待服务端确认，连击只发一次，取消后可重新保存再取消',async()=>{
 const receipt=deferred<void>();let saved=true,deletes=0,posts=0;const keys:string[]=[];
 const c=client(async<T>(_path:string,options?:RequestInit)=>{
  if(options?.method==='DELETE'){keys.push(new Headers(options.headers).get('Idempotency-Key')!);deletes++;if(deletes===1)await receipt.promise;saved=false;return undefined as T;}
  if(options?.method==='POST'){posts++;saved=true;return {id:'saved',result_id:'result'} as T;}
  return {items:saved?[{id:'saved',result_id:'result'}]:[],total:saved?1:0} as T;
 });
 const store=new Bookmarks(c);await store.refresh();const a=store.remove('result'),b=store.remove('result');assert.equal(a,b);assert.ok(store.snapshot().items.result);assert.equal(deletes,1);
 receipt.resolve();await a;assert.equal(store.snapshot().items.result,undefined);assert.equal(store.snapshot().total,0);
 await store.save('result');await store.remove('result');assert.equal(posts,1);assert.equal(deletes,2);assert.notEqual(keys[0],keys[1]);
});
test('取消收藏失败不伪装取消，重试复用原身份且旧读取不能复活收藏',async()=>{
 let saved=true,lost=true;const keys:string[]=[];
 const c=client(async<T>(_path:string,options?:RequestInit)=>{
  if(options?.method==='DELETE'){keys.push(new Headers(options.headers).get('Idempotency-Key')!);saved=false;if(lost){lost=false;throw new TypeError('回执丢失');}return undefined as T;}
  return {items:saved?[{id:'saved',result_id:'result'}]:[],total:saved?1:0} as T;
 });
 const store=new Bookmarks(c);await store.refresh();await assert.rejects(store.remove('result'),/回执丢失/);assert.ok(store.snapshot().items.result);
 await store.remove('result');assert.equal(keys[0],keys[1]);assert.equal(store.snapshot().total,0);assert.equal(store.snapshot().items.result,undefined);
});
