import {terminal,type Run} from './model';
// Only public answer text is accepted, never tool JSON or provider reasoning.
export function applyTextDelta(run:Run,payload:unknown,sequence:number):Run{
 if(!Number.isSafeInteger(sequence)||sequence<1||sequence<=(run.live_sequence??0)||terminal(run.state)||!payload||typeof payload!=='object')return run;
 const p=payload as Record<string,unknown>;
 if(p.tentative!==true||typeof p.delta!=='string'||typeof p.message_id!=='string'||!p.message_id||p.delta.length>16000)return run;
 return {...run,live_sequence:sequence,live_message_id:p.message_id,live_text:(run.live_message_id===p.message_id?run.live_text??'':'')+p.delta};
}
