import type {Message} from './model';
export interface PendingMessage {key:string;text:string;cid:string|null;created_at?:string;view?:string;}
export function withPendingMessage(messages:Message[],pending:PendingMessage|null,cid:string|null,view?:string):Message[]{
 if(!pending||pending.cid!==cid||(!cid&&pending.view&&view!==pending.view)||messages.some(message=>message.client_message_id===pending.key))return messages;
 return [...messages,{id:`pending:${pending.key}`,client_message_id:pending.key,role:'user',sequence:Math.max(0,...messages.map(message=>message.sequence))+1,body:{text:pending.text},created_at:pending.created_at??new Date().toISOString()}];
}
