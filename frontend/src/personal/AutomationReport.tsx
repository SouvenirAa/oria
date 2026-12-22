import type {BuildVersion} from '../model';
import {confirmations} from '../model';
import {Status,useResource,type Props} from './common';
import {currency,dateLabel} from './model';

export interface AutomationReport {
  id:string;public_summary:string;generated_at:string;outdated_at_commit:boolean;candidate_build_version_id?:string|null;candidate_unavailable?:boolean;
  target?:{conversation_id:string;task_id:string;task_title:string;requirement_version_number:number;build_version_id:string|null;build_version_number:number|null}|null;
  methods?:{title?:string;revision_number?:number;attribution?:string;available:boolean}[];
  current_build_version_id?:string|null;current_build_version_number?:number|null;
  result_payload?:{availability?:string;quote?:{amount_minor:number;currency:string;observed_at:string;seller:string;package_key:string;price_kind:string}};
}
export const reportComparison=(report:AutomationReport):[string,string]|null=>report.candidate_build_version_id&&report.current_build_version_id&&report.candidate_build_version_id!==report.current_build_version_id?[report.current_build_version_id,report.candidate_build_version_id]:null;

export function AutomationReportContent({report,candidate,onConversation,onOpenBuildVersion,onCompareVersion}:{report:AutomationReport;candidate?:BuildVersion|null}&Pick<Props,'onConversation'|'onOpenBuildVersion'|'onCompareVersion'>) {
  const target=report.target,pair=reportComparison(report),quote=report.result_payload?.quote;
  const outdated=report.outdated_at_commit||!!(target?.build_version_id&&report.current_build_version_id&&target.build_version_id!==report.current_build_version_id);
  return <><small>{dateLabel(report.generated_at)}</small><h3>{report.public_summary}</h3>
    {target?<><p>检查任务：{target.task_title} · 需求版本 {target.requirement_version_number}</p><p>本次目标：{target.build_version_number!=null?`配置版本 ${target.build_version_number}`:'本次只检查需求，没有配置版本'}</p></>:<p className="muted">此报告没有可打开的任务目标；普通提醒无需配置，已失效的任务无法从报告恢复。</p>}
    <h3>本次采用的方法</h3>{report.methods?.length?report.methods.map((method,index)=><p key={index}>{method.available?`${method.title} · 版本 ${method.revision_number} · ${method.attribution}`:'当时所选方法目前不可使用，请重新选择可用版本。'}</p>):<p className="muted">本次未指定方法。</p>}
    {quote&&quote.price_kind==='current_offer'&&quote.amount_minor>0&&<p>本次现售报价：{currency(quote.amount_minor,quote.currency)} · {quote.seller}<br/>观察时间：{dateLabel(quote.observed_at)} · 销售条件：{quote.package_key}</p>}
    {report.result_payload?.availability==='unavailable'&&<p className="muted">暂未取得可比较的新报价。</p>}
    {outdated&&<p className="p-note">此报告基于上述历史目标，当前配置{report.current_build_version_number!=null?`已为版本 ${report.current_build_version_number}`:'可能已更新'}。查看报告不会切换当前结果。</p>}
    {candidate&&<><h3>本次保存的候选 · 版本 {candidate.version_number}</h3><p>{candidate.pricing_mode==='reference'?'参考新购合计':'新购合计'}：{currency(candidate.new_purchase_total_minor,candidate.currency)}</p><h3>采用前需要确认</h3>{confirmations(candidate).length?<ul>{confirmations(candidate).map(item=><li key={item}>{item}</li>)}</ul>:<p className="muted">报告未附加确认项；请打开候选核对完整配置。</p>}<p className="p-footnote">候选仅保存供你查看。采用时仍需单独确认，并核对需求是否已更新。</p></>}
    {report.candidate_unavailable&&<p className="muted">此报告曾保存候选，目前已无法访问。</p>}
    <div className="p-actions">{target?.build_version_id&&onOpenBuildVersion&&<button className="btn" onClick={()=>onOpenBuildVersion(target.build_version_id!)}>查看本次目标版本</button>}
      {target&&<button className="btn" onClick={()=>onConversation(target.conversation_id)}>回到对应对话</button>}
      {report.current_build_version_id&&onOpenBuildVersion&&<button className="btn" onClick={()=>onOpenBuildVersion(report.current_build_version_id!)}>查看当前配置</button>}
      {candidate&&onOpenBuildVersion&&<button className="btn" onClick={()=>onOpenBuildVersion(candidate.id)}>查看候选</button>}
      {candidate&&pair&&onCompareVersion&&<button className="btn" onClick={()=>onCompareVersion(...pair)}>与当前配置比较</button>}</div>
    {report.candidate_build_version_id&&!pair&&<p className="muted">没有可比较的另一份准确当前配置，暂不能比较。</p>}
  </>;
}
export function AutomationReportCard({report,...props}:{report:AutomationReport}&Props) {
  const candidate=useResource<BuildVersion>(props.client,report.candidate_build_version_id?`/v1/build-versions/${report.candidate_build_version_id}`:null);
  return <article className="card"><AutomationReportContent report={report} candidate={candidate.data} {...props}/>{report.candidate_build_version_id&&<Status loading={candidate.loading} error={candidate.error} retry={candidate.reload}/>}</article>;
}
