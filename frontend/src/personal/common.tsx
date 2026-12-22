import {useEffect,useRef,useState,type ReactNode} from 'react';
import {ChevronLeft,ChevronRight,RefreshCw} from 'lucide-react';
import type {Client} from '../api';

export interface MethodBinding {ref:{skill_id:string;revision_id:string;publication_id?:string;content_sha256:string};origin:'explicit_personal'|'explicit_platform'|'explicit_community';}
export interface Props {client:Client;onSavedResultsChanged?:()=>void;onConversation:(id:string)=>void;onResult?:(id:string)=>void;onOpenBuildVersion?:(id:string)=>void;onCompareVersion?:(leftId:string,rightId:string)=>void;onUseMethod?:(binding:MethodBinding,title:string)=>void;}
export function useResource<T>(client:Client,path:string|null) {
  const [stored,setData]=useState<{path:string;value:T}|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true),[revision,reload]=useState(0);
  useEffect(()=>{const cancel=new AbortController();setError('');if(!path){setLoading(false);return()=>cancel.abort();}setLoading(true);
    client.request<T>(path,{signal:cancel.signal}).then(x=>{if(!cancel.signal.aborted){setData({path,value:x});setLoading(false);}}).catch(e=>{if(!cancel.signal.aborted){setError(message(e));setLoading(false);}});
    return()=>cancel.abort();},[client,path,revision]);
  return {data:stored?.path===path?stored.value:null,error,loading,reload:()=>reload(x=>x+1)};
}
export function message(error:unknown) {return error instanceof Error?error.message:'操作暂未完成，请稍后重试。';}
export function Status({error,loading,retry}:{error:string;loading:boolean;retry:()=>void}) {return error?<div className="error-banner" role="alert">{error}<button className="btn" onClick={retry}><RefreshCw size={15}/>重试</button></div>:loading?<p className="muted" role="status">正在读取…</p>:null;}
export function Pager({page,total,size=6,onPage}:{page:number;total:number;size?:number;onPage:(p:number)=>void}) {const count=Math.max(1,Math.ceil(total/size));return <nav className="p-pagination" aria-label="分页"><span>共 {total} 项 · 第 {page} / {count} 页</span><div><button className="btn" disabled={page<=1} onClick={()=>onPage(page-1)}><ChevronLeft size={16}/>上一页</button><button className="btn" disabled={page>=count} onClick={()=>onPage(page+1)}>下一页<ChevronRight size={16}/></button></div></nav>;}
export function Empty({children}:{children:ReactNode}) {return <div className="p-empty">{children}</div>;}
export function useMutation(){const[busy,setBusy]=useState(false),[error,setError]=useState(''),[note,setNote]=useState('');const lock=useRef(false);async function run(action:()=>Promise<void>){if(lock.current)return;lock.current=true;setBusy(true);setError('');setNote('');try{await action();}catch(e){setError(message(e));}finally{lock.current=false;setBusy(false);}}return {busy,error,setError,note,setNote,run};}
