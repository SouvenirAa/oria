import {useEffect,useState} from 'react';
import {ApiError,type Client} from './api';
import {mutate} from './mutations';
import {Dialog} from './components/Dialog';
import {type Task,type TaskState,type Message,money,decimalMinor} from './model';
interface Group {group:{id:string};revision:{id:string;total_limit_minor:number;cost_scope?:{fixed_cost_minor?:number}};allocations:{task_id:string;limit_minor:number;requirement_revision_id:string|null}[]}
export function BudgetDialog({cid,tasks,states,client,close,refresh}:{cid:string;tasks:Task[];states:Record<string,TaskState>;client:Client;close:()=>void;refresh:()=>void}){
 const [groups,setGroups]=useState<Group[]>([]),[current,setCurrent]=useState<Group|null>(null),[total,setTotal]=useState(''),[amounts,setAmounts]=useState<Record<string,string>>({}),[selected,setSelected]=useState<string[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false),[loaded,setLoaded]=useState(false),[conflict,setConflict]=useState(false);
 useEffect(()=>{let live=true;client.request<{items:Group[]}>(`/v1/conversations/${cid}/budget-groups`).then(d=>{if(live){setGroups(d.items);setLoaded(true);if(d.items[0])choose(d.items[0]);}}).catch(e=>{if(live)setError(e.message);});return()=>{live=false;};},[cid,client]);
 function choose(g:Group|null){setCurrent(g);setTotal(g?String(g.revision.total_limit_minor/100):'');setSelected(g?g.allocations.map(a=>a.task_id):[]);setAmounts(g?Object.fromEntries(g.allocations.map(a=>[a.task_id,String(a.limit_minor/100)])):{});setError('');}
 const fixed=current?.revision.cost_scope?.fixed_cost_minor??0;
 async function save(){if(busy)return;setBusy(true);setError('');try{
   const limit=decimalMinor(total);if(limit==null)throw new Error('请填写明确的共同预算');if(selected.length<2&&!current)throw new Error('共同预算至少关联两项同时采购需求；两套选一不创建共同预算');
   const allocations=selected.map(id=>{const amount=decimalMinor(amounts[id]??'');if(amount==null)throw new Error('请填写每项任务的明确分配');return {task_id:id,limit_minor:amount,expected_requirement_revision_id:states[id]?.revision?.id??null,locked_by_user:true};});
   const unallocated=limit-fixed-allocations.reduce((sum,a)=>sum+a.limit_minor,0);if(unallocated<0)throw new Error('分配金额超过共同预算，请明确调整哪一项额度');
   await mutate(client,`group-budget:${cid}:${current?.group.id??'new'}`,{limit,selected,amounts},async op=>{
    const binding=await op.read('binding',async()=>({current,body:{total_limit_minor:limit,unallocated_minor:unallocated,fixed_cost_minor:fixed,allocations},detach:current?.allocations.filter(a=>!selected.includes(a.task_id)).map(a=>({task_id:a.task_id,expected_requirement_revision_id:states[a.task_id]?.revision?.id??a.requirement_revision_id})),text:`这些设备需要同时购买。共同预算${total}元；${allocations.map(a=>`${tasks.find(t=>t.id===a.task_id)?.title}分配${a.limit_minor/100}元`).join('；')}`}));
    const source=await op.write<Message>('message',`/v1/conversations/${cid}/messages`,{client_message_id:op.key,text:binding.text});
    const body={...binding.body,source_message_id:source.id};
    if(binding.current)return op.write('budget',`/v1/budget-groups/${binding.current.group.id}/revisions`,{...body,expected_budget_group_revision_id:binding.current.revision.id,detach_allocations:binding.detach});
    return op.write('budget','/v1/budget-groups',{...body,conversation_id:cid,purpose:'simultaneous_purchase'});
   });
   refresh();close();
  }catch(e){setError(e instanceof Error?e.message:'预算分配暂未保存');if(e instanceof ApiError&&e.status===409){setConflict(true);refresh();}}finally{setBusy(false);}}
 return <Dialog title="共同预算与分配" close={close} footer={<><span className="muted">调整仅在你确认后生效，不自动挪用其他任务额度。</span><button className="btn primary" disabled={busy||!loaded||conflict} onClick={()=>void save()}>确认同时采购与分配</button></>}>
  <p className="muted">多个设备一起购买时分配共同预算。两套配置选一时，分别比较各自价格，不累加采购金额。</p>
  {groups.length>0&&<label className="field">预算范围<select value={current?.group.id??'new'} onChange={e=>choose(groups.find(g=>g.group.id===e.target.value)??null)}><option value="new">建立新的共同预算</option>{groups.map((g,i)=><option key={g.group.id} value={g.group.id}>预算 {i+1} · {money(g.revision.total_limit_minor)}</option>)}</select></label>}
  <label className="field">共同预算（元）<input value={total} inputMode="decimal" onChange={e=>setTotal(e.target.value)}/></label>
  {tasks.map(t=><div className="budget-allocation" key={t.id}><label><input type="checkbox" checked={selected.includes(t.id)} onChange={()=>setSelected(old=>old.includes(t.id)?old.filter(id=>id!==t.id):[...old,t.id])}/>{t.title}</label><label className="field">分配（元）<input value={amounts[t.id]??''} inputMode="decimal" disabled={!selected.includes(t.id)} onChange={e=>setAmounts(old=>({...old,[t.id]:e.target.value}))}/></label></div>)}
  {fixed>0&&<p className="muted">已固定费用：{money(fixed)}</p>}{error&&<p className="error-banner" role="alert">{error}</p>}{conflict&&<div className="attention"><p>预算或任务已经更新，本次分配尚未覆盖。请重新读取最新分配后再编辑。</p><button className="btn" onClick={()=>{setBusy(true);void client.request<{items:Group[]}>(`/v1/conversations/${cid}/budget-groups`).then(d=>{setGroups(d.items);choose(d.items.find(g=>g.group.id===current?.group.id)??d.items[0]??null);setConflict(false);}).catch(e=>setError(e.message)).finally(()=>setBusy(false));}} disabled={busy}>读取最新分配</button></div>}
 </Dialog>;
}
