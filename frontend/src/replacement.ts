import {json,type Client} from './api';
import {mutate} from './mutations';
import type {ResultActionContext} from './commands';

export interface ReplacementPrice {pricing_mode?:string;source?:string|null;captured_at?:string|null;amount_minor?:number|null;currency?:string|null;}
export interface ReplacementCandidate {id:string;name:string;category:string;unit_price_minor:number|null;currency:string|null;price:ReplacementPrice;specs:Record<string,unknown>|null;}
export interface ReplacementCandidates {items:ReplacementCandidate[];total:number;page:number;page_size:number;}
export interface ReplacementChoice extends ResultActionContext {product_id:string;installed_quantity?:number;budget_minor?:number;}
export interface ReplacementPreview {
 status:'ready'|'over_budget'|'blocked';preview_sha256:string;total_minor:number;previous_total_minor:number|null;budget_minor:number|null;over_budget_minor:number;
 confirmations:{message:string}[];violations:string[];blocked_message?:string|null;
 candidate:ReplacementCandidate&{purchase_quantity:number;installed_quantity:number;units_per_sales_unit:number;purchase_cost_minor:number};
}
export const candidatePath=(taskId:string)=>`/v1/tasks/${taskId}/replacement-candidates`;
export function previewReplacement(client:Client,taskId:string,choice:ReplacementChoice){return client.request<ReplacementPreview>(`/v1/tasks/${taskId}/replacement-preview`,json('POST',choice));}
export function applyReplacement(client:Client,taskId:string,choice:ReplacementChoice,preview:ReplacementPreview){
 if(preview.status!=='ready')throw new Error('请先处理预算或明确冲突，再采用配件');
 const request={...choice,expected_preview_sha256:preview.preview_sha256};
 return mutate(client,`replace-apply:${taskId}:${choice.slot_key}`,request,op=>op.write<{result_id:string;version_id:string}>('apply',`/v1/tasks/${taskId}/replacement-apply`,request));
}
export function replacementDelta(preview:ReplacementPreview){return preview.previous_total_minor===null?null:preview.total_minor-preview.previous_total_minor;}
export function replacementCanApply(preview:ReplacementPreview|null,reviewed:boolean){return !!preview&&preview.status==='ready'&&(preview.confirmations.length===0||reviewed);}
