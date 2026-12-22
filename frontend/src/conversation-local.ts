type LocalStore=Pick<Storage,'getItem'|'setItem'|'removeItem'>;
// Only this account's exact conversation references are cleared.
export function clearConversationLocal(storage:LocalStore,userId:string,conversationId:string){
 const draftsKey=`oria.frontend.drafts.${userId}`,pendingKey=`oria.frontend.pending.${userId}`,commandsKey=`oria.frontend.commands.${userId}`;
 function read(key:string){try{return JSON.parse(storage.getItem(key)??'null');}catch{return null;}}
 const drafts=read(draftsKey);if(drafts&&typeof drafts==='object'){delete drafts[conversationId];storage.setItem(draftsKey,JSON.stringify(drafts));}
 const pending=read(pendingKey);if(pending?.cid===conversationId)storage.removeItem(pendingKey);
 const commands=read(commandsKey);if(commands?.version===1&&commands.records){
  const references=(value:unknown):boolean=>typeof value==='string'?(value===conversationId||value.includes(`/conversations/${conversationId}/`)||value===`/v1/conversations/${conversationId}`):!!value&&typeof value==='object'&&Object.values(value).some(references);
  for(const [key,record] of Object.entries(commands.records)){
   let signature:unknown;try{signature=JSON.parse((record as {signature:string}).signature);}catch{signature=null;}
   if(key.includes(conversationId)||references(record)||references(signature))delete commands.records[key];
  }
  storage.setItem(commandsKey,JSON.stringify(commands));
 }
}
