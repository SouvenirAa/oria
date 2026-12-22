import type {Client} from '../api';

/** An ambiguous network response must not turn a retry into another write. */
export function withPendingWrites(client:Client):Client {
  const pending=new Map<string,string>();
  return {stream:client.stream.bind(client),content:client.content.bind(client),image:client.image.bind(client),async request<T>(path:string,options:RequestInit={}):Promise<T>{
    const headers=new Headers(options.headers),provided=headers.get('Idempotency-Key');
    if(!provided)return client.request<T>(path,options);
    const identity=JSON.stringify([path,options.method??'GET',options.body??null]);
    const key=pending.get(identity)??provided;pending.set(identity,key);headers.set('Idempotency-Key',key);
    try {const result=await client.request<T>(path,{...options,headers});pending.delete(identity);return result;}
    catch(error){const status=(error as {status?:number}).status;
      if(status&&status>=400&&status<500&&status!==408&&status!==429)pending.delete(identity);
      throw error;
    }
  }};
}
