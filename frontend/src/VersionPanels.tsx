import {useEffect,useState} from 'react';
import {ImageOff} from 'lucide-react';
import type {Client} from './api';
import {type BuildVersion,type BuildItem,money,itemName,confirmations,budgetNotice} from './model';
import {Dialog} from './components/Dialog';

export type Product={product:{name:string};specs:Record<string,unknown>|null;price:{captured_at:string|null;source:string|null;pricing_mode:string};media:{images:{asset_id:string;role:string}[]};performance:{primary:{label:string;value:number;unit:string|null;provider_label:string}|null;metrics:{value_id:string;label:string;value:number;unit:string|null;provider_label:string;suite_code:string}[]}};
export type VersionProduct=Product&{history?:{versionId:string;productId:string}};
export function historyProductPath(versionId:string,productId:string){
 const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
 if(!uuid.test(versionId)||!uuid.test(productId))throw new Error('缺少准确配置商品身份');
 return `/v1/build-versions/${versionId}/products/${productId}`;
}
export async function readVersionProduct(client:Client,versionId:string,productId:string):Promise<VersionProduct>{
 const result=await client.request<{scope:string;build_version_id:string;frozen_item:{product_id:string};current_catalog:Product}>(historyProductPath(versionId,productId));
 if(result.scope!=='historical_version_context'||result.build_version_id!==versionId||result.frozen_item.product_id!==productId)throw new Error('配置商品身份不一致，请重新打开方案');
 return {...result.current_catalog,history:{versionId,productId}};
}
export function ProductImage({product,assetId,client,apiBase,alt}:{product:VersionProduct;assetId:string;client:Client;apiBase:string;alt:string}){
 const history=product.history;
 const [url,setUrl]=useState<string|null>(()=>history?null:mediaUrl(apiBase,assetId)),[failed,setFailed]=useState(false);
 useEffect(()=>{const controller=new AbortController();let active=true,objectUrl:string|null=null;setUrl(null);setFailed(false);
  if(history){const path=`${historyProductPath(history.versionId,history.productId)}/media/${assetId}/content`;
   client.image(path,controller.signal).then(blob=>{if(active){objectUrl=URL.createObjectURL(blob);setUrl(objectUrl);}}).catch(()=>{if(active)setFailed(true);});
  }else setUrl(mediaUrl(apiBase,assetId));
  return()=>{active=false;controller.abort();if(objectUrl)URL.revokeObjectURL(objectUrl);};
 },[client,apiBase,assetId,history?.versionId,history?.productId]);
 return url&&!failed?<img src={url} alt={alt} onError={()=>setFailed(true)}/>:<ImageOff size={23}/>;
}
export function mediaUrl(apiBase:string,assetId:string):string|null {
  return /^\/[a-zA-Z0-9/_-]*$/.test(apiBase)&&!apiBase.startsWith('//')&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(assetId)?`${apiBase}/v1/media/${assetId}/content`:null;
}
export function frozenPerformance(version:BuildVersion) {
  return version.items.flatMap(item=>{
    const benchmark=item.fact_snapshot.benchmark as Record<string,unknown>|null|undefined,value=benchmark?.value;
    if(value==null||value===''||!['number','string'].includes(typeof value)||!Number.isFinite(Number(value)))return [];
    return [{name:itemName(item),value:Number(value),unit:typeof benchmark?.original_unit==='string'?benchmark.original_unit:''}];
  });
}
export function FrozenPerformance({version}:{version:BuildVersion}) {
  const rows=frozenPerformance(version);
  return <section><h3>生成时保存的性能</h3>{rows.length?rows.map((row,index)=><p key={index}>{row.name}：{row.value.toLocaleString('zh-CN')} {row.unit}</p>):<p className="muted">此版本未保存可展示的性能数值。</p>}<p className="muted">各项保留当时数值；不同测试口径分别阅读。当前商品资料不回填历史版本。</p></section>;
}
export function ConfirmationList({version}:{version:BuildVersion}) {
  const notes=confirmations(version);
  return <section><h3>购买或安装前请确认</h3>{notes.length?<ul>{notes.map(note=><li key={note}>{note}</li>)}</ul>:<p className="muted">此版本未记录额外确认项；不代表所有条件都已核实。</p>}</section>;
}
export function BuildVersionContent({version,onProduct}:{version:BuildVersion;onProduct?:(id:string)=>void}) {
  return <><div className="result-total"><div><span className="badge">版本 {version.version_number}</span><h3>{money(version.new_purchase_total_minor,version.currency)}</h3><p className="muted">{version.pricing_mode==='reference'?'参考新购总价':'新购总价'} · {version.items.length} 项配件 · 按采购数量合计</p></div></div>
    {budgetNotice(version)&&<p className="attention">{budgetNotice(version)}</p>}<ConfirmationList version={version}/>{version.items.map(item=><div className="part-row" key={item.id}><div className="part-info"><small className="muted">{item.category}{item.acquisition==='owned'?' · 已有配件':''}</small>{onProduct?<button className="text-button" onClick={()=>onProduct(item.product_id)}>{itemName(item)}</button>:<strong>{itemName(item)}</strong>}<small className="muted">装配 {item.installed_quantity} · 新购 {item.purchase_quantity}</small></div><div className="part-price"><strong>{item.acquisition==='owned'?'无需新购':money(item.purchase_cost_minor,version.currency)}</strong><small className="muted">{money(item.unit_price_minor,version.currency)} / 销售包</small></div></div>)}<FrozenPerformance version={version}/></>;
}
type Comparison={added:BuildItem[];removed:BuildItem[];changed:{before:BuildItem;after:BuildItem}[];unchanged:BuildItem[];new_purchase_delta_minor:number|null;left:BuildVersion;right:BuildVersion};
export function confirmationDifference(left:BuildVersion,right:BuildVersion) {
  const a=confirmations(left),b=confirmations(right);return {added:b.filter(note=>!a.includes(note)),leftOnly:a.filter(note=>!b.includes(note))};
}
export function Compare({data}:{data:Comparison}) {
  const {left,right}=data,conditions=confirmationDifference(left,right),comparable=left.currency===right.currency&&left.pricing_mode===right.pricing_mode;
  return <><div className="compare-head"><p>左侧版本 {left.version_number} · {left.pricing_mode==='reference'?'参考总价':'新购总价'} {money(left.new_purchase_total_minor,left.currency)}</p><p>右侧版本 {right.version_number} · {right.pricing_mode==='reference'?'参考总价':'新购总价'} {money(right.new_purchase_total_minor,right.currency)}</p></div><p className="attention">新购金额变化：{!comparable?'两版金额口径不同，不能直接作差':data.new_purchase_delta_minor==null?'暂无可比较的金额':money(data.new_purchase_delta_minor,right.currency)}</p>
    <div className="compare-snapshots">{[left,right].map((version,index)=><article key={index}><h3>{index===0?'左侧':'右侧'}版本 {version.version_number} 的保存内容</h3>{budgetNotice(version)&&<p className="attention">{budgetNotice(version)}</p>}<ConfirmationList version={version}/><FrozenPerformance version={version}/></article>)}</div>
    <section><h3>确认事项变化</h3>{conditions.added.length?<><p>右侧新增：</p><ul>{conditions.added.map(note=><li key={note}>{note}</li>)}</ul></>:<p className="muted">右侧没有新增确认项。</p>}{conditions.leftOnly.length>0&&<><p>仅左侧记录，右侧未列出（不代表已解决）：</p><ul>{conditions.leftOnly.map(note=><li key={note}>{note}</li>)}</ul></>}</section>
    {(['added','removed','changed','unchanged'] as const).map(key=><section key={key}><h3>{{added:'新增配件',removed:'移除配件',changed:'变更配件',unchanged:'保持不变'}[key]}</h3>{data[key].length?data[key].map((row,index)=>key==='changed'?<div className="compare-change" key={index}><p>{itemName((row as {before:BuildItem}).before)} · {money((row as {before:BuildItem}).before.purchase_cost_minor,left.currency)}</p><p>→ {itemName((row as {after:BuildItem}).after)} · {money((row as {after:BuildItem}).after.purchase_cost_minor,right.currency)}</p></div>:<p key={index}>{itemName(row as BuildItem)} · 装配 {(row as BuildItem).installed_quantity} · 新购 {(row as BuildItem).purchase_quantity}</p>):<p className="muted">无</p>}</section>)}</>;
}
export function VersionComparisonDialog({leftId,rightId,client,close}:{leftId:string;rightId:string;client:Client;close:()=>void}) {
  const[pair,setPair]=useState({leftId,rightId}),[data,setData]=useState<Comparison|null>(null),[error,setError]=useState(''),[versions,setVersions]=useState<BuildVersion[]>([]);
  useEffect(()=>setPair({leftId,rightId}),[leftId,rightId]);
  useEffect(()=>{const abort=new AbortController();setData(null);setError('');setVersions([]);
    Promise.all([client.request<Omit<Comparison,'left'|'right'>>(`/v1/build-version-comparisons?left=${pair.leftId}&right=${pair.rightId}`,{signal:abort.signal}),client.request<BuildVersion>(`/v1/build-versions/${pair.leftId}`,{signal:abort.signal}),client.request<BuildVersion>(`/v1/build-versions/${pair.rightId}`,{signal:abort.signal})]).then(async([diff,left,right])=>{
      if(abort.signal.aborted)return;setData({...diff,left,right});setVersions([left,right]);
      const builds=await Promise.allSettled([...new Set([left.build_id,right.build_id])].map(id=>client.request<{versions:BuildVersion[]}>(`/v1/builds/${id}`,{signal:abort.signal})));
      if(!abort.signal.aborted)setVersions([...new Map([left,right,...builds.flatMap(build=>build.status==='fulfilled'?build.value.versions:[])].map(version=>[version.id,version])).values()]);
    }).catch(e=>{if(!abort.signal.aborted)setError(e.message);});return()=>abort.abort();
  },[pair,client]);
  return <Dialog title="版本比较" wide close={close}><p className="muted">比较两份准确保存的配置，不会切换当前结果或采用候选。</p>{error&&<p className="error-banner" role="alert">{error}</p>}{data?<><div className="compare-selectors"><label className="field">左侧版本<select value={pair.leftId} onChange={e=>setPair({...pair,leftId:e.target.value})}>{versions.map((version,index)=><option key={version.id} value={version.id}>{version.build_id===data.left.build_id?'方案一':'方案二'} · 版本 {version.version_number}{version.id===leftId?' · 原左侧':version.id===rightId?' · 原右侧':` · 条目 ${index+1}`}</option>)}</select></label><label className="field">右侧版本<select value={pair.rightId} onChange={e=>setPair({...pair,rightId:e.target.value})}>{versions.map((version,index)=><option key={version.id} value={version.id}>{version.build_id===data.left.build_id?'方案一':'方案二'} · 版本 {version.version_number}{version.id===leftId?' · 原左侧':version.id===rightId?' · 原右侧':` · 条目 ${index+1}`}</option>)}</select></label></div><Compare data={data}/></>:!error&&<p role="status">正在读取准确版本…</p>}</Dialog>;
}
export function ProductDialog({product,client,apiBase,close}:{product:VersionProduct;client:Client;apiBase:string;close:()=>void}) {
  const[index,setIndex]=useState(0);
  const images=product.media.images.slice(0,8),selected=images[index];
  return <Dialog title={product.product.name} close={close}>{product.history&&<p className="muted">这里为当前商品档案；保存配置的金额、数量和规格保持原版本。</p>}<section aria-label="商品图片" className="product-gallery"><div className="product-gallery-main">{selected?<ProductImage product={product} assetId={selected.asset_id} client={client} apiBase={apiBase} alt={`${product.product.name} · ${index===0?'主图':`详情图 ${index}`}`}/>:<p className="muted"><ImageOff size={24} aria-hidden="true"/> 图片暂不可用</p>}</div>{images.length>1&&<div className="product-gallery-options" role="group" aria-label="切换商品图片">{images.map((image,position)=><button key={image.asset_id} className="btn" aria-pressed={index===position} onClick={()=>setIndex(position)}>{position===0?'主图':`详情图 ${position}`}</button>)}</div>}</section>
    <h3>关键参数</h3><dl className="spec-grid">{Object.entries(product.specs??{}).filter(([key,value])=>value!=null&&!['product_id','created_at','source_metadata'].includes(key)&&typeof value!=='object').map(([key,value])=><div key={key}><dt>{key}</dt><dd>{String(value)}</dd></div>)}</dl><h3>当前商品性能指标</h3>{product.performance.metrics.length?product.performance.metrics.map(metric=><p key={metric.value_id}><strong>{metric.provider_label}</strong> · {metric.suite_code} · {metric.label}：{metric.value} {metric.unit??''}</p>):<p className="muted">暂无可展示的性能数据。</p>}<p className="muted">这里为当前商品资料；版本比较只使用各配置生成时保存的性能与条件。</p><p className="muted">价格来源：{product.price.source??'暂无'}{product.price.captured_at?' · '+new Date(product.price.captured_at).toLocaleDateString():''}</p></Dialog>;
}
