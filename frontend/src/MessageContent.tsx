import {FileText} from 'lucide-react';
import type {Message} from './model';
import type {ProgressReference} from './RunProgress';

export function messageSources(message:Message):ProgressReference[]{
 if(message.role!=='assistant')return [];
 const result=message.body.result;
 // Persisted agent messages wrap the validated payload in body.result.
 // A nested result is authoritative; legacy top-level citations are fallback
 // only when there is no result, never mixed into a newer answer.
 const payload=result&&typeof result==='object'&&!Array.isArray(result)?result as Record<string,unknown>:null;
 if(payload&&payload.kind!=='knowledge_answer')return [];
 const citations=payload?payload.citations:message.body.citations;
 if(!Array.isArray(citations))return [];
 const seen=new Set<string>(),items:ProgressReference[]=[];
 for(const citation of citations){
  if(!citation||typeof citation!=='object')continue;
  const value=citation as Record<string,unknown>,raw=value.evidence_id;
  if(typeof raw!=='string'||!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(raw))continue;
  const id=raw.toLowerCase();if(seen.has(id))continue;seen.add(id);
  // The answer contract uses evidence_id for a knowledge chunk, not an
  // evidence_records primary key. Raw archive/locator paths are never links.
  const title=typeof value.source_title==='string'?value.source_title.trim():'';
  items.push({kind:'knowledge',id,label:title&&!/^[0-9a-f]{32,}\.(pdf|html?)$/i.test(title)?title:`来源${items.length+1}`});
  if(items.length===8)break;
 }
 return items;
}

export function MessageContent({message,onOpen}:{message:Message;onOpen:(ref:ProgressReference)=>void}){
 const sources=messageSources(message);
 return <>{message.body.text&&<div className="message-text">{message.body.text}</div>}{!!sources.length&&<div className="message-sources" aria-label="回答依据"><small>查看依据</small>{sources.map(ref=><button key={ref.id} className="btn" onClick={()=>onOpen(ref)}><FileText size={13} aria-hidden="true"/><span>{ref.label}</span></button>)}</div>}</>;
}
