import {domainName,type MethodPublicSnapshot} from './model';

export function MethodPublicPreview({snapshot}:{snapshot:MethodPublicSnapshot}) {
  return <article aria-label="将公开的方法内容"><h3>{snapshot.title}</h3><p>{snapshot.summary}</p>
    <p>适用品类：{snapshot.domain_keys.map(domainName).join('、')||'无'}</p>
    <p>能力范围：{snapshot.capability_keys.map(key=>({pc_diy:'主机 DIY',single_device:'单品选购',keyboard_custom:'键盘客制化'}[key]??key)).join('、')||'无'}</p>
    <p>标签：{snapshot.tags.join('、')||'无'}</p><p>关键词：{snapshot.keywords.join('、')||'无'}</p>
    <div className="p-method-body">{snapshot.body_markdown}</div>
    {(['applicability','evidence_requirements','stop_conditions'] as const).map((key,index)=><section key={key}><h3>{['适用条件','证据要求','停止与澄清条件'][index]}</h3><pre className="p-method-body">{JSON.stringify(snapshot[key],null,2)}</pre></section>)}
    <p>公开来源：{snapshot.public_sources.join('、')||'未附加公开来源'}</p><p>公开署名：{snapshot.attribution||'请填写'}</p><p>许可说明：{snapshot.license||'请填写'}</p>
  </article>;
}
