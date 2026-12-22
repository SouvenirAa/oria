import {test} from 'node:test';
import assert from 'node:assert/strict';
import {budgetNotice,decimalMinor,money,sortedConversations,confirmations,terminal,runLabel,progressLabel,runFailureMessage,type Conversation,type BuildVersion,type Run} from './model';
test('金额以分计算，未知不写零，输入精度与非法金额有门槛',()=>{
 assert.equal(decimalMinor('12.01'),1201);assert.equal(decimalMinor(''),null);assert.equal(money(null),'暂无价格');assert.throws(()=>decimalMinor('1.001'));assert.throws(()=>decimalMinor('-4'));assert.throws(()=>decimalMinor('0'));
});
test('会话按最后用户消息排序，与点击或模型完成无关',()=>{
 const rows=[{id:'older',created_at:'2026-01-01',last_message_at:'2026-11-01'},{id:'newer',created_at:'2026-10-01',last_message_at:'2026-10-20'}] as Conversation[];
 assert.deepEqual(sortedConversations(rows).map(x=>x.id),['older','newer']);assert.equal(rows[0].id,'older');
});
test('兼容确认保留具体动作，不渲染内部资格标签',()=>{
 const version={result_summary:{confirmation_items:['购买前确认BIOS版本','政策参考','购买前确认BIOS版本']}} as unknown as BuildVersion;
 assert.deepEqual(confirmations(version),['购买前确认BIOS版本']);
});
test('正式成功终态停止订阅，具体确认从持久展示投影读取',()=>{
 assert.ok(terminal('succeeded'));assert.equal(runLabel.succeeded,'已完成');assert.ok(!terminal('waiting_user'));
 const version={result_summary:{public_presentation:{confirmation_section:{items:[{message:'购买前核对显卡安装空间'}]}}}} as unknown as BuildVersion;
 assert.deepEqual(confirmations(version),['购买前核对显卡安装空间']);
});
test('进度只投影实际公开阶段，不编造动作、ETA或展示未知内部字段',()=>{
 assert.equal(progressLabel({state:'running',phase:'retrieval'} as Run),'正在检索商品和依据');
 assert.equal(progressLabel({state:'queued',queue_wait_ms:2560} as Run),'正在排队，已累计等待 2 秒');
 assert.equal(progressLabel({state:'running',phase:'private_checkpoint'} as Run),'');
 assert.equal(progressLabel({state:'cancelled',phase:'solving'} as Run),'');
});
test('模型额度不足具体说明且不混为采购预算或调用次数',()=>{
 assert.equal(runFailureMessage('COST_LIMIT'),'本次模型调用额度不足，尚未完成处理，请稍后重试。');
 assert.equal(runFailureMessage('MODEL_BUDGET_EXHAUSTED'),'本次处理未完成，请稍后重试。');
 assert.ok(!runFailureMessage('COST_LIMIT').includes('COST_LIMIT'));
 assert.equal(runFailureMessage('MODEL_CALLS_PAUSED'),'模型服务当前未启用，本次尚未生成回答。');
 assert.equal(runFailureMessage('private-provider-text'),'本次处理未完成，请稍后重试。');
});

test('运行失败优先使用服务器公开原因，未知错误不虚构已有答案或配置',()=>{
 assert.equal(runFailureMessage('CONTRACT_REJECTED','本次模型没有返回可用回答，请稍后重试。'),'本次模型没有返回可用回答，请稍后重试。');
 const unknown=runFailureMessage('PRIVATE_FAILURE');assert.ok(!unknown.includes('已有'));assert.ok(!unknown.includes('PRIVATE_FAILURE'));
});

test('求解策略未就绪显示明确安全原因，不泄露内部策略文件或哈希',()=>{
 assert.equal(runFailureMessage('SOLVER_POLICY_UNAVAILABLE'),'配置生成服务尚未就绪，本次未生成新方案。请稍后重试。');
 assert.ok(!runFailureMessage('SOLVER_POLICY_UNAVAILABLE').includes('SOLVER_POLICY_UNAVAILABLE'));
});

test('预算偏低说明只采用冻结公开展示文字，无说明不自行推断',()=>{
 assert.equal(budgetNotice({result_summary:{public_presentation:{budget_notice:' 当前价格低于参考区间，建议核对需求。 '}}} as unknown as BuildVersion),'当前价格低于参考区间，建议核对需求。');
 assert.equal(budgetNotice({result_summary:{public_presentation:{budget_notice:100}}} as unknown as BuildVersion),'');assert.equal(budgetNotice(),'');
});
