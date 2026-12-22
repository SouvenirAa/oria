export interface Conversation {id:string;title:string|null;title_revision:number;focus_version:number;focused_task_id:string|null;created_at:string;last_message_at?:string;}
export interface Message {id:string;role:string;sequence:number;body:{text?:string;[key:string]:unknown};created_at:string;run_id?:string|null;client_message_id?:string|null;}
export interface Task {id:string;title:string;domain_key:string;capability:string;requirement_id:string|null;current_result_id:string|null;state:string;}
export interface TaskState {task:Task;requirement:{id:string;current_revision_id:string}|null;revision:{id:string;budget_minor:number|null;payload:Record<string,unknown>}|null;result:Result|null;}
export interface Result {id:string;task_id:string;run_id?:string|null;conversation_id:string;title:string;build_version_id:string|null;result_type:string;purchase_total_minor:number|null;currency:string;pricing_mode:string;completeness:string;created_at:string;version_number?:number;item_count?:number;confirmation_items?:string[];budget_notice?:string;detail?:BuildVersion;}
export interface BuildItem {id:string;slot_key:string;category:string;product_id:string;purchase_quantity:number;installed_quantity:number;locked:boolean;acquisition:string;unit_price_minor:number|null;purchase_cost_minor:number|null;fact_snapshot:Record<string,unknown>;}
export interface BuildVersion {id:string;build_id:string;version_number:number;requirement_revision_id:string;new_purchase_total_minor:number|null;pricing_mode:string;currency:string;result_summary:Record<string,unknown>;items:BuildItem[];evaluations:Record<string,unknown>[];}
export interface Run {live_text?:string;live_message_id?:string;live_sequence?:number; id:string;run_kind?:string;task_id?:string;state:string;phase?:string;scheduler_status?:string;queue_wait_ms?:number;queued_since?:string|null;next_retry_at?:string|null;next_sequence?:number;allowed_next_actions?:string[];source_message_id?:string|null;result_ref?:string|null;parent_run_id?:string|null;requirement_revision_id:string;created_at:string;operation_id:string;error?:{code?:string;message?:string;public_message?:string}|null;}
export interface User {id:string;display_name?:string;roles?:string[];}
export const domainName:Record<string,string>={pc_tower:'主机配置',headphones:'耳机',speakers:'音箱',monitor:'显示器',keyboard_custom:'键盘客制化',general_digital:'数码咨询'};
export function money(value:number|null|undefined,currency='CNY'){return value==null?'暂无价格':new Intl.NumberFormat('zh-CN',{style:'currency',currency,maximumFractionDigits:value%100?2:0}).format(value/100);}
export function sortedConversations(rows:Conversation[]){return [...rows].sort((a,b)=>Date.parse(b.last_message_at??b.created_at)-Date.parse(a.last_message_at??a.created_at)||a.id.localeCompare(b.id));}
export const terminal=(state:string)=>['succeeded','completed','failed','cancelled','expired','superseded','stale'].includes(state);
export const runLabel:Record<string,string>={queued:'等待开始',running:'正在处理',waiting_user:'等待你确认',waiting_children:'正在核对资料',succeeded:'已完成',completed:'已完成',failed:'暂未完成',cancelled:'已停止',expired:'执行已结束',superseded:'需求已更新',stale:'需求已更新'};
export function runFailureMessage(code?:string,publicMessage?:string){
 if(publicMessage?.trim())return publicMessage.trim();
 if(code==='COST_LIMIT')return '本次模型调用额度不足，尚未完成处理，请稍后重试。';
 if(['MODEL_CALLS_PAUSED','MODEL_GRANT_INVALID','CALLS_PAUSED'].includes(code??''))return '模型服务当前未启用，本次尚未生成回答。';
 if(code==='VERSION_CONFLICT')return '需求或方案已更新，请重新确认当前版本后继续。';
 if(code==='SOLVER_POLICY_UNAVAILABLE')return '配置生成服务尚未就绪，本次未生成新方案。请稍后重试。';
 return '本次处理未完成，请稍后重试。';
}
export function progressLabel(run:Run){
 if(run.state==='queued')return run.queue_wait_ms&&run.queue_wait_ms>=1000?`正在排队，已累计等待 ${Math.floor(run.queue_wait_ms/1000)} 秒`:'正在排队，轮到后会开始处理';
 if(run.state==='waiting_children')return '正在等待资料核对结果';
 if(run.state!=='running')return '';
 return ({understanding:'正在确认本次需求',retrieval:'正在检索商品和依据',solving:'正在比较可用配置',checking:'正在核对预算与安装条件',committing:'正在保存本次结果'} as Record<string,string>)[run.phase??'']??'';
}
export const itemName=(item:BuildItem)=>String((item.fact_snapshot.product as Record<string,unknown>|undefined)?.name??item.fact_snapshot.product_name??item.fact_snapshot.name??item.category);
// Stored internal qualifications never become user-facing labels.
export function confirmations(version?:BuildVersion):string[]{
  const direct=version?.result_summary.confirmation_items;
  const display=version?.result_summary.public_presentation as {confirmation_section?:{items?:{message:string}[]}}|undefined;
  const notes=Array.isArray(direct)?direct.filter((x):x is string=>typeof x==='string'):(display?.confirmation_section?.items??[]).map(x=>x.message);
  const clean=notes.filter(x=>!/(政策假设|政策参考|条件性参考|fencing|Harness|needs_verification)/i.test(x));
  return [...new Set(clean)];
}
export function decimalMinor(value:string):number|null{
  if(!value.trim())return null;if(!/^\d+(\.\d{1,2})?$/.test(value.trim()))throw new Error('请输入有效金额，最多两位小数');
  const [whole,fraction='']=value.trim().split('.'),n=Number(whole)*100+Number(fraction.padEnd(2,'0'));if(!Number.isSafeInteger(n)||n<=0)throw new Error('预算须大于0');return n;
}

export function budgetNotice(version?:BuildVersion):string {
 const value=(version?.result_summary.public_presentation as {budget_notice?:unknown}|undefined)?.budget_notice;
 return typeof value==='string'?value.trim():'';
}
