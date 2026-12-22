import {ApiError,json,newKey,type Client,type StreamEvent} from './api';

type StorageLike=Pick<Storage,'getItem'|'setItem'|'removeItem'>;
type Slot={done:boolean;value?:unknown;path?:string;options?:RequestInit};
interface Pending {signature:string;key:string;slots:Record<string,Slot>;}
export interface Mutation {key:string;read<T>(name:string,load:()=>Promise<T>):Promise<T>;write<T>(name:string,path:string,body:unknown,method?:string,onEvent?:(event:StreamEvent)=>void):Promise<T>;}

/** One user command can span several writes. Preserve its bindings and receipts together. */
export class MutationJournal {
 private records:Record<string,Pending>={};
 private running=new Map<string,Promise<unknown>>();
 constructor(private storage?:StorageLike,private storageKey=''){
  try{const saved=JSON.parse(storage?.getItem(storageKey)??'null');if(saved?.version===1)this.records=saved.records??{};}catch{/* A damaged draft is not authority. */}
 }
 private save(){this.storage?.setItem(this.storageKey,JSON.stringify({version:1,records:this.records}));}
 async run<T>(client:Client,scope:string,input:unknown,work:(operation:Mutation)=>Promise<T>):Promise<T>{
  const signature=JSON.stringify(input),previous=this.records[scope];
  if(previous&&previous.signature!==signature)throw new Error('上一操作的结果还未确认，请先按原内容重试，再提交修改。');
  const active=this.running.get(scope);if(active)return active as Promise<T>;
  const record=previous??{signature,key:newKey(),slots:{}};this.records[scope]=record;this.save();
  const operation:Mutation={key:record.key,
   read:async<T>(name:string,load:()=>Promise<T>)=>{const slot=record.slots[name];if(slot?.done)return slot.value as T;
    const value=await load();record.slots[name]={done:true,value};this.save();return value;},
   write:async<T>(name:string,path:string,body:unknown,method='POST',onEvent?:(event:StreamEvent)=>void)=>{
    let slot=record.slots[name];if(slot?.done)return slot.value as T;
    // Save the exact request BEFORE sending; retries must not rebind current revisions.
    if(!slot){const turn=method==='POST'&&(/^\/v1\/conversations\/[^/]+\/turns$/.test(path)||/^\/v1\/tasks\/[^/]+\/result-commands$/.test(path));
     const messageKey=turn&&(body as {client_message_id?:unknown})?.client_message_id;
     if(turn&&(typeof messageKey!=='string'||!messageKey))throw new Error('本条消息缺少有效标识，请重新发送。');
     slot={done:false,path,options:json(method,body,turn?messageKey as string:`${record.key}.${name}`)};record.slots[name]=slot;this.save();}
    const value=onEvent&&client.postStream?await client.postStream<T>(slot.path!+'/stream',slot.options!,onEvent):await client.request<T>(slot.path!,slot.options);slot.done=true;slot.value=value;this.save();return value;}
  };
  const promise=(async()=>{try{const value=await work(operation);delete this.records[scope];this.save();return value;}
   catch(error){const definitive=error instanceof ApiError&&error.status>=400&&error.status<500&&![408,429].includes(error.status);
    if(definitive||!Object.values(record.slots).some(s=>s.path)){delete this.records[scope];this.save();}throw error;}
   finally{this.running.delete(scope);}})();
  this.running.set(scope,promise);return promise;
 }
}
const journals=new WeakMap<Client,MutationJournal>();
export function withMutationJournal(client:Client,userId:string,storage:StorageLike):Client {
 const scoped={...client};journals.set(scoped,new MutationJournal(storage,`oria.frontend.commands.${userId}`));return scoped;
}
export function mutate<T>(client:Client,scope:string,input:unknown,work:(operation:Mutation)=>Promise<T>):Promise<T>{
 let journal=journals.get(client);if(!journal){journal=new MutationJournal();journals.set(client,journal);}return journal.run(client,scope,input,work);
}
