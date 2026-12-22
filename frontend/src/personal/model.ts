export const domains = [
  ['global', '全局'], ['pc_tower', '主机 DIY'], ['headphones', '耳机'],
  ['speakers', '音箱'], ['monitor', '显示器'], ['keyboard_custom', '键盘客制化'],
  ['general_digital', '其他数码'],
] as const;
export const domainName = (key: string | null | undefined) => domains.find(([k]) => k === key)?.[1] ?? '其他数码';
const states:Record<string,string>={active:'已启用',paused:'已暂停',draft:'草稿',enabled:'已启用',needs_action:'需要处理',completed:'已结束',deleted:'已删除',submitted:'审核中',reviewed:'已审核',approved:'已审核待发布',published:'已发布',withdrawn:'已撤回',blocked:'已限制',rejected:'未通过',available:'未读',read:'已读',revoked:'已撤销'};
export const stateName = (key: string) => states[key] ?? '处理中';
export function currency(amount: number | null | undefined, unit = 'CNY') {
  return amount == null ? '暂无价格' : new Intl.NumberFormat('zh-CN', {style:'currency',currency:unit,maximumFractionDigits:2}).format(amount / 100);
}
export const dateLabel = (value: string | null | undefined) => value ? new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium',timeStyle:'short'}).format(new Date(value)) : '尚未安排';
export const mutationKey = () => crypto.randomUUID();
export function rows<T>(value: T[] | {items: T[]}) { return Array.isArray(value) ? value : value.items; }
export function pageSlice<T>(items:T[], page:number, size=6) { return items.slice((page-1)*size,page*size); }

export function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value !== null && typeof value === 'object') return '{' + Object.keys(value).sort().map(k => JSON.stringify(k)+':'+canonical((value as Record<string,unknown>)[k])).join(',') + '}';
  return JSON.stringify(value);
}
export async function digest(value:unknown) {
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(canonical(value))))].map(n=>n.toString(16).padStart(2,'0')).join('');
}

export interface Preference {
  id:string; preference_id:string; revision_id?:string; statement:string; source_text:string;
  source_language?:string; scope_kind:'global'|'domain'; domain_key:string|null;
  polarity:'like'|'avoid'; strength:'soft'|'required'; state:string;
  applicability?:{recipient?:string;usages?:string[]}; normalized_conditions?:Record<string,unknown>[]|null;
  target_categories?:string[]|null; normalization_version?:string;
  exception_of_preference_id?:string|null;exception_of_revision_id?:string|null;
}
export function preferenceFormFact(text:string,domain:string,polarity:string,strength:string,condition:string,recipient:string,usages:string[],original:Preference|null) {
  const source=text.trim(),sameScope=original&&(original.domain_key??'global')===domain;
  if(original?.target_categories?.length&&!sameScope)throw new Error('原偏好限定了具体配件。请收起明确设置，重新识别新的适用范围后保存。');
  if(condition==='existing'&&source!==original?.source_text.trim())throw new Error('偏好内容已修改，请重新选择对应属性，或收起明确设置后重新识别。');
  const normalized=condition==='existing'?original?.normalized_conditions??null:condition==='rgb_on'?[{attribute:'rgb',operator:'eq',value:true}]:condition==='rgb_off'?[{attribute:'rgb',operator:'eq',value:false}]:condition==='quiet'?[{attribute:'noise_preference',operator:'eq',value:'quiet'}]:null;
  if(strength==='required'&&!normalized?.length)throw new Error('必须满足的条件需要可核对的属性；请明确灯效或噪声要求，或改为尽量满足。');
  return {source_text:source,statement:source===original?.source_text.trim()?original.statement:source,
    source_language:original?.source_language??'und',scope_kind:domain==='global'?'global':'domain',domain_key:domain==='global'?null:domain,
    polarity,strength,normalized_conditions:normalized,applicability:{recipient,usages},
    ...(original?{target_categories:original.target_categories??null,
      normalization_version:original.normalization_version??'preference-conditions-v1',
      exception_of_preference_id:original.exception_of_preference_id??null,exception_of_revision_id:original.exception_of_revision_id??null}:{})};
}
export interface MethodContent {
  schema_version:'skill-v1';title:string;summary:string;body_markdown:string;domain_keys:string[];
  capability_keys:string[];tags:string[];keywords:string[];applicability:Record<string,unknown>;
  evidence_requirements:Record<string,unknown>;stop_conditions:Record<string,unknown>;
}
export interface MethodRevision extends MethodContent {id:string;revision_number:number;content_sha256:string;source_kind?:string;}
export interface MethodPublicSnapshot extends Omit<MethodContent,'schema_version'> {schema_version:'skill-public-v1';attribution:string;license:string;public_sources:string[];}
export interface MethodRoot {id:string;state:string;lock_version:number;latest_revision_id:string;active_revision_id:string|null;title?:string;summary?:string;}
export function methodDraftBody(content:MethodContent,root?:MethodRoot,expectedRevisionId?:string) {
  const clean={schema_version:content.schema_version,title:content.title,summary:content.summary,body_markdown:content.body_markdown,
    domain_keys:content.domain_keys,capability_keys:content.capability_keys,tags:content.tags,keywords:content.keywords,
    applicability:content.applicability,evidence_requirements:content.evidence_requirements,stop_conditions:content.stop_conditions};
  return {content:clean,confirm_save:false,...(root?{expected_lock_version:root.lock_version,expected_latest_revision_id:expectedRevisionId??root.latest_revision_id}:{})};
}
export function methodPublicSnapshot(content:MethodContent,attribution:string,license:string):MethodPublicSnapshot {
  return {...structuredClone(methodDraftBody(content).content),schema_version:'skill-public-v1',public_sources:[],attribution:attribution.trim(),license:license.trim()};
}
export async function methodPublicationBody(root:MethodRoot,revision:MethodRevision,snapshot:MethodPublicSnapshot,mode:'user_submission'|'platform_submission') {
  if(!snapshot.attribution||!snapshot.license)throw new Error('请填写公开署名与许可说明。');
  return {expected_lock_version:root.lock_version,revision_id:revision.id,snapshot,snapshot_sha256:await digest(snapshot),confirm_public_snapshot:true,
    evaluation_manifest:{checks:['public_fields_reviewed'],mode}};
}
export const methodHasNewDraft=(root:MethodRoot)=>!!root.active_revision_id&&root.active_revision_id!==root.latest_revision_id;
export const methodStatus=(root:MethodRoot)=>root.state==='active'&&methodHasNewDraft(root)?'有未启用的新版本':stateName(root.state);
export const methodPrimaryCommand=(root:MethodRoot)=>root.state==='active'&&!methodHasNewDraft(root)?'pause' as const:'activate' as const;
export interface MethodItem extends MethodRoot {skill_id?:string;revision_id?:string;snapshot_sha256?:string;snapshot?:Omit<MethodContent,'schema_version'>&{schema_version:string;attribution:string;license:string;public_sources:string[]};}
export const capabilityForDomain=(domain:string)=>domain==='pc_tower'?'pc_diy':domain==='keyboard_custom'?'keyboard_custom':'single_device';
export const emptyMethod = ():MethodContent => ({schema_version:'skill-v1',title:'',summary:'',body_markdown:'',domain_keys:['pc_tower'],capability_keys:['pc_diy'],tags:[],keywords:[],applicability:{},evidence_requirements:{},stop_conditions:{}});
export function methodFields(content:MethodContent) {
  return {title:content.title.trim() ? '' : '请填写方法名称。',summary:content.summary.trim() ? '' : '请填写一句话说明。',body_markdown:content.body_markdown.trim() ? '' : '请写下可复用的选购步骤。'};
}

export interface ScheduleForm {kind:'once'|'daily'|'weekly';timezone:string;date:string;time:string;weekdays:number[];ends:string;}
export interface AutomationSelection {intent:'reminder'|'recheck'|'candidate_report';conversationId:string;taskId:string;mode:'fixed_version'|'follow_latest_task';requirementRevisionId?:string;buildVersionId?:string;}
export interface AutomationPayload extends Record<string,unknown> {name:string;instructions:string;intent_kind:string;target:Record<string,unknown>;schedule:Record<string,unknown>;model_cost:Record<string,unknown>;}
export function automationContent(name:string,instructions:string,schedule:ScheduleForm,selection:AutomationSelection,original?:Record<string,unknown>):AutomationPayload {
  const reminder=reminderContent(name,instructions,schedule);
  if(original){const base=original as AutomationPayload,oldSchedule=base.schedule;return {...base,name:reminder.name,instructions:reminder.instructions,
    schedule:{...oldSchedule,...reminder.schedule,starts_at:oldSchedule.starts_at}};}
  if(selection.intent==='reminder')return reminder;
  if(!selection.conversationId||!selection.taskId)throw new Error('请选择检查所属的对话与任务。');
  if(selection.mode==='fixed_version'&&(!selection.requirementRevisionId||!selection.buildVersionId))throw new Error('请选择准确的配置版本，或主动改为跟随最新任务。');
  return {...reminder,intent_kind:selection.intent,conversation_id:selection.conversationId,task_id:selection.taskId,
    target:selection.mode==='fixed_version'?{mode:'fixed_version',requirement_revision_id:selection.requirementRevisionId,build_version_id:selection.buildVersionId}:{mode:'follow_latest_task'}};
}
export function reminderContent(name:string,instructions:string,schedule:ScheduleForm) {
  if (!name.trim()) throw new Error('请填写计划名称。');
  if (!instructions.trim()) throw new Error('请填写提醒内容。');
  if (!schedule.timezone.trim()) throw new Error('请选择时区。');
  // For an absolute one-off instant the UI intentionally collects the local
  // date with an explicit UTC offset; recurring schedules use the IANA zone.
  if(schedule.kind==='once'&&!/(?:Z|[+-]\d{2}:\d{2})$/.test(schedule.date))throw new Error('提醒时刻需包含明确时区偏移，例如 +08:00。');
  if(!/(?:Z|[+-]\d{2}:\d{2})$/.test(schedule.ends))throw new Error('有效期结束需包含明确时区偏移，例如 +08:00。');
  const once = schedule.kind === 'once' ? new Date(schedule.date).toISOString() : null;
  const starts = new Date().toISOString();
  const ends = new Date(schedule.ends).toISOString();
  if (new Date(ends) <= new Date(starts)) throw new Error('结束时间应晚于现在。');
  if (once && (new Date(once) < new Date(starts) || new Date(once) >= new Date(ends))) throw new Error('提醒时刻应在有效期内。');
  if (schedule.kind === 'weekly' && !schedule.weekdays.length) throw new Error('请选择至少一个星期。');
  return {name:name.trim(),instructions:instructions.trim(),intent_kind:'reminder',target:{mode:'no_target'},
    schedule:{kind:schedule.kind,timezone:schedule.timezone,once_at:once,local_time:schedule.kind==='once'?null:schedule.time+':00',weekdays:schedule.kind==='weekly'?[...schedule.weekdays].sort((a,b)=>a-b):[],starts_at:starts,ends_at:ends},
    model_cost:{currency:'CNY',single_execution_limit:'0',period_limit:'0',lifetime_limit:'0'},notification_policy:{channel:'in_app',quiet_if_unchanged:true}};
}
