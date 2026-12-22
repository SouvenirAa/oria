import {useState} from 'react';
import {ArrowUpRight,Bookmark,MessageSquare,Search,Trash2} from 'lucide-react';
import {json} from '../api';
import {Dialog} from '../components/Dialog';
import {useResource,useMutation,Status,Empty,Pager,type Props} from './common';
import {currency,dateLabel,domains,domainName,mutationKey} from './model';
interface SavedResult {id:string;result_id:string;title:string;version_number:number;result_type:string;domain_key:string;amount_minor:number|null;currency:string;conversation_id:string;conversation_title:string;created_at:string;}
export function Saved({client,onConversation,onResult,onSavedResultsChanged}:Props) {
  const[page,setPage]=useState(1),[query,setQuery]=useState(''),[domain,setDomain]=useState(''),[group,setGroup]=useState(false),[remove,setRemove]=useState<SavedResult|null>(null);
  const resource=useResource<{items:SavedResult[];total:number}>(client,`/v1/saved-results?limit=12&offset=${(page-1)*12}&q=${encodeURIComponent(query)}${domain?'&domain_key='+domain:''}`),action=useMutation();
  const items=resource.data?.items??[];
  const groups=group?[...new Set(items.map(r=>r.conversation_id))].map(id=>({name:items.find(r=>r.conversation_id===id)?.conversation_title,items:items.filter(r=>r.conversation_id===id)})):[{name:null,items}];
  return <section className="personal-page saved-page"><header className="page-header"><div><h1>保存的方案 <span className="badge">{resource.data?.total??0}</span></h1><p className="muted">保留当时的选择与版本，也能回到原对话。</p></div><Bookmark size={26}/></header>
    <div className="p-toolbar"><label className="p-search"><Search size={17}/><input value={query} onChange={e=>{setQuery(e.target.value);setPage(1);}} placeholder="搜索方案或会话" aria-label="搜索保存的方案"/></label><label className="p-checkbox"><input type="checkbox" checked={group} onChange={e=>setGroup(e.target.checked)}/>按会话分组</label></div>
    <div className="p-chips" role="group" aria-label="方案品类筛选"><button className={`btn ${!domain?'selected':''}`} onClick={()=>{setDomain('');setPage(1);}}>全部类型</button>{domains.filter(([d])=>d!=='global'&&d!=='general_digital').map(([d,n])=><button key={d} className={`btn ${domain===d?'selected':''}`} onClick={()=>{setDomain(d);setPage(1);}}>{n}</button>)}</div>
    <Status error={resource.error} loading={resource.loading} retry={resource.reload}/>{action.error&&<p role="alert" className="error-banner">{action.error}</p>}
    {groups.map((g,i)=><section key={i} className="p-saved-group">{g.name&&<h2>{g.name}</h2>}<div className="p-saved-grid">{g.items.map(r=><article key={r.id} className="card p-saved-card"><div className="p-meta"><Bookmark size={17}/><span>{domainName(r.domain_key)}</span><span>版本 {r.version_number}</span></div><h2>{r.title}</h2><button className="p-text-link" onClick={()=>onConversation(r.conversation_id)}>来自「{r.conversation_title||'未命名对话'}」</button><strong className="p-saved-amount">{currency(r.amount_minor,r.currency)}</strong><small className="muted">参考总价 · 保存于 {dateLabel(r.created_at)}</small><footer className="p-actions"><button className="btn primary" onClick={()=>onResult?.(r.result_id)} disabled={!onResult}>查看方案<ArrowUpRight size={14}/></button><button className="btn" onClick={()=>onConversation(r.conversation_id)}><MessageSquare size={14}/>原对话</button><button className="btn danger icon" aria-label={`移除收藏${r.title}`} onClick={()=>setRemove(r)}><Trash2 size={15}/></button></footer></article>)}</div></section>)}
    {!resource.loading&&!items.length&&<Empty><Bookmark size={28}/><h2>{resource.data?.total?'当前筛选没有结果':'留住值得再看的选择'}</h2><p>在推荐结果中点击保存，可以在这里查看准确版本。</p></Empty>}
    <Pager page={page} total={resource.data?.total??0} size={12} onPage={setPage}/>
    {remove&&<Dialog title="移除这份收藏？" close={()=>setRemove(null)} footer={<><button className="btn" onClick={()=>setRemove(null)}>保留</button><button className="btn danger" disabled={action.busy} onClick={()=>void action.run(async()=>{await client.request(`/v1/saved-results/${remove.id}`,json('DELETE',undefined,mutationKey()));setRemove(null);resource.reload();onSavedResultsChanged?.();})}>确认移除</button></>}><p>{remove.title} · 版本 {remove.version_number}</p><p className="muted">只移除收藏，原对话与推荐结果仍保留。</p></Dialog>}
  </section>;
}
