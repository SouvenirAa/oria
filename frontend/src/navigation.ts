import {useEffect,useState} from 'react';

export type Page='chat'|'saved'|'preferences'|'methods'|'automations'|'admin';
export interface WorkspaceLocation {page:Page;cid:string|null;entry:string;}
type Route={page:Page;cid:string|null};
type StorageLike=Pick<Storage,'getItem'|'setItem'>;
const pages:Page[]=['chat','saved','preferences','methods','automations','admin'];
const initial:Route={page:'chat',cid:null};
function valid(value:unknown):value is WorkspaceLocation {
 const row=value as WorkspaceLocation|null;
 return !!row&&pages.includes(row.page)&&typeof row.entry==='string'&&(row.cid===null||row.page==='chat'&&typeof row.cid==='string'&&/^[\w-]+$/.test(row.cid));
}
function legacy(hash:string):Route|null {
 const [page,id]=hash.replace(/^#/,'').split('/');
 if(page==='conversation'&&/^[\w-]+$/.test(id??''))return {page:'chat',cid:id};
 if(page==='new')return initial;
 return pages.includes(page as Page)?{page:page as Page,cid:null}:null;
}

/** Navigation identity is only presentation state; all data access still goes through the authenticated API. */
export class WorkspaceNavigation {
 private key:string;
 constructor(private userId:string,private history:Pick<History,'state'|'pushState'|'replaceState'>,private storage:StorageLike,private root='/'){this.key=`oria.frontend.navigation.${userId}`;}
 private saved(){try{const saved=JSON.parse(this.storage.getItem(this.key)??'null');return valid(saved)?saved:null;}catch{return null;}}
 private owned(state:unknown){const row=state as {oria?:{userId?:string;location?:unknown}}|null;return row?.oria?.userId===this.userId&&valid(row.oria.location)?row.oria.location:null;}
 private commit(location:WorkspaceLocation,push=false){
  this.history[push?'pushState':'replaceState']({oria:{userId:this.userId,location}},'',this.root);
  this.storage.setItem(this.key,JSON.stringify(location));return location;
 }
 restore(hash='',state:unknown=this.history.state){
  const old=legacy(hash),location=old?{...old,entry:crypto.randomUUID()}:this.owned(state)??this.saved()??{...initial,entry:crypto.randomUUID()};
  return this.commit(location);
 }
 navigate(page:Page,cid:string|null=null){return this.commit({page,cid:page==='chat'?cid:null,entry:crypto.randomUUID()},true);}
}
export function useWorkspaceNavigation(userId:string){
 const [navigation]=useState(()=>new WorkspaceNavigation(userId,history,sessionStorage));
 const [location,setLocation]=useState(()=>navigation.restore(window.location.hash));
 useEffect(()=>{const pop=(event:PopStateEvent)=>setLocation(navigation.restore('',event.state));const hash=()=>setLocation(navigation.restore(window.location.hash));window.addEventListener('popstate',pop);window.addEventListener('hashchange',hash);return()=>{window.removeEventListener('popstate',pop);window.removeEventListener('hashchange',hash);};},[navigation]);
 return {location,navigate:(page:Page,cid?:string)=>setLocation(navigation.navigate(page,cid??null))};
}
