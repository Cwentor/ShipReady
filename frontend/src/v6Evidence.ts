/** Evidence viewer guards. Never turn a screenshot or a clock sequence into a
 * business verdict. The backend re-seals proof; this module only consumes
 * scoped metadata and independently verifies the rendered PNG bytes. */
import type { Evidence, Observation, ProblemCard, Run } from './v2Api'
import { evidenceUrl } from './v2Api'
export type EvidenceScope = Pick<Run,'project_id'|'revision'|'run_id'>
export interface ScreenshotRef extends EvidenceScope {evidence_id:string;sha256:string;bytes:number;case_id:string;case_version:number;assertion_id:string}
const ID=/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/
const HASH=/^[0-9a-f]{64}$/
const AUTH=/(?:log[ _-]?in|sign[ _-]?in|password|passwd|credential|authorization|(?:^|[^a-z])auth(?:[^a-z]|$)|token|secret|cookie|account|登录|密码|凭据|账号|授权码)/i
const PNG='image/png'
const MAX_PNG=8*1024*1024
export const isId=(v:unknown):v is string=>typeof v==='string'&&ID.test(v)
export const sameEvidenceScope=(a:EvidenceScope|null|undefined,b:EvidenceScope|null|undefined)=>!!a&&!!b&&isId(a.run_id)&&isId(a.project_id)&&isId(a.revision)&&a.run_id===b.run_id&&a.project_id===b.project_id&&a.revision===b.revision
const row=(x:unknown):x is Record<string,unknown>=>!!x&&typeof x==='object'&&!Array.isArray(x)
const rows=(x:unknown):Record<string,unknown>[]=>Array.isArray(x)?x.filter(row):[]
export function safeEvidenceValue(value:unknown):string {
 if(value==null)return '未记录'
 if(typeof value==='number'&&Number.isFinite(value))return String(value)
 if(typeof value==='boolean')return value?'是':'否'
 if(typeof value==='string'&&value.length<=180&&!AUTH.test(value)&&!/[\x00-\x1f]/.test(value)&&!/@|\b\d{11,}\b|[?&][^ ]*=/.test(value))return value
 return '详情已隐藏'
}
export function sensitiveCard(card:ProblemCard,run:Run):boolean{
 // Never add a screenshot to a login/credential card or a known sensitive
 // invocation. Only inspect structural labels/paths, never typed values.
 const labels:unknown[]=[card.title,card.assertion_id,card.observation_id]
 for(const part of [...rows(card.steps),...rows(card.observed_facts)]){
  for(const k of ['title','action','kind','path','step_id','assertion_id','page_role'])labels.push(part[k])
  if(row(part.target))labels.push(part.target.test_id,part.target.name,part.target.role)
 }
 for(const o of run.observations||[])if(o.case_id===card.case_id&&o.case_version===card.case_version){
  labels.push(o.assertion_id)
  if(row(o.target)){const t=o.target as Record<string,unknown>;labels.push(t.test_id,t.name,t.role)}
 }
 return labels.some(x=>typeof x==='string'&&AUTH.test(x))
}
function uniqueObservation(run:Run,card:ProblemCard):Observation|undefined {
 const found=(run.observations||[]).filter(o=>o.run_id===run.run_id&&o.revision===run.revision&&o.case_id===card.case_id&&o.case_version===card.case_version&&o.assertion_id===card.assertion_id)
 if(found.length!==1||!['PASS','FAIL','OBSERVED'].includes(found[0].status))return
 if(!Array.isArray(found[0].evidence_ids)||new Set(found[0].evidence_ids).size!==found[0].evidence_ids.length)return
 return found[0]
}
function meta(run:Run,id:string,caseId:string):Evidence|undefined{
 const hits=(run.evidence||[]).filter(e=>e.evidence_id===id)
 const e=hits[0]
 return hits.length===1&&e?.available===true&&e.case_id===caseId&&typeof e.sha256==='string'&&HASH.test(e.sha256)?e:undefined
}
export function screenshotRefs(run:Run,card:ProblemCard,comparison?:{baseline:Run;target:EvidenceScope}):ScreenshotRef[]{
 const current=!!comparison
 if(!isId(card.case_id)||!isId(card.assertion_id)||!Number.isInteger(card.case_version)||card.case_version<1||
   (comparison?!comparisonMatches(card,comparison.baseline,comparison.target,run):!sameEvidenceScope(run,card))||sensitiveCard(card,run))return []
 const o=uniqueObservation(run,card)
 if(!o)return []
 const allowed=new Set((card.evidence||[]).filter(e=>e.kind==='screenshot'&&e.downloadable===true).map(e=>e.evidence_id))
 return o.evidence_ids.filter(isId).flatMap(id=>{
  if(!current&&!allowed.has(id))return []
  const e=meta(run,id,card.case_id)
  return e?.kind==='screenshot'&&e.assertion_id===card.assertion_id&&typeof e.bytes==='number'&&Number.isSafeInteger(e.bytes)&&e.bytes>8&&e.bytes<=MAX_PNG?
   [{project_id:run.project_id,revision:run.revision,run_id:run.run_id,evidence_id:id,sha256:e.sha256!,bytes:e.bytes,case_id:card.case_id,case_version:card.case_version,assertion_id:card.assertion_id!}]:[]
 }).slice(0,6)
}
function sameValue(a:unknown,b:unknown){try{return JSON.stringify(a)===JSON.stringify(b)}catch{return false}}
export function comparisonMatches(card:ProblemCard,baseline:Run,target:EvidenceScope|null|undefined,current?:Run):boolean{
 const c=card.observed_comparison as (Record<string,unknown>|null|undefined)
 if(!sameEvidenceScope(card,baseline)||!target||target.project_id!==baseline.project_id||target.run_id===baseline.run_id||
   !isId(target.run_id)||!isId(target.revision)||!isId(card.assertion_id)||!c||c.status!=='VERIFIED_BEHAVIOR_COMPARISON'||
   c.baseline_run_id!==baseline.run_id||c.baseline_revision!==baseline.revision||c.current_run_id!==target.run_id||c.current_revision!==target.revision||
   c.assertion_id!==card.assertion_id||c.case_version!==card.case_version||!['PASS','FAIL'].includes(String(c.baseline_status))||!['PASS','FAIL'].includes(String(c.current_status)))return false
 const a=uniqueObservation(baseline,card)
 if(!a||a.status!==c.baseline_status||!sameValue(a.expected,c.expected)||!sameValue(a.actual,c.baseline_actual))return false
 if(!current)return true
 if(!sameEvidenceScope(current,target))return false
 const b=uniqueObservation(current,card)
 const l=(baseline.cases||[]).filter(x=>x.case_id===card.case_id&&x.case_version===card.case_version)
 const r=(current.cases||[]).filter(x=>x.case_id===card.case_id&&x.case_version===card.case_version)
 return !!b&&b.kind===a.kind&&b.status===c.current_status&&sameValue(b.expected,c.expected)&&sameValue(b.actual,c.current_actual)&&
  l.length===1&&r.length===1&&typeof l[0].rule_digest==='string'&&HASH.test(l[0].rule_digest)&&l[0].rule_digest===r[0].rule_digest&&sameValue(l[0].requirement_refs,r[0].requirement_refs)
}
/** A user-facing explanation of an already recorded, exact observation.
 * Never manufacture a verdict from source suggestions or an image alone. */
export function verifiedObservationSummary(run:Run,card:ProblemCard):{expected:string;actual:string;conclusion:'VERIFIED_FAILURE'|'VERIFIED_OBSERVATION'}|undefined{
 if(!sameEvidenceScope(card,run)||sensitiveCard(card,run)||!isId(card.case_id)||!isId(card.assertion_id)||!Number.isInteger(card.case_version)||card.case_version<1)return
 const o=uniqueObservation(run,card)
 if(!o||!o.evidence_ids.length||!o.evidence_ids.every(id=>isId(id)&&!!meta(run,id,card.case_id))||o.expected==null||o.actual==null||!sameValue(o.expected,card.expected)||!sameValue(o.actual,card.actual))return
 const failure=card.status_group==='CONFIRMED'&&card.status==='FAIL'&&card.verification_status==='VERIFIED_FAILURE'&&o.status==='FAIL'
 const observed=card.status_group==='OBSERVED'&&card.verification_status==='VERIFIED_OBSERVATION'&&['PASS','OBSERVED'].includes(o.status)
 if(!failure&&!observed)return
 const proof=o.evidence_ids.some(id=>{
  const linked=(card.evidence||[]).filter(e=>e.evidence_id===id),record=meta(run,id,card.case_id)
  return linked.length===1&&!!record&&record.assertion_id===card.assertion_id&&record.kind===linked[0].kind
 })
 if(!proof)return
 const expected=safeEvidenceValue(o.expected),actual=safeEvidenceValue(o.actual)
 if(expected==='详情已隐藏'||actual==='详情已隐藏'||expected==='未记录'||actual==='未记录')return
 return {expected,actual,conclusion:failure?'VERIFIED_FAILURE':'VERIFIED_OBSERVATION'}
}
export async function verifiedPng(ref:ScreenshotRef,signal:AbortSignal):Promise<Blob>{
 if(!isId(ref.run_id)||!isId(ref.evidence_id)||!HASH.test(ref.sha256)||ref.bytes>MAX_PNG||ref.bytes<=8)throw new Error('证据编号或摘要不可核验。')
 const res=await fetch(evidenceUrl(ref.run_id,ref.evidence_id),{credentials:'same-origin',redirect:'error',cache:'no-store',signal,headers:{Accept:PNG}})
 if(!res.ok||res.headers.get('content-type')?.split(';')[0]!==PNG||!res.body)throw new Error('原始截图当前不可用。')
 const reader=res.body.getReader()
 const buffer=new Uint8Array(ref.bytes);let used=0
 try{
  while(true){const {value,done}=await reader.read();if(done)break;if(value){if(used+value.length>buffer.length)throw new Error('截图大小与证据不符。');buffer.set(value,used);used+=value.length}}
 }finally{try{await reader.cancel()}catch{/* aborted */}}
 if(used!==ref.bytes||![137,80,78,71,13,10,26,10].every((b,i)=>buffer[i]===b))throw new Error('截图格式或大小未核验。')
 if(!globalThis.crypto?.subtle)throw new Error('本环境无法核验截图摘要。')
 const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',buffer)),b=>b.toString(16).padStart(2,'0')).join('')
 if(hash!==ref.sha256||signal.aborted)throw new Error('截图已变化或核对已取消。')
 return new Blob([buffer],{type:PNG})
}
export type TimelineItem={event_id:string;seq:number;kind:string;basis:string;status?:number|string;elapsed_ms?:number;method?:string;action?:string;level?:string;request_id?:string;assertion_id?:string;evidence_ids:string[]}
export function verifiedTimeline(raw:unknown,run:Run,card:ProblemCard):TimelineItem[] {
 if(!row(raw)||!sameEvidenceScope(raw as unknown as EvidenceScope,run)||!sameEvidenceScope(card,run)||!Array.isArray(raw.events))return []
 const bounded=rows(raw.events).slice(0,1000),ids=new Map<unknown,number>(),seqs=new Map<unknown,number>()
 for(const e of bounded){ids.set(e.event_id,(ids.get(e.event_id)||0)+1);seqs.set(e.seq,(seqs.get(e.seq)||0)+1)}
 return bounded.flatMap(e=>{
  if(e.case_id!==card.case_id||e.case_version!==card.case_version||!isId(e.event_id)||typeof e.seq!=='number'||!Number.isSafeInteger(e.seq)||e.seq<1||ids.get(e.event_id)!==1||seqs.get(e.seq)!==1||
    typeof e.kind!=='string'||!ID.test(e.kind)||!['client_observed','service_reported','unknown','static_candidate'].includes(String(e.basis))||
    !Array.isArray(e.evidence_ids)||!e.evidence_ids.length||e.evidence_ids.length>24||!e.evidence_ids.every(v=>isId(v)&&!!meta(run,v,card.case_id)))return []
  const take=(v:unknown)=>typeof v==='string'&&ID.test(v)?v:undefined
  const only=(v:unknown,allowed:string[])=>typeof v==='string'&&allowed.includes(v)?v:undefined
  return [{event_id:e.event_id,seq:e.seq,kind:e.kind,basis:String(e.basis),status:typeof e.status==='number'&&Number.isInteger(e.status)&&e.status>=100&&e.status<=599?e.status:only(e.status,['PASS','FAIL','OBSERVED','BLOCKED','UNVERIFIED','CANCELLED','TRUNCATED','FINISHED','STARTED','ERROR','MISSING','INVALID','RECEIVED','INTERRUPTED','ok','error','cancelled']),
   elapsed_ms:typeof e.elapsed_ms==='number'&&Number.isFinite(e.elapsed_ms)&&e.elapsed_ms>=0?e.elapsed_ms:undefined,
   method:only(e.method,['GET','HEAD','POST','PUT','PATCH','DELETE','OPTIONS','OTHER']),action:only(e.action,['open','fill','select','click','wait','reload','resize','read_table','download','api','observe','wait_requests']),level:only(e.level,['log','debug','info','error','warning','warn','assert','trace','other']),request_id:take(e.request_id),assertion_id:take(e.assertion_id),evidence_ids:e.evidence_ids as string[]}]
 }).sort((a,b)=>a.seq-b.seq)
}
export function verifiedReadbackCount(run:Run,card:ProblemCard):number{
 const ledger=run as Run&{owner_operation_observations?:{observations?:unknown[]}}
 if(!sameEvidenceScope(card,run))return 0
 const refs=new Set((card.evidence||[]).filter(e=>!e.downloadable&&e.kind==='independent_service_read').map(e=>e.evidence_id))
 const ids=new Set<string>()
 for(const r of rows(ledger.owner_operation_observations?.observations))
  if(r.project_id===run.project_id&&r.revision===run.revision&&r.run_id===run.run_id&&r.case_id===card.case_id&&r.case_version===card.case_version&&r.source_kind==='independent_service_read'&&r.independently_verified===true&&r.completeness==='COMPLETE'&&isId(r.evidence_id)&&refs.has(r.evidence_id)&&typeof r.evidence_digest==='string'&&HASH.test(r.evidence_digest))ids.add(r.evidence_id)
 return ids.size
}
