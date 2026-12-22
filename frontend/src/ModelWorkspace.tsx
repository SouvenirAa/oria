import {useEffect,useRef,useState} from 'react';
import {createPortal,flushSync} from 'react-dom';
import {Check,ChevronDown,CircleHelp,Link2,Plus,RefreshCw,Search,Settings2,Sparkles,Trash2,X} from 'lucide-react';
import {ApiError,json,type Client} from './api';
import {Dialog} from './components/Dialog';
import './model-workspace.css';

type Model={id:string;label:string;available:boolean;thinking:string|null;context_window_tokens:number|null;output_reserve_tokens:number|null;safety_reserve_tokens:number|null;input_budget_tokens:number|null;auto_compact_trigger_tokens:number|null;source?:'configured'|'added'|'custom';api_model_id?:string|null;supports_tools?:boolean|null;gateway_id?:string|null;gateway_label?:string|null};
type Gateway={id:string;label:string};
type GatewayDiscovery={model_ids:string[];existing_model_ids:string[]};
type GatewayModelRow={id:number;modelId?:string};
type Catalog={models:Model[];active_model_id:string|null;addable_models:Model[];gateways?:Gateway[]};
type ModelFields={label:string;model_id:string;context_window_tokens:number;output_reserve_tokens:number;thinking:'default'|'disabled'};
type GatewayInput=({gateway_id:string}|{label:string;base_url:string;api_key:string})&{models:ModelFields[]};
type CustomInput=GatewayInput|(ModelFields&{reuse_gateway:true});
type Usage={input_tokens:number;input_budget_tokens:number;window_tokens:number;output_reserve_tokens:number;safety_reserve_tokens:number;trigger_tokens:number;before_tokens:number;context_epoch:number};
type Context={usage:Usage|null;summary:{title:string|null;recent_request:string|null;active_task_title:string|null}};
type Resource<T>={value:T|null;error:boolean;loading:boolean};
const empty={value:null,error:false,loading:false};
const tokens=new Intl.NumberFormat('zh-CN');
const count=(value:number|null|undefined)=>value==null?'—':tokens.format(value);
const shortWindow=(value:number)=>value%1024===0?`${value/1024}K`:value%1000===0?`${value/1000}K`:count(value);
const thinkingLabel=(thinking:string|null)=>({disabled:'关闭',enabled:'开启',off:'关闭',on:'开启',default:'模型默认',low:'低',medium:'中',high:'高',max:'最高'}[thinking??'default']??'按服务端配置');
const modelName=(model:Model)=>model.api_model_id??model.id;
function modelGroups(models:Model[]){
 const groups=new Map<string,{id:string;label:string;models:Model[]}>();
 for(const model of models){
  const id=model.gateway_id??(model.source==='custom'?'legacy':'preset');
  const label=model.gateway_label??(model.source==='custom'?'原有自定义模型':'Oria 预设');
  const group=groups.get(id)??{id,label,models:[]};
  group.models.push(model);groups.set(id,group);
 }
 return [...groups.values()];
}
const customModelErrors:Readonly<Record<string,string>>={
 MODEL_ENDPOINT_INVALID:'请输入可公开访问的 HTTPS 服务地址。',
 MODEL_CONNECTION_FAILED:'连接检查失败。请核对服务地址、API Key、模型 ID，以及模型是否支持流式回复和工具调用。',
 MODEL_NOT_AVAILABLE:'当前网关未开放这个模型。请选择已配置的模型，或填写自己的服务地址和 API Key。',
 MODEL_ALREADY_ADDED:'这个服务地址下的模型已经添加。',
 CUSTOM_MODEL_STORAGE_UNAVAILABLE:'服务端的自定义模型密钥存储暂不可用。',
};

export function ModelWorkspace({client,conversationId,userId,activityKey,busy,draftModelId,pendingModelId,onDraftModel,onSelecting}:{client:Client;conversationId:string|null;userId:string;activityKey:string;busy:boolean;draftModelId:string|null;pendingModelId?:string;onDraftModel:(id:string)=>void;onSelecting:(active:boolean)=>void}){
 const [panel,setPanel]=useState<'model'|'context'|null>(null),[manage,setManage]=useState<'list'|'add'|null>(null),[query,setQuery]=useState('');
 const [catalog,setCatalog]=useState<Resource<Catalog>>({...empty,loading:true});
 const [preset,setPreset]=useState(''),[saving,setSaving]=useState(false),[actionError,setActionError]=useState('');
 const [addMode,setAddMode]=useState<'preset'|'custom'>('preset');
 const savingModel=useRef(false);
 const [context,setContext]=useState<{id:string;resource:Resource<Context>}|null>(null);
 const [reload,setReload]=useState(0),[reloadContext,setReloadContext]=useState(0);
 const key=`oria.frontend.model-label.${userId}`;
 const [showLabel,setShowLabel]=useState(()=>{try{return localStorage.getItem(key)!=='hidden';}catch{return true;}});
 const wrapper=useRef<HTMLDivElement>(null),modelTrigger=useRef<HTMLButtonElement>(null),contextTrigger=useRef<HTMLButtonElement>(null);
 const search=useRef<HTMLInputElement>(null),contextClose=useRef<HTMLButtonElement>(null);
 const scope=useRef(conversationId),addButton=useRef<HTMLButtonElement>(null),presetInput=useRef<HTMLSelectElement>(null);
 const catalogScope=useRef(conversationId);
 scope.current=conversationId;
 const currentContext=context?.id===conversationId?context?.resource:undefined;
 const activeId=pendingModelId||(!conversationId&&draftModelId)||catalog.value?.active_model_id;
 const model=catalog.value?.models.find(item=>item.id===activeId);
 const usage=currentContext?.value?.usage;
 const percent=usage&&usage.window_tokens>0?Math.round(100*usage.input_tokens/usage.window_tokens):null;
 const models=catalog.value?.models.filter(item=>`${item.label} ${modelName(item)} ${item.gateway_label??''}`.toLowerCase().includes(query.trim().toLowerCase()))??[];
 const addable=catalog.value?.addable_models??[];

 useEffect(()=>{
  const controller=new AbortController();
  const sameScope=catalogScope.current===conversationId;
  catalogScope.current=conversationId;
  setCatalog(previous=>({...(sameScope?previous:empty),error:false,loading:true}));
  setActionError('');
  const path=conversationId?`/v1/model-workspace?conversation_id=${encodeURIComponent(conversationId)}`:'/v1/model-workspace';
  void client.request<Catalog>(path,{signal:controller.signal}).then(value=>{
   if(!controller.signal.aborted)setCatalog({value,error:false,loading:false});
  },()=>{if(!controller.signal.aborted)setCatalog(old=>({...old,error:true,loading:false}));});
  return()=>controller.abort();
 },[client,conversationId,pendingModelId,reload]);

 useEffect(()=>{
  if(!conversationId)return;
  const controller=new AbortController();
  setContext(old=>({id:conversationId,resource:{...(old?.id===conversationId?old.resource:empty),loading:true,error:false}}));
  void client.request<Context>(`/v1/conversations/${encodeURIComponent(conversationId)}/context-workspace`,{signal:controller.signal}).then(value=>{
   if(!controller.signal.aborted)setContext({id:conversationId,resource:{value,error:false,loading:false}});
  },()=>{if(!controller.signal.aborted)setContext(old=>({id:conversationId,resource:{...(old?.id===conversationId?old.resource:empty),error:true,loading:false}}));});
  return()=>controller.abort();
 },[client,conversationId,activityKey,reloadContext]);

 useEffect(()=>{
  if(!panel)return;
  (panel==='model'?search.current:contextClose.current)?.focus({preventScroll:true});
  const outside=(event:PointerEvent)=>{if(event.target instanceof Node&&!wrapper.current?.contains(event.target))setPanel(null);};
  const dismiss=(event:KeyboardEvent)=>{if(event.key==='Escape'){event.preventDefault();setPanel(null);(panel==='model'?modelTrigger:contextTrigger).current?.focus({preventScroll:true});}};
  document.addEventListener('pointerdown',outside);
  document.addEventListener('keydown',dismiss);
  return()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',dismiss);};
 },[panel]);

 function closeManagement(){if(savingModel.current)return;setManage(null);setActionError('');requestAnimationFrame(()=>modelTrigger.current?.focus({preventScroll:true}));}
 function toggleLabel(checked:boolean){setShowLabel(checked);try{localStorage.setItem(key,checked?'shown':'hidden');}catch{/* Keep the preference for this page. */}}
 function openAdd(){setPreset(addable.find(item=>item.available)?.id??'');setAddMode('preset');setActionError('');setManage('add');requestAnimationFrame(()=>presetInput.current?.focus());}
 function backToModels(){setManage(current=>current==='add'?'list':current);setActionError('');requestAnimationFrame(()=>addButton.current?.focus());}
 async function updateModel(path:string,method:'POST'|'PUT',body:{model_id:string}|CustomInput){
  if(savingModel.current)return false;
  savingModel.current=true;
  setSaving(true);setActionError('');
  try{
   const value=await client.request<Catalog>(path,json(method,body));
   if(scope.current!==conversationId){setReload(current=>current+1);return false;}
   setCatalog({value:method==='POST'&&conversationId?{...value,active_model_id:catalog.value?.active_model_id??value.active_model_id}:value,error:false,loading:false});return true;
  }catch(error){
   if(scope.current===conversationId){
    const index=error instanceof ApiError?error.details.model_index:undefined;
    const prefix=typeof index==='number'&&Number.isInteger(index)&&index>0?`第 ${index} 个模型：`:'';
    setActionError('models' in body||'reuse_gateway' in body
     ?prefix+((error instanceof ApiError?customModelErrors[error.code]:undefined)??'未能添加模型。请核对网关和模型设置后重试。')
     :error instanceof Error?error.message:'模型设置暂未保存，请重试。');
   }
   return false;
  }
  finally{savingModel.current=false;setSaving(false);}
 }
 async function selectModel(id:string){
  if(id!==activeId){
   if(conversationId){
    onSelecting(true);
    try{if(!await updateModel(`/v1/conversations/${encodeURIComponent(conversationId)}/model-workspace`,'PUT',{model_id:id}))return;}
    finally{onSelecting(false);}
   }else onDraftModel(id);
  }
  setPanel(null);modelTrigger.current?.focus({preventScroll:true});
 }

 return <div className="model-tools" ref={wrapper}>
  <button type="button" className="model-trigger" ref={modelTrigger} aria-expanded={panel==='model'} aria-controls={panel==='model'?'oria-model-menu':undefined} aria-label={model?`对话模型 ${model.label}`:'对话模型'} onClick={()=>{setQuery('');setActionError('');setPanel(panel==='model'?null:'model');}}>
   <Sparkles size={15}/>{showLabel&&<span>{model?.label??'对话模型'}</span>}<ChevronDown size={13}/>
  </button>
  <button type="button" className="context-trigger" ref={contextTrigger} aria-expanded={panel==='context'} aria-controls={panel==='context'?'oria-context-panel':undefined} aria-label={percent===null?'上下文窗口，用量待统计':`上下文窗口，已用约 ${percent}%`} onClick={()=>setPanel(panel==='context'?null:'context')}>
   <svg viewBox="0 0 36 36" aria-hidden="true"><circle cx="18" cy="18" r="15"/><circle cx="18" cy="18" r="15" pathLength="100" strokeDasharray={`${Math.min(100,Math.max(0,percent??0))} 100`} transform="rotate(-90 18 18)"/></svg>
   {percent===null?<span aria-hidden="true">—</span>:<span aria-hidden="true">{percent}%</span>}
  </button>

  {panel==='model'&&<section id="oria-model-menu" className="model-popover" aria-label="对话模型">
   <div className="model-menu-head"><strong>对话模型</strong></div>
   <label className="model-search"><Search size={15}/><input ref={search} aria-label="搜索模型" placeholder="搜索模型" value={query} onChange={event=>setQuery(event.target.value)} onKeyDown={event=>{if(event.key==='Enter'&&!event.nativeEvent.isComposing)event.preventDefault();}}/></label>
   {catalog.error&&<p className="model-empty" role="status">模型配置暂不可用 <button type="button" className="model-link" onClick={()=>setReload(v=>v+1)}>重试</button></p>}
   {catalog.loading&&!catalog.value&&<p className="model-empty" role="status">正在读取模型配置…</p>}
   {catalog.value&&models.length===0&&<p className="model-empty">{query.trim()?'没有匹配的模型':'当前环境尚未配置对话模型。'}</p>}
   {modelGroups(models).map(group=><section key={group.id} className="model-choice-group" aria-label={group.label}><h3>{group.label}</h3>
    {group.models.map(item=><button type="button" className="model-list-row model-choice" key={item.id} disabled={busy||saving||catalog.loading||!item.available} aria-pressed={item.id===model?.id} onClick={()=>void selectModel(item.id)}><span className="model-list-icon"><Sparkles size={16}/></span><span className="model-choice-name"><strong>{item.label}</strong>{(!item.available||modelName(item)!==item.label)&&<small>{item.available?modelName(item):'当前不可用'}</small>}</span><span className="model-list-window">{item.context_window_tokens?shortWindow(item.context_window_tokens):'—'}</span>{item.id===model?.id&&<Check size={17} aria-hidden="true"/>}</button>)}
   </section>)}
   {actionError&&<p className="model-error" role="alert">{actionError}</p>}
   <button type="button" className="model-menu-settings" onClick={()=>{setActionError('');setPanel(null);setManage('list');}}><Settings2 size={16}/>模型管理</button>
  </section>}

  {panel==='context'&&<section id="oria-context-panel" className="model-popover context-popover" aria-label="上下文窗口" aria-busy={currentContext?.loading??false}>
   <div className="model-menu-head"><div><strong>上下文窗口</strong><small>本次对话的模型工作空间</small></div><button type="button" className="model-mini-icon" aria-label="关闭上下文窗口" ref={contextClose} onClick={()=>{setPanel(null);contextTrigger.current?.focus({preventScroll:true});}}><X size={17}/></button></div>
   <div className="context-usage"><div><strong>{percent===null?'—':`${percent}%`}</strong><small>输入占窗口（估算）</small></div><div><b>{count(usage?.input_tokens)} / {count(usage?.window_tokens??model?.context_window_tokens)}</b><small>tokens</small></div></div>
   {percent!==null&&<div className="context-meter" role="meter" aria-label="估算输入占窗口比例" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.min(100,Math.max(0,percent))}><div style={{width:`${Math.min(100,Math.max(0,percent))}%`}}/></div>}
   <p className="context-note" role="status">{!conversationId?'发送消息后可查看此对话的用量。':currentContext?.error?'上下文暂时无法读取。':currentContext?.loading&&!usage?'正在读取上下文…':usage?'来自最近一次记录的助手工作集，草稿不计入。':'这段对话暂无已记录的上下文用量。'}</p>
   <dl className="context-breakdown"><div><dt>输入预算</dt><dd>{count(usage?.input_budget_tokens??model?.input_budget_tokens)}</dd></div><div><dt>回复预留</dt><dd>{count(usage?.output_reserve_tokens??model?.output_reserve_tokens)}</dd></div><div><dt>安全余量</dt><dd>{count(usage?.safety_reserve_tokens??model?.safety_reserve_tokens)}</dd></div><div><dt>整理阈值</dt><dd>{count(usage?.trigger_tokens??model?.auto_compact_trigger_tokens)}</dd></div></dl>
   {(usage?.trigger_tokens??model?.auto_compact_trigger_tokens)!=null&&<div className="context-policy"><CircleHelp size={16}/><p>达到整理阈值时，助手会自动整理工作上下文，完整对话和已保存方案仍可查看。</p></div>}
   {usage&&usage.before_tokens>usage.input_tokens&&<p className="context-note">最近一次记录由 {count(usage.before_tokens)} 整理至 {count(usage.input_tokens)} tokens。</p>}
   {currentContext?.value?.summary&&<details className="context-summary"><summary>对话摘要</summary><dl><div><dt>会话</dt><dd>{currentContext.value.summary.title??'新对话'}</dd></div>{currentContext.value.summary.active_task_title&&<div><dt>当前任务</dt><dd>{currentContext.value.summary.active_task_title}</dd></div>}{currentContext.value.summary.recent_request&&<div><dt>最近请求</dt><dd>{currentContext.value.summary.recent_request}</dd></div>}</dl></details>}
   {conversationId&&<button type="button" className="model-menu-settings" disabled={currentContext?.loading} onClick={()=>setReloadContext(v=>v+1)}><RefreshCw size={15}/>{currentContext?.error?'重试读取':'刷新用量'}</button>}
  </section>}

  {manage&&wrapper.current?.closest('.app')&&createPortal(<Dialog title={manage==='list'?'模型管理':'添加模型'} close={closeManagement} className="model-manager-dialog">
   {manage==='list'?<div className="model-manage">
    <div className="model-manage-toolbar"><h3>我的对话模型</h3><button ref={addButton} type="button" className="btn primary" disabled={catalog.loading||saving} onClick={openAdd}><Plus size={16}/>添加模型</button></div>
    {catalog.error?<p className="model-empty" role="status">模型配置暂不可用 <button type="button" className="model-link" onClick={()=>setReload(v=>v+1)}>重试</button></p>:catalog.loading?<p className="model-empty" role="status">正在读取模型配置…</p>:!catalog.value?.models.length?<p className="model-empty">当前尚未配置对话模型。</p>:<ul className="model-manager-list" aria-label="我的对话模型">
     {catalog.value.models.map(item=><li key={item.id}>
      <span className="model-list-icon"><Sparkles size={18}/></span>
      <div className="model-manager-name"><strong>{item.label}</strong>{item.source==='custom'?<small>{item.gateway_label??'自定义'} · {modelName(item)}</small>:modelName(item)!==item.label&&<small>{modelName(item)}</small>}</div>
      <dl><div><dt>思考设置</dt><dd>{thinkingLabel(item.thinking)}</dd></div><div><dt>上下文窗口</dt><dd>{item.context_window_tokens?`${shortWindow(item.context_window_tokens)} tokens`:'—'}</dd></div></dl>
      <span className="model-manager-status" data-active={item.id===model?.id}>{item.id===model?.id?'当前使用':item.available?'可选':'不可用'}</span>
     </li>)}
    </ul>}
    <label className="model-display-option"><span><strong id="oria-model-label">在输入框显示模型名称</strong><small id="oria-model-label-hint">即时生效，仅应用于此浏览器。关闭后可通过图标打开模型列表。</small></span><input type="checkbox" role="switch" aria-labelledby="oria-model-label" aria-describedby="oria-model-label-hint" checked={showLabel} onChange={event=>toggleLabel(event.target.checked)}/></label>
   </div>:<div className="model-add-layout">
    <div className="model-add-modes" role="group" aria-label="添加方式">
     <button type="button" aria-pressed={addMode==='preset'} disabled={saving} onClick={()=>{setAddMode('preset');setActionError('');}}><Sparkles size={16}/>选择预设</button>
     <button type="button" aria-pressed={addMode==='custom'} disabled={saving} onClick={()=>{setAddMode('custom');setActionError('');}}><Link2 size={16}/>自定义接入</button>
    </div>
    {addMode==='custom'?<CustomModelForm client={client} saving={saving} error={actionError} gateways={catalog.value?.gateways??[]} onBack={backToModels} onAdd={body=>{
     void updateModel('models' in body?'/v1/model-workspace/custom-gateways':'/v1/model-workspace/custom-models','POST',body).then(ok=>{if(ok)backToModels();});
    }}/>:<form className="model-add-form" onSubmit={event=>{
    event.preventDefault();event.stopPropagation();if(!preset)return;
    void updateModel('/v1/model-workspace/models','POST',{model_id:preset}).then(ok=>{if(ok)backToModels();});
   }}>
    <label htmlFor="oria-model-preset">可添加的对话模型</label>
    <select id="oria-model-preset" ref={presetInput} value={preset} disabled={saving||!addable.some(item=>item.available)} onChange={event=>setPreset(event.target.value)}>
     <option value="">{addable.some(item=>item.available)?'请选择模型':'暂无可添加的模型'}</option>
     {addable.map(item=><option key={item.id} value={item.id} disabled={!item.available}>{item.label}{item.context_window_tokens?` · ${shortWindow(item.context_window_tokens)}`:''}{item.available?'':' · 不可用'}</option>)}
    </select>
    <p className="muted">沿用 Oria 已配置的模型服务。添加后可在输入框旁切换。</p>
    {actionError&&<p className="model-error" role="alert">{actionError}</p>}
    <div className="model-add-actions"><button type="button" className="btn" disabled={saving} onClick={backToModels}>返回</button><button type="submit" className="btn primary" disabled={saving||!preset}>{saving?'正在添加…':'添加到我的模型'}</button></div>
   </form>}
   </div>}
  </Dialog>,wrapper.current.closest('.app')!)}
 </div>;
}

function CustomModelForm({client,saving,error,gateways,onBack,onAdd}:{client:Client;saving:boolean;error:string;gateways:Gateway[];onBack:()=>void;onAdd:(input:CustomInput)=>void}){
 const [connection,setConnection]=useState('new'),[rows,setRows]=useState<GatewayModelRow[]>([{id:0}]);
 const [expandedRows,setExpandedRows]=useState<number[]>([]);
 const [fieldError,setFieldError]=useState('');
 const [catalog,setCatalog]=useState<GatewayDiscovery|null>(null),[finding,setFinding]=useState(false);
 const [catalogError,setCatalogError]=useState(''),[catalogNote,setCatalogNote]=useState('');
 const [selected,setSelected]=useState<string[]>([]),[filter,setFilter]=useState('');
 const form=useRef<HTMLFormElement>(null);
 const discovery=useRef<AbortController|null>(null);
 const nextRow=useRef(1);
 const legacy=connection==='server';
 const visibleRows=legacy?rows.slice(0,1):rows;
 const catalogIds=catalog?.model_ids.filter(id=>!catalog.existing_model_ids.includes(id))??[];
 const filteredIds=catalogIds.filter(id=>id.toLowerCase().includes(filter.trim().toLowerCase()));
 useEffect(()=>()=>discovery.current?.abort(),[]);

 function resetDiscovery(){
  discovery.current?.abort();discovery.current=null;
  setFinding(false);setCatalog(null);setCatalogError('');setCatalogNote('');setSelected([]);setFilter('');
 }
 async function discover(){
  if(!form.current)return;
  resetDiscovery();
  const values=new FormData(form.current);
  const base_url=String(values.get('base_url')??'').trim(),api_key=String(values.get('api_key')??'').trim();
  if(connection==='new'&&(!base_url||!api_key)){
   setCatalogError('请先填写服务地址和 API Key。');return;
  }
  const controller=new AbortController();
  discovery.current=controller;setFinding(true);
  try{
   const body=connection==='new'?{base_url,api_key}:{gateway_id:connection};
   const result=await client.request<GatewayDiscovery>('/v1/model-workspace/custom-gateways/discover',
    {...json('POST',body),signal:controller.signal});
   if(!controller.signal.aborted)setCatalog(result);
  }catch(error){
   if(!controller.signal.aborted)setCatalogError(error instanceof ApiError?error.message:'暂时无法读取模型列表，请重试。');
  }finally{
   if(discovery.current===controller){discovery.current=null;setFinding(false);}
  }
 }
 function applySelection(){
  if(!form.current)return;
  const values=new FormData(form.current);
  const entered=new Set(rows.map(({id})=>String(values.get(`model_id-${id}`)??'').trim()));
  const freeRows=new Set(rows.filter(({id})=>
   !String(values.get(`model_id-${id}`)??'').trim() &&
   !String(values.get(`label-${id}`)??'').trim() && values.get(`window-${id}`)==='32768' &&
   values.get(`reserve-${id}`)==='4096' && values.get(`thinking-${id}`)==='default').map(({id})=>id));
  const newIds=selected.filter(id=>!entered.has(id));
  if(rows.length-freeRows.size+newIds.length>8){
   setCatalogError('模型目录每次最多添加 8 个，请减少选中项。');return;
  }
  const additions=newIds.map(modelId=>({id:nextRow.current++,modelId}));
  const updated=rows.map(row=>freeRows.has(row.id)?additions.shift()??row:row);
  setRows([...updated,...additions]);
  setExpandedRows(current=>current.filter(id=>updated.some(row=>row.id===id)));
  setSelected([]);setCatalog(null);setCatalogError('');setFieldError('');
  setCatalogNote(newIds.length?`已加入 ${newIds.length} 个模型。请检查设置后保存。`:'选中的模型已在目录中。');
  requestAnimationFrame(()=>document.getElementById('oria-fetch-gateway-models')?.focus());
 }

 return <form ref={form} className="model-add-form" aria-busy={saving} onInvalidCapture={event=>{
  const settings=(event.target as HTMLElement).closest<HTMLElement>('[data-model-settings]');
  if(settings?.hidden){
   const row=Number(settings.dataset.modelSettings);
   flushSync(()=>setExpandedRows(current=>[...current,row]));
  }
 }} onSubmit={event=>{
  event.preventDefault();event.stopPropagation();
  const values=new FormData(event.currentTarget);
  const read=(field:string)=>String(values.get(field)??'').trim();
  const models:ModelFields[]=[];
  for(const [index,{id:row}] of visibleRows.entries()){
   const label=read(`label-${row}`),modelId=read(`model_id-${row}`);
   const window=Number(read(`window-${row}`)),reserve=Number(read(`reserve-${row}`));
   if(!label||!modelId){setFieldError(`请填写第 ${index+1} 个模型的展示名称和 API 模型 ID。`);return;}
   if(reserve+2048>=window){
    setExpandedRows(current=>current.includes(row)?current:[...current,row]);
    setFieldError(`第 ${index+1} 个模型的上下文窗口需大于回复预留与 2,048 tokens 安全余量之和。`);
    requestAnimationFrame(()=>document.getElementById(`oria-model-window-${row}`)?.focus());
    return;
   }
   if(models.some(model=>model.model_id===modelId)){setFieldError(`第 ${index+1} 个模型的 API 模型 ID 重复。`);return;}
   models.push({label,model_id:modelId,context_window_tokens:window,output_reserve_tokens:reserve,thinking:read(`thinking-${row}`)==='disabled'?'disabled':'default'});
  }
  if(connection==='new'&&(!read('gateway_label')||!read('api_key'))){setFieldError('请填写网关名称和 API Key。');return;}
  setFieldError('');
  if(legacy)onAdd({...models[0],reuse_gateway:true});
  else if(connection==='new')onAdd({label:read('gateway_label'),base_url:read('base_url'),api_key:read('api_key'),models});
  else onAdd({gateway_id:connection,models});
 }} onChange={event=>{
  if(fieldError)setFieldError('');
  const input=event.target;
  if(input instanceof HTMLInputElement&&(input.name==='base_url'||input.name==='api_key'))resetDiscovery();
 }}>
  <fieldset disabled={saving} className="custom-model-fields">
   <label>网关连接<select value={connection} onChange={event=>{setConnection(event.target.value);resetDiscovery();}}>
    <option value="new">新建自定义网关</option>
    {gateways.map(gateway=><option key={gateway.id} value={gateway.id}>{gateway.label}</option>)}
    <option value="server">沿用 Oria 已配置的网关</option>
   </select></label>
   {connection==='new'&&<div className="gateway-config">
    <label>网关名称<input name="gateway_label" required maxLength={80} placeholder="例如：我的模型网关"/></label>
    <label>服务地址<input name="base_url" type="url" required maxLength={500} placeholder="https://provider.example/v1"/><small>支持 OpenAI Chat Completions 兼容的 HTTPS 接口。</small></label>
    <label>API Key<input name="api_key" type="password" autoComplete="new-password" required maxLength={2048}/></label>
   </div>}
   <div className="gateway-catalog">
    <div className="gateway-catalog-head"><div><h3>模型目录</h3><small>{legacy?'仅添加 Oria 已配置的模型。':'同一网关共用连接。请添加支持流式回复和工具调用的对话模型。'}</small></div>
     {!legacy&&<div className="gateway-catalog-actions">
      <button id="oria-fetch-gateway-models" type="button" className="btn" disabled={finding} onClick={()=>void discover()}><RefreshCw size={16}/>{finding?'正在获取…':'获取可用模型'}</button>
      <button type="button" className="btn" disabled={rows.length>=8} onClick={()=>{const id=nextRow.current++;setRows(current=>[...current,{id}]);requestAnimationFrame(()=>document.getElementById(`oria-model-id-${id}`)?.focus());}}><Plus size={16}/>添加一行</button>
     </div>}
    </div>
    {catalogError&&<p className="model-error" role="alert">{catalogError}</p>}
    {catalogNote&&<p className="muted" role="status">{catalogNote}</p>}
    {catalog&&<div className="gateway-discovery">
     {catalogIds.length===0?<p className="muted" role="status">{catalog.model_ids.length?'网关返回的模型已全部添加。':'网关未返回可添加的模型。你可以手动填写模型 ID。'}</p>:<>
      <p className="muted" role="status">找到 {catalogIds.length} 个可加入目录的型号。添加时会检查对话和工具调用能力。</p>
      <label>筛选模型 ID<input type="search" value={filter} onChange={event=>setFilter(event.target.value)} placeholder="输入模型 ID"/></label>
      <div className="gateway-discovery-list" role="group" aria-label="网关返回的模型">
       {filteredIds.length===0&&<p className="muted">没有匹配的模型 ID。</p>}
       {filteredIds.map(id=><label key={id}><input type="checkbox" checked={selected.includes(id)} disabled={selected.length>=8&&!selected.includes(id)} onChange={event=>setSelected(event.target.checked?[...selected,id]:selected.filter(item=>item!==id))}/><span>{id}</span></label>)}
      </div>
      <div className="gateway-catalog-actions"><button type="button" className="btn" onClick={()=>{resetDiscovery();document.getElementById('oria-fetch-gateway-models')?.focus();}}>关闭列表</button><button type="button" className="btn primary" disabled={!selected.length} onClick={applySelection}>加入目录{selected.length?`（${selected.length}）`:''}</button></div>
     </>}
    </div>}
    <div className="gateway-model-directory">
     <div className="gateway-model-line gateway-model-labels" aria-hidden="true"><span>API 模型 ID</span><span>展示名称</span></div>
     {rows.map(({id:row,modelId},index)=>{
      const expanded=expandedRows.includes(row);
      const settingsId=`oria-model-settings-${row}`;
      return <fieldset key={row} aria-label={`模型 ${index+1}`} className="gateway-model-row" hidden={legacy&&index>0} disabled={legacy&&index>0}>
       <div className="gateway-model-line">
        <input id={`oria-model-id-${row}`} name={`model_id-${row}`} aria-label={`第 ${index+1} 个 API 模型 ID`} defaultValue={modelId} required maxLength={150} placeholder="模型 ID" spellCheck={false}/>
        <input name={`label-${row}`} aria-label={`第 ${index+1} 个展示名称`} defaultValue={modelId?.slice(0,80)} required maxLength={80} placeholder="展示名称"/>
        <button type="button" className="model-mini-icon gateway-expand-row" aria-label={`${expanded?'收起':'展开'}第 ${index+1} 个模型的设置`} aria-expanded={expanded} aria-controls={settingsId} onClick={()=>setExpandedRows(current=>expanded?current.filter(id=>id!==row):[...current,row])}><ChevronDown size={16}/></button>
        <button type="button" className="model-mini-icon gateway-remove-row" aria-label={`移除第 ${index+1} 个模型`} disabled={legacy||rows.length===1} onClick={()=>{
         setRows(current=>current.filter(item=>item.id!==row));
         setExpandedRows(current=>current.filter(id=>id!==row));
         setFieldError('');
         const adjacent=rows[index+1]??rows[index-1];
         requestAnimationFrame(()=>document.getElementById(`oria-model-id-${adjacent.id}`)?.focus());
        }}><Trash2 size={16}/></button>
       </div>
       <div id={settingsId} className="model-advanced" data-model-settings={row} hidden={!expanded}>
        <div className="custom-model-grid">
         <label>上下文窗口（tokens）<input id={`oria-model-window-${row}`} name={`window-${row}`} type="number" defaultValue={32768} min={8192} max={2000000} required/></label>
         <label>回复预留（tokens）<input name={`reserve-${row}`} type="number" defaultValue={4096} min={256} max={393216} required/></label>
        </div>
        <label>思考设置<select name={`thinking-${row}`}><option value="default">使用模型默认</option><option value="disabled">关闭（需网关支持）</option></select></label>
       </div>
      </fieldset>;
     })}
    </div>
   </div>
  </fieldset>
  <p className="muted" role="status">{legacy?(saving?'正在添加模型…':'支持服务端已配置的模型。'):(saving?'正在逐一检查模型的连接和工具调用能力…':'每次最多添加 8 个模型。连接检查可能计入供应商用量；全部通过后才会保存。')}</p>
  {(fieldError||error)&&<p className="model-error" role="alert">{fieldError||error}</p>}
  <div className="model-add-actions"><button type="button" className="btn" disabled={saving} onClick={onBack}>返回</button><button type="submit" className="btn primary" disabled={saving}>{legacy?(saving?'正在添加…':'添加模型'):(saving?'正在连接…':`连接并添加 ${rows.length} 个模型`)}</button></div>
 </form>;
}
