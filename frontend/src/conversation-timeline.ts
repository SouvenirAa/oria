import type {Message,Result,Run} from './model';
import {isRoutingReceipt} from './routing-receipt';

export type ConversationRow={key:string;kind:'message';message:Message}|{key:string;kind:'turn';run:Run|null;messages:Message[];results:Result[];receipts?:Message[]};

// Timestamps order unrelated records; only durable IDs attach a result to a reply.
export function conversationTimeline(messages:Message[],results:Result[],runs:Run[]):ConversationRow[]{
 const publicRuns=runs.filter(run=>run.run_kind!=='expert'),byRun=new Map(publicRuns.map(run=>[run.id,run]));
 const claimedMessages=new Set<string>(),claimedResults=new Set<string>();
 const rows:{row:ConversationRow;sequence:number;time:number}[]=[];
 const messageRun=(message:Message)=>message.run_id??(typeof message.body.run_id==='string'?message.body.run_id:null);
 for(const run of publicRuns){
  const replies=messages.filter(message=>message.role!=='user'&&messageRun(message)===run.id).sort((a,b)=>a.sequence-b.sequence);
  // Results persist their generating run before the run's terminal result_ref.
  // Prefer that durable ownership throughout execution; references only serve
  // legacy rows without a run_id, never override an explicit different owner.
  const linked=results.filter(result=>result.task_id===run.task_id&&(result.run_id?result.run_id===run.id:!!run.result_ref&&[result.id,result.build_version_id].includes(run.result_ref))&&!claimedResults.has(result.id));
  replies.forEach(message=>claimedMessages.add(message.id));linked.forEach(result=>claimedResults.add(result.id));
  const source=messages.find(message=>message.id===run.source_message_id),time=Date.parse(run.created_at);
  const nextUser=source?messages.filter(message=>message.role==='user'&&message.sequence>source.sequence).sort((a,b)=>a.sequence-b.sequence)[0]:undefined;
  const acknowledgements=source?messages.filter(message=>message.role!=='user'&&message.sequence>source.sequence&&message.sequence<(nextUser?.sequence??Infinity)&&!byRun.has(messageRun(message)??'')):[];
  const receipts=acknowledgements.filter(message=>!claimedMessages.has(message.id)&&isRoutingReceipt(message));receipts.forEach(message=>claimedMessages.add(message.id));
  const preceding=messages.filter(message=>Date.parse(message.created_at)<=time).at(-1);
  const sequence=source?Math.max(source.sequence,...acknowledgements.map(message=>message.sequence))+.5:replies[0]?.sequence??(preceding?.sequence??0)+.5;
  rows.push({row:{key:`run:${run.id}`,kind:'turn',run,messages:replies,results:linked,...(receipts.length?{receipts}:{})},sequence,time});
 }
 for(const message of messages){
  if(claimedMessages.has(message.id))continue;
  // Only expert execution belongs to coordinator progress. Handoffs and clarification
  // continuations can also have a parent and must keep their own public replies.
  const runId=messageRun(message);if(runId&&runs.some(run=>run.id===runId&&run.run_kind==='expert'))continue;
  rows.push({row:{key:`message:${message.id}`,kind:'message',message},sequence:message.sequence,time:Date.parse(message.created_at)});
 }
 for(const result of results){
  if(claimedResults.has(result.id))continue;
  const time=Date.parse(result.created_at),preceding=messages.filter(message=>Date.parse(message.created_at)<=time).at(-1);
  rows.push({row:{key:`result:${result.id}`,kind:'turn',run:null,messages:[],results:[result]},sequence:(preceding?.sequence??0)+.75,time});
 }
 const generation=(row:ConversationRow)=>{let depth=0,parent=row.kind==='turn'?row.run?.parent_run_id:null;
  while(parent&&depth<runs.length){depth++;parent=runs.find(run=>run.id===parent)?.parent_run_id;}
  return depth;};
 return rows.sort((a,b)=>a.sequence-b.sequence||generation(a.row)-generation(b.row)||a.time-b.time||a.row.key.localeCompare(b.row.key)).map(value=>value.row);
}
