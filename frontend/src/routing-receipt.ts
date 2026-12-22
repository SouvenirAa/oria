import type {Message} from './model';

// Only the old router's exact durable receipt is a progress event. Normal
// assistant/user text with the same words must remain an ordinary message.
export function isRoutingReceipt(message:Message){
 return message.role==='assistant'&&message.body.text==='已记录本次需求。'
  &&typeof message.body.routing_decision_id==='string'
  &&message.client_message_id?.startsWith('route:')===true;
}
