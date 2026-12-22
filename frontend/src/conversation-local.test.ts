import {test} from 'node:test';
import assert from 'node:assert/strict';
import {clearConversationLocal} from './conversation-local';
test('删除仅清本账户准确会话草稿/待发送和操作回执，保留其他会话',()=>{
 const data=new Map<string,string>();const storage={getItem:(k:string)=>data.get(k)??null,setItem:(k:string,v:string)=>{data.set(k,v);},removeItem:(k:string)=>{data.delete(k);}};
 storage.setItem('oria.frontend.drafts.u',JSON.stringify({one:'私有内容',two:'保留'}));storage.setItem('oria.frontend.pending.u',JSON.stringify({cid:'one',text:'待发'}));
 storage.setItem('oria.frontend.commands.u',JSON.stringify({version:1,records:{a:{signature:JSON.stringify({cid:'one'}),slots:{}},b:{signature:'{}',slots:{read:{value:{conversation_id:'two'}}}},c:{signature:'{}',slots:{write:{path:'/v1/conversations/one/messages'}}}}}));
 storage.setItem('oria.frontend.drafts.other',JSON.stringify({one:'其他用户'}));clearConversationLocal(storage,'u','one');
 assert.deepEqual(JSON.parse(storage.getItem('oria.frontend.drafts.u')!),{two:'保留'});assert.equal(storage.getItem('oria.frontend.pending.u'),null);assert.deepEqual(Object.keys(JSON.parse(storage.getItem('oria.frontend.commands.u')!).records),['b']);assert.match(storage.getItem('oria.frontend.drafts.other')!,/其他用户/);
});
