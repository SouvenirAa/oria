import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {emptyMethod,methodPublicSnapshot,methodPublicationBody,digest,type MethodRoot} from './model';
import {MethodPublicPreview} from './MethodPublicPreview';
import {AutomationReportContent,reportComparison,type AutomationReport} from './AutomationReport';
import type {BuildVersion} from '../model';

test('完整公开预览与投稿共享同一冻结对象，私有扩展不进入快照',async()=>{
  const content={...emptyMethod(),title:'安装核对',summary:'先看限制',body_markdown:'核对插槽与尺寸',tags:['紧凑'],keywords:['限高'],applicability:{case:{maximum_mm:165}},evidence_requirements:{manual:['主板手册']},stop_conditions:{uncertain:'先问安装空间'},source_refs:['private-message'],id:'private-root'};
  const snapshot=methodPublicSnapshot(content,' 作者 ',' CC BY 4.0 '),root:MethodRoot={id:'s',lock_version:2,state:'draft',latest_revision_id:'r',active_revision_id:null};
  const revision={...content,id:'r',revision_number:3,content_sha256:'a'.repeat(64)};
  const body=await methodPublicationBody(root,revision,snapshot,'user_submission');
  assert.equal(body.snapshot,snapshot);assert.equal(body.snapshot_sha256,await digest(snapshot));
  assert.ok(!('source_refs' in snapshot));assert.ok(!('id' in snapshot));
  content.applicability.case.maximum_mm=999;assert.equal((snapshot.applicability.case as {maximum_mm:number}).maximum_mm,165);
  const html=renderToStaticMarkup(createElement(MethodPublicPreview,{snapshot}));
  for(const text of ['安装核对','先看限制','核对插槽与尺寸','紧凑','限高','165','主板手册','先问安装空间','作者','CC BY 4.0','主机 DIY'])assert.ok(html.includes(text),text);
  assert.ok(!html.includes('private-message'));await assert.rejects(()=>methodPublicationBody(root,revision,{...snapshot,license:''},'user_submission'),/许可/);
});
const report:AutomationReport={id:'report-id',public_summary:'本次候选已保存',generated_at:'2026-11-06T08:00:00Z',outdated_at_commit:true,
  target:{conversation_id:'private-conversation-id',task_id:'private-task-id',task_title:'客厅主机',requirement_version_number:2,build_version_id:'old-id',build_version_number:3},
  methods:[{title:'安静优先',revision_number:4,attribution:'平台作者',available:true}],candidate_build_version_id:'candidate-id',current_build_version_id:'current-id',current_build_version_number:5};
const candidate:BuildVersion={id:'candidate-id',build_id:'build-id',version_number:6,requirement_revision_id:'req-id',new_purchase_total_minor:null,pricing_mode:'reference',currency:'CNY',items:[],evaluations:[],result_summary:{confirmation_items:['安装前核对 BIOS','条件性参考']}};

test('报告比较只使用该报告同任务准确版本，不猜当前界面目标',()=>{
  assert.deepEqual(reportComparison(report),['current-id','candidate-id']);
  assert.equal(reportComparison({...report,current_build_version_id:null}),null);
  assert.equal(reportComparison({...report,current_build_version_id:'candidate-id'}),null);
});
test('报告显示冻结版本与候选确认项，隐藏身份字段且不提供自动采用',()=>{
  const html=renderToStaticMarkup(createElement(AutomationReportContent,{report,candidate,onConversation:()=>{},onOpenBuildVersion:()=>{},onCompareVersion:()=>{}}));
  for(const text of ['客厅主机','需求版本 2','配置版本 3','版本 4','版本 5','版本 6','安装前核对 BIOS','暂无价格','查看候选','与当前配置比较'])assert.ok(html.includes(text),text);
  for(const text of ['private-conversation-id','private-task-id','old-id','candidate-id','current-id','条件性参考','确认采用','自动采用'])assert.ok(!html.includes(text),text);
});
test('报告无当前基准、资料撤权与缺价时不提供虚假比较或零报价',()=>{
  const html=renderToStaticMarkup(createElement(AutomationReportContent,{report:{...report,target:null,current_build_version_id:null,methods:[{available:false}],result_payload:{availability:'unavailable'}},candidate,onConversation:()=>{},onCompareVersion:()=>{}}));
  assert.ok(html.includes('暂未取得可比较的新报价'));assert.ok(html.includes('目前不可使用'));assert.ok(html.includes('暂不能比较'));
  assert.ok(!html.includes('与当前配置比较'));assert.ok(!html.includes('¥0'));
});
