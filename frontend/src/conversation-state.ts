import {sortedConversations,type Conversation} from './model';

export interface SidebarConversation extends Conversation {pending?:'sending'|'failed';}
export function pendingConversation(key:string,text:string,createdAt:string,state:'sending'|'failed'='sending'):SidebarConversation {
 const amount=text.match(/(\d+(?:\.\d+)?)\s*(元|块|人民币)/),domain=[[/耳机/,'耳机选购'],[/音箱/,'音箱选购'],[/显示器/,'显示器选购'],[/键盘/,'键盘选购'],[/升级/,'电脑升级'],[/主机|电脑|装机/,'主机配置']] as const;
 const name=domain.find(([pattern])=>pattern.test(text))?.[1];
 return {id:`pending-${key}`,title:(amount&&name?`${amount[1]}元`:'')+(name??'新对话'),title_revision:0,focus_version:0,focused_task_id:null,created_at:createdAt,last_message_at:createdAt,pending:state};
}
export function sidebarConversations(rows:Conversation[],pending:SidebarConversation|null):SidebarConversation[]{
 // A real row wins, including a later generated/manual title. Never retain two IDs.
 return sortedConversations(pending&&!rows.some(row=>row.id===pending.id)?[...rows,pending]:rows) as SidebarConversation[];
}
