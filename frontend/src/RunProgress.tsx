import {useEffect,useId,useState} from 'react';
import {Check,ChevronDown,FileText,RefreshCw} from 'lucide-react';
import type {Client} from './api';
import {type Run,runLabel,terminal,progressLabel} from './model';

export type ProgressReference={kind:'evidence'|'knowledge'|'build_version'|'product';id:string;label:string};
type Artifact={available:boolean;summary:string|null;claims:{text?:string;statement?:string}[];conditions:string[];unresolved:string[];references:ProgressReference[]};
type Step={step_key:string;title:string;description:string;execution:{state:string;adoption_state:string;current_adoption:boolean;reused_from_step_execution_id:string|null;artifact:Artifact|null}|null};
export type Activity={sequence:number;first_sequence?:number;activity_id?:string;label?:string;state?:string;source_kind?:string;phase?:string;stage?:string;category?:string;counts?:Record<string,number>;tool_call_id?:string;tool_name?:string;started_at?:string;finished_at?:string;summary?:string;public_note?:string};
export type RunProgressData={sequence:number;is_current:boolean;cancelled:boolean;activities?:Activity[];plan:null|{revision_number:number;goal:string;change_reason:string|null;steps:Step[];experts:{dispatch_id:string;step_execution_id:string;label:string;state:string;scheduler_status:string;activities:Activity[]}[]}};
export function visibleActivities(activities:Activity[]=[]){
 const items=new Map<string,Activity>();
 for(const activity of [...activities].sort((a,b)=>a.sequence-b.sequence)){
  if(/^(private[.:]|reasoning[.:]|model\.reasoning)/.test(activity.source_kind??''))continue;
  if(!activity.label&&!['run.checkpoint','run.attempt_started','expert.result_ready'].includes(activity.source_kind??''))continue;
  const key=activity.activity_id?`activity:${activity.activity_id}`:activity.tool_call_id?`tool:${activity.tool_call_id}`:`event:${activity.sequence}`;
  const previous=items.get(key);items.set(key,{...activity,started_at:activity.started_at??previous?.started_at,first_sequence:previous?.first_sequence??activity.first_sequence??activity.sequence,
   ...(activity.source_kind==='model.activity'?{public_note:activity.public_note??previous?.public_note}:{})});
 }
 return [...items.values()].sort((a,b)=>(a.first_sequence??a.sequence)-(b.first_sequence??b.sequence));
}
const activityKey=(activity:Activity)=>activity.activity_id??activity.tool_call_id??String(activity.first_sequence??activity.sequence);
export function activitySections(activities:Activity[]){
 const sections:{key:string;kind:'note'|'operations';items:Activity[]}[]=[];
 for(const activity of visibleActivities(activities)){
  const kind=activity.source_kind==='model.activity'?'note':'operations',previous=sections.at(-1);
  if(kind==='operations'&&previous?.kind==='operations')previous.items.push(activity);
  else sections.push({key:activityKey(activity),kind,items:[activity]});
 }
 return sections;
}
export function operationGroupLabel(items:Activity[],current?:Activity|null){
 const pending=[...items].reverse().find(item=>item.state==='running'||item.state==='queued');
 const active=current===null?null:items.find(item=>current&&activityKey(item)===activityKey(current))??pending;
 if(active&&['running','queued'].includes(active.state??''))return `${activitySummary(active)} · ${items.length} 项操作`;
 const completed=items.filter(item=>['succeeded','completed'].includes(item.state??'')).length;
 return completed===items.length?`已完成 ${items.length} 项操作`:`已完成 ${completed} / ${items.length} 项操作`;
}
function ActivityItem({activity,active}:{activity:Activity;active:boolean}){
 return <li data-first-sequence={activity.first_sequence}>
  <span className={`activity-indicator ${activity.state??''}`}>{['succeeded','completed'].includes(activity.state??'')?<Check size={12}/>:null}</span>
  <div>{active?<p className="current-activity" role="status" aria-atomic="true"><span className={activity.state==='running'?'activity-shimmer':undefined}>{activitySummary(activity)}</span></p>:<span>{activityLabel(activity)}</span>}
   {activity.source_kind==='model.activity'&&activity.public_note?.trim()?<p className="public-activity-note">{activity.public_note}</p>:!active&&activity.summary&&<small>{activityHistorySummary(activity)}</small>}
  </div></li>;
}
function OperationGroup({items,current}:{items:Activity[];current?:Activity|null}){
 const [open,setOpen]=useState(false),id=useId();
 const active=!open&&current&&items.some(item=>activityKey(item)===activityKey(current))&&['running','queued'].includes(current.state??'');
 return <li className="operation-group" data-first-sequence={items[0].first_sequence}>
  <button className="operation-group-toggle" aria-expanded={open} aria-controls={id} onClick={()=>setOpen(value=>!value)}>
   <ChevronDown size={14} className={open?'':'collapsed'}/><span className={active&&current?.state==='running'?'activity-shimmer':undefined} role={active?'status':undefined} aria-atomic={active?'true':undefined}>{operationGroupLabel(items,current)}</span>
  </button>
  {open&&<ol id={id} className="activity-list operation-group-items" aria-label="操作明细">{items.map(activity=><ActivityItem key={activityKey(activity)} activity={activity} active={current?.sequence===activity.sequence}/>)}</ol>}
 </li>;
}
// Notes keep their chronological position; only adjacent real operations form
// a disclosure group. Stable first-item keys preserve it across SSE updates.
export function ActivityTimeline({activities,current}:{activities:Activity[];current?:Activity|null}){
 const sections=activitySections(activities);
 return sections.length?<ol className="activity-list" aria-label="处理过程">{sections.map(section=>section.kind==='operations'&&section.items.length>1?
  <OperationGroup key={section.key} items={section.items} current={current}/>:
  <ActivityItem key={section.key} activity={section.items[0]} active={current?.sequence===section.items[0].sequence}/>)}</ol>:null;
}
export function currentActivity(activities:Activity[],run:Run){return terminal(run.state)?null:[...activities].sort((a,b)=>a.sequence-b.sequence).at(-1)??null;}
export function activitySummary(activity:Activity){
 if(!['business.activity','model.activity'].includes(activity.source_kind??''))return activityLabel(activity);
 if(['failed','cancelled'].includes(activity.state??''))return activityLabel(activity);
 if(activity.summary)return activity.summary;
 return activity.state==='running'&&activity.label?(activity.label.startsWith('正在')?activity.label:`正在${activity.label}`):activityLabel(activity);
}
export function activityHistorySummary(activity:Activity){return activity.summary&&['failed','cancelled'].includes(activity.state??'')&&/正在|处理中|进行中/.test(activity.summary)?`中断时：${activity.summary}`:activity.summary;}
export function activityLabel(activity:Activity){
 if(activity.label)return activity.label+(['succeeded','completed'].includes(activity.state??'')?' · 操作完成':activity.state==='failed'?' · 暂未完成':activity.state==='cancelled'?' · 已停止':'');
 if(activity.source_kind==='expert.result_ready')return '核对结果已返回';
 if(activity.source_kind==='run.attempt_started')return '已开始本次协作处理';
 if(activity.source_kind==='run.checkpoint')return ({retrieval:'已进入资料检索阶段',checking:'已进入条件核对阶段',understanding:'已进入需求确认阶段'} as Record<string,string>)[activity.phase??'']??'处理进度已记录';
 return runLabel[activity.state??'']??'处理状态已更新';
}
export function stepLabel(step:Step,current:boolean,cancelled:boolean){
 const e=step.execution;if(!e)return '尚未开始';
 if(cancelled&&['queued','running','pending'].includes(e.state))return '已停止';
 if(['succeeded','completed','result_ready'].includes(e.state)){
  if(e.current_adoption&&current)return '已用于本次结果';
  if(e.artifact&&!e.artifact.available)return '结果目前不可用';
  return e.adoption_state==='accepted'?'历史步骤已完成':e.adoption_state==='rejected'?'未用于结果':'已完成，尚未用于结果';
 }
 return ({pending:'等待开始',queued:'等待开始',running:'正在处理',failed:'暂未完成',cancelled:'已停止',superseded:'已被新步骤替代',skipped:'无需执行'} as Record<string,string>)[e.state]??'等待处理';
}
export function RunProgress({run,client,onOpen}:{run:Run;client:Client;onOpen:(ref:ProgressReference)=>void}){
 return <RunProgressView key={run.id} run={run} client={client} onOpen={onOpen}/>;
}
function RunProgressView({run,client,onOpen}:{run:Run;client:Client;onOpen:(ref:ProgressReference)=>void}){
 const ended=terminal(run.state);
 const [data,setData]=useState<RunProgressData|null>(null),[error,setError]=useState(''),[reload,setReload]=useState(0),[disclosure,setDisclosure]=useState({ended,open:!ended});
 // Reset only on lifecycle transitions. A user reopening a completed record
 // must not lose that choice when a later projection/sequence arrives.
 if(disclosure.ended!==ended)setDisclosure({ended,open:!ended});
 const open=!ended||(disclosure.ended===ended&&disclosure.open);
 useEffect(()=>{const abort=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;
  async function read(){try{const value=await client.request<RunProgressData>(`/v1/runs/${run.id}/progress`,{signal:abort.signal});if(!abort.signal.aborted){setData(value);setError('');}}catch{if(!abort.signal.aborted)setError('处理进度暂时无法读取，请重新读取。任务是否完成以实际运行状态为准。');}
   if(!abort.signal.aborted&&!terminal(run.state))timer=setTimeout(()=>void read(),3000);}
  void read();return()=>{abort.abort();clearTimeout(timer);};
 },[run.id,run.state,run.next_sequence,client,reload]);
 const plan=data?.plan,activities=visibleActivities(data?.activities),current=currentActivity(activities,run);
 if(!plan&&!activities.length&&!error)return progressLabel(run)?<p className="current-activity muted" role="status"><span className={run.state==='running'?'activity-shimmer':undefined}>{progressLabel(run)}</span></p>:null;
 return <div className="run-progress">{ended&&<button className="progress-toggle" aria-expanded={open} onClick={()=>setDisclosure({ended,open:!open})}><span>处理记录</span>{activities.length>0&&<small>{activities.length} 项活动</small>}{plan&&<small>第 {plan.revision_number} 版 · {plan.steps.length} 项</small>}<ChevronDown size={15} className={open?'rotated':''}/></button>}
 {open&&<div className="progress-detail"><ActivityTimeline activities={activities} current={current}/>{error?<p className="error-banner" role="alert">{error}<button className="btn" onClick={()=>setReload(x=>x+1)}><RefreshCw size={14}/>重新读取</button></p>:plan&&data&&<>
 <p>{plan.goal}</p>{!data.is_current&&<p className="muted">这是先前需求的处理记录；当前需求与结果以最新版本为准。</p>}{data.cancelled&&<p className="muted">本次任务已停止，已完成记录保留。继续处理会创建新的执行。</p>}{plan.change_reason&&plan.revision_number>1&&<p className="muted">计划调整：{plan.change_reason}</p>}
 <ol className="progress-steps">{plan.steps.map(step=><li key={step.step_key}><div className="progress-step-heading"><span className="step-indicator">{step.execution?.current_adoption?<Check size={13}/>:null}</span><strong>{step.title}</strong><small>{stepLabel(step,data.is_current,data.cancelled)}</small></div>{step.description&&<p className="muted">{step.description}</p>}
 {step.execution?.reused_from_step_execution_id&&<small className="muted">已复用之前完成的有效结果</small>}
 {step.execution?.artifact&&<ArtifactView artifact={step.execution.artifact} onOpen={onOpen}/>}
 </li>)}</ol>
 {!!plan.experts.length&&<section className="expert-progress"><h4>协作处理</h4>{plan.experts.map(expert=><div key={expert.dispatch_id}><div className="progress-step-heading"><strong>{expert.label}</strong><small>{runLabel[expert.state]??(expert.scheduler_status==='queued'?'等待开始':'正在处理')}</small></div>{expert.activities.length?<ul>{expert.activities.map(a=><li key={a.sequence}>{activityLabel(a)}</li>)}</ul>:<p className="muted">已安排处理，等待可展示的执行记录。</p>}</div>)}</section>}
 </> }</div>}
 </div>;
}
function ArtifactView({artifact,onOpen}:{artifact:Artifact;onOpen:(ref:ProgressReference)=>void}){
 if(!artifact.available)return <p className="muted">此步骤的资料目前不可用，请以仍可回查的依据为准。</p>;
 return <div className="step-artifact">{artifact.summary&&<p>{artifact.summary}</p>}{!!artifact.claims.length&&<ul>{artifact.claims.map((claim,i)=><li key={i}>{claim.text}</li>)}</ul>}{!!artifact.conditions.length&&<><strong>适用条件</strong><ul>{artifact.conditions.map((text,i)=><li key={i}>{text}</li>)}</ul></>}{!!artifact.unresolved.length&&<><strong>仍需确认</strong><ul>{artifact.unresolved.map((text,i)=><li key={i}>{text}</li>)}</ul></>}{!!artifact.references.length&&<div className="actions">{artifact.references.map(ref=><button className="btn" key={ref.kind+ref.id} onClick={()=>onOpen(ref)}><FileText size={14}/>{ref.label}</button>)}</div>}</div>;
}
