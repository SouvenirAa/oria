import {test} from 'node:test';
import assert from 'node:assert/strict';
import type {Client} from './api';
import {ApiError} from './api';
import {withMutationJournal} from './mutations';
import {applyReplacement,previewReplacement,replacementCanApply,replacementDelta,type ReplacementPreview,type ReplacementChoice} from './replacement';
const choice:ReplacementChoice={result_id:'result',expected_requirement_revision_id:'revision',expected_build_version_id:'version',slot_key:'ram',product_id:'new',installed_quantity:2};
const preview={status:'ready',preview_sha256:'a'.repeat(64),total_minor:810001,previous_total_minor:800000,confirmations:[]} as unknown as ReplacementPreview;
test('预算不足或硬冲突不能应用，确认仅表示保留条件，不跳过冲突',()=>{
 assert.equal(replacementCanApply({...preview,status:'blocked'},true),false);
 assert.equal(replacementCanApply({...preview,status:'over_budget'},true),false);
 assert.equal(replacementCanApply({...preview,confirmations:[{message:'购买前确认BIOS'}]},false),false);
 assert.equal(replacementCanApply({...preview,confirmations:[{message:'购买前确认BIOS'}]},true),true);
 assert.equal(replacementDelta(preview),10001);assert.equal(replacementDelta({...preview,previous_total_minor:null}),null);
});
test('预览绑定准确配件与装配量，提交冻结同一预览指纹与明确新预算',async()=>{
 const seen:{path:string;body:unknown}[]=[];
 const client={request:async(path:string,o:RequestInit)=>{seen.push({path,body:JSON.parse(String(o.body))});return preview;}} as Client;
 const raised={...choice,budget_minor:820000};await previewReplacement(client,'task',raised);await applyReplacement(client,'task',raised,preview);
 assert.deepEqual(seen,[{path:'/v1/tasks/task/replacement-preview',body:raised},{path:'/v1/tasks/task/replacement-apply',body:{...raised,expected_preview_sha256:preview.preview_sha256}}]);
 assert.throws(()=>applyReplacement(client,'task',choice,{...preview,status:'over_budget'}),/先处理预算/);
});
test('提交响应丢失后复用同一指纹及幂等键，409不自动改新版本重提',async()=>{
 const values=new Map<string,string>(),storage={getItem:(k:string)=>values.get(k)??null,setItem:(k:string,v:string)=>{values.set(k,v);},removeItem:(k:string)=>{values.delete(k);}};
 const seen:{key:string|null;body:unknown}[]=[];let lost=true;
 const raw={request:async(_p:string,o:RequestInit)=>{seen.push({key:new Headers(o.headers).get('Idempotency-Key'),body:JSON.parse(String(o.body))});if(lost){lost=false;throw new TypeError('lost');}return {result_id:'new-result',version_id:'v2'};}} as Client;
 await assert.rejects(applyReplacement(withMutationJournal(raw,'user',storage),'task',choice,preview));
 await applyReplacement(withMutationJournal(raw,'user',storage),'task',choice,preview);assert.deepEqual(seen[0],seen[1]);
 raw.request=async()=>{throw new ApiError(409,'PREVIEW_CHANGED','配件或价格已变化，请重新查看预览');};
 await assert.rejects(applyReplacement(raw,'task',choice,preview),/配件或价格已变化/);
});
