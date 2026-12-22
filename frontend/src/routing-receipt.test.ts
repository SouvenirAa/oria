import {test} from 'node:test';
import assert from 'node:assert/strict';
import {isRoutingReceipt} from './routing-receipt';
import type {Message} from './model';
test('历史回执只按角色、路由身份和固定合同识别，不隐藏普通同文消息',()=>{
 const receipt={id:'receipt',sequence:2,created_at:'2026-11-08T00:00:00Z',role:'assistant',client_message_id:'route:source',body:{text:'已记录本次需求。',routing_decision_id:'decision'}} as Message;
 assert.equal(isRoutingReceipt(receipt),true);
 assert.equal(isRoutingReceipt({...receipt,role:'user'}),false);
 assert.equal(isRoutingReceipt({...receipt,client_message_id:null}),false);
 assert.equal(isRoutingReceipt({...receipt,body:{text:'已记录本次需求。'}}),false);
});
