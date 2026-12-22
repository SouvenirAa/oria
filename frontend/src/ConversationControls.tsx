import {useState} from 'react';
import {Archive,ArchiveRestore,MoreHorizontal,Trash2} from 'lucide-react';
import {type Client} from './api';
import {mutate} from './mutations';
import {Dialog} from './components/Dialog';
import type {Conversation} from './model';

export function ConversationControls({client,conversationId,title,busy,onChanged}:{client:Client;conversationId?:string|null;title?:string|null;busy:boolean;onChanged:(id:string,action:'archived'|'restored'|'deleted')=>Promise<void>}){
 const [menu,setMenu]=useState(false),[archived,setArchived]=useState<Conversation[]|null>(null),[target,setTarget]=useState<{id:string;title:string}|null>(null);
 const [working,setWorking]=useState(false),[error,setError]=useState('');
 async function loadArchived(){setWorking(true);setError('');setArchived([]);try{setArchived(await client.request<Conversation[]>('/v1/conversations?state=archived'));}catch{setError('暂时无法读取已归档对话，请重试。');}finally{setWorking(false);}}
 async function archive(id:string,value:boolean){if(working)return;setWorking(true);setError('');try{
  await mutate(client,`archive-conversation:${id}`,{archived:value},op=>op.write('archive',`/v1/conversations/${id}/archive`,{archived:value}));
  setMenu(false);if(!value)setArchived(rows=>rows?.filter(row=>row.id!==id)??null);await onChanged(id,value?'archived':'restored');
 }catch{setError('归档操作未完成，请重试。');}finally{setWorking(false);}}
 async function remove(){if(!target||working)return;const id=target.id;setWorking(true);setError('');try{
  await mutate(client,`delete-conversation:${id}`,{confirm:true},op=>op.write('delete',`/v1/conversations/${id}`,{confirm:true},'DELETE'));
  setTarget(null);setMenu(false);setArchived(rows=>rows?.filter(row=>row.id!==id)??null);await onChanged(id,'deleted');
 }catch{setError('删除尚未确认完成，请重试；不会自动删除其他对话。');}finally{setWorking(false);}}
 return <>
  <button className="btn icon" aria-label="会话管理" onClick={()=>{setError('');setMenu(true);}}><MoreHorizontal size={17}/></button>
  {menu&&<Dialog title="会话管理" close={()=>{if(!working)setMenu(false);}}>
   {conversationId&&<div className="conversation-actions"><p>{title||'当前对话'}</p><button className="btn" disabled={busy||working} onClick={()=>void archive(conversationId,true)}><Archive size={16}/>归档当前对话</button><button className="btn" disabled={busy||working} onClick={()=>{setMenu(false);setTarget({id:conversationId,title:title||'当前对话'});}}><Trash2 size={16}/>删除当前对话</button></div>}
   <button className="btn" disabled={working} onClick={()=>{setMenu(false);void loadArchived();}}><Archive size={16}/>查看已归档对话</button>
   {error&&<p role="alert" className="error-banner">{error}</p>}
  </Dialog>}
  {archived&&<Dialog title="已归档对话" close={()=>{if(!working)setArchived(null);}}>
   <p className="muted">归档保留内容，恢复后会重新出现在最近的对话中。</p>
   {working&&<p role="status">正在处理…</p>}{error&&<p role="alert" className="error-banner">{error}<button className="btn" onClick={()=>void loadArchived()}>重新读取</button></p>}
   {!working&&!archived.length&&!error&&<p>暂无已归档对话。</p>}
   {archived.map(row=><div className="conversation-archive-row" key={row.id}><strong>{row.title||'未命名对话'}</strong><button className="btn" disabled={working} onClick={()=>void archive(row.id,false)}><ArchiveRestore size={15}/>恢复</button><button className="btn icon" aria-label={`删除${row.title||'未命名对话'}`} disabled={working} onClick={()=>{setError('');setTarget({id:row.id,title:row.title||'未命名对话'});}}><Trash2 size={15}/></button></div>)}
  </Dialog>}
  {target&&<Dialog title="删除对话" close={()=>{if(!working)setTarget(null);}} footer={<><button className="btn" disabled={working} onClick={()=>setTarget(null)}>保留对话</button><button className="btn primary" disabled={working} onClick={()=>void remove()}>{working?'正在删除…':'确认删除对话'}</button></>}>
   <p>确定删除“{target.title}”？此操作无法恢复。</p><p>会清除这段对话的消息、需求、结果和收藏关联，并停止相关任务。</p><p className="muted">独立保存的偏好、选购方法、公共商品资料及必要的费用记录保留。</p>{error&&<p role="alert" className="error-banner">{error}</p>}
  </Dialog>}
 </>;
}
