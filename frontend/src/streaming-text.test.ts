import {test} from 'node:test';
import assert from 'node:assert/strict';
import {applyTextDelta} from './streaming-text';
import type {Run} from './model';
const run:Run={id:'r',state:'running',requirement_revision_id:'q',created_at:'now',operation_id:'o'};
test('公开正文增量按序累积、去重，新的模型答复不拼接旧草稿',()=>{
 const a=applyTextDelta(run,{message_id:'m',delta:'你好',tentative:true},1);
 const b=applyTextDelta(a,{message_id:'m',delta:'，朋友',tentative:true},2);
 assert.equal(b.live_text,'你好，朋友');assert.equal(applyTextDelta(b,{message_id:'m',delta:'重复',tentative:true},2),b);
 assert.equal(applyTextDelta(b,{message_id:'n',delta:'替换',tentative:true},3).live_text,'替换');
});
test('终态或非公开正文不能成为草稿，取消后的晚到文本不复活回答',()=>{
 for(const payload of [{reasoning_content:'secret'},{delta:'x',message_id:'m',tentative:false},{delta:42,message_id:'m',tentative:true}])assert.equal(applyTextDelta(run,payload,1),run);
 for(const state of ['cancelled','failed','succeeded']){const ended={...run,state};assert.equal(applyTextDelta(ended,{message_id:'m',delta:'late',tentative:true},1),ended);}
});
