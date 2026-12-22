import {test} from 'node:test';
import assert from 'node:assert/strict';
import {withPendingMessage} from './optimistic-messages';
import type {Message} from './model';
const pending={key:'client-one',text:'已经点发送的消息',cid:'one',created_at:'2026-11-08T12:00:00Z',view:'view-one'};
test('发送受理后立即显示，保持服务端序号并与当前会话隔离',()=>{
 const old:Message={id:'old',role:'assistant',sequence:12,body:{text:'旧回复'},created_at:pending.created_at};
 const rows=withPendingMessage([old],pending,'one');assert.equal(rows.length,2);assert.equal(rows[1].body.text,pending.text);assert.equal(rows[1].sequence,13);
 assert.deepEqual(withPendingMessage([old],pending,'two'),[old]);
});
test('准确client_message_id去重，不按相同文本误删真实重复发送',()=>{
 const receipt:Message={id:'server',role:'user',sequence:1,body:{text:pending.text},created_at:pending.created_at,client_message_id:pending.key};
 assert.deepEqual(withPendingMessage([receipt],pending,'one'),[receipt]);
 assert.equal(withPendingMessage([{...receipt,client_message_id:'another-send'}],pending,'one').length,2);
});
test('首发未回执时展示；用户打开另一个新草稿不串入旧发送',()=>{
 const first={...pending,cid:null};assert.equal(withPendingMessage([],first,null,'view-one').length,1);assert.equal(withPendingMessage([],first,null,'view-two').length,0);
});
