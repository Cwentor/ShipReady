<script setup lang="ts">
import {computed,onUnmounted,ref,watch} from 'vue'
import V6Judgment from './V6Judgment.vue'
import V6Brief from './V6Brief.vue'
import V6CodeInspector from './V6CodeInspector.vue'
import V6Diff from './V6Diff.vue'
import V6ImpactGraph from './V6ImpactGraph.vue'
import {errorText,query,read,write,v2Revision,showValue} from './v2Api'
import type {ProblemImpactPath,ProjectRevision} from './v2Api'
type Line={line:number;text:string;truncated?:boolean}
interface Anchor{ref_id:string;project_id:string;revision:string;path:string;symbol:string;start_line:number;end_line:number;source_file_sha256:string;snippet_hash:string}
interface Detail extends Anchor{snippet:string;lines:Line[]}
interface Context{ref_id:string;path:string;revision:string;source_file_sha256:string;lines:Line[]}
interface Finding {
 id:string;group_id:string;project_id:string;revision:string;title:string;rule_id:string;severity:'HIGH'|'MEDIUM';evidence_kind:'STATIC_HYPOTHESIS';confirmed_defect:false;runtime_execution_confirmed:false
 source:Anchor&{evidence_kind:'VERIFIED_SOURCE';snapshot_bytes_verified:true;lines:Line[];excerpt_truncated:boolean}
 reason:string;hypothesis_conditions:string[];structural_facts:unknown
 recommendation:{kind:'MANUAL_MINIMAL_CHANGE';target_lines:number[];description:string;preview:string;preview_is_patch?:boolean;expected_effect:string;limitations:unknown[];auto_apply:false;auto_execute:false}
 impact_paths:ProblemImpactPath[];regression_suggestions:{precise_case_versions:Record<string,number>;expanded_case_versions:Record<string,number>;draft_explorations:string[];oracle_status:string;auto_execute:false}
 limitations:unknown[];screenshot_status:'NOT_OBSERVED';model_calls:0;auto_apply:false
}
interface StaticReport{schema:string;project_id:string;revision:string;scope:string;content_digest?:string;status:string;findings:Finding[];top_three_ids:string[];coverage:unknown;unknowns:unknown[];limitations:unknown[];evidence_kind:string;model_calls:0;auto_apply:false;target_execution:false}
type ImpactRequest={ref_id:string;path:string;start_line:number;end_line:number;snippet_hash:string;before:string;after:string}
type ImpactPreview={schema:string;project_id:string;revision:string;content_digest?:string;status:string;source:Anchor;change:{before:string;after:string;before_hash:string;after_hash:string};impact_paths:ProblemImpactPath[];unknowns:unknown[];limitations:unknown[];related_case_versions?:Record<string,number>;expanded_case_versions?:Record<string,number>;model_calls:0;target_execution:false;auto_apply:false;evidence_kind:string}
type SourceFile={project_id:string;revision:string;path:string;content:string;sha256:string}
type Location={ref_id?:string;path?:string;line?:number;symbol?:string;source_file_sha256?:string;snippet_hash?:string}
const props=defineProps<{project:ProjectRevision;scope:string;readOnlyDemo?:boolean;solSetup?:boolean;preferenceScope?:string;plainDoubts?:{id:string;problem:string;possible_impact:string;possible_cause:string;suggested_change:string;related_impact:string[];how_to_verify:string[];source_ref:{ref_id:string;path:string;snippet_hash:string;source_file_sha256:string};evidence_kind:'STATIC_HYPOTHESIS';confirmed_defect:false;runtime_execution_confirmed:false;screenshot_status:'NOT_OBSERVED'}[]}>()
const emit=defineEmits<{advanced:[];model:[]}>()
const simplified=ref(true)
const brief=ref<InstanceType<typeof V6Brief>>()
function startBrief(){if(brief.value&&!props.readOnlyDemo&&confirmLeave()){simplified.value=true;brief.value.startBrief()}}
const data=ref<StaticReport>(),opened=ref(''),loading=ref(false),error=ref(''),all=ref(false),filter=ref('')
const judgment=ref<InstanceType<typeof V6Judgment>>()
const detail=ref<Detail>(),sourceLoading=ref(false),sourceError=ref(''),context=ref<Context>(),contextError=ref(''),contextBusy=ref(false),focusLine=ref<number>()
const preview=ref<ImpactPreview>(),impactError=ref(''),impactBusy=ref(false),copyNotice=ref(''),graphError=ref('')
const tab=ref<'problem'|'suggestion'|'impact'|'evidence'>('suggestion')
const tabs=[{id:'problem',label:'问题分析'},{id:'suggestion',label:'修改建议'},{id:'impact',label:'影响分析'},{id:'evidence',label:'测试证据'}] as const
let token=0,sourceSeq=0,contextSeq=0,impactSeq=0,graphSeq=0
let anchors=new Map<string,Anchor>()
const scopeKey=computed(()=>JSON.stringify([props.project.project_id,props.project.revision,props.scope,opened.value]))
const selected=computed(()=>data.value?.findings.find(f=>f.id===opened.value))
const candidates=computed(()=>all.value?data.value?.findings||[]:(data.value?.top_three_ids||[]).map(id=>data.value?.findings.find(f=>f.id===id)).filter((x):x is Finding=>!!x))
const findings=computed(()=>{const q=filter.value.trim().toLocaleLowerCase();return candidates.value.filter(f=>!q||[f.title,f.source.path,f.source.symbol].some(x=>x.toLocaleLowerCase().includes(q)))})
const highlightLines=computed(()=>detail.value?.ref_id===selected.value?.source.ref_id?selected.value?.recommendation.target_lines||[]:focusLine.value?[focusLine.value]:[])
const reportStatus:Record<string,string>={COMPLETE:'当前规则扫描完成',PARTIAL:'部分规则与关系待验证',UNSUPPORTED:'当前范围不支持该静态规则'}
const hex=/^[a-f0-9]{64}$/
function manifest(path:string){const rows=props.project.files.filter(f=>f.path===path);return rows.length===1?rows[0]:undefined}
function confirmLeave(){return judgment.value?.confirmLeave()!==false}
defineExpose({confirmLeave,startBrief,reanalyze:()=>load()})
function selectIssue(id:string){
 const item=data.value?.findings.find(f=>f.id===id)
 if(item)void choose(item)
}
function showDetails(target?:'problem'|'suggestion'|'impact'|'evidence'){
 if(selected.value&&!candidates.value.some(f=>f.id===opened.value))all.value=true
 filter.value=''
 simplified.value=false
 if(target)tab.value=target
}
const prefKey=()=>props.preferenceScope&&!props.readOnlyDemo?'shipready:v61:static:'+props.preferenceScope+':'+props.project.project_id+':'+props.project.revision+':'+props.scope:''
function restorePosition(){const key=prefKey();if(!key)return;try{const saved=JSON.parse(localStorage.getItem(key)||'null');return saved&&typeof saved.id==='string'?saved:undefined}catch{/* optional */}}
watch(()=>[opened.value,tab.value,simplified.value],()=>{const key=prefKey();if(key&&data.value&&selected.value)try{localStorage.setItem(key,JSON.stringify({id:opened.value,tab:tab.value,simplified:simplified.value}))}catch{/* optional */}})
function sameScope(pid:string,rev:string){return pid===props.project.project_id&&rev===props.project.revision}
function validAnchor(a:Anchor,pid:string,rev:string){
 return !!a&&a.project_id===pid&&a.revision===rev&&typeof a.path==='string'&&typeof a.symbol==='string'&&typeof a.ref_id==='string'&&!!a.ref_id&&
 Number.isInteger(a.start_line)&&Number.isInteger(a.end_line)&&a.start_line>0&&a.end_line>=a.start_line&&hex.test(a.snippet_hash)&&hex.test(a.source_file_sha256)&&manifest(a.path)?.sha256===a.source_file_sha256
}
function validPaths(rows:unknown,pid:string,rev:string):rows is ProblemImpactPath[]{
 return Array.isArray(rows)&&rows.every(p=>p&&typeof p==='object'&&p.project_id===pid&&p.revision===rev&&typeof p.id==='string'&&p.candidate_only===true&&p.runtime_execution_confirmed===false&&p.relation&&Array.isArray(p.relation.steps)&&p.changed_object&&p.behavior)
}
function valid(f:Finding,pid:string,rev:string){
 return !!f&&f.project_id===pid&&f.revision===rev&&typeof f.id==='string'&&typeof f.title==='string'&&f.evidence_kind==='STATIC_HYPOTHESIS'&&f.confirmed_defect===false&&f.runtime_execution_confirmed===false&&f.screenshot_status==='NOT_OBSERVED'&&f.auto_apply===false&&f.model_calls===0&&
 validAnchor(f.source,pid,rev)&&f.source.evidence_kind==='VERIFIED_SOURCE'&&f.source.snapshot_bytes_verified===true&&Array.isArray(f.source.lines)&&f.source.lines.every((l,i)=>l.line===f.source.start_line+i&&typeof l.text==='string')&&
 f.recommendation?.kind==='MANUAL_MINIMAL_CHANGE'&&f.recommendation.auto_apply===false&&f.recommendation.auto_execute===false&&f.recommendation.preview_is_patch!==true&&Array.isArray(f.recommendation.target_lines)&&Array.isArray(f.recommendation.limitations)&&typeof f.recommendation.preview==='string'&&
 validPaths(f.impact_paths,pid,rev)&&f.regression_suggestions?.auto_execute===false&&Array.isArray(f.regression_suggestions.draft_explorations)&&Array.isArray(f.hypothesis_conditions)&&Array.isArray(f.limitations)
}
function invalidatePreview(){++impactSeq;preview.value=undefined;impactBusy.value=false;impactError.value=''}
function clearSource(resetAnchors=false){
 ++sourceSeq;++contextSeq;++graphSeq;detail.value=undefined;sourceLoading.value=false;sourceError.value='';context.value=undefined;contextError.value='';contextBusy.value=false;focusLine.value=undefined;copyNotice.value='';graphError.value='';invalidatePreview()
 if(resetAnchors)anchors=new Map()
}
async function choose(f:Finding,force=false){
 if(!force&&(f.id===opened.value||!confirmLeave()))return
 if(!data.value?.findings.some(x=>x.id===f.id)||!valid(f,props.project.project_id,props.project.revision))return
 clearSource(true);opened.value=f.id;tab.value='suggestion';anchors.set(f.source.ref_id,f.source)
 await openAnchor(f.source,f.recommendation.target_lines[0]||f.source.start_line)
}
async function load(scopeChanged=false){
 if(!scopeChanged&&!confirmLeave())return
 const seq=++token,pid=props.project.project_id,rev=props.project.revision,scope=props.scope,digest=props.project.content_digest
 clearSource(true);loading.value=true;data.value=undefined;opened.value='';error.value='';all.value=false;filter.value=''
 try{
  const result=await read<StaticReport>('/api/v6/projects/'+encodeURIComponent(pid)+'/revisions/'+encodeURIComponent(rev)+'/source-review'+query({scope}))
  if(seq!==token||!sameScope(pid,rev)||scope!==props.scope)return
  if(result.schema!=='shipready.source-review.v1'||result.project_id!==pid||result.revision!==rev||result.scope!==scope||digest&&result.content_digest!==digest||result.evidence_kind!=='STATIC_HYPOTHESIS'||result.auto_apply!==false||result.target_execution!==false||result.model_calls!==0||!['COMPLETE','PARTIAL','UNSUPPORTED'].includes(result.status)||!Array.isArray(result.findings)||!result.findings.every(f=>valid(f,pid,rev))||!Array.isArray(result.top_three_ids)||result.top_three_ids.some(id=>!result.findings.some(f=>f.id===id))||!Array.isArray(result.unknowns)||!Array.isArray(result.limitations))throw new Error('静态疑点范围或证据类别不匹配，已拒绝展示。')
  data.value=result
  const saved=restorePosition()
  const first=result.findings.find(f=>f.id===saved?.id)||candidates.value[0]||result.findings[0]
  if(first){void choose(first,true);if(saved?.id===first.id){if(!candidates.value.some(f=>f.id===first.id))all.value=true;if(['problem','suggestion','impact','evidence'].includes(saved.tab))tab.value=saved.tab;simplified.value=saved.simplified!==false}}
 }catch(e){if(seq===token)error.value=errorText(e)}
 finally{if(seq===token)loading.value=false}
}
async function sha(value:string){if(!crypto.subtle)throw new Error('当前环境无法核验源码摘要。');return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value))),b=>b.toString(16).padStart(2,'0')).join('')}
function splitLines(text:string){const rows=text.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/);if(rows.at(-1)==='')rows.pop();return rows}
async function readFile(anchor:Anchor):Promise<string[]>{
 const f=manifest(anchor.path)
 if(!f||f.sha256!==anchor.source_file_sha256)throw new Error('源码文件不属于当前固定快照。')
 const raw=await read<SourceFile>(v2Revision(anchor.project_id,anchor.revision)+'/source'+query({path:anchor.path}))
 if(raw.project_id!==anchor.project_id||raw.revision!==anchor.revision||raw.path!==anchor.path||raw.sha256!==f.sha256||typeof raw.content!=='string')throw new Error('源码回执与当前固定版本不匹配。')
 const contentHash=await sha(raw.content)
 // The authorized source endpoint decodes UTF-8-sig; accept exactly the
 // original UTF-8 bytes or those with a single removed BOM, not arbitrary
 // normalization. File digest and selected LF snippet are checked separately.
 if(contentHash!==f.sha256&&await sha('\ufeff'+raw.content)!==f.sha256)throw new Error('源码内容摘要不一致，已拒绝展示。')
 return splitLines(raw.content)
}
async function openAnchor(anchor:Anchor,line?:number){
 if(!selected.value||!anchors.has(anchor.ref_id)||!validAnchor(anchor,props.project.project_id,props.project.revision))return
 const key=scopeKey.value,seq=++sourceSeq;++contextSeq;++graphSeq;graphError.value='';context.value=undefined;contextError.value='';contextBusy.value=false;sourceLoading.value=true;sourceError.value='';detail.value=undefined;focusLine.value=undefined;invalidatePreview()
 try{
  if(anchor.end_line-anchor.start_line>=2000)throw new Error('函数源码过长，当前只读查看达到行数上限。')
  const rows=await readFile(anchor)
  if(anchor.end_line>rows.length)throw new Error('源文件行号超出快照。')
  const lines=rows.slice(anchor.start_line-1,anchor.end_line).map((text,i)=>({line:anchor.start_line+i,text}))
  const snippet=lines.map(x=>x.text).join('\n')
  if(await sha(snippet)!==anchor.snippet_hash)throw new Error('具体源码片段摘要不一致。')
  if(seq!==sourceSeq||key!==scopeKey.value)return
  const f=selected.value
  if(f?.source.ref_id===anchor.ref_id&&!f.source.lines.every(l=>{const actual=lines.find(q=>q.line===l.line)?.text;return l.truncated?actual?.startsWith(l.text):actual===l.text}))throw new Error('静态疑点节选与完整源码不一致。')
  detail.value={...anchor,lines,snippet};focusLine.value=line&&line>=anchor.start_line&&line<=anchor.end_line?line:anchor.start_line
 }catch(e){if(seq===sourceSeq&&key===scopeKey.value)sourceError.value=errorText(e)}
 finally{if(seq===sourceSeq&&key===scopeKey.value)sourceLoading.value=false}
}
function openTab(id:string){const a=anchors.get(id);if(a)void openAnchor(a)}
function activeDetail(d:Detail|undefined):d is Detail{return !!d&&!!selected.value&&anchors.has(d.ref_id)&&sameScope(d.project_id,d.revision)&&manifest(d.path)?.sha256===d.source_file_sha256}
async function requestContext(req:{ref_id:string;path:string;start_line:number;end_line:number}){
 const d=detail.value
 if(!activeDetail(d)||req.ref_id!==d.ref_id||req.path!==d.path||!Number.isInteger(req.start_line)||!Number.isInteger(req.end_line)||req.start_line<1||req.start_line>d.start_line||req.end_line<d.end_line||req.end_line-req.start_line>=2000)return
 const seq=++contextSeq,key=scopeKey.value;contextError.value='';contextBusy.value=true
 try{
  const rows=await readFile(d)
  if(seq!==contextSeq||key!==scopeKey.value||detail.value?.ref_id!==d.ref_id)return
  const lines=rows.slice(req.start_line-1,req.end_line).map((text,i)=>({line:req.start_line+i,text}))
  if(!d.lines.every(l=>lines.some(q=>q.line===l.line&&q.text===l.text)))throw new Error('上下文不匹配已核验源码。')
  context.value={ref_id:d.ref_id,path:d.path,revision:d.revision,source_file_sha256:d.source_file_sha256,lines}
 }catch(e){if(seq===contextSeq&&key===scopeKey.value)contextError.value=errorText(e)}
 finally{if(seq===contextSeq&&key===scopeKey.value)contextBusy.value=false}
}
function locateInPaths(loc:Location,paths:ProblemImpactPath[]):Location|undefined{
 if(!loc.ref_id||!loc.path||!Number.isInteger(loc.line)||Number(loc.line)<1)return
 const result:Location[]=[]
 for(const p of paths){
  const objects=[p.changed_object,p.usage,...p.relation.steps?.flatMap(s=>[s.usage,s.from,s.to])||[]]
  for(const value of objects){
   if(!value||typeof value!=='object')continue
   const q=value as Location
   if(q.ref_id===loc.ref_id&&q.path===loc.path&&q.line===loc.line)result.push(q)
  }
 }
 if(!result.length)return
 const digests=new Set(result.map(r=>r.source_file_sha256).filter(Boolean)),snippets=new Set(result.map(r=>r.snippet_hash).filter(Boolean))
 if(digests.size>1||snippets.size>1)return
 return {...loc,source_file_sha256:[...digests][0],snippet_hash:[...snippets][0]}
}
async function graphSource(loc:Location,fromPreview=false){
 const f=selected.value;if(!f)return
 const permitted=locateInPaths(loc,fromPreview?preview.value?.impact_paths||[]:f.impact_paths)
 if(!permitted){graphError.value='该关系没有可核验的准确源码符号；保留静态关系说明。';return}
 const prior=anchors.get(permitted.ref_id!)
 if(prior){if(prior.path===permitted.path&&permitted.line!>=prior.start_line&&permitted.line!<=prior.end_line)void openAnchor(prior,permitted.line);else graphError.value='该源码关系与已打开符号不匹配。';return}
 const seq=++graphSeq,key=scopeKey.value,pid=props.project.project_id,rev=props.project.revision;graphError.value=''
 try{
  const graph=await read<{project_id:string;revision:string;candidate_only:boolean;runtime_execution_confirmed:boolean;nodes:(Anchor&{candidate_only:boolean;basis:string})[]}>(v2Revision(pid,rev)+'/source-graph')
  if(seq!==graphSeq||key!==scopeKey.value)return
  if(graph.project_id!==pid||graph.revision!==rev||graph.candidate_only!==true||graph.runtime_execution_confirmed!==false||!Array.isArray(graph.nodes))throw new Error('关系图范围不匹配。')
  const hits=graph.nodes.filter(n=>validAnchor(n,pid,rev)&&n.candidate_only===true&&n.basis==='static'&&n.ref_id===permitted.ref_id&&n.path===permitted.path&&permitted.line!>=n.start_line&&permitted.line!<=n.end_line&&(!permitted.source_file_sha256||permitted.source_file_sha256===n.source_file_sha256)&&(!permitted.snippet_hash||permitted.snippet_hash===n.snippet_hash))
  if(hits.length!==1)throw new Error('关系节点未唯一绑定固定源码；暂不能跳转。')
  anchors.set(hits[0].ref_id,hits[0]);await openAnchor(hits[0],permitted.line)
 }catch(e){if(seq===graphSeq&&key===scopeKey.value)graphError.value=errorText(e)}
}
async function analyzeImpact(req:ImpactRequest){
 const d=detail.value
 if(impactBusy.value||!activeDetail(d)||d.ref_id!==req.ref_id||d.path!==req.path||!Number.isInteger(req.start_line)||!Number.isInteger(req.end_line)||req.start_line<d.start_line||req.end_line>d.end_line||req.end_line<req.start_line||typeof req.after!=='string'||req.before===req.after||d.lines.filter(l=>l.line>=req.start_line&&l.line<=req.end_line).map(l=>l.text).join('\n')!==req.before)return
 const seq=++impactSeq,key=scopeKey.value,pid=props.project.project_id,rev=props.project.revision,digest=props.project.content_digest
 tab.value='impact';impactBusy.value=true;impactError.value='';preview.value=undefined
 try{
  if(await sha(req.before)!==req.snippet_hash)throw new Error('所选原代码摘要不一致。')
  if(seq!==impactSeq||key!==scopeKey.value||detail.value?.ref_id!==d.ref_id)return
  const {ref_id:_outer,...span}=req
  const result=await write<ImpactPreview>('/api/v6/projects/'+encodeURIComponent(pid)+'/revisions/'+encodeURIComponent(rev)+'/impact-preview',span)
  if(seq!==impactSeq||key!==scopeKey.value||detail.value?.ref_id!==d.ref_id)return
  if(result.schema!=='shipready.impact-preview.v1'||result.project_id!==pid||result.revision!==rev||digest&&result.content_digest!==digest||!['STATIC_PREVIEW','PARTIAL','UNSUPPORTED'].includes(result.status)||result.evidence_kind!=='STATIC_HYPOTHESIS'||result.model_calls!==0||result.target_execution!==false||result.auto_apply!==false||result.source.path!==d.path||result.source.source_file_sha256!==d.source_file_sha256||typeof result.source.ref_id!=='string'||!result.source.ref_id||result.source.start_line!==req.start_line||result.source.end_line!==req.end_line||result.source.snippet_hash!==req.snippet_hash||result.change.before!==req.before||result.change.after!==req.after||result.change.before_hash!==req.snippet_hash||!validPaths(result.impact_paths,pid,rev)||!Array.isArray(result.unknowns)||!Array.isArray(result.limitations)||await sha(req.after)!==result.change.after_hash)throw new Error('修改影响预览未匹配选定源码或范围，已拒绝展示。')
  if(seq!==impactSeq||key!==scopeKey.value||detail.value?.ref_id!==d.ref_id)return
  preview.value=result
 }catch(e){if(seq===impactSeq&&key===scopeKey.value)impactError.value=errorText(e)}
 finally{if(seq===impactSeq&&key===scopeKey.value)impactBusy.value=false}
}
async function copyIllustration(){
 const f=selected.value;if(!f)return
 const key=scopeKey.value;copyNotice.value=''
 try{await navigator.clipboard.writeText(f.recommendation.preview);if(key===scopeKey.value)copyNotice.value='已复制逻辑示意。不是已核验的替换补丁，源文件未修改。'}
 catch{if(key===scopeKey.value)copyNotice.value='剪贴板不可用，请手动选中示意文本。'}
}
function display(item:unknown){return typeof item==='string'?item:item&&typeof item==='object'&&'detail' in item?String(item.detail):showValue(item)}
function caseList(values:Record<string,number>|undefined){return Object.entries(values||{}).map(([id,v])=>id+' v'+v).join('、')||'暂无已批准关联用例'}
watch(()=>[props.project.project_id,props.project.revision,props.scope,props.project.content_digest],()=>void load(true),{immediate:true})
onUnmounted(()=>{++token;clearSource(true)})
</script>
<template>
 <V6Brief v-if="data" v-show="simplified" ref="brief" :project-id="project.project_id" :revision="project.revision" :items="data.findings" :scope="scope" :status="data.status" :selected="selected" :demo="readOnlyDemo" :sol-setup="solSetup" :source-error="sourceError" :plain-doubts="plainDoubts" @model="emit('model')" @advanced="emit('advanced')" @reload="load()" @select="selectIssue" @details="showDetails"/>
 <nav v-show="!simplified||!data" :class="{'sr6-brief-mode':simplified}" class="v6-panel sr6-static-candidates" aria-label="静态疑点列表" data-testid="v6-static-candidates">
  <button v-if="!simplified" type="button" class="v6-button" @click="simplified=true">返回问题概览</button>
  <header><h3>静态疑点 <span v-if="data" class="sr6-static-count">{{data.findings.length}}</span></h3><span class="v6-muted">尚未运行 · 需人工核对</span></header>
  <input v-model="filter" aria-label="搜索静态疑点" placeholder="搜索问题或源码"/>
  <p v-if="loading" role="status" class="v6-muted">正在分析只读源码…</p><p v-if="error" role="alert" class="v6-inline-error">{{error}}</p>
  <div v-if="findings.length" class="v6-issue-list"><button v-for="f in findings" :key="f.id" type="button" class="v6-issue-button" :aria-pressed="opened===f.id" @click="choose(f)"><small :class="{'sr6-static-high':f.severity==='HIGH'}">{{f.severity==='HIGH'?'优先核对':'建议核对'}} · {{f.source.path}}:{{f.source.start_line}}</small><strong>{{f.title}}</strong></button></div>
  <p v-else-if="data&&!loading" class="v6-muted">{{filter?'没有匹配疑点。':'当前范围没有可列静态候选；不等于通过。'}}</p>
  <button v-if="data&&data.findings.length>candidates.length&&!all" class="v6-link" @click="all=true">查看全部 {{data.findings.length}} 个候选</button>
  <button type="button" class="v6-link" :disabled="loading" @click="load()">重新读取静态范围</button>
 </nav>
 <article v-show="!simplified" class="v6-panel sr6-static-source" aria-label="静态候选源码工作区" data-testid="v6-static-source">
  <header class="sr6-static-head"><span class="v6-pill" data-tone="warn">静态疑点 · 非实测</span><h2>{{selected?.title||'优先核对的源码'}}</h2><p class="v6-muted">{{selected?.reason||'未选择运行。仅显示已核验快照中的静态候选。'}}</p></header>
  <template v-if="selected">
   <V6CodeInspector :detail="detail" :context="context" :scope-key="scopeKey" :highlight-lines="highlightLines" candidate :loading="sourceLoading" :error="sourceError" @open-source="openTab" @request-context="requestContext" @analyze-impact="analyzeImpact"/>
   <p v-if="graphError" role="alert" class="v6-inline-error">{{graphError}}</p><p v-if="contextBusy" class="v6-muted" role="status">正在核对上下文…</p><p v-if="contextError" role="alert" class="v6-inline-error">{{contextError}}</p>
   <button v-if="detail&&detail.ref_id!==selected.source.ref_id" type="button" class="v6-link" @click="openTab(selected.source.ref_id)">返回原可疑位置</button>
   <p class="sr6-static-note">高亮为建议检查的源码位置，不是确认故障行。修改计划、实际运行和人工判断彼此独立。</p>
   <details><summary>成立条件与结构证据</summary><ul><li v-for="(c,i) in selected.hypothesis_conditions" :key="i">{{c}}</li></ul><pre class="v6-snippet">{{showValue(selected.structural_facts)}}</pre></details>
  </template>
  <p v-else-if="data&&!loading" class="v6-muted">选择候选后查看已核验只读源码；没有候选并不表示没有缺陷。</p>
  <details v-if="data"><summary>{{reportStatus[data.status]||'扫描范围'}} · 未知与限制</summary><pre class="v6-snippet">{{showValue(data.coverage)}}</pre><ul><li v-for="(l,i) in [...data.unknowns,...data.limitations]" :key="i">{{display(l)}}</li></ul></details>
 </article>
 <aside v-show="!simplified" class="v6-panel v6-recommendations sr6-static-inspector" aria-label="静态建议与人工复核">
  <header class="sr6-static-head"><h2>静态检查器</h2><span class="v6-pill" data-tone="warn">仅人工审阅</span></header>
  <template v-if="selected">
   <div class="v6-ide-tabs" role="tablist" aria-label="静态检查器标签"><button v-for="t in tabs" :key="t.id" role="tab" :aria-selected="tab===t.id" @click="tab=t.id">{{t.label}}</button></div>
   <section v-show="tab==='problem'" role="tabpanel" aria-label="问题分析" class="sr6-static-tab"><h3>{{selected.title}}</h3><p>{{selected.reason}}</p><p>需满足：{{selected.hypothesis_conditions.join('；')}}</p><p class="v6-muted">已验证源码语法及候选位置，不代表业务缺陷或根因已确认。</p><V6Judgment ref="judgment" :key="selected.id" :project-id="selected.project_id" :revision="selected.revision" run-id="static" :problem-id="selected.id" :scope="scope"/></section>
   <section v-show="tab==='suggestion'" role="tabpanel" aria-label="修改建议" class="sr6-static-tab"><h3>最小检查范围</h3><p>{{selected.recommendation.description}}</p><span class="v6-muted">逻辑示意 · 不是替换补丁</span><pre class="v6-snippet sr6-static-example">{{selected.recommendation.preview}}</pre><button type="button" class="v6-link" @click="copyIllustration">复制逻辑示意</button><p v-if="copyNotice" role="status" class="v6-muted">{{copyNotice}}</p><p><strong>预计效果（待复测）：</strong>{{selected.recommendation.expected_effect}}</p><p class="v6-muted">在中间源码选中具体行，输入计划改动后可查看真实文本 Diff 和静态影响预览；不会写源。</p></section>
   <section v-show="tab==='impact'" role="tabpanel" aria-label="影响分析" class="sr6-static-tab">
    <p v-if="impactBusy" class="v6-muted" role="status">正在分析计划改动的静态依赖…</p><p v-if="impactError" class="v6-inline-error" role="alert">{{impactError}}</p>
    <template v-if="preview"><h3>计划修改 · 静态影响预览</h3><p>{{preview.source.path}}:{{preview.source.start_line}}–{{preview.source.end_line}} · {{preview.source.symbol}}</p><p v-if="preview.source.ref_id!==detail?.ref_id" class="v6-muted">匹配了选区内具体的源码符号，不把外层候选当作实际影响点。</p><V6Diff :before="preview.change.before" :after="preview.change.after" :start-line="preview.source.start_line" label="已核验原文与计划改动"/><V6ImpactGraph :paths="preview.impact_paths" :scope-key="scopeKey+':'+preview.change.after_hash" :uncertain="true" @open-source="graphSource($event,true)"/><p>直接相关测试：{{caseList(preview.related_case_versions)}}</p><p>其他建议测试：{{caseList(preview.expanded_case_versions)}}</p><details><summary>预览未知范围</summary><ul><li v-for="(l,i) in [...preview.unknowns,...preview.limitations]" :key="i">{{display(l)}}</li></ul></details></template>
    <template v-else><h3>原候选静态影响</h3><p class="v6-muted">尚未提交计划修改；此处仅原源码静态关联。</p><V6ImpactGraph :paths="selected.impact_paths" :scope-key="scopeKey" :uncertain="true" @open-source="graphSource($event,false)"/><p>直接相关测试：{{caseList(selected.regression_suggestions.precise_case_versions)}}</p><p>其他建议测试：{{caseList(selected.regression_suggestions.expanded_case_versions)}}</p></template>
    <details><summary>待人工批准的回归草稿</summary><ul><li v-for="(draft,i) in selected.regression_suggestions.draft_explorations" :key="i">{{draft}}</li></ul><p class="v6-muted">未执行回归。静态关系不是实际调用或影响证明。</p></details>
   </section>
   <section v-show="tab==='evidence'" role="tabpanel" aria-label="测试证据" class="sr6-static-tab"><div class="sr6-static-evidence" data-testid="static-no-screenshot"><span aria-hidden="true">▧</span><strong>尚无实测截图</strong><p>本轮未执行被测项目，未观察运行、网络请求、数据库或实际修改效果。根因未确认。</p></div><details><summary>未运行的限制</summary><ul><li v-for="(l,i) in [...selected.limitations,...selected.recommendation.limitations]" :key="i">{{display(l)}}</li></ul></details></section>
  </template>
  <p v-else class="v6-muted">无可核验候选时不生成修改补丁。</p>
  <button v-if="!readOnlyDemo" class="v6-button" @click="emit('advanced')">打开项目探索与测试入口</button>
 </aside>
</template>
<style src="./v6StaticReview.css"></style>
