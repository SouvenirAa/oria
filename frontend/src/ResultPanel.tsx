import {useEffect,useState} from 'react';
import {Bookmark,FileText,LockKeyhole,Unlock,RefreshCw,ImageOff,GitCompareArrows} from 'lucide-react';
import {isRevisionConflict,type Client} from './api';
import {type Result,type BuildVersion,type BuildItem,type TaskState,money,itemName,confirmations,budgetNotice} from './model';
import {Dialog} from './components/Dialog';
import {toggleLock,isPartLocked} from './commands';
import {ReplacementDialog} from './ReplacementDialog';
import {BuildVersionContent,FrozenPerformance,VersionComparisonDialog,ProductDialog,ProductImage,readVersionProduct,historyProductPath,type Product,type VersionProduct} from './VersionPanels';
export {VersionComparisonDialog} from './VersionPanels';
import {useResource,Status} from './personal/common';

export function ResultPanel({id,client,apiBase,close,onChanged,saved,saving,save}:{id:string;client:Client;apiBase:string;close:()=>void;onChanged:()=>void;saved:boolean;saving:boolean;save:()=>Promise<void>}){
 const [result,setResult]=useState<Result|null>(null),[products,setProducts]=useState<Record<string,VersionProduct>>({}),[error,setError]=useState(''),[busy,setBusy]=useState(false),[note,setNote]=useState('');
 const [conflict,setConflict]=useState<{before:TaskState['revision'];after:TaskState['revision']}|null>(null);
 const [taskState,setTaskState]=useState<TaskState|null>(null);
 const [replacement,setReplacement]=useState<BuildItem|null>(null);
 const [selected,setSelected]=useState<string|null>(null),[comparison,setComparison]=useState<{leftId:string;rightId:string}|null>(null),[versions,setVersions]=useState<BuildVersion[]>([]),[source,setSource]=useState<string|null>(null);
 useEffect(()=>{let active=true;setResult(null);setProducts({});setError('');setConflict(null);client.request<Result>(`/v1/recommendation-results/${id}`).then(async r=>{
   if(!active)return;setResult(r);setTaskState(await client.request<TaskState>(`/v1/tasks/${r.task_id}/state`));if(r.detail){const outcomes=await Promise.allSettled(r.detail.items.map(async i=>[i.product_id,await readVersionProduct(client,r.detail!.id,i.product_id)] as const));
    if(active){setProducts(Object.fromEntries(outcomes.flatMap(x=>x.status==='fulfilled'?[x.value]:[])));if(outcomes.some(x=>x.status==='rejected'))setError('部分商品档案暂不可用，保存的配置内容保持不变。');}
    const build=await client.request<{versions:BuildVersion[]}>(`/v1/builds/${r.detail.build_id}`);if(active)setVersions(build.versions);}
 }).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[id,client]);
 async function operate(work:()=>Promise<unknown>,message:string){if(busy)return false;const before=taskState?.revision??null;setBusy(true);setError('');setNote('');setConflict(null);try{await work();if(result)setTaskState(await client.request<TaskState>(`/v1/tasks/${result.task_id}/state`));setNote(message);onChanged();return true;}catch(e){setError(e instanceof Error?e.message:'操作未完成');if(isRevisionConflict(e)&&result){try{const current=await client.request<TaskState>(`/v1/tasks/${result.task_id}/state`);setTaskState(current);setConflict({before,after:current.revision});}catch{setError('需求或配置已经更新，当前需求暂未能重新读取。请关闭后重开核对，本次操作不会自动重提。');}}return false;}finally{setBusy(false);}}
 async function lock(item:BuildItem){if(result)await operate(()=>toggleLock(client,result,item),locked(item)?'已解除锁定。':'已锁定此配件。');}
 const version=result?.detail,notes=confirmations(version);
 const locked=(item:BuildItem)=>isPartLocked(taskState?.revision??null,item);
 return <><Dialog title={result?.title??'查看方案'} wide close={close} footer={<><p className="muted" role="status">{note||'打开历史版本不会改变当前方案。'}</p><button className={`btn primary ${saved?'saved':''}`} aria-pressed={saved} disabled={!result||busy||saving} onClick={()=>void save().catch(error=>setError(error instanceof Error?error.message:'保存暂未完成'))}>{saving?<RefreshCw size={16} className="spin"/>:<Bookmark size={16} fill={saved?'currentColor':'none'}/>}{saving?'正在更新…':saved?'取消收藏':'保存方案'}</button></>}>
  {error&&<p className="error-banner" role="alert">{error}</p>}
  {conflict&&<ResultConflictSummary before={conflict.before} after={conflict.after}/>}
  {!result&&!error&&<p role="status">正在读取方案…</p>}
  {result&&<><div className="result-total"><div><span className="badge">版本 {version?.version_number??'—'}</span><h3>{money(result.purchase_total_minor,result.currency)}</h3><p className="muted">{result.pricing_mode==='reference'?'参考总价':'采购总价'} · {version?.items.length??0} 项配件 · 按采购数量合计</p></div><button className="btn" disabled={versions.length<2} onClick={()=>{const previous=versions.find(v=>v.id!==version?.id);if(previous&&version)setComparison({leftId:previous.id,rightId:version.id});}}><GitCompareArrows size={16}/>比较版本</button></div>
   {budgetNotice(version)&&<p className="attention">{budgetNotice(version)}</p>}
   {result.completeness==='partial'&&<div className="attention">还有项目未完成。这里显示已形成的结果，暂无完整总额。</div>}
   {!!notes.length&&<div className="attention"><strong>购买或安装前请确认</strong><ul>{notes.map(n=><li key={n}>{n}</li>)}</ul></div>}
   {version?.items.map(item=><div className="part-row" key={item.id}><button className="part-thumb" aria-label={`查看${itemName(item)}详情`} onClick={()=>setSelected(item.product_id)}>{products[item.product_id]?.media.images[0]?<ProductImage product={products[item.product_id]} assetId={products[item.product_id].media.images[0].asset_id} client={client} apiBase={apiBase} alt="商品图片"/>:<ImageOff size={23}/>}</button><div className="part-info"><small className="muted">{item.category}{item.acquisition==='owned'?' · 已有配件':''}</small><button className="text-button" onClick={()=>setSelected(item.product_id)}>{itemName(item)}</button><small className="muted">装配 {item.installed_quantity} · 新购 {item.purchase_quantity}</small></div><div className="part-price"><strong>{item.acquisition==='owned'?'无需新购':money(item.purchase_cost_minor,result.currency)}</strong><small className="muted">{money(item.unit_price_minor,result.currency)} / 销售包</small></div><div className="part-actions"><button className="btn icon" title={locked(item)?'解除锁定':'锁定到本次需求'} aria-label={`${locked(item)?'解除锁定':'锁定'}${itemName(item)}`} aria-pressed={locked(item)} disabled={busy} onClick={()=>void lock(item)}>{locked(item)?<LockKeyhole size={16}/>:<Unlock size={16}/>}</button><button className="btn icon" title="更换配件" aria-label={`更换${itemName(item)}`} disabled={busy||locked(item)} onClick={()=>setReplacement(item)}><RefreshCw size={16}/></button></div></div>)}
   {version&&<FrozenPerformance version={version}/>}<section className="evidence-links"><h3>推荐依据</h3>{version?.evaluations.flatMap(e=>Array.isArray(e.evidence_ids)?e.evidence_ids as string[]:[]).map(e=><button className="btn" key={e} onClick={()=>setSource(e)}><FileText size={16}/>查看原文依据</button>)}<p className="muted">{!version?.evaluations.some(e=>Array.isArray(e.evidence_ids)&&e.evidence_ids.length)?'当前版本暂无可展开的原文引用。':'引用包含来源版本及适用条件。'}</p></section>
  </>}
 </Dialog>
 {selected&&products[selected]&&<ProductDialog product={products[selected]} client={client} apiBase={apiBase} close={()=>setSelected(null)}/>}
 {source&&<EvidenceDialog id={source} client={client} apiBase={apiBase} close={()=>setSource(null)}/>}
 {comparison&&<VersionComparisonDialog leftId={comparison.leftId} rightId={comparison.rightId} client={client} close={()=>setComparison(null)}/>}
 {replacement&&result&&<ReplacementDialog client={client} result={result} item={replacement} close={()=>setReplacement(null)} onApplied={()=>{setReplacement(null);onChanged();close();}} onAssistantStarted={()=>{setReplacement(null);onChanged();close();}}/>}
 </>;
}
export function ResultConflictSummary({before,after}:{before:TaskState['revision'];after:TaskState['revision']}) {
 const budget=(revision:TaskState['revision'])=>revision?revision.budget_minor==null?'未设上限':money(revision.budget_minor):'暂无可读取需求';
 const locks=(revision:TaskState['revision'])=>revision?Array.isArray(revision.payload.locked_items)?revision.payload.locked_items.length:0:null;
 return <section className="attention"><strong>需求或配置已经更新，本次操作没有覆盖当前内容</strong><p>操作前预算：{budget(before)}；当前预算：{budget(after)}。</p><p>操作前锁定配件：{locks(before)==null?'无法读取':`${locks(before)} 件`}；当前锁定配件：{locks(after)==null?'无法读取':`${locks(after)} 件`}。</p><p>这里继续展示原配置版本。请核对以上差异后，再决定是否重新锁定或更换配件；不会自动重提。</p></section>;
}
export function BuildVersionPanel({id,client,apiBase,close}:{id:string;client:Client;apiBase:string;close:()=>void}) {
 const version=useResource<BuildVersion>(client,`/v1/build-versions/${id}`),[selected,setSelected]=useState<string|null>(null),[source,setSource]=useState<string|null>(null);
 const archive=useResource<{scope:string;build_version_id:string;frozen_item:{product_id:string};current_catalog:Product}>(client,selected?historyProductPath(id,selected):null);
 const product={...archive,data:archive.data&&selected?{...archive.data.current_catalog,history:{versionId:id,productId:selected}}:null};
 useEffect(()=>{setSelected(null);setSource(null);},[id]);
 const evidenceIds=[...new Set(version.data?.evaluations.flatMap(e=>Array.isArray(e.evidence_ids)?e.evidence_ids as string[]:[])??[])];
 return <><Dialog title="查看保存的配置" wide close={close}><p className="muted">这里是准确保存的版本。查看不会采用候选或改变当前方案。</p><Status loading={version.loading} error={version.error} retry={version.reload}/>{version.data&&<><BuildVersionContent version={version.data} onProduct={setSelected}/><section className="evidence-links"><h3>推荐依据</h3>{evidenceIds.length?evidenceIds.map(e=><button key={e} className="btn" onClick={()=>setSource(e)}><FileText size={16}/>查看原文依据</button>):<p className="muted">此版本暂无可展开的原文引用。</p>}</section></>}{selected&&<Status loading={product.loading} error={product.error} retry={product.reload}/>}</Dialog>{selected&&product.data&&<ProductDialog product={product.data} client={client} apiBase={apiBase} close={()=>setSelected(null)}/>} {source&&<EvidenceDialog id={source} client={client} apiBase={apiBase} close={()=>setSource(null)}/>}</>;
}
export function ProductDetailsDialog({id,client,apiBase,close}:{id:string;client:Client;apiBase:string;close:()=>void}) {
 const product=useResource<Product>(client,`/v1/products/${id}`);
 return product.data?<ProductDialog product={product.data} client={client} apiBase={apiBase} close={close}/>:<Dialog title="商品详情" close={close}><Status loading={product.loading} error={product.error} retry={product.reload}/></Dialog>;
}
export function archiveContentPath(kind:'evidence'|'knowledge',id:string,value:unknown) {
 const path=`/v1/${kind}/${id}/content`;
 return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)&&value===path?path:null;
}
export function EvidenceDialog({id,client,apiBase,close,kind='evidence'}:{id:string;client:Client;apiBase:string;close:()=>void;kind?:'evidence'|'knowledge'}){
 const [data,setData]=useState<Record<string,unknown>|null>(null),[error,setError]=useState(''),[original,setOriginal]=useState(false),[raw,setRaw]=useState<string|null>(null),[rawError,setRawError]=useState('');
 useEffect(()=>{let active=true;setData(null);setError('');setOriginal(false);client.request<Record<string,unknown>>(`/v1/${kind}/${id}`).then(d=>{if(active)setData(d);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[id,kind,client]);
 const contentPath=archiveContentPath(kind,id,data?.content_url);
 const locator=data?.locator as Record<string,unknown>|undefined,page=locator?.page??locator?.page_number;
 const textSource=/^(text\/(plain|markdown)|application\/json)(;|$)/i.test(String(data?.source_mime_type??''));
 useEffect(()=>{if(!original||!textSource||!contentPath)return;const abort=new AbortController();setRaw(null);setRawError('');client.content(contentPath,abort.signal).then(setRaw).catch(e=>{if(!abort.signal.aborted)setRawError(e.message);});return()=>abort.abort();},[original,textSource,contentPath,client]);
 const fragments=Array.isArray(data?.fragments)?data.fragments as {id:string;content:string;locator?:{page?:number;page_number?:number;section?:string};conditions?:string[]}[]:[];
 return <Dialog title="原文依据" wide close={close}>{error&&<p className="error-banner" role="alert">{error}</p>}{data?<><h3>{String(data.source_title??'来源资料')}</h3><p className="muted">修订 {String(data.source_version??'未提供')}{page?` · 第 ${page} 页`:''}</p><div className="actions"><button className="btn" onClick={()=>setOriginal(false)}>引用内容</button><button className="btn" disabled={!contentPath} onClick={()=>setOriginal(true)}>查看原件</button></div>{original?(textSource?<section className="source-excerpt">{rawError?<p className="error-banner" role="alert">{rawError}</p>:raw===null?<p role="status">正在读取归档原文…</p>:<><small className="muted">归档原始文本 · 保留表头、单位与原有格式</small><pre className="source-raw">{raw}</pre></>}</section>:<iframe title="归档原文" className="source-frame" sandbox="allow-same-origin" src={`${/^\/[a-zA-Z0-9/_-]*$/.test(apiBase)&&!apiBase.startsWith('//')?apiBase:'/api'}${contentPath??''}${Number.isSafeInteger(Number(page))&&Number(page)>0?`#page=${Number(page)}`:''}`}/>):<>{fragments.length?fragments.map(f=><section className="source-excerpt" key={f.id}>{!!(f.locator?.page??f.locator?.page_number)&&<small className="muted">原文第 {f.locator?.page??f.locator?.page_number} 页</small>}{f.locator?.section&&<h4>{f.locator.section}</h4>}<div>{f.content}</div>{!!f.conditions?.length&&<ul>{f.conditions.map((c,i)=><li key={i}>{c}</li>)}</ul>}</section>):<div className="source-excerpt">{typeof data.content==='string'&&data.content?data.content:'此引用暂未提供可独立阅读的文字片段，请打开原件核对。'}</div>}{!!data.preview_truncated&&<p className="muted">此处为部分摘录，完整条件请查看原件。</p>}{Array.isArray(data.conditions)&&<ul>{data.conditions.map((x,i)=><li key={i}>{String(x)}</li>)}</ul>}<p className="muted">表格的表头、单位、脚注和适用条件应一起阅读。{page?`原文第 ${page} 页`:''}</p></> }</>:!error&&<p role="status">正在读取准确来源…</p>}</Dialog>;
}
