import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {stepLabel,activityLabel,visibleActivities,currentActivity,activitySummary,activityHistorySummary,ActivityTimeline,activitySections,operationGroupLabel} from './RunProgress';
import type {Run} from './model';

test('步骤完成、采用及历史修订是不同事实，停止不冒充成功',()=>{
 const ready={step_key:'research',title:'核对资料',description:'',execution:{state:'result_ready',adoption_state:'pending',current_adoption:false,reused_from_step_execution_id:null,artifact:null}};
 assert.equal(stepLabel(ready,true,false),'已完成，尚未用于结果');
 const accepted={...ready,execution:{...ready.execution,adoption_state:'accepted',current_adoption:true}};
 assert.equal(stepLabel(accepted,true,false),'已用于本次结果');assert.equal(stepLabel(accepted,false,false),'历史步骤已完成');
 assert.equal(stepLabel({...ready,execution:{...ready.execution,state:'running'}},true,true),'已停止');
 assert.equal(stepLabel({...ready,execution:{...ready.execution,artifact:{available:false,summary:null,claims:[],conditions:[],unresolved:[],references:[]}}},true,false),'结果目前不可用');
});
test('专家进度按实际阶段与结果返回显示，不把记录进度说成调用工具或采用结论',()=>{
 assert.equal(activityLabel({sequence:1,source_kind:'run.checkpoint',phase:'retrieval'}),'已进入资料检索阶段');
 assert.equal(activityLabel({sequence:2,source_kind:'expert.result_ready'}),'核对结果已返回');
 assert.equal(activityLabel({sequence:3,source_kind:'run.status',state:'succeeded'}),'已完成');
 assert.equal(activityLabel({sequence:4,source_kind:'private.reasoning'}),'处理状态已更新');
});

test('无计划的主控工具活动仍可显示，同次工具结束替换开始且不复制调用记录',()=>{
 const activities=visibleActivities([{sequence:1,tool_call_id:'search',label:'检索商品',state:'running'},
  {sequence:2,tool_call_id:'solve',label:'比较配置',state:'running'},
  {sequence:3,tool_call_id:'search',label:'检索商品',state:'succeeded'},
  {sequence:4,source_kind:'private.reasoning'}]);
 assert.equal(activities.length,2);assert.equal(activities[0].tool_call_id,'search');assert.equal(activities[0].state,'succeeded');
 assert.equal(activities[1].tool_call_id,'solve');assert.equal(activityLabel(activities[0]),'检索商品 · 操作完成');
});

test('业务进度按持久sequence显示短说明，同activity_id更新不重复且不让旧运行中工具盖住新阶段',()=>{
 const rows=visibleActivities([
  {sequence:1,tool_call_id:'build',label:'组合主机',state:'running'},
  {sequence:2,source_kind:'business.activity',activity_id:'candidates',label:'检索候选',summary:'正在检索CPU与显卡候选',state:'running'},
  {sequence:3,source_kind:'business.activity',activity_id:'candidates',label:'候选已找到',summary:'已找到适用候选，正在核对容量与预算',state:'succeeded'},
  {sequence:4,source_kind:'business.activity',activity_id:'validation',label:'核对安装条件',summary:'正在核对插槽、供电和安装尺寸',state:'running'},
  {sequence:5,source_kind:'private.reasoning',label:'秘密推理',summary:'不能出现'}]);
 assert.equal(rows.length,3);assert.equal(rows[1].first_sequence,2);assert.equal(rows[1].sequence,3);
 const current=currentActivity(rows,{state:'running'} as Run)!;
 assert.equal(current.activity_id,'validation');assert.equal(activitySummary(current),'正在核对插槽、供电和安装尺寸');
 assert.equal(currentActivity(rows,{state:'failed'} as Run),null);
});

test('业务完成事件未提供新说明时不沿用上一条正在执行的文本',()=>{
 const rows=visibleActivities([{sequence:1,source_kind:'business.activity',activity_id:'search',label:'检索CPU',summary:'正在检索CPU候选',state:'running'},
  {sequence:2,source_kind:'business.activity',activity_id:'search',label:'CPU候选已返回',state:'succeeded'}]);
 assert.equal(rows.length,1);assert.equal(rows[0].summary,undefined);assert.equal(activitySummary(rows[0]),'CPU候选已返回 · 操作完成');
 assert.equal(activitySummary({sequence:1,source_kind:'business.activity',label:'筛选CPU候选',state:'running'}),'正在筛选CPU候选');
 const interrupted={sequence:2,source_kind:'business.activity',label:'筛选CPU候选',summary:'正在筛选CPU候选',state:'failed'};
 assert.equal(activitySummary(interrupted),'筛选CPU候选 · 暂未完成');assert.equal(activityHistorySummary(interrupted),'中断时：正在筛选CPU候选');
});

test('模型整理活动使用真实公开短说明，按准确请求归并且不展示隐藏推理',()=>{
 const activities=visibleActivities([
  {sequence:1,activity_id:'attempt:model-1',source_kind:'model.activity',label:'整理回答',summary:'正在整理回答',state:'running'},
  {sequence:2,activity_id:'attempt:model-1',source_kind:'model.activity',label:'整理回答',summary:'已整理本步',state:'succeeded',public_note:'先核对接口，再比较候选。'},
  {sequence:3,activity_id:'attempt:model-2',source_kind:'model.activity',label:'整理回答',summary:'正在整理回答',state:'running'},
  {sequence:4,source_kind:'model.reasoning',label:'秘密推理',summary:'PRIVATE'}]);
 assert.equal(activities.length,2);assert.equal(activities[0].public_note,'先核对接口，再比较候选。');
 assert.equal(activitySummary(activities[0]),'已整理本步');
 assert.equal(activitySummary(currentActivity(activities,{state:'running'} as Run)!),'正在整理回答');
 assert.equal(currentActivity(activities,{state:'cancelled'} as Run),null);
});

test('公开说明与工具按首次sequence穿插，累计更新原位替换且过滤私有推理',()=>{
 const activities=[
  {sequence:1,activity_id:'model-a',source_kind:'model.activity',label:'比较候选',state:'running',public_note:'我先比较'},
  {sequence:2,activity_id:'model-a',source_kind:'model.activity',label:'比较候选',state:'running',public_note:'我先比较游戏性能，再检查供电。'},
  {sequence:3,activity_id:'model-a',source_kind:'model.activity',label:'比较候选',state:'succeeded'},
  {sequence:4,tool_call_id:'solve',source_kind:'tool.started',label:'组合配置',state:'running',public_note:'工具字段不能冒充模型说明'},
  {sequence:5,activity_id:'model-b',source_kind:'model.activity',label:'审阅配置',state:'succeeded',public_note:'这套配置保留了内存容量。'},
  {sequence:6,activity_id:'private',source_kind:'model.reasoning',label:'隐藏推理',public_note:'PRIVATE'},
 ];
 const html=renderToStaticMarkup(createElement(ActivityTimeline,{activities}));
 assert.ok(html.includes('我先比较游戏性能，再检查供电。'));assert.ok(html.includes('这套配置保留了内存容量。'));
 assert.ok(!html.includes('PRIVATE'));assert.ok(!html.includes('工具字段不能冒充模型说明'));
 assert.equal((html.match(/我先比较/g)??[]).length,1);
 assert.ok(html.indexOf('我先比较')<html.indexOf('组合配置'));assert.ok(html.indexOf('组合配置')<html.indexOf('这套配置保留'));
 assert.equal(renderToStaticMarkup(createElement(ActivityTimeline,{activities:[]})),'');
});

test('持久投影携带first_sequence时保留原始穿插位置，当前阶段仅出现一次',()=>{
 const activities=[
  {sequence:9,first_sequence:3,activity_id:'read',source_kind:'business.activity',label:'读取规格',state:'succeeded'},
  {sequence:10,first_sequence:1,activity_id:'model',source_kind:'model.activity',label:'整理回答',state:'succeeded',public_note:'我先查找规格。'},
  {sequence:11,first_sequence:8,activity_id:'check',source_kind:'business.activity',label:'核对安装条件',state:'running'},
 ];
 assert.deepEqual(visibleActivities(activities).map(x=>x.activity_id),['model','read','check']);
 const html=renderToStaticMarkup(createElement(ActivityTimeline,{activities,current:activities[2]}));
 assert.ok(html.indexOf('我先查找规格')<html.indexOf('正在核对安装条件'));
 assert.ok(!html.includes('读取规格'));assert.ok(html.includes('2 项操作'));
 assert.equal((html.match(/正在核对安装条件/g)??[]).length,1);assert.equal((html.match(/role="status"/g)??[]).length,1);
});

test('仅相邻实际操作分组，公开说明保持位置及边界，重复状态不增加计数',()=>{
 const activities=[
  {sequence:1,activity_id:'note-a',source_kind:'model.activity',label:'说明',public_note:'先核对'},
  {sequence:2,activity_id:'read',source_kind:'business.activity',label:'读目录',state:'running'},
  {sequence:3,tool_call_id:'search',label:'查显卡',state:'running'},
  {sequence:4,activity_id:'note-b',source_kind:'model.activity',label:'说明',public_note:'再比较'},
  {sequence:5,activity_id:'check',label:'核对预算',state:'running'},
  {sequence:6,activity_id:'read',source_kind:'business.activity',label:'读目录',state:'succeeded'},
 ];
 const sections=activitySections(activities);
 assert.deepEqual(sections.map(section=>[section.kind,section.items.map(activity=>activity.activity_id??activity.tool_call_id)]),
  [['note',['note-a']],['operations',['read','search']],['note',['note-b']],['operations',['check']]]);
 assert.equal(sections[1].key,'read');assert.equal(sections[1].items.length,2);
});

test('操作组默认收起，说明可见，单条操作保持直接显示',()=>{
 const html=renderToStaticMarkup(createElement(ActivityTimeline,{activities:[
  {sequence:1,activity_id:'n',source_kind:'model.activity',label:'说明',public_note:'先按预算筛选'},
  {sequence:2,activity_id:'a',label:'读目录',state:'succeeded'},
  {sequence:3,activity_id:'b',label:'查显卡',state:'succeeded'},
  {sequence:4,activity_id:'n2',source_kind:'model.activity',label:'说明',public_note:'接下来复核'},
  {sequence:5,activity_id:'c',label:'确认保存',state:'running'},
 ]}));
 assert.ok(html.includes('先按预算筛选'));assert.ok(html.includes('接下来复核'));
 assert.ok(html.includes('已完成 2 项操作'));assert.ok(html.includes('aria-expanded="false"'));
 assert.ok(!html.includes('读目录'));assert.ok(!html.includes('查显卡'));assert.ok(html.includes('确认保存'));
 assert.ok(html.indexOf('先按预算筛选')<html.indexOf('已完成 2 项操作'));assert.ok(html.indexOf('已完成 2 项操作')<html.indexOf('接下来复核'));
});

test('收起摘要保留当前阶段，部分失败不声称全部成功，终态不显示仍在执行',()=>{
 const items=[{sequence:1,activity_id:'a',label:'读目录',state:'succeeded'},
  {sequence:2,activity_id:'b',source_kind:'business.activity',label:'核对预算',state:'running',summary:'正在核对预算'}];
 assert.equal(operationGroupLabel(items,items[1]),'正在核对预算 · 2 项操作');
 assert.equal(operationGroupLabel(items,null),'已完成 1 / 2 项操作');
 assert.equal(operationGroupLabel([{...items[0]},{...items[1],state:'failed'}]),'已完成 1 / 2 项操作');
 assert.equal(operationGroupLabel(items.map(item=>({...item,state:'succeeded'}))),'已完成 2 项操作');
});
