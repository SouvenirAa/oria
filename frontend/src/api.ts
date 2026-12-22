export type Client = {postStream?<T>(path:string,options:RequestInit,onEvent:(event:StreamEvent)=>void):Promise<T>; request<T>(path:string, options?:RequestInit):Promise<T>; content(path:string,signal?:AbortSignal):Promise<string>; image(path:string,signal?:AbortSignal):Promise<Blob>; stream(path:string, after:number, signal:AbortSignal, onEvent:(event:StreamEvent)=>void):Promise<void>};
export type StreamEvent = {id:number;event:string;data:Record<string,unknown>};
export function progressEventSequence(event:StreamEvent):number|null{
  if(event.event!=='run.event'||event.data.type!=='CUSTOM'||!['model.activity','business.activity','tool.started','tool.completed'].includes(String(event.data.name)))return null;
  const sequence=event.id||event.data.sequence;
  return typeof sequence==='number'&&Number.isSafeInteger(sequence)&&sequence>0?sequence:null;
}
export class ApiError extends Error {
  constructor(public status:number,public code:string,message:string,public details:Record<string,unknown>={}){super(message);}
}
export function isRevisionConflict(error:unknown){return error instanceof ApiError&&error.status===409&&['VERSION_CONFLICT','TASK_REVISION_CONFLICT','STALE_REQUIREMENT','REQUIREMENT_CHANGED','STALE_BUILD_VERSION'].includes(error.code);}
export const json=(method:string,body?:unknown,key?:string):RequestInit=>({method,headers:{'Content-Type':'application/json',...(key?{'Idempotency-Key':key}:{})},...(body===undefined?{}:{body:JSON.stringify(body)})});
export const newKey=()=>crypto.randomUUID();
export type PublicConfig={apiBase:string;environment:string;authMode:string};
declare global {interface Window {ORIA_CONFIG?:Partial<PublicConfig>}}
export function readConfig():PublicConfig {
  const c=window.ORIA_CONFIG??{};
  // Only same-origin paths are accepted; frontend config cannot exfiltrate credentials.
  const base=typeof c.apiBase==='string'&&/^\/[a-zA-Z0-9/_-]*$/.test(c.apiBase)&&!c.apiBase.startsWith('//')?c.apiBase:'/api';
  const environment=typeof c.environment==='string'?c.environment:'development';
  return {apiBase:base.replace(/\/$/,''),environment,authMode:c.authMode==='local'&&environment==='integration'&&['127.0.0.1','localhost'].includes(window.location.hostname)?'local':'bearer'};
}
export function createClient(base:string,token:()=>string,fetcher:typeof fetch=fetch):Client {
  function authHeaders(headers:Record<string,string>){const result=new Headers(headers),value=token();if(value)result.set('Authorization',`Bearer ${value}`);return result;}
  async function request<T>(path:string,options:RequestInit={}):Promise<T>{
    if(!path.startsWith('/v1/')&&!path.startsWith('/health/'))throw new Error('不支持的请求路径');
    const headers=new Headers(options.headers);headers.set('Accept','application/json');const t=token();if(t)headers.set('Authorization',`Bearer ${t}`);
    // Whole-conversation extraction may summarize several complete segments.
    // Keep the normal request limit; only this explicit, idempotent action waits longer.
    const extraction=path==='/v1/skill-extractions'&&options.method?.toUpperCase()==='POST';
    const gatewayCheck=path==='/v1/model-workspace/custom-gateways'&&options.method?.toUpperCase()==='POST';
    const deadline=AbortSignal.timeout(extraction?900000:gatewayCheck?90000:45000),signal=options.signal?AbortSignal.any([options.signal,deadline]):deadline;
    const response=await fetcher(base+path,{...options,headers,signal,credentials:'same-origin',cache:'no-store'});
    if(!response.ok){let e:{error?:{code?:string;message?:string;details?:Record<string,unknown>}}={};try{e=await response.json();}catch{/* non-JSON proxy error */}
      throw new ApiError(response.status,e.error?.code??'HTTP_ERROR',e.error?.message??`服务暂不可用（${response.status}）`,e.error?.details??{});}
    if(response.status===204)return undefined as T;return response.json() as Promise<T>;
  }
  async function stream(path:string,after:number,signal:AbortSignal,onEvent:(e:StreamEvent)=>void){
    if(!/^\/v1\/runs\/[\w-]+\/stream$/.test(path))throw new Error('不支持的事件路径');
    const response=await fetcher(`${base}${path}?after=${after}`,{headers:authHeaders({Accept:'text/event-stream'}),signal,cache:'no-store'});
    if(!response.ok||!response.body)throw new ApiError(response.status,'STREAM_UNAVAILABLE','执行状态连接暂不可用');
    const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='';
    try{while(true){const {done,value}=await reader.read();if(done)break;buffer=(buffer+decoder.decode(value,{stream:true})).replace(/\r\n/g,'\n');let index;
      while((index=buffer.indexOf('\n\n'))>=0){const frame=buffer.slice(0,index);buffer=buffer.slice(index+2);const e=parseEvent(frame);if(e)onEvent(e);}
    }}finally{await reader.cancel().catch(()=>{});reader.releaseLock();}
  }
  async function postStream<T>(path:string,options:RequestInit,onEvent:(event:StreamEvent)=>void):Promise<T>{
    if(!/^\/v1\/conversations\/[^/]+\/turns\/stream$/.test(path))throw new Error('不支持的流式请求');
    const headers=authHeaders({Accept:'text/event-stream','Content-Type':'application/json'});
    new Headers(options.headers).forEach((value,key)=>headers.set(key,value));
    const signal=options.signal?AbortSignal.any([options.signal,AbortSignal.timeout(120000)]):AbortSignal.timeout(120000);
    const response=await fetcher(base+path,{...options,headers,signal,cache:'no-store'});
    if(!response.ok||!response.body)throw new ApiError(response.status,'STREAM_UNAVAILABLE','回答连接暂不可用，请按原请求重试');
    const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='',result:T|undefined,received=false;
    try{while(true){const {done,value}=await reader.read();if(done)break;buffer=(buffer+decoder.decode(value,{stream:true})).replace(/\r\n/g,'\n');let index;
      while((index=buffer.indexOf('\n\n'))>=0){const frame=buffer.slice(0,index);buffer=buffer.slice(index+2);const event=parseEvent(frame);if(!event)continue;
        if(event.event==='routing.error')throw new ApiError(typeof event.data.status==='number'?event.data.status:503,String(event.data.code??'STREAM_FAILED'),String(event.data.message??'本次回复未完成'));
        if(event.event==='routing.result'){result=event.data as T;received=true;}else onEvent(event);
      }
    }}finally{await reader.cancel().catch(()=>{});reader.releaseLock();}
    if(!received)throw new ApiError(503,'STREAM_INTERRUPTED','回答连接已中断，请按原请求重试');
    return result as T;
  }
  async function content(path:string,signal?:AbortSignal){
    if(!/^\/v1\/(evidence|knowledge)\/[\w-]+\/content$/.test(path))throw new Error('不支持的原文地址');
    const response=await fetcher(base+path,{headers:authHeaders({Accept:'text/plain, text/markdown, application/json'}),signal:signal?AbortSignal.any([signal,AbortSignal.timeout(45000)]):AbortSignal.timeout(45000),cache:'no-store'});
    if(!response.ok)throw new ApiError(response.status,'SOURCE_UNAVAILABLE','原文暂不可读，请稍后重试');
    if(!/^(text\/(plain|markdown)|application\/json)(;|$)/i.test(response.headers.get('Content-Type')??''))throw new Error('原文格式已变化，请重新打开引用');
    return response.text();
  }
  async function image(path:string,signal?:AbortSignal){
    const uuid='[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';
    if(!/^\/[a-zA-Z0-9/_-]*$/.test(base)||base.startsWith('//')||!new RegExp(`^/v1/build-versions/${uuid}/products/${uuid}/media/${uuid}/content$`,'i').test(path))throw new Error('不支持的图片地址');
    const response=await fetcher(base+path,{headers:authHeaders({Accept:'image/png,image/jpeg,image/webp,image/gif,image/avif'}),signal:signal?AbortSignal.any([signal,AbortSignal.timeout(45000)]):AbortSignal.timeout(45000),cache:'no-store',redirect:'error'});
    if(!response.ok)throw new ApiError(response.status,'IMAGE_UNAVAILABLE','图片暂不可用');
    if(!/^image\/(png|jpeg|webp|gif|avif)(;|$)/i.test(response.headers.get('Content-Type')??''))throw new Error('图片格式不可展示');
    return response.blob();
  }
  return {request,content,image,stream,postStream};
}
export function parseEvent(frame:string):StreamEvent|null{
  let id=0,event='message';const data:string[]=[];
  for(const line of frame.split('\n')){if(line.startsWith('id:'))id=Number(line.slice(3).trim());else if(line.startsWith('event:'))event=line.slice(6).trim();else if(line.startsWith('data:'))data.push(line.slice(5).trimStart());}
  if(!data.length)return null;
  try{const parsed=JSON.parse(data.join('\n'));return {id:Number.isSafeInteger(id)?id:0,event,data:parsed};}catch{return null;}
}
