import {test} from 'node:test';
import assert from 'node:assert/strict';
import {WorkspaceNavigation} from './navigation';
function fixture(){const storage=new Map<string,string>(),entries:{state:unknown;url?:string|URL|null}[]=[];const history={state:null as unknown,pushState(state:unknown,_title:string,url?:string|URL|null){this.state=state;entries.push({state,url});},replaceState(state:unknown,_title:string,url?:string|URL|null){this.state=state;entries.push({state,url});}};return {history,entries,storage:{getItem:(key:string)=>storage.get(key)??null,setItem:(key:string,value:string)=>{storage.set(key,value);}}};}
test('旧会话链接迁移到根地址并可刷新恢复',()=>{
 const f=fixture(),nav=new WorkspaceNavigation('user-one',f.history,f.storage),location=nav.restore('#conversation/abc-123');assert.equal(location.cid,'abc-123');assert.equal(f.entries.at(-1)?.url,'/');
 assert.deepEqual(new WorkspaceNavigation('user-one',f.history,f.storage).restore(),location);
});
test('根地址下保存不同历史状态，前后退恢复会话与页面',()=>{
 const f=fixture(),nav=new WorkspaceNavigation('user-one',f.history,f.storage);nav.restore();const one=nav.navigate('chat','one'),prior=f.history.state;nav.navigate('saved');
 assert.deepEqual(nav.restore('',prior),one);assert.equal(nav.restore('',f.entries.at(-2)?.state).page,'saved');assert.ok(f.entries.every(entry=>entry.url==='/'));
});
test('账号隔离且损坏存储不成为授权或导航身份',()=>{
 const f=fixture();new WorkspaceNavigation('user-one',f.history,f.storage).navigate('chat','private-one');const second=new WorkspaceNavigation('user-two',f.history,f.storage);assert.equal(second.restore().cid,null);
 f.storage.setItem('oria.frontend.navigation.user-three','broken');assert.equal(new WorkspaceNavigation('user-three',f.history,f.storage).restore().page,'chat');
});
test('同一个新建入口有独立历史身份，晚到首发不能接管新草稿',()=>{
 const f=fixture(),nav=new WorkspaceNavigation('user-one',f.history,f.storage);assert.notEqual(nav.navigate('chat').entry,nav.navigate('chat').entry);
});
