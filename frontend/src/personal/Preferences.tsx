import {useState} from 'react';
import {Pause,Play,Pencil,Trash2,Sparkles} from 'lucide-react';
import {json} from '../api';
import {Dialog} from '../components/Dialog';
import {domains,domainName,stateName,type Preference,mutationKey,preferenceFormFact} from './model';
import {useResource,useMutation,Status,Empty,type Props} from './common';

interface PreferenceList {profile_revision:number;preferences:Preference[];}
interface SaveResult {state:string;reason?:string;proposal?:Record<string,unknown>;conflicts?:{preference_id:string;revision_id:string;statement:string}[];}
export function Preferences({client}:Props) {
  const[scope,setScope]=useState('all'),[state,setState]=useState('active');
  const resource=useResource<PreferenceList>(client,`/v1/me/preferences?state=${state}&limit=200`);
  const[text,setText]=useState(''),[editing,setEditing]=useState<Preference|null>(null),[manual,setManual]=useState(false);
  const[domain,setDomain]=useState('global'),[strength,setStrength]=useState('soft'),[polarity,setPolarity]=useState('like');
  const[condition,setCondition]=useState(''),[control,setControl]=useState<{preference:Preference;action:'delete'|'pause'|'resume'}|null>(null);
  const[recipient,setRecipient]=useState('self'),[usages,setUsages]=useState('');
  const[result,setResult]=useState<SaveResult|null>(null);const action=useMutation();
  const preferences=resource.data?.preferences??[],visible=preferences.filter(p=>scope==='all'||(p.domain_key??'global')===scope);
  function edit(p:Preference){setEditing(p);setText(p.source_text);setDomain(p.domain_key??'global');setStrength(p.strength);setPolarity(p.polarity);setCondition(p.normalized_conditions?.length?'existing':'');setRecipient(p.applicability?.recipient??'self');setUsages((p.applicability?.usages??[]).join('、'));setManual(true);setResult(null);}
  async function save(replacement?:{preference_id:string;revision_id:string}) {
    if(!text.trim()){action.setError('请填写希望长期记住的内容。');return;}
    await action.run(async()=>{
      const target=replacement??(editing?{preference_id:editing.id,revision_id:editing.revision_id??''}:null);
      const body={source_text:text.trim(),explicit_save:true,expected_profile_revision:resource.data?.profile_revision??0,
        ...(target?{replace_preference_id:target.preference_id,expected_revision_id:target.revision_id}:{}),
        ...(manual?{fact:preferenceFormFact(text,domain,polarity,strength,condition,recipient,usages.split(/[、，,\n]/).map(x=>x.trim()).filter(Boolean),editing)}:{})};
      const response=await client.request<SaveResult>(target?`/v1/me/preferences/${target.preference_id}`:'/v1/me/preferences',json(target?'PATCH':'POST',body,mutationKey()));
      setResult(response);
      if(response.state==='saved'||response.state==='unchanged'){setText('');setEditing(null);setManual(false);setCondition('');setRecipient('self');setUsages('');resource.reload();action.setNote(response.state==='unchanged'?'这条偏好已存在，无需重复添加。':'偏好已保存，后续选择会按适用范围参考。');}
    });
  }
  async function change(){if(!control)return;await action.run(async()=>{
    const p=control.preference;await client.request(`/v1/me/preferences/${p.id}`,json(control.action==='delete'?'DELETE':'PATCH',{action:control.action,expected_profile_revision:resource.data?.profile_revision??0,expected_revision_id:p.revision_id},mutationKey()));
    setControl(null);resource.reload();action.setNote(control.action==='delete'?'偏好已删除。':'偏好状态已更新。');
  });}
  return <section className="personal-page preference-page"><header className="page-header"><div><h1>我的偏好</h1><p className="muted">把偏好留给以后，把这次需求留在对话里。</p></div><span className="badge"><Sparkles size={15}/>{preferences.filter(p=>p.state==='active').length} 条正在使用</span></header>
    <Status error={resource.error} loading={resource.loading} retry={resource.reload}/>
    {action.error&&<div role="alert" className="error-banner">{action.error}</div>}{action.note&&<p role="status" className="p-note">{action.note}</p>}
    <div className="p-preferences-grid"><div className="p-library"><div className="p-toolbar"><h2>你希望我们记住的</h2><label>显示状态<select value={state} onChange={e=>setState(e.target.value)}><option value="active">正在使用</option><option value="paused">已暂停</option><option value="all">全部</option></select></label></div>
      <div className="p-chips" role="group" aria-label="偏好适用范围"><button className={`btn ${scope==='all'?'selected':''}`} onClick={()=>setScope('all')}>全部</button>{domains.map(([key,label])=><button className={`btn ${scope===key?'selected':''}`} key={key} onClick={()=>setScope(key)}>{label}<span>{preferences.filter(p=>(p.domain_key??'global')===key).length}</span></button>)}</div>
      <div className="p-preference-list">{!resource.loading&&visible.length===0&&<Empty><Sparkles size={28}/><h3>从一件小事开始</h3><p>例如主机尽量安静，或者耳机优先舒适。</p></Empty>}{visible.map(p=><article className="card p-preference" key={p.id}><div className="p-meta"><span className="badge">{p.polarity==='avoid'?'避免':'喜欢'}</span><span>{p.strength==='required'?'必须满足':'尽量满足'}</span><span>{stateName(p.state)}</span></div><h3>{p.statement}</h3><p className="muted">{domainName(p.domain_key??'global')} · {p.applicability?.recipient==='other'?'为别人选择':p.applicability?.recipient==='any'?'不限定对象':'为自己选择'}</p><footer><details><summary>原话与适用说明</summary><p>{p.source_text}</p></details><div className="p-actions"><button className="btn" onClick={()=>edit(p)}><Pencil size={14}/>修改</button><button className="btn" onClick={()=>setControl({preference:p,action:p.state==='active'?'pause':'resume'})}>{p.state==='active'?<Pause size={14}/>:<Play size={14}/>}{p.state==='active'?'暂停':'启用'}</button><button className="btn danger" onClick={()=>setControl({preference:p,action:'delete'})}><Trash2 size={14}/>删除</button></div></footer></article>)}</div>
    </div><form className="card p-compose" onSubmit={e=>{e.preventDefault();void save();}}><h2><Sparkles size={20}/>{editing?'调整这条偏好':'用自己的话说就好'}</h2><p className="muted">自动识别适用范围，不明确时再向你确认。</p><label className="field">{editing?'偏好内容':'你想长期记住什么？'}<textarea value={text} maxLength={4000} rows={4} onChange={e=>{setText(e.target.value);setResult(null);}} placeholder="例如：以后主机和键盘尽量不要灯效" required/></label><div className="p-input-note"><span>只记录你明确说出的内容。</span><span>{text.length}/4000</span></div>
      <details open={manual} onToggle={e=>setManual(e.currentTarget.open)}><summary>自行指定范围与要求</summary><div className="p-form-grid"><label className="field">适用范围<select value={domain} onChange={e=>setDomain(e.target.value)}>{domains.map(([k,n])=><option key={k} value={k}>{n}</option>)}</select></label><label className="field">希望如何满足<select value={strength} onChange={e=>setStrength(e.target.value)}><option value="soft">尽量满足</option><option value="required">必须满足</option></select></label><label className="field">喜欢或避免<select value={polarity} onChange={e=>setPolarity(e.target.value)}><option value="like">喜欢</option><option value="avoid">避免</option></select></label><label className="field">喜欢或避免的属性<select value={condition} onChange={e=>setCondition(e.target.value)}><option value="">仅保存文字倾向</option>{editing?.normalized_conditions?.length&&<option value="existing">保留已有属性条件</option>}<option value="rgb_off">没有灯效</option><option value="rgb_on">有灯效</option><option value="quiet">安静</option></select></label><label className="field">适用对象<select value={recipient} onChange={e=>setRecipient(e.target.value)}><option value="self">为自己选择</option><option value="other">为别人选择</option><option value="any">不限定对象</option></select></label><label className="field">适用用途<input value={usages} onChange={e=>setUsages(e.target.value)} placeholder="可留空；多个用途用顿号分隔"/></label></div>{editing?.target_categories?.length&&<p className="muted">原偏好的具体配件范围会保留；若要改变该范围，请收起明确设置后重新识别。</p>}<p className="muted">例如不想要灯效，可选“避免”与“有灯效”。这些明确设置应与上面的原话一致。</p></details>
      {result&&result.state!=='saved'&&result.state!=='unchanged'&&<div className="p-note"><strong>{result.state==='conflict'?'与已有偏好需要协调':'请补充确认'}</strong><p>{result.reason??'请选择准确范围与要求，再保存。'}</p>{result.conflicts?.map(conflict=><div key={conflict.preference_id}><p>已有：{conflict.statement}</p><p>这次：{text}</p><button className="btn" type="button" disabled={action.busy} onClick={()=>void save(conflict)}>以后改用这条偏好</button></div>)}<p>只想本次例外，可回到当前对话说明；不会自动改动长期偏好。</p></div>}
      <div className="p-actions"><button className="btn primary" disabled={action.busy||!text.trim()}>{action.busy?'正在保存…':manual?'保存明确设置':'识别并保存偏好'}</button>{editing&&<button className="btn" type="button" onClick={()=>{setEditing(null);setText('');setManual(false);setCondition('');setRecipient('self');setUsages('');setResult(null);}}>取消修改</button>}</div><p className="p-footnote">明确保存才会记住。暂停或删除不会改写已保存的方案。</p>
    </form></div>
    {control&&<Dialog title={control.action==='delete'?'删除偏好？':control.action==='pause'?'暂停这条偏好？':'启用这条偏好？'} close={()=>!action.busy&&setControl(null)} footer={<><button className="btn" disabled={action.busy} onClick={()=>setControl(null)}>取消</button><button className={`btn ${control.action==='delete'?'danger':'primary'}`} disabled={action.busy} onClick={()=>void change()}>确认</button></>}><p>{control.preference.statement}</p><p className="muted">{control.action==='delete'?'删除后不再用于新的推荐，原有配置保持不变。':'只调整以后推荐时是否采用，原有配置保持不变。'}</p></Dialog>}
  </section>;
}
