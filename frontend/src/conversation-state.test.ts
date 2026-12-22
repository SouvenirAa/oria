import {test} from 'node:test';
import assert from 'node:assert/strict';
import {pendingConversation,sidebarConversations} from './conversation-state';
import type {Conversation} from './model';

test('没有首发时不创建侧栏项；首发采用短主题而非完整提示词',()=>{
 assert.deepEqual(sidebarConversations([],null),[]);
 const item=pendingConversation('key','预算8000元配主机，主要玩游戏和剪辑','2026-11-07T01:00:00Z');
 assert.equal(item.id,'pending-key');assert.equal(item.title,'8000元主机配置');assert.equal(item.pending,'sending');
});
test('服务器ID协调后仅一条历史；读取真实标题优先，点击不改排序时间',()=>{
 const pending=pendingConversation('key','配主机','2026-11-07T01:00:00Z'),older={...pending,id:'older',pending:undefined,last_message_at:'2026-11-06T01:00:00Z'} as Conversation;
 assert.deepEqual(sidebarConversations([older],pending).map(row=>row.id),['pending-key','older']);
 const confirmed={...pending,id:'server',pending:undefined,title:'游戏与剪辑主机'} as Conversation;
 assert.deepEqual(sidebarConversations([older,confirmed],confirmed).map(row=>row.id),['server','older']);
 assert.equal(sidebarConversations([older,{...confirmed,title:'手动标题'}],confirmed)[0].title,'手动标题');
 assert.equal(older.last_message_at,'2026-11-06T01:00:00Z');
});
