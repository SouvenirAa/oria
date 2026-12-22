import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {BuildVersionContent,Compare,frozenPerformance,confirmationDifference,mediaUrl,ProductDialog,readVersionProduct,historyProductPath,type Product} from './VersionPanels';
import {archiveContentPath,ResultConflictSummary} from './ResultPanel';
import type {BuildVersion,BuildItem} from './model';
import {createClient} from './api';
const item={id:'item',slot_key:'CPU',category:'CPU',product_id:'product',purchase_quantity:1,installed_quantity:1,locked:false,acquisition:'new',unit_price_minor:10000,purchase_cost_minor:10000,fact_snapshot:{product_name:'冻结样本处理器',benchmark:{value:'12345',original_unit:'分',metric_id:'private-metric',value_kind:'estimated'}}} as BuildItem;
const left:BuildVersion={id:'left-id',build_id:'left-build',version_number:2,requirement_revision_id:'requirement',new_purchase_total_minor:10000,pricing_mode:'reference',currency:'CNY',items:[item],evaluations:[],result_summary:{confirmation_items:['安装前确认 BIOS','安装前核对机箱空间','条件性参考']}};
const right:BuildVersion={...left,id:'right-id',build_id:'right-build',version_number:1,items:[{...item,fact_snapshot:{product_name:'冻结样本处理器',benchmark:{value:'23456',original_unit:'分'}}}],result_summary:{confirmation_items:['安装前确认 BIOS','先核对散热高度']}};

test('比较分别展示两版冻结性能与条件，遗漏条件不声称已解决',()=>{
  assert.deepEqual(confirmationDifference(left,right),{added:['先核对散热高度'],leftOnly:['安装前核对机箱空间']});
  const html=renderToStaticMarkup(createElement(Compare,{data:{left,right,added:[],removed:[],changed:[],unchanged:[],new_purchase_delta_minor:null}}));
  for(const text of ['12,345','23,456','左侧版本 2','右侧版本 1','安装前核对机箱空间','先核对散热高度','不代表已解决','暂无可比较的金额'])assert.ok(html.includes(text),text);
  for(const text of ['estimated','private-metric','条件性参考'])assert.ok(!html.includes(text),text);
  const other=renderToStaticMarkup(createElement(Compare,{data:{left,right:{...right,pricing_mode:'current_purchase'},added:[],removed:[],changed:[],unchanged:[],new_purchase_delta_minor:0}}));assert.ok(other.includes('不能直接作差'));
});
test('只读配置保留准确版本，不展示变更或采用按钮；未知性能不补零',()=>{
  assert.deepEqual(frozenPerformance({...left,items:[{...item,fact_snapshot:{benchmark:{value:null}}}]}),[]);
  const html=renderToStaticMarkup(createElement(BuildVersionContent,{version:left}));
  assert.ok(html.includes('冻结样本处理器'));assert.ok(html.includes('12,345'));for(const text of ['更换','锁定','采用候选'])assert.ok(!html.includes(text));
});
test('商品图和原件地址严格限定同源白名单与准确资料类型',()=>{
  const id='12345678-1234-1234-1234-123456789abc';assert.equal(mediaUrl('/api',id),`/api/v1/media/${id}/content`);
  for(const base of ['https://external.example','//external.example','/api/../private'])assert.equal(mediaUrl(base,id),null);
  assert.equal(mediaUrl('/api','../secret'),null);assert.equal(archiveContentPath('knowledge',id,`/v1/knowledge/${id}/content`),`/v1/knowledge/${id}/content`);
  assert.equal(archiveContentPath('evidence',id,`/v1/knowledge/${id}/content`),null);assert.equal(archiveContentPath('evidence',id,'https://external.example'),null);
});
test('商品图片切换提供主图与最多七张详情图的具名按钮',()=>{
  const product:Product={product:{name:'图片样本'},specs:null,price:{captured_at:null,source:null,pricing_mode:'reference'},media:{images:Array.from({length:10},(_,index)=>({asset_id:`12345678-1234-1234-1234-${String(index).padStart(12,'0')}`,role:index?'detail':'main'}))},performance:{primary:null,metrics:[]}};
  const html=renderToStaticMarkup(createElement(ProductDialog,{product,client:createClient('/api',()=>''),apiBase:'/api',close:()=>{}}));
  assert.ok(html.includes('详情图 7'));assert.ok(!html.includes('详情图 8'));assert.ok(html.includes('aria-pressed="true"'));assert.ok(html.includes('/api/v1/media/'));
});
test('准确版本商品详情读取独立当前档案，不把当前值回填冻结配置',async()=>{
 const version='12345678-1234-1234-1234-123456789abc',productId='22345678-1234-1234-1234-123456789abc';
 const current:Product={product:{name:'当前档案名称'},specs:{capacity:2048},price:{captured_at:null,source:null,pricing_mode:'reference'},media:{images:[]},performance:{primary:null,metrics:[]}};
 let url='';const client=createClient('/api',()=>'',async(u)=>{url=String(u);return Response.json({scope:'historical_version_context',build_version_id:version,frozen_item:{product_id:productId,fact_snapshot:{capacity:1024},unit_price_minor:10000},current_catalog:current});});
 const archive=await readVersionProduct(client,version,productId);assert.equal(url,'/api'+historyProductPath(version,productId));assert.equal(archive.product.name,'当前档案名称');assert.equal(archive.specs?.capacity,2048);assert.deepEqual(archive.history,{versionId:version,productId});assert.equal(item.unit_price_minor,10000);assert.equal(item.fact_snapshot.product_name,'冻结样本处理器');
 assert.throws(()=>historyProductPath('../wrong',productId));
 const wrong=createClient('/api',()=>'',async()=>Response.json({scope:'historical_version_context',build_version_id:productId,frozen_item:{product_id:productId},current_catalog:current}));await assert.rejects(()=>readVersionProduct(wrong,version,productId),/身份不一致/);
 const html=renderToStaticMarkup(createElement(ProductDialog,{product:archive,client,apiBase:'/api',close:()=>{}}));assert.ok(html.includes('保存配置的金额、数量和规格保持原版本'));
});

test('冲突提示保留操作前预算与锁件数量，明确当前差异且不自动重提',()=>{
  const before={id:'private-old',budget_minor:800000,payload:{locked_items:['a']}},after={id:'private-new',budget_minor:900000,payload:{locked_items:['a','b']}};
  const html=renderToStaticMarkup(createElement(ResultConflictSummary,{before,after}));
  for(const text of ['¥8,000','¥9,000','1 件','2 件','原配置版本','不会自动重提'])assert.ok(html.includes(text),text);
  assert.ok(!html.includes('private-old'));assert.ok(!html.includes('private-new'));
  const unknown=renderToStaticMarkup(createElement(ResultConflictSummary,{before:{...before,budget_minor:null},after:null}));assert.ok(unknown.includes('未设上限'));assert.ok(unknown.includes('无法读取'));assert.ok(!unknown.includes('¥0'));
});
