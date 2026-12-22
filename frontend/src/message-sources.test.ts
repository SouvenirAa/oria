import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {MessageContent,messageSources} from './MessageContent';
import type {Message} from './model';

const id='a1234567-1234-1234-1234-123456789abc';
const message=(citations:unknown,role='assistant')=>({id:'answer',role,sequence:2,created_at:'2026-11-07T00:00:00Z',body:{text:'DDR5不能插入DDR4插槽。',result:{kind:'knowledge_answer',text:'DDR5不能插入DDR4插槽。',citations}}}) as Message;

test('回答引用按合同chunk UUID回查knowledge，不误用evidence表或原始归档路径',()=>{
 const refs=messageSources(message([{evidence_id:id,source_title:'主板用户手册',source_url:'https://example.invalid/source',content_ref:'D:/PRIVATE.pdf',locator_text:'PRIVATE LOCATION'},
  {evidence_id:id.toUpperCase(),source_title:'重复来源'},{evidence_id:'../../private',source_title:'非法来源'},null]));
 assert.deepEqual(refs,[{kind:'knowledge',id,label:'主板用户手册'}]);
 assert.ok(!JSON.stringify(refs).includes('PRIVATE'));assert.deepEqual(messageSources(message({evidence_id:id})),[]);
 for(const role of ['user','tool','system'])assert.deepEqual(messageSources(message([{evidence_id:id}],role)),[]);
});

test('缺标题采用来源序号，仅取8个去重合法来源，安全纯文本保留型号与文案',()=>{
 const citations=Array.from({length:10},(_,n)=>({evidence_id:`a1234567-1234-1234-1234-${String(n).padStart(12,'0')}`,source_title:n===0?'':`手册${n}`}));
 const refs=messageSources(message(citations));assert.equal(refs.length,8);assert.equal(refs[0].label,'来源1');assert.equal(refs[7].label,'手册7');
 const html=renderToStaticMarkup(createElement(MessageContent,{message:message([{evidence_id:id,source_title:'手册 <img src=x onerror=alert(1)>',content:'PRIVATE BODY',content_ref:'PRIVATE PATH'}]),onOpen:()=>{}}));
 assert.ok(html.indexOf('DDR5不能')<html.indexOf('查看依据'));
 assert.ok(html.includes('&lt;img'));assert.ok(!html.includes('<img'));assert.ok(!html.includes('PRIVATE'));
});

test('真实body.result引用优先，非知识结果不能混入旧顶层来源；仅无result时兼容历史顶层',()=>{
 const nested=message([{evidence_id:id,source_title:'正式嵌套来源'}]);
 nested.body.citations=[{evidence_id:'b1234567-1234-1234-1234-123456789abc',source_title:'旧顶层来源'}];
 assert.deepEqual(messageSources(nested).map(ref=>ref.label),['正式嵌套来源']);
 const empty=message([]);empty.body.citations=nested.body.citations;assert.deepEqual(messageSources(empty),[]);
 const build=message([]);build.body.result={kind:'build_answer',citations:[{evidence_id:id}]};build.body.citations=nested.body.citations;assert.deepEqual(messageSources(build),[]);
 const legacy=message([]);delete legacy.body.result;legacy.body.citations=[{evidence_id:id,source_title:'历史顶层来源'}];
 assert.deepEqual(messageSources(legacy),[{kind:'knowledge',id,label:'历史顶层来源'}]);
});

test('实际纯哈希PDF与HTML标题回退来源序号，不改变准确UUID或正常手册标题',()=>{
 const refs=messageSources(message([
  {evidence_id:id,source_title:'Micron DDR5技术资料'},
  {evidence_id:'b1234567-1234-1234-1234-123456789abc',source_title:'a'.repeat(64)+'.pdf'},
  {evidence_id:'c1234567-1234-1234-1234-123456789abc',source_title:'b'.repeat(64)+'.html'},
  {evidence_id:'d1234567-1234-1234-1234-123456789abc',source_title:'ASUS用户手册.pdf'}]));
 assert.deepEqual(refs.map(ref=>ref.label),['Micron DDR5技术资料','来源2','来源3','ASUS用户手册.pdf']);
 assert.equal(refs[1].id,'b1234567-1234-1234-1234-123456789abc');assert.equal(refs[1].kind,'knowledge');
});
