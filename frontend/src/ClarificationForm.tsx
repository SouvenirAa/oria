import {useState} from 'react';
import {type Client} from './api';
import {type Run,decimalMinor} from './model';
import {answerQuestion} from './commands';

const categories=[['CPU','处理器'],['Motherboard','主板'],['GPU','显卡'],['RAM','内存'],['Storage','存储'],['PSU','电源'],['PCCase','机箱'],['CPUCooler','散热器']];
const usages=[['gaming','游戏'],['office','办公'],['editing','视频剪辑'],['rendering','渲染'],['compute','计算'],['storage','存储']];
type Product={id:string;name:string};
export function ClarificationForm({run,question,client,refresh}:{run:Run;question:{id:string;reason:string;question_schema:Record<string,unknown>};client:Client;refresh:()=>void}){
 const field=String(question.question_schema.field??''),[text,setText]=useState(''),[selected,setSelected]=useState<string[]>([]),[choices,setChoices]=useState<Product[]>([]),[quantity,setQuantity]=useState(1),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const productField=['owned_items','locked_items'].includes(field);
 const options=field==='usage_weights'?usages:field==='allowed_change_categories'?categories:field==='pricing_mode'?[['reference','参考价'],['current_purchase','当前采购价']]:field==='budget_scope'?[['tower','仅主机'],['tower_and_extras','主机及其他设备']]:[];
 function toggle(id:string){setSelected(old=>old.includes(id)?old.filter(v=>v!==id):[...old,id]);}
 async function find(){setError('');try{const r=await client.request<{candidates:Product[]}>(`/v1/products/resolve?query=${encodeURIComponent(text)}`);setChoices(r.candidates);if(!r.candidates.length)setError('没有找到准确型号，请补充品牌、容量或完整型号。');}catch(e){setError(e instanceof Error?e.message:'查询未完成');}}
 function value():unknown{
  if(field==='budget_minor')return decimalMinor(text);
  if(field==='usage_weights'){if(!selected.length)throw new Error('请至少选择一种用途');return Object.fromEntries(selected.map(x=>[x,1]));}
  if(field==='owned_items')return selected.map(id=>({product_id:id,quantity,locked:false,acquisition:'owned'}));
  if(['locked_items','allowed_change_categories'].includes(field))return selected;
  if(!text.trim())throw new Error('请填写你的答复');return text.trim();
 }
  async function submit(){if(busy)return;setBusy(true);setError('');try{const v=value();
  const readable=productField?choices.filter(p=>selected.includes(p.id)).map(p=>p.name).join('、'):selected.length?options.filter(([key])=>selected.includes(key)).map(([,label])=>label).join('、'):text;
   await answerQuestion(client,run,question,v,`${readable}${field==='owned_items'?`，每种${quantity}件`:''}`);refresh();
 }catch(e){setError(e instanceof Error?e.message:'答复未提交');}finally{setBusy(false);}}
 return <form onSubmit={e=>{e.preventDefault();void submit();}}><p><strong>{question.reason}</strong></p>
  {productField?<><label className="field">准确商品型号<input value={text} onChange={e=>setText(e.target.value)} placeholder="输入完整型号或料号"/></label><button type="button" className="btn" onClick={()=>void find()}>查找型号</button><div className="clarification-options">{choices.map(p=><label key={p.id}><input type="checkbox" checked={selected.includes(p.id)} onChange={()=>toggle(p.id)}/>{p.name}</label>)}</div>{field==='owned_items'&&<label className="field">每种型号实际拥有数量<input type="number" min={1} max={32} value={quantity} onChange={e=>setQuantity(Number(e.target.value))}/></label>}</>
   :options.length?['pricing_mode','budget_scope'].includes(field)?<label className="field">你的选择<select value={text} onChange={e=>setText(e.target.value)}><option value="">请选择</option>{options.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>:<div className="clarification-options">{options.map(([key,label])=><label key={key}><input type="checkbox" checked={selected.includes(key)} onChange={()=>toggle(key)}/>{label}</label>)}</div>
   :<label className="field">{field==='budget_minor'?'预算上限（元，可留空）':'你的答复'}<input value={text} inputMode={field==='budget_minor'?'decimal':'text'} onChange={e=>setText(e.target.value)}/></label>}
  {error&&<p className="field-error" role="alert">{error}</p>}<button className="btn primary" disabled={busy}>{busy?'正在提交…':'确认并继续'}</button>
 </form>;
}
