import {useCallback,useEffect,useRef,useState} from 'react';
import {type Client,json,newKey,ApiError,progressEventSequence} from './api';
import {type Conversation,type Message,type Task,type TaskState,type Result,type Run,terminal,sortedConversations} from './model';
import type {MethodBinding} from './personal';
import {continueCommand} from './commands';
import {mutate} from './mutations';
import {pendingConversation,sidebarConversations,type SidebarConversation} from './conversation-state';
import {applyTextDelta} from './streaming-text';
import {withPendingMessage} from './optimistic-messages';

interface Pending {key:string;text:string;cid:string|null;focus:number;created_at?:string;target?:string;methods?:MethodBinding[];view?:string;cancelled?:boolean;modelId?:string;}
interface TurnReply {state:string;source_message_id:string;purpose?:string;router_mode?:string;error_code?:string;tasks:{task_id:string;status:string;intent:string}[];questions:string[];}
export function useWorkspace(client:Client,uid:string,cid:string|null,navigate:(id:string)=>void,view?:string){
 const [conversations,setConversations]=useState<Conversation[]>([]),[conversation,setConversation]=useState<Conversation|null>(null);
 const [messages,setMessages]=useState<Message[]>([]),[tasks,setTasks]=useState<Task[]>([]),[states,setStates]=useState<Record<string,TaskState>>({});
 const [results,setResults]=useState<Result[]>([]),[runs,setRuns]=useState<Run[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [requestedCid,setRequestedCid]=useState(cid),[loading,setLoading]=useState(!!cid),[historyAttempt,setHistoryAttempt]=useState(0);
 const currentSnapshot=conversation?.id===cid;
 const [connections,setConnections]=useState<Record<string,string>>({});
 const [submission,setSubmission]=useState<{cid:string|null;label:string;text?:string;source_message_id?:string}|null>(null);
 const activeSubmission=useRef<Pending|null>(null),cancellation=useRef<Promise<unknown>|null>(null);
 const [stopping,setStopping]=useState(false);
 const epoch=useRef(0),lock=useRef(false),currentCid=useRef(cid),currentView=useRef(view),navigateRef=useRef(navigate),pendingKey=`oria.frontend.pending.${uid}`;
 const [pending,setPending]=useState<Pending|null>(()=>{try{return JSON.parse(sessionStorage.getItem(pendingKey)??'null');}catch{return null;}});
 const [sidebarPending,setSidebarPending]=useState<SidebarConversation|null>(()=>pending&&!pending.cid?pendingConversation(pending.key,pending.text,pending.created_at??new Date().toISOString(),'failed'):null);
 currentCid.current=cid;
 currentView.current=view;
 navigateRef.current=navigate;
 const list=useCallback(async()=>{const rows=await client.request<Conversation[]>('/v1/conversations');setConversations(sortedConversations(rows));setSidebarPending(previous=>previous&&rows.some(row=>row.id===previous.id)?null:previous);},[client]);
 const refresh=useCallback(async()=>{
   const cid=currentCid.current;if(!cid)return;const generation=++epoch.current;
   const [c,m,t,r,u]=await Promise.all([
    client.request<Conversation>(`/v1/conversations/${cid}`),client.request<Message[]>(`/v1/conversations/${cid}/messages`),
    client.request<Task[]>(`/v1/conversations/${cid}/tasks`),client.request<Result[]>(`/v1/conversations/${cid}/results`),
    client.request<{items:Run[]}>(`/v1/conversations/${cid}/runs`)]);
   if(currentCid.current!==cid||epoch.current!==generation)return;
   setConversation(c);setMessages(m);setTasks(t);setResults(r);setRuns(previous=>u.items.map(run=>{const old=previous.find(row=>row.id===run.id);return old&&!terminal(run.state)?{...run,live_text:old.live_text,live_message_id:old.live_message_id,live_sequence:old.live_sequence}:run;}));
   const pairs=await Promise.all(t.map(async x=>[x.id,await client.request<TaskState>(`/v1/tasks/${x.id}/state`)] as const));
   if(currentCid.current===cid&&epoch.current===generation)setStates(Object.fromEntries(pairs));
 },[client]);
 useEffect(()=>{let active=true;list().catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[list]);
 useEffect(()=>{epoch.current++;setRequestedCid(cid);setError('');setLoading(!!cid);setStates({});
   if(!cid){setConversation(null);setMessages([]);setTasks([]);setResults([]);setRuns([]);return;}
   let active=true;refresh().catch(e=>{if(active)setError(e.message);}).finally(()=>{if(active)setLoading(false);});return()=>{active=false;epoch.current++;};
 },[cid,refresh,historyAttempt]);
 const running=currentSnapshot?runs.filter(r=>!terminal(r.state)&&r.state!=='waiting_user').map(r=>r.id).sort().join(','):'';
 useEffect(()=>{if(!running)return;const abort=new AbortController();const timers:ReturnType<typeof setTimeout>[]=[];
   for(const id of running.split(','))void(async()=>{
     let cursor=0,backoff=700;
     while(!abort.signal.aborted){
       try{setConnections(x=>({...x,[id]:'已连接'}));await client.stream(`/v1/runs/${id}/stream`,cursor,abort.signal,event=>{
           if(abort.signal.aborted)return;
           if(event.id&&event.id<=cursor)return;if(event.id)cursor=event.id;
           // Progress-only frames invalidate the owned run projection, not the
           // entire conversation/catalog. Final/state frames still reconcile all.
           if(event.event==='run.event'&&event.data.kind==='model.text.delta'){setRuns(rows=>rows.map(run=>run.id===id?applyTextDelta(run,event.data.payload,event.id):run));backoff=700;return;}
           const sequence=progressEventSequence(event);
           if(sequence!==null)setRuns(rows=>rows.map(run=>run.id===id?{...run,next_sequence:Math.max(run.next_sequence??0,sequence+1)}:run));
           else void refresh().catch(()=>{});backoff=700;
         });if(!abort.signal.aborted){await refresh();await new Promise<void>(resolve=>timers.push(setTimeout(resolve,700)));}
       }catch(e){if(abort.signal.aborted)break;setConnections(x=>({...x,[id]:'连接中断，正在补读'}));
         if(e instanceof ApiError&&[401,403].includes(e.status)){setError(e.message);break;}
         await new Promise<void>(resolve=>timers.push(setTimeout(resolve,backoff)));backoff=Math.min(backoff*2,8000);
       }
     }
   })();return()=>{abort.abort();for(const timer of timers)clearTimeout(timer);};
 },[running,client,refresh]);
 // A long agent-turn POST may still be running before its response arrives.
 // Discover the durable run while that write is pending, then let its SSE take over.
 const awaitingRun=busy&&submission?.cid===cid&&submission?.source_message_id&&!runs.some(run=>run.source_message_id===submission.source_message_id)?submission.source_message_id:null;
 useEffect(()=>{if(!awaitingRun)return;let active=true,timer:ReturnType<typeof setTimeout>|undefined;
   async function discover(){try{await refresh();}catch{/* The pending write owns send errors; discovery is read-only. */}if(active)timer=setTimeout(()=>void discover(),1000);}
   void discover();return()=>{active=false;clearTimeout(timer);};
 },[awaitingRun,refresh]);
 function remember(p:Pending|null){setPending(p);if(p)sessionStorage.setItem(pendingKey,JSON.stringify(p));else sessionStorage.removeItem(pendingKey);}
 function persistCancellation(operation:Pending){
   if(!operation.cid)return Promise.resolve();
   if(!cancellation.current)cancellation.current=client.request(`/v1/conversations/${operation.cid}/turns/cancel`,json('POST',{client_message_id:operation.key,text:operation.text,expected_focus_version:operation.focus})).catch(error=>{cancellation.current=null;throw error;});
   return cancellation.current;
 }
 async function cancelSubmission(){
   const operation=activeSubmission.current;if(!operation||(operation.cancelled&&cancellation.current))return;
   operation.cancelled=true;remember({...operation});setStopping(true);setSubmission({cid:operation.cid,label:'正在停止本次回复'});
   try{await persistCancellation(operation);}catch(e){setStopping(false);setError(e instanceof Error?e.message:'停止请求尚未确认，请稍后重试');}
 }
 async function submit(text:string,retry=false,methods:MethodBinding[]=[],onAccepted?:()=>void,modelId?:string){
   if(lock.current||!text.trim()||(cid&&!currentSnapshot&&!retry))return false;lock.current=true;setBusy(true);setError('');
   // Free conversation input is routed across all tasks. A selected visual tab
   // must not force a newly mentioned device into that task's write scope.
   if(pending&&!retry){setError('上一条消息的发送结果尚未确认，请先按原请求重试。');lock.current=false;setBusy(false);return false;}
   const operation=pending??{key:newKey(),text:text.trim(),cid,focus:conversation?.focus_version??0,methods,created_at:new Date().toISOString(),view,modelId};remember(operation);
   activeSubmission.current=operation;cancellation.current=null;setStopping(!!operation.cancelled);
   onAccepted?.();
   if(!operation.cid)setSidebarPending(pendingConversation(operation.key,operation.text,operation.created_at??new Date().toISOString()));
   setSubmission({cid:operation.cid,label:'正在发送你的消息'});
   let rejected=false;
   try{
    await mutate(client,`send:${operation.key}`,{text:operation.text,methods:operation.methods},async op=>{
    if(!operation.cid){const first=await op.write<{conversation:Conversation;message:Message}>('first','/v1/conversations',{first_message:{client_message_id:operation.key,text:operation.text}});
      operation.cid=first.conversation.id;operation.focus=first.conversation.focus_version;remember({...operation});setSidebarPending(first.conversation);setConversations(rows=>sortedConversations([...rows.filter(row=>row.id!==first.conversation.id),first.conversation]));if(currentCid.current===cid&&currentView.current===operation.view)navigateRef.current(operation.cid);}
    const target=operation.cid;
    if(operation.cancelled){await persistCancellation(operation);return;}
    setSubmission({cid:target,label:'正在理解你的消息'});
    const route=await op.write<TurnReply>('route',`/v1/conversations/${target}/turns`,{client_message_id:operation.key,text:operation.text,expected_focus_version:operation.focus,...(operation.target?{target_task_id:operation.target}:{}),...(operation.modelId?{model_id:operation.modelId}:{})},'POST',event=>{
      if(operation.cancelled||currentCid.current!==target)return;
      if(event.event==='routing.text.delta'&&event.data.tentative===true&&typeof event.data.delta==='string')setSubmission(previous=>previous?.cid===target?{...previous,label:'正在生成回答，完成后核对',text:(previous.text??'')+event.data.delta}:previous);
    });
    if(operation.cancelled){await persistCancellation(operation);return;}
    if(route.state==='cancelled')return;
    if(route.state==='rejected'){rejected=true;setError(route.router_mode==='model_unavailable'?'当前无法连接对话服务，请稍后重试。你的消息已保留。':'本次请求未完成。你的消息已保留，可以稍后重试。');return;}
    if(route.purpose==='conversation_answer')return;
    setSubmission({cid:target,label:'已记录本次需求，正在准备处理',source_message_id:route.source_message_id});
    for(const routed of route.tasks){if(routed.status!=='ready')continue;
      const state=await op.read(`state-${routed.task_id}`,()=>client.request<TaskState>(`/v1/tasks/${routed.task_id}/state`));if(!state.revision)continue;
      if(operation.cancelled){await persistCancellation(operation);return;}
      if(['create_task','revise_task','ask'].includes(routed.intent))await op.write(`agent-${routed.task_id}`,`/v1/tasks/${routed.task_id}/agent-turns`,{source_message_id:route.source_message_id,expected_requirement_revision_id:state.revision.id,mode:'auto',...(operation.methods?.length?{selected_methods:operation.methods}:{})});
    }
    });await list();if(currentCid.current===operation.cid)await refresh();remember(null);
    // Clarifications are durable assistant messages; avoid rendering them again.
    return !rejected;
   }catch(e){if(operation.cancelled&&e instanceof ApiError&&e.code==='TURN_CANCELLED'){remember(null);await refresh();return false;}setError(e instanceof Error?e.message:'消息暂未发送成功');if(!operation.cid){
     if(e instanceof ApiError&&e.status>=400&&e.status<500&&![408,429].includes(e.status)){remember(null);setSidebarPending(null);}
     else setSidebarPending(previous=>previous?{...previous,pending:'failed'}:previous);
    }else try{await list();await refresh();}catch{/* keep actionable send error */}return false;}
   finally{activeSubmission.current=null;lock.current=false;setBusy(false);setSubmission(null);setStopping(false);}
 }
 async function action(work:()=>Promise<unknown>){if(lock.current)return;lock.current=true;setBusy(true);setError('');try{await work();await refresh();await list();}catch(e){setError(e instanceof Error?e.message:'操作暂未完成');}finally{lock.current=false;setBusy(false);}}
 async function focus(task:Task){await action(()=>client.request(`/v1/conversations/${cid}/focus`,json('PUT',{task_id:task.id,expected_focus_version:conversation?.focus_version??0})));}
 async function cancel(run:Run){await action(()=>client.request(`/v1/runs/${run.id}/cancel`,json('POST')));}
 async function continueRun(run:Run){const state=run.task_id?states[run.task_id]:undefined;if(!state?.revision||!cid)return;
  await action(()=>continueCommand(client,cid,run,state));}
 function forgetConversation(id:string){if(pending?.cid===id)remember(null);setConversations(rows=>rows.filter(row=>row.id!==id));if(sidebarPending?.id===id)setSidebarPending(null);if(conversation?.id===id){setConversation(null);setMessages([]);setResults([]);setRuns([]);}}
 const unresolvedHere=pending?.cid===cid&&(!!cid||!pending.view||pending.view===view);
 return {conversations:sidebarConversations(conversations,sidebarPending),conversation:currentSnapshot?conversation:null,
  messages:withPendingMessage(currentSnapshot?messages:[],pending,cid,view),tasks:currentSnapshot?tasks:[],states:currentSnapshot?states:{},results:currentSnapshot?results:[],runs:currentSnapshot?runs:[],
  previous:cid&&conversation&&!currentSnapshot?{conversation,messages,results,runs}:null,
  error:(requestedCid===cid?error:'')||(unresolvedHere&&!busy?'上一条消息的发送结果尚未确认，请按原请求重试。':''),
  busy,loading:!!cid&&!currentSnapshot&&(requestedCid!==cid||loading),connections,pending,submission,stopping,cancelSubmission,submit,refresh,
  retryHistory:()=>setHistoryAttempt(value=>value+1),list,action,focus,cancel,continueRun,forgetConversation};
}
