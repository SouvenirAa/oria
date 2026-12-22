import {ApiError,type Client} from './api';
import {mutate} from './mutations';
import type {BuildItem,Message,Result,Run,TaskState} from './model';

export async function answerQuestion(client:Client,run:Run,question:{id:string;reason:string},answer:unknown,readable:string){
 return mutate(client,`answer:${run.id}:${question.id}`,{answer,readable},async op=>{
  const detail=await op.read('run',()=>client.request<{conversation_id:string}>(`/v1/runs/${run.id}`));
  const message=await op.write<Message>('message',`/v1/conversations/${detail.conversation_id}/messages`,{text:`${question.reason}\n我的选择：${readable}`,client_message_id:op.key});
  return op.write('answer',`/v1/runs/${run.id}/clarifications/${question.id}/answer`,{expected_requirement_revision_id:run.requirement_revision_id,source_message_id:message.id,answer:{value:answer}});
 });
}
export interface ResultActionContext {result_id:string;expected_requirement_revision_id:string;expected_build_version_id:string;slot_key:string;}
export function isPartLocked(revision:TaskState['revision'],item:BuildItem){
 const payload=revision?.payload;
 return (Array.isArray(payload?.locked_items)&&(payload.locked_items as string[]).includes(item.product_id))||
  (Array.isArray(payload?.owned_items)&&(payload.owned_items as {product_id?:string;locked?:boolean}[]).some(owned=>owned.product_id===item.product_id&&owned.locked===true));
}
export async function resultActionContext(client:Client,result:Result,item:BuildItem):Promise<ResultActionContext>{
 if(!result.detail)throw new Error('缺少准确配置版本');
 const state=await client.request<TaskState>(`/v1/tasks/${result.task_id}/state`);
 if(!state.revision)throw new ApiError(422,'REQUIREMENT_MISSING','当前任务还没有可修改需求');
 return {result_id:result.id,expected_requirement_revision_id:state.revision.id,expected_build_version_id:result.detail.id,slot_key:item.slot_key};
}
export function toggleLock(client:Client,result:Result,item:BuildItem){
 return mutate(client,`lock:${result.task_id}:${item.product_id}`,{result:result.id,product:item.product_id},async op=>{
  const base=await op.read('task',()=>client.request<TaskState>(`/v1/tasks/${result.task_id}/state`));
  if(!result.detail)throw new Error('缺少准确配置版本');
  if(!base.revision)throw new ApiError(422,'REQUIREMENT_MISSING','当前任务还没有可修改需求');
  const locked=isPartLocked(base.revision,item);
  const context:ResultActionContext={result_id:result.id,expected_requirement_revision_id:base.revision.id,expected_build_version_id:result.detail.id,slot_key:item.slot_key};
  return op.write('lock',`/v1/tasks/${result.task_id}/result-actions`,{...context,operation:locked?'unlock':'lock'});
 });
}
export function replacePart(client:Client,result:Result,item:BuildItem){
 return mutate(client,`replace:${result.task_id}:${item.slot_key}`,{result:result.id,slot:item.slot_key},async op=>{
  if(!result.detail)throw new Error('缺少准确配置版本');
  const context=await op.read('context',()=>resultActionContext(client,result,item));
  return op.write('replace',`/v1/tasks/${result.task_id}/result-actions`,{...context,operation:'replace_assistant'});
 });
}
export function continueCommand(client:Client,cid:string,run:Run,state:TaskState){
 return mutate(client,`continue:${run.id}`,{cid,run:run.id},async op=>{
  const revision=await op.read('revision',async()=>state.revision!.id);
  const message=await op.write<Message>('message',`/v1/conversations/${cid}/messages`,{client_message_id:op.key,text:'从之前中断的地方继续'});
  return op.write('continue',`/v1/conversations/${cid}/continue`,{task_id:run.task_id,from_run_id:run.id,source_message_id:message.id,expected_requirement_revision_id:revision});
 });
}
export function reviseBudget(client:Client,cid:string,taskId:string,revision:NonNullable<TaskState['revision']>,budget:number|null,text:string){
 return mutate(client,`requirement:${taskId}`,{budget,text},async op=>{
  const binding=await op.read('binding',async()=>revision);
  const message=await op.write<Message>('message',`/v1/conversations/${cid}/messages`,{client_message_id:op.key,text});
  return op.write('revision',`/v1/tasks/${taskId}/requirement-revisions`,{source_message_id:message.id,expected_requirement_revision_id:binding.id,draft:{...binding.payload,budget_minor:budget}});
 });
}
