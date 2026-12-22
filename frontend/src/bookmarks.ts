import type {Client} from './api';
import {mutate} from './mutations';

export interface SavedResultRef {id:string;result_id:string;}
export interface BookmarkState {items:Record<string,SavedResultRef>;total:number|null;saving:string[];error:string;}
export async function readBookmarks(client:Client){
 const items:Record<string,SavedResultRef>={};let offset=0,total=0;
 do{const page=await client.request<{items:SavedResultRef[];total:number}>(`/v1/saved-results?limit=100&offset=${offset}`);
  total=page.total;for(const item of page.items)items[item.result_id]=item;
  offset+=page.items.length;if(!page.items.length&&offset<total)throw new Error('保存状态尚未读完整，请重新读取');
 }while(offset<total);
 return {items,total};
}
// Shared by conversation cards and the open result, with server receipts as authority.
export class Bookmarks {
 private value:BookmarkState={items:{},total:null,saving:[],error:''};
 private listeners=new Set<()=>void>();private inflight=new Map<string,Promise<void>>();private generation=0;
 constructor(private client:Client){}
 snapshot=()=>this.value;
 subscribe=(listener:()=>void)=>{this.listeners.add(listener);return()=>{this.listeners.delete(listener);};};
 private publish(change:Partial<BookmarkState>){this.value={...this.value,...change};this.listeners.forEach(listener=>listener());}
 refresh=async()=>{const generation=++this.generation;try{const saved=await readBookmarks(this.client);if(generation===this.generation)this.publish({...saved,error:''});}
  catch(error){if(generation===this.generation)this.publish({error:error instanceof Error?error.message:'保存状态暂不可用'});}};
 save=(resultId:string):Promise<void>=>{
  if(this.value.items[resultId])return Promise.resolve();const active=this.inflight.get(resultId);if(active)return active;
  this.publish({saving:[...this.value.saving,resultId],error:''});
  const work=(async()=>{try{const receipt=await mutate(this.client,`save-result:${resultId}`,{result_id:resultId},op=>op.write<SavedResultRef>('save','/v1/saved-results',{result_id:resultId}));
   ++this.generation;const existed=!!this.value.items[resultId];this.publish({items:{...this.value.items,[resultId]:receipt},total:this.value.total==null?null:this.value.total+(existed?0:1)});
   await this.refresh();
  }catch(error){this.publish({error:error instanceof Error?error.message:'保存暂未完成'});throw error;}
  finally{this.inflight.delete(resultId);this.publish({saving:this.value.saving.filter(id=>id!==resultId)});}})();
  this.inflight.set(resultId,work);return work;
 };
 remove=(resultId:string):Promise<void>=>{
  const active=this.inflight.get(resultId);if(active)return active;
  const saved=this.value.items[resultId];if(!saved)return Promise.resolve();
  this.publish({saving:[...this.value.saving,resultId],error:''});
  const work=(async()=>{try{
   await mutate(this.client,`remove-result:${saved.id}`,{saved_id:saved.id},op=>op.write('remove',`/v1/saved-results/${saved.id}`,undefined,'DELETE'));
   ++this.generation;const items={...this.value.items};delete items[resultId];
   this.publish({items,total:this.value.total==null?null:Math.max(0,this.value.total-1)});
   await this.refresh();
  }catch(error){this.publish({error:error instanceof Error?error.message:'取消收藏暂未完成'});throw error;}
  finally{this.inflight.delete(resultId);this.publish({saving:this.value.saving.filter(id=>id!==resultId)});}})();
  this.inflight.set(resultId,work);return work;
 };
}
