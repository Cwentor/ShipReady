<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import V6Judgment from './V6Judgment.vue'
import V6FeatureTree from './V6FeatureTree.vue'
import V6EvidenceViewer from './V6EvidenceViewer.vue'
import V6CodeInspector from './V6CodeInspector.vue'
import V6Diff from './V6Diff.vue'
import V6ImpactGraph from './V6ImpactGraph.vue'
import type { DemoGuide,FeatureTree } from './v6Types'
import { active,errorText,evidenceUrl,query,read,short,showValue,tone,v2Revision,v2Run,write } from './v2Api'
import type { CaseVersion,ProblemCard,ProblemCards,ProblemImpactPath,ProjectRevision,Run,SourceDetail } from './v2Api'
const props=defineProps<{run:Run;runs?:Run[];projectCases?:CaseVersion[];targetRevision?:ProjectRevision;busy?:boolean;compact?:boolean;reviewLayout?:boolean;readOnlyDemo?:boolean;demoGuide?:DemoGuide;featureTree?:FeatureTree;featureLoading?:boolean;featureError?:string;preferenceScope?:string;initialProblemId?:string;initialInspector?:'analysis'|'suggestion'|'impact'|'evidence'}>()
const emit=defineEmits<{ full:[];drafts:[];retest:[ids:string[],versions:Record<string,number>];analyze:[caseId:string];reviewRun:[];featureScope:[scope:string];openStaticFile:[path:string];knowledge:[];reviewSummary:[value:{count:number|null;path:string;line:number|null}] }>()
const data=ref<ProblemCards>()
type Scope=Pick<Run,'project_id'|'run_id'|'revision'>
const loadedComparison=ref<Scope>()
const loading=ref(false),error=ref(''),opened=ref(''),baseline=ref('')
const judgment=ref<InstanceType<typeof V6Judgment>>(),featureBrowser=ref<InstanceType<typeof V6FeatureTree>&{confirmLeave?:()=>boolean}>(),showAll=ref(false)
const explorer=ref<'issues'|'features'|'files'|'cases'|'knowledge'>('issues'),inspector=ref<'analysis'|'suggestion'|'impact'|'evidence'>('suggestion'),explorerSearch=ref('')
const explorerTabs=[{id:'issues',label:'问题列表'},{id:'features',label:'功能树'},{id:'files',label:'源码目录'},{id:'cases',label:'测试用例'},{id:'knowledge',label:'知识库'}] as const
const inspectorTabs=[{id:'analysis',label:'问题分析'},{id:'suggestion',label:'修改建议'},{id:'impact',label:'影响分析'},{id:'evidence',label:'测试证据'}] as const
const leftWidth=ref(20),rightWidth=ref(30),leftCollapsed=ref(false),codeOnly=ref(false),grid=ref<HTMLElement>()
const sizePrefsKey=props.reviewLayout&&props.preferenceScope&&!props.readOnlyDemo?'shipready:v6:layout:widths:'+props.preferenceScope:''
if(sizePrefsKey&&typeof window!=='undefined'){
 try{const p=JSON.parse(localStorage.getItem(sizePrefsKey)||'null');if(p&&Number.isFinite(p.left)&&Number.isFinite(p.right)&&p.left>=14&&p.left<=30&&p.right>=24&&p.right<=40&&p.left+p.right<=70){leftWidth.value=p.left;rightWidth.value=p.right;leftCollapsed.value=p.collapsed===true}}catch{/* layout defaults are safe */}
}
function saveWidths(){if(!sizePrefsKey)return;try{localStorage.setItem(sizePrefsKey,JSON.stringify({left:leftWidth.value,right:rightWidth.value,collapsed:leftCollapsed.value}))}catch{/* no storage needed */}}
function resize(side:'left'|'right',value:number){if(side==='left')leftWidth.value=Math.round(Math.min(30,70-rightWidth.value,Math.max(14,value))*10)/10;else rightWidth.value=Math.round(Math.min(40,70-leftWidth.value,Math.max(24,value))*10)/10}
let resizing:'left'|'right'|undefined
function beginResize(side:'left'|'right',event:PointerEvent){if(event.button!==0)return;resizing=side;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);event.preventDefault()}
function moveResize(event:PointerEvent){if(!resizing||!grid.value)return;const b=grid.value.getBoundingClientRect();if(b.width>0)resize(resizing,100*(resizing==='left'?event.clientX-b.left:b.right-event.clientX)/b.width)}
function endResize(){if(resizing){resizing=undefined;saveWidths()}}
function keyboardResize(side:'left'|'right',event:KeyboardEvent){
 if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return
 event.preventDefault();const current=side==='left'?leftWidth.value:rightWidth.value
 const change=(event.key==='ArrowRight'?1:-1)*(side==='left'?1:-1)*2
 resize(side,event.key==='Home'?(side==='left'?14:24):event.key==='End'?(side==='left'?30:40):current+change);saveWidths()
}
function keyboardTab(event:KeyboardEvent,which:'explorer'|'inspector'){
 if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return
 event.preventDefault()
 const tabs=which==='explorer'?explorerTabs:inspectorTabs
 const current=which==='explorer'?explorer.value:inspector.value,idx=tabs.findIndex(x=>x.id===current)
 const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(idx+tabs.length+(event.key==='ArrowRight'?1:-1))%tabs.length
 if(which==='explorer')explorer.value=explorerTabs[next].id;else inspector.value=inspectorTabs[next].id
 const group=(event.currentTarget as HTMLElement).parentElement
 void nextTick(()=>group?.querySelector<HTMLElement>('[aria-selected=true]')?.focus())
}
const searchableFiles=computed(()=>{const q=explorerSearch.value.trim().toLocaleLowerCase();return (props.targetRevision?.files||[]).filter(f=>!q||f.path.toLocaleLowerCase().includes(q))})
const searchableCases=computed(()=>{const q=explorerSearch.value.trim().toLocaleLowerCase();return (props.projectCases||[]).filter(c=>c.project_id===props.run.project_id&&(!q||c.title.toLocaleLowerCase().includes(q)))})
const v6Label={CONFIRMED:'已证实问题',OBSERVED:'疑似问题',UNVERIFIED:'需要进一步验证',BLOCKED:'当前无法测试'}
function issuePriority(card:ProblemCard){return card.status_group==='CONFIRMED'?'优先核对 · 已证实':card.status_group==='OBSERVED'?'优先核对 · 疑似':'待补证或条件'}
function fileFocus(path:string){const card=selectedReview.value,ref=card?.source_candidates.find(c=>c.path===path);if(card&&ref)void readSource(card,ref.ref_id);else if(confirmLeave())emit('openStaticFile',path)}
function searchFeatures(){const q=explorerSearch.value.trim();if(q.length<=120&&confirmLeave())emit('featureScope',q?'text:'+q:'all')}

const selectedReview=computed(()=>cards.value.find(c=>c.problem_id===opened.value))
const demoScoped=computed(()=>{const g=props.demoGuide;return g&&g.kind==='SYNTHETIC_PUBLIC_FIXTURE_REAL_RUN'&&g.project_id===props.run.project_id&&g.baseline_revision===props.run.revision&&g.baseline_run_id===props.run.run_id&&g.model_calls===0&&g.auto_apply===false?g:undefined})
const demoSelected=computed(()=>demoScoped.value&&selectedReview.value?.problem_id===demoScoped.value.problem_id?demoScoped.value:undefined)
function confirmLeave(){return judgment.value?.confirmLeave()!==false&&featureBrowser.value?.confirmLeave?.()!==false}
defineExpose({confirmLeave})
const sourceDetail=ref<SourceDetail>(),sourceError=ref(''),sourceLoading=ref(false),selectedSource=ref('')
let request=0,sourceRequest=0,demoSourceRequest=0
const demoSnapshot=ref<{path:string;sha256:string;lines:{line:number;text:string;candidate:boolean}[]}>(),demoSourceError=ref('')
type CodeContext={ref_id:string;path:string;revision:string;source_file_sha256:string;lines:{line:number;text:string}[]}
type ImpactRequest={ref_id:string;path:string;start_line:number;end_line:number;snippet_hash:string;before:string;after:string}
type ImpactPreview={schema:string;project_id:string;revision:string;content_digest:string;status:string;source:{path:string;ref_id:string;symbol?:string;start_line:number;end_line:number;snippet_hash:string;source_file_sha256:string};change:{before:string;after:string;before_hash:string;after_hash:string};impact_paths:ProblemImpactPath[];unknowns:unknown[];limitations:unknown[];model_calls:number;target_execution:boolean;auto_apply:boolean}
const context=ref<CodeContext>(),contextLoading=ref(false),contextError=ref('')
const impactPreview=ref<ImpactPreview>(),impactBusy=ref(false),impactError=ref(''),copyNotice=ref('')
type ReviewSummary={schema:string;project_id:string;revision:string;run_id:string;problem_id:string;case_id:string;case_version:number;headline:string;status_group:string;severity:{level:string;label:string;reason:string};review_priority:{level:string;label:string;reason:string};evidence_grade:{level:string;label:string;reason:string};phenomenon:{text:string;expected_text:string;actual_text:string;difference_text:string;expectation_known:boolean;measured:boolean};reproduction_steps:{text:string;evidence_ids:string[]}[];possible_causes:{kind:string;label:string;text:string;verify:string;source_ref_ids:string[];evidence_ids:string[]}[]}
const reviewSummary=ref<ReviewSummary>(),summaryLoading=ref(false),summaryError=ref('')
let summarySeq=0
async function loadSummary(){
 const card=selectedReview.value
 if(!props.reviewLayout||!card||inspector.value!=='analysis'||!scopeMatches(card,props.run))return
 const key=scopeKey.value,token=++summarySeq
 const params:Record<string,string>={project_id:card.project_id,revision:card.revision,problem_id:card.problem_id}
 if(verifiedBehavior(card)&&baseline.value)params.retest_run_id=baseline.value
 reviewSummary.value=undefined;summaryError.value='';summaryLoading.value=true
 try{
  const result=await read<ReviewSummary>('/api/v6/runs/'+encodeURIComponent(card.run_id)+'/problem-summary'+query(params))
  if(token!==summarySeq||key!==scopeKey.value||inspector.value!=='analysis')return
  if(result.schema!=='shipready.problem-summary/v1'||result.project_id!==card.project_id||result.revision!==card.revision||result.run_id!==card.run_id||result.problem_id!==card.problem_id||result.case_id!==card.case_id||result.case_version!==card.case_version||result.status_group!==card.status_group||result.severity?.level!=='UNASSESSED'||!Array.isArray(result.possible_causes)||!Array.isArray(result.reproduction_steps))throw new Error('问题摘要范围或证据类别不匹配。')
  reviewSummary.value=result
 }catch(e){if(token===summarySeq&&key===scopeKey.value)summaryError.value='通俗摘要暂不可用；以下保留原有核验证据。'}
 finally{if(token===summarySeq)summaryLoading.value=false}
}

const sourceLine=ref<number|null>(null)
let contextSeq=0,impactSeq=0
const scopeKey=computed(()=>props.run.project_id+':'+props.run.revision+':'+props.run.run_id+':'+opened.value)
const activeSourceDetails=computed(()=>sourceDetail.value?{...sourceDetail.value,source_file_sha256:props.targetRevision?.files.find(f=>f.path===sourceDetail.value?.path)?.sha256}:undefined)
function sourceValid(s:SourceDetail|undefined){const card=selectedReview.value;return !!s&&!!card&&scopeMatches(card,props.run)&&card.source_candidates.some(r=>r.ref_id===s.ref_id&&r.path===s.path&&r.snippet_hash===s.snippet_hash)}
function uniqueLine(source:SourceDetail|undefined,before:string){
 if(!source||!before)return undefined
 const i=source.snippet.indexOf(before)
 return i>=0&&source.snippet.indexOf(before,i+before.length)<0?source.start_line+source.snippet.slice(0,i).split('\n').length-1:undefined
}
const demoReferenceStart=computed(()=>demoSnapshot.value?.lines.find(l=>l.candidate)?.line??(demoSelected.value?uniqueLine(sourceDetail.value,demoSelected.value.before):undefined))
function verifiedAdvice(suggestion:Record<string,unknown>){
 const source=sourceDetail.value
 return suggestion.kind==='VALIDATED_MODEL_ADVICE'&&sourceValid(source)&&suggestion.source_ref_id===source?.ref_id&&typeof suggestion.before==='string'&&typeof suggestion.after==='string'&&suggestion.before!==suggestion.after&&!!suggestion.before&&uniqueLine(source,suggestion.before)!==undefined
}
const inlineSuggestion=computed(()=>{
 const d=sourceDetail.value,card=selectedReview.value,g=demoSelected.value
 if(!d||!card||!sourceValid(d))return undefined
 if(g&&d.path===g.source_path&&d.snippet.includes(g.before))return {before:g.before,after:g.after,label:'公开演示的人工参考改动'}
 const advice=card.suggestions.find(verifiedAdvice)
 return advice?{before:String(advice.before),after:String(advice.after),label:'已核验建议（未执行）'}:undefined
})
function openBoundSource(refId:string){const card=selectedReview.value;if(card&&card.source_candidates.some(r=>r.ref_id===refId))void readSource(card,refId)}
function graphSource(value:{ref_id?:string;path?:string;line?:number}){
 const card=selectedReview.value;if(!card)return
 const found=card.source_candidates.find(r=>value.ref_id===r.ref_id||!value.ref_id&&r.path===value.path&&typeof value.line==='number'&&value.line>=r.start_line&&value.line<=r.end_line)
 const current=sourceDetail.value
 if(current&&value.path===current.path&&Number.isInteger(value.line)&&current.lines.some(l=>l.line===value.line)){sourceLine.value=value.line!;const row=grid.value?.querySelector<HTMLElement>('[data-source-line="'+value.line+'"]');row?.scrollIntoView({block:'nearest'});row?.querySelector<HTMLElement>('button')?.focus({preventScroll:true});return}
 if(found){void readSource(card,found.ref_id);return}
 if(value.path&&props.targetRevision?.files.some(f=>f.path===value.path)&&confirmLeave())emit('openStaticFile',value.path)
}
async function requestContext(req:{ref_id:string;path:string;start_line:number;end_line:number}){
 const d=sourceDetail.value,target=props.targetRevision
 if(!d||!sourceValid(d)||!target||target.project_id!==props.run.project_id||target.revision!==props.run.revision||d.ref_id!==req.ref_id||d.path!==req.path||!Number.isInteger(req.start_line)||!Number.isInteger(req.end_line)||req.start_line<1||req.end_line<d.end_line||req.start_line>d.start_line||req.end_line-req.start_line>=2000)return
 const manifest=target.files.find(f=>f.path===d.path);if(!manifest)return
 const token=++contextSeq,key=scopeKey.value
 contextLoading.value=true;contextError.value=''
 try{
  const result=await read<{project_id:string;revision:string;path:string;sha256:string;content:string}>(v2Revision(props.run.project_id,props.run.revision)+'/source'+query({path:d.path}))
  if(token!==contextSeq||key!==scopeKey.value||sourceDetail.value?.ref_id!==d.ref_id)return
  if(result.project_id!==target.project_id||result.revision!==target.revision||result.path!==d.path||result.sha256!==manifest.sha256||typeof result.content!=='string')throw new Error('上下文文件与固定快照不匹配。')
  const lines=result.content.split(/\r?\n/).slice(req.start_line-1,req.end_line).map((text,i)=>({line:req.start_line+i,text}))
  if(!d.lines.every(l=>lines.some(x=>x.line===l.line&&x.text===l.text)))throw new Error('上下文与原已核验候选片段不一致。')
  context.value={ref_id:d.ref_id,path:d.path,revision:d.revision,source_file_sha256:result.sha256,lines}
 }catch(e){if(token===contextSeq)contextError.value=errorText(e)}
 finally{if(token===contextSeq)contextLoading.value=false}
}
async function previewImpact(req:ImpactRequest){
 const d=sourceDetail.value,target=props.targetRevision,card=selectedReview.value
 if(impactBusy.value||!d||!card||!sourceValid(d)||!target||target.revision!==props.run.revision||target.project_id!==props.run.project_id||d.ref_id!==req.ref_id||d.path!==req.path||!Number.isInteger(req.start_line)||!Number.isInteger(req.end_line)||req.start_line<d.start_line||req.end_line>d.end_line||req.end_line<req.start_line||d.lines.filter(l=>l.line>=req.start_line&&l.line<=req.end_line).map(l=>l.text).join('\n')!==req.before||typeof req.after!=='string'||req.before===req.after)return
 const manifest=target.files.find(f=>f.path===d.path)
 if(!manifest)return
 const key=scopeKey.value,token=++impactSeq
 inspector.value='impact';impactBusy.value=true;impactPreview.value=undefined;impactError.value=''
 try{
  // The selected line bytes already matched the verified outer source. Bind
  // the first request to that exact span and digest, not a guessed outer
  // symbol; backend resolves its unique innermost static symbol or rejects.
  const {ref_id:_outer,...span}=req
  const result=await write<ImpactPreview>('/api/v6/projects/'+encodeURIComponent(props.run.project_id)+'/revisions/'+encodeURIComponent(props.run.revision)+'/impact-preview',span)
  if(token!==impactSeq||key!==scopeKey.value||sourceDetail.value?.ref_id!==d.ref_id)return
  if(result.schema!=='shipready.impact-preview.v1'||result.project_id!==target.project_id||result.revision!==target.revision||target.content_digest&&result.content_digest!==target.content_digest||!['STATIC_PREVIEW','PARTIAL','UNSUPPORTED'].includes(result.status)||result.source.path!==d.path||typeof result.source.ref_id!=='string'||!result.source.ref_id||result.source.start_line!==req.start_line||result.source.end_line!==req.end_line||result.source.snippet_hash!==req.snippet_hash||result.source.source_file_sha256!==manifest.sha256||result.change.before!==req.before||result.change.after!==req.after||result.change.before_hash!==req.snippet_hash||!Array.isArray(result.impact_paths)||!Array.isArray(result.unknowns)||!Array.isArray(result.limitations)||result.model_calls!==0||result.target_execution!==false||result.auto_apply!==false)throw new Error('影响预览与选定源码或计划修改范围不匹配。')
  const afterHash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(req.after))),b=>b.toString(16).padStart(2,'0')).join('')
  if(token!==impactSeq||key!==scopeKey.value||sourceDetail.value?.ref_id!==d.ref_id)return
  if(result.change.after_hash!==afterHash)throw new Error('计划改动摘要不一致。')
  impactPreview.value=result
 }catch(e){if(token===impactSeq&&key===scopeKey.value)impactError.value=errorText(e)}
 finally{if(token===impactSeq)impactBusy.value=false}
}
async function copyReference(after:string){copyNotice.value='';try{await navigator.clipboard.writeText(after);copyNotice.value='已复制参考文本，未修改项目。'}catch{copyNotice.value='浏览器未允许写剪贴板，请选中代码后手动复制。'}}

watch(()=>[data.value,sourceDetail.value,demoSnapshot.value,sourceLine.value],()=>{if(props.reviewLayout)emit('reviewSummary',{count:data.value&&dataScope(data.value,props.run)?cards.value.length:null,path:sourceDetail.value?.path||demoSnapshot.value?.path||'',line:sourceLine.value??sourceDetail.value?.start_line??demoSnapshot.value?.lines.find(x=>x.candidate)?.line??null})})
const order={CONFIRMED:0,OBSERVED:1,UNVERIFIED:2,BLOCKED:3}
const label={CONFIRMED:'已证实问题',OBSERVED:'已观察异常 · 待确认',UNVERIFIED:'证据待核验',BLOCKED:'受阻'}
const cards=computed(()=>[...(data.value&&dataScope(data.value,props.run)?data.value.cards:[])].sort((a,b)=>order[a.status_group]-order[b.status_group]))
const visible=computed(()=>props.compact?cards.value.slice(0,4):cards.value)
const filteredCards=computed(()=>{const q=explorerSearch.value.trim().toLocaleLowerCase();return cards.value.filter(c=>!q||c.title.toLocaleLowerCase().includes(q)||c.source_candidates.some(f=>f.path.toLocaleLowerCase().includes(q)))})
const reviewList=computed(()=>showAll.value?filteredCards.value:filteredCards.value.slice(0,3))
const possibleRetests=computed(()=>(props.runs||[]).filter(r=>r.project_id===props.run.project_id&&r.run_id!==props.run.run_id&&!active(r.status)))
const caseTitles=computed(()=>new Map((props.projectCases||[]).map(c=>[c.case_id,c.title])))
const statusTone=(c:ProblemCard)=>c.status_group==='CONFIRMED'?'fail':c.status_group==='OBSERVED'?'warn':c.status_group==='BLOCKED'?'warn':'muted'
function scopeMatches(value:Scope,run:Scope){return value.project_id===run.project_id&&value.revision===run.revision&&value.run_id===run.run_id}
function dataScope(value:ProblemCards,run:Run){
 return !!value&&scopeMatches(value,run)&&Array.isArray(value.cards)&&value.cards.every(card=>!!card&&scopeMatches(card,run))
}
function retestTarget(id:string){
 const matches=possibleRetests.value.filter(r=>r.run_id===id)
 return matches.length===1?matches[0]:undefined
}
function snapshotScope(value:Scope):Scope{return {project_id:value.project_id,run_id:value.run_id,revision:value.revision}}
async function load(analysis=false){
 if(active(props.run.status))return
 const run=snapshotScope(props.run)
 const token=++request
 const selected=analysis?baseline.value:''
 const target=selected?retestTarget(selected):undefined
 const selectedScope=target?snapshotScope(target):undefined
 loadedComparison.value=undefined
 clearSource()
 loading.value=true;error.value=''
 try{
  if(selected&&!selectedScope)throw new Error('所选复测运行已不在当前项目范围，请重新选择。')
  const params:Record<string,string>={include_analysis:String(analysis)}
  if(selected)params.retest_run_id=selected
  const result=await read<ProblemCards>(v2Run(run.run_id)+'/problem-cards'+query(params))
  if(token!==request)return
  if(!scopeMatches(run,props.run)||!dataScope(result,props.run))throw new Error('运行版本不匹配，请重新核验证据。')
  if(selectedScope){
   const current=retestTarget(baseline.value)
   if(!current||!scopeMatches(selectedScope,current))throw new Error('所选复测运行版本已改变，请重新核验证据。')
  }
  data.value=result
  loadedComparison.value=selectedScope
  if(props.reviewLayout){
   const selectedCard=cards.value.find(c=>c.problem_id===opened.value)||(props.initialProblemId?cards.value.find(c=>c.problem_id===props.initialProblemId):cards.value.find(c=>c.problem_id===demoScoped.value?.problem_id)||cards.value[0])
   opened.value=selectedCard?.problem_id||''
   if(selectedCard){
    const guide=demoScoped.value
    const preferred=guide&&selectedCard.problem_id===guide.problem_id?(selectedCard.source_candidates.find(r=>r.path===guide.source_path&&r.symbol===guide.symbol)||selectedCard.source_candidates.find(r=>r.path===guide.source_path)):undefined
    const first=preferred||selectedCard.source_candidates[0]
    if(first)void readSource(selectedCard,first.ref_id)
    if(guide&&selectedCard.problem_id===guide.problem_id)void readDemoSnapshot(selectedCard)
   }
  }
 }catch(err){if(token===request)error.value=errorText(err)}
 finally{if(token===request)loading.value=false}
}
function clearSource(){
 ++sourceRequest;++demoSourceRequest;++contextSeq;++impactSeq
 context.value=undefined;contextLoading.value=false;contextError.value='';impactPreview.value=undefined;impactBusy.value=false;impactError.value='';copyNotice.value='';sourceLine.value=null
 demoSnapshot.value=undefined;demoSourceError.value=''
 sourceDetail.value=undefined
 sourceLoading.value=false
 sourceError.value=''
 selectedSource.value=''
}
function reset(){
 ++request;clearSource();data.value=undefined;loading.value=false;opened.value='';baseline.value='';loadedComparison.value=undefined;error.value=''
 showAll.value=false;explorer.value='issues';inspector.value=props.reviewLayout&&props.initialInspector?props.initialInspector:'suggestion';explorerSearch.value='';codeOnly.value=false
 if(props.reviewLayout&&demoScoped.value&&possibleRetests.value.some(r=>r.run_id===demoScoped.value?.current_run_id&&r.revision===demoScoped.value?.current_revision))baseline.value=demoScoped.value.current_run_id
 if(!active(props.run.status))void load(!!props.reviewLayout)
}
watch(()=>[props.run.project_id,props.run.run_id,props.run.revision,active(props.run.status)],reset,{immediate:true})
watch(opened,clearSource,{flush:'sync'})
watch(baseline,()=>{
 // A pending response must not update the card even on A → B → A.
 ++request
 loading.value=false
 loadedComparison.value=undefined
 error.value=''
},{flush:'sync'})
function selectionTarget(card:ProblemCard){
 const target=retestTarget(baseline.value)
 if(!target||loading.value||error.value||!loadedComparison.value||!scopeMatches(loadedComparison.value,target)||!scopeMatches(card,props.run))return undefined
 return target
}
function behaviorScope(card:ProblemCard,target:Run){
 const c=card.observed_comparison as (NonNullable<ProblemCard['observed_comparison']>&{baseline_run_id:string;baseline_revision:string;case_version:number;assertion_id:string})|null|undefined
 return !!c&&c.status==='VERIFIED_BEHAVIOR_COMPARISON'&&c.current_run_id===target.run_id&&c.current_revision===target.revision&&
  c.baseline_run_id===props.run.run_id&&c.baseline_revision===props.run.revision&&c.case_version===card.case_version&&
  !!card.assertion_id&&c.assertion_id===card.assertion_id&&['PASS','FAIL'].includes(c.baseline_status)&&['PASS','FAIL'].includes(c.current_status)
}
function matchesSelection(card:ProblemCard){
 const target=selectionTarget(card)
 if(!target)return false
 const r=card.retest,c=card.observed_comparison
 // Absence of a qualified result is not a proof, even if a response carried old rows.
 if(r.status==='VERIFIED_ISOLATED_COMPARISON'||r.run_id!=null||r.revision!=null){
  if(r.run_id!==target.run_id||r.revision!==target.revision)return false
 }
 return !c||behaviorScope(card,target)
}
function verifiedRetest(card:ProblemCard){
 const target=selectionTarget(card),r=card.retest
 return !!target&&matchesSelection(card)&&r.status==='VERIFIED_ISOLATED_COMPARISON'&&r.run_id===target.run_id&&r.revision===target.revision
}
function verifiedBehavior(card:ProblemCard){
 const target=selectionTarget(card)
 return !!target&&matchesSelection(card)&&behaviorScope(card,target)
}
function patchBoundToCard(card:ProblemCard){
 const r=card.retest,p=r.patch_reference as Record<string,unknown>|undefined
 return verifiedRetest(card)&&r.patch_bound===true&&r.case_comparison_only!==true&&!!p&&card.suggestions.some(s=>
  s.kind==='VALIDATED_MODEL_ADVICE'&&typeof s.job_id==='string'&&s.job_id===p.job_id&&s.source_ref_id===p.source_ref_id)
}
function retestStatus(card:ProblemCard){
 return verifiedRetest(card)?'隔离副本版本对照已核验':card.retest.status==='NOT_RUN'?'尚未执行复测':'未核验复测'
}
function suggestionSource(card:ProblemCard,s:Record<string,unknown>){
 return card.source_candidates.find(ref=>ref.ref_id===s.source_ref_id)
}
function jump(card:ProblemCard,section:string){
 const heading=document.getElementById(card.problem_id+'-'+section)
 heading?.focus({preventScroll:true})
 heading?.scrollIntoView({block:'start'})
}
function riskText(value:unknown){
 return Array.isArray(value)?value.map(item=>showValue(item)).join(' · '):showValue(value)
}
watch(()=>[inspector.value,opened.value,baseline.value,loadedComparison.value],()=>{++summarySeq;reviewSummary.value=undefined;summaryError.value='';summaryLoading.value=false;if(inspector.value==='analysis')void loadSummary()})
onUnmounted(()=>{++request;++sourceRequest;++demoSourceRequest;++contextSeq;++impactSeq;++summarySeq})
function show(card:ProblemCard){
 opened.value=opened.value===card.problem_id?'':card.problem_id
 if(opened.value&&!data.value?.analysis_loaded&&!loading.value)void load(true)
}
async function readSource(card:ProblemCard,id:string){
 const candidate=card.source_candidates.find(c=>c.ref_id===id)
 if(!candidate||!scopeMatches(card,props.run))return
 ++contextSeq;++impactSeq;context.value=undefined;contextError.value='';contextLoading.value=false;impactPreview.value=undefined;impactError.value='';impactBusy.value=false;sourceLine.value=null
 const token=++sourceRequest,run=snapshotScope(props.run);sourceLoading.value=true;sourceDetail.value=undefined;sourceError.value='';selectedSource.value=id
 try{
  const detail=await read<SourceDetail&{project_id:string}>(v2Run(run.run_id)+'/source/'+encodeURIComponent(id))
  if(token!==sourceRequest||!scopeMatches(run,props.run)||opened.value!==card.problem_id)return
  if(detail.project_id!==run.project_id||detail.ref_id!==id||detail.revision!==run.revision||detail.snippet_hash!==candidate.snippet_hash||
     detail.path!==candidate.path||detail.symbol!==candidate.symbol||detail.start_line!==candidate.start_line||detail.end_line!==candidate.end_line)
   throw new Error('源码与本问题固定候选不匹配，请重新核验。')
  sourceDetail.value=detail
 }catch(err){if(token===sourceRequest)sourceError.value=errorText(err)}
 finally{if(token===sourceRequest)sourceLoading.value=false}
}
async function readDemoSnapshot(card:ProblemCard){
 const guide=demoScoped.value,target=props.targetRevision
 if(!guide||card.problem_id!==guide.problem_id||!scopeMatches(card,props.run)||!target||
    target.project_id!==card.project_id||target.revision!==card.revision)return
 const manifest=target.files.find(f=>f.path===guide.source_path)
 if(!manifest)return
 const seq=++demoSourceRequest,scope=snapshotScope(card)
 demoSnapshot.value=undefined;demoSourceError.value=''
 try{
  const result=await read<{project_id:string;revision:string;path:string;content:string;sha256:string}>(v2Revision(scope.project_id,scope.revision)+'/source'+query({path:guide.source_path}))
  if(seq!==demoSourceRequest||opened.value!==card.problem_id||!scopeMatches(scope,props.run))return
  if(result.project_id!==scope.project_id||result.revision!==scope.revision||result.path!==guide.source_path||result.sha256!==manifest.sha256||typeof result.content!=='string'||!guide.before||!result.content.includes(guide.before))
   throw new Error('预置演示快照源码未通过固定文件摘要和片段校验。')
  const pos=result.content.indexOf(guide.before),unique=result.content.indexOf(guide.before,pos+guide.before.length)===-1
  const start=result.content.slice(0,pos).split('\n').length
  const lines=result.content.split('\n').map((text,i)=>({line:i+1,text,candidate:unique&&i+1===start}))
  demoSnapshot.value={path:result.path,sha256:result.sha256,lines:lines.slice(Math.max(0,start-12),Math.min(lines.length,start+12))}
 }catch(e){if(seq===demoSourceRequest)demoSourceError.value=errorText(e)}
}

function chooseReviewCard(card:ProblemCard){
 if(card.problem_id===opened.value||!scopeMatches(card,props.run)||!confirmLeave())return
 baseline.value='';loadedComparison.value=undefined;opened.value=card.problem_id;inspector.value='suggestion'
 if(data.value?.analysis_loaded&&card.source_candidates[0])void readSource(card,card.source_candidates[0].ref_id)
 if(demoScoped.value?.problem_id===card.problem_id)void readDemoSnapshot(card)
 if(!data.value?.analysis_loaded&&!loading.value)void load(true)
}
function exportReview(card:ProblemCard){
 if(!scopeMatches(card,props.run)||!data.value||!dataScope(data.value,props.run))return
 const {problem_id,project_id,revision,run_id,case_id,case_version,title,status_group,status,expected,actual,difference,steps,observed_facts,evidence,source_candidates,impact_paths,unverified_dimensions,suggestions,limitations}=card
 // Local, explicit download of the already returned evidence index; no
 // credential, source file fetch, network export or automatic modification.
 const blob=new Blob([JSON.stringify({schema:'shipready.issue-export/v1',problem_id,project_id,revision,run_id,case_id,case_version,title,status_group,status,expected,actual,difference,steps,observed_facts,evidence,source_candidates,impact_paths,unverified_dimensions,suggestions,limitations,auto_apply:false},null,2)],{type:'application/json'})
 const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='ShipReady-problem-'+problem_id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
const evidenceErrors=ref<Set<string>>(new Set())
function evidenceFailed(id:string){evidenceErrors.value=new Set(evidenceErrors.value).add(id)}
watch(opened,()=>{evidenceErrors.value=new Set()})

function regression(card:ProblemCard){
 const choices=card.regression.precise_case_versions||{}
 const versions:Record<string,number>={}
 for(const [id,v] of Object.entries(choices)){
  if(props.projectCases?.some(c=>c.case_id===id&&c.review_state==='approved'&&c.case_version===v))versions[id]=v
 }
 return versions
}
function runRegression(card:ProblemCard){
 const versions=regression(card),ids=Object.keys(versions)
 if(!props.busy&&props.targetRevision?.can_run&&ids.length&&ids.length<=30)emit('retest',ids,versions)
}
function showItem(v:unknown){return showValue(v)}
const factLabels:Record<string,string>={step_end:'执行步骤',assertion:'实测断言',dom_read:'页面读值',request_start:'发送请求',response:'收到响应',http_response:'收到响应',request_failed:'请求失败',api_failed:'接口失败',page_error:'页面错误',api_response:'接口响应',client_operation:'用户动作',independent_readback:'独立回读'}
const actionLabels:Record<string,string>={open:'打开页面',click:'点击',fill:'填写',select:'选择',enter:'回车',reload:'刷新',api:'调用接口',wait:'等待'}
function factSummary(v:unknown):string{
 if(!v||typeof v!=='object'||Array.isArray(v))return showItem(v)
 const o=v as Record<string,unknown>,k=String(o.kind||''),parts:string[]=[]
 if(o.action)parts.push(actionLabels[String(o.action)]||String(o.action))
 else parts.push(factLabels[k]||k||'记录')
 if(o.method)parts.push(String(o.method))
 if(o.path)parts.push(String(o.path))
 if(o.target!=null)parts.push(showItem(o.target))
 if(o.status!=null)parts.push('状态 '+showItem(o.status))
 if(o.actual!=null)parts.push('实际 '+showItem(o.actual))
 if(typeof o.elapsed_ms==='number')parts.push('+'+Math.round(o.elapsed_ms)+'ms')
 return parts.join(' · ')
}
function importantFacts(card:ProblemCard){
 const events=card.observed_facts||[]
 const preferred=events.filter(v=>v&&typeof v==='object'&&['assertion','dom_read','response','http_response','api_response','request_failed','api_failed','page_error'].includes(String((v as Record<string,unknown>).kind)))
 return (preferred.length?preferred:events).slice(0,6)
}
const evidenceLabels:Record<string,string>={screenshot:'实测截图',observation:'观察数据',api_observation:'接口证据',runtime_trace:'运行轨迹',client_observed:'客户端证据',independent_service_read:'独立回读'}
function retestRows(card:ProblemCard):Record<string,unknown>[]{
 if(!verifiedRetest(card)||!Array.isArray(card.retest.case_results))return []
 return (card.retest.case_results.filter(v=>v&&typeof v==='object') as Record<string,unknown>[])
  .map(row=>row.independent_rule_reverified===true?row:{case_id:row.case_id,purpose:row.purpose,classification:'INCOMPARABLE',independent_rule_reverified:false})
}
function retestDetails(card:ProblemCard){return {...card.retest,patch_bound:patchBoundToCard(card),case_results:retestRows(card)}}
const compareLabels:Record<string,string>={FAIL_TO_PASS:'失败 → 通过',REGRESSION:'通过 → 失败',UNCHANGED_PASS:'仍通过',STILL_FAILING:'仍失败',INCOMPARABLE:'不可比较'}

</script>

<template>
 <section v-if="reviewLayout" aria-label="V6 真实问题审阅" class="v6-issue-review">
  <p v-if="active(run.status)" class="v6-inline-notice">此运行还未完成。仅在结束后展示真实问题卡；可在高级执行页查看进度或取消。 <button v-if="!readOnlyDemo" class="v6-link" @click="emit('reviewRun')">打开运行页</button></p>
  <p v-if="loading" class="v6-inline-notice" role="status">{{data?'正在重新核对同一运行的源码、影响与建议…':'正在核验已保存运行证据…'}}</p>
  <p v-if="error" class="v6-inline-error" role="alert">{{error}}</p>
  <div ref="grid" class="v6-grid v6-ide-grid" :class="{'v6-left-collapsed':leftCollapsed,'v6-code-only':codeOnly}" :style="{'--v6-left-width':leftWidth+'%','--v6-right-width':rightWidth+'%'}">
   <aside v-show="!codeOnly" class="v6-panel v6-sidebar v6-resource" aria-label="功能范围与问题列表">
    <header class="v6-resource-header"><h2 v-if="!leftCollapsed">资源管理器</h2><button type="button" class="v6-link" :aria-label="leftCollapsed?'展开资源管理器':'折叠资源管理器'" :aria-expanded="!leftCollapsed" @click="leftCollapsed=!leftCollapsed;saveWidths()">{{leftCollapsed?'»':'«'}}</button></header>
    <template v-if="!leftCollapsed">
     <div class="v6-ide-tabs v6-explorer-tabs" role="tablist" aria-label="资源管理器类别"><button v-for="tab in explorerTabs" :id="'explorer-tab-'+tab.id" :key="tab.id" type="button" role="tab" :aria-controls="'explorer-'+tab.id" :aria-selected="explorer===tab.id" :tabindex="explorer===tab.id?0:-1" @click="explorer=tab.id;explorerSearch=''" @keydown="keyboardTab($event,'explorer')">{{tab.label}}</button></div>
     <label v-if="explorer!=='knowledge'" class="v6-search"><span class="v6-muted">查找</span><input v-model="explorerSearch" maxlength="120" aria-label="搜索资源" placeholder="搜索名称、文件..." @keydown.enter.prevent="explorer==='features'&&searchFeatures()"/></label>
     <div v-show="explorer==='issues'" id="explorer-issues" role="tabpanel" aria-labelledby="explorer-tab-issues" class="v6-resource-content">
      <div v-if="data" class="v6-status-counts"><span v-for="k in ['CONFIRMED','OBSERVED','UNVERIFIED','BLOCKED']" :key="k" :data-state="k">{{v6Label[k as keyof typeof v6Label]}} {{data.counts[k]||0}}</span></div>
      <nav class="v6-issue-list" aria-label="真实问题列表"><button v-for="card in reviewList" :data-state="card.status_group" :key="card.problem_id" :aria-pressed="opened===card.problem_id" class="v6-issue-button" type="button" @click="chooseReviewCard(card)"><span class="v6-small v6-muted">{{issuePriority(card)}}</span><strong>{{card.title}}</strong><small class="v6-muted">{{v6Label[card.status_group]}} · 用例 v{{card.case_version}}</small></button></nav>
      <button v-if="filteredCards.length>3" type="button" class="v6-link" :aria-expanded="showAll" @click="showAll=!showAll">{{showAll?'只看优先三项':'查看全部 '+filteredCards.length+' 项'}}</button>
      <p v-if="data&&!cards.length" class="v6-muted">本轮没有可列问题；尚未验证的功能仍未知。</p><p v-else-if="cards.length&&!filteredCards.length" class="v6-muted">没有匹配的已保存问题。</p>
      <button class="v6-button" :disabled="loading||active(run.status)" @click="load(true)">重新验证</button><p class="v6-muted v6-small">按证据状态排序。严重程度未评估，不将未测视为通过。</p>
     </div>
     <div v-show="explorer==='features'" id="explorer-features" role="tabpanel" aria-labelledby="explorer-tab-features" class="v6-resource-content"><div class="v6-row"><button class="v6-button" @click="searchFeatures">本地检索</button><button class="v6-link" @click="explorerSearch='';searchFeatures()">全项目</button></div><p class="v6-muted">仅静态功能候选，不改变本轮问题或证据。</p><p v-if="featureLoading" class="v6-muted">读取功能树…</p><p v-if="featureError" class="v6-muted">{{featureError}}</p><V6FeatureTree v-if="featureTree" ref="featureBrowser" :read-only="readOnlyDemo" :tree="featureTree" @scope="scope=>emit('featureScope',scope)"/></div>
     <div v-show="explorer==='files'" id="explorer-files" role="tabpanel" aria-labelledby="explorer-tab-files" class="v6-resource-content"><p class="v6-muted">固定快照文件 {{searchableFiles.length}} 项。若本问题没有绑定候选，打开该文件的静态范围。</p><button v-for="file in searchableFiles.slice(0,300)" :key="file.path" class="v6-file-row" type="button" :title="file.path" @click="fileFocus(file.path)">{{file.path}}</button><p v-if="searchableFiles.length>300" class="v6-muted">仅列前300项；搜索完整文件名缩小范围。</p></div>
     <div v-show="explorer==='cases'" id="explorer-cases" role="tabpanel" aria-labelledby="explorer-tab-cases" class="v6-resource-content"><p v-if="!searchableCases.length" class="v6-muted">暂无匹配用例。</p><div v-for="c in searchableCases.slice(0,100)" :key="c.case_id+':'+c.case_version" class="v6-file-row"><strong>{{c.title}}</strong><small class="v6-muted">v{{c.case_version}} · {{c.review_state==='approved'?'已批准':c.review_state==='draft'?'待人工确认':'已停用'}}</small></div><p v-if="searchableCases.length>100" class="v6-muted">仅列前100项，可搜索缩小范围。</p><button v-if="!readOnlyDemo" class="v6-button" @click="emit('drafts')">打开测试用例管理</button></div>
     <div v-show="explorer==='knowledge'" id="explorer-knowledge" role="tabpanel" aria-labelledby="explorer-tab-knowledge" class="v6-resource-content"><p class="v6-muted">业务知识可选。没有独立预期仍可探索，但不判定业务错误。</p><button v-if="!readOnlyDemo" class="v6-button" @click="emit('knowledge')">打开本地知识库</button><p v-else class="v6-muted">演示仅包含公开夹具，不访问正式知识库。</p></div>
    </template>
   </aside>
   <div v-show="!codeOnly&&!leftCollapsed" class="v6-resizer v6-resizer-left" role="separator" aria-label="调整左栏宽度" aria-orientation="vertical" :aria-valuenow="leftWidth" aria-valuemin="14" aria-valuemax="30" tabindex="0" @pointerdown="beginResize('left',$event)" @pointermove="moveResize" @pointerup="endResize" @lostpointercapture="endResize" @keydown="keyboardResize('left',$event)" @dblclick="leftWidth=20;saveWidths()"></div>
   <template v-if="selectedReview">
    <article class="v6-panel v6-source-panel" aria-label="已观察行为与候选源码">
     <header class="v6-panel-header"><div class="v6-row v6-source-title"><span class="v6-pill" :data-state="selectedReview.status_group">{{v6Label[selectedReview.status_group]}}</span><span class="v6-muted">严重程度待评估</span><button type="button" class="v6-link" :aria-pressed="codeOnly" @click="codeOnly=!codeOnly">{{codeOnly?'恢复三栏':'专注源码'}}</button></div><h1>{{selectedReview.title}}</h1><p v-if="selectedReview.recorded_status==='FAIL'&&selectedReview.status_group!=='CONFIRMED'" class="v6-muted v6-review-caution">实际结果与预期不一致；尚未证实为业务缺陷。</p></header>
     <div class="v6-issue-summary"><div><small class="v6-muted">实际结果（原运行）</small><strong>{{selectedReview.actual==null?'没有可核验实际值':showItem(selectedReview.actual)}}</strong></div><div><small class="v6-muted">预期结果（独立依据）</small><strong>{{selectedReview.expected==null?'未确认独立预期':showItem(selectedReview.expected)}}</strong></div><div v-if="selectedReview.difference!=null"><small class="v6-muted">结果相差</small><strong>{{showItem(selectedReview.difference)}}</strong></div></div>
     <div class="v6-source-heading"><h2>可疑代码位置</h2><p class="v6-muted">静态关联不等于实际调用；无绑定不编造行号。</p></div>
     <V6CodeInspector v-if="selectedReview.source_candidates.length||sourceLoading||sourceDetail" :detail="activeSourceDetails" :context="context" :scope-key="scopeKey" :highlight-lines="sourceDetail?[sourceDetail.start_line]:[]" :suggestion="inlineSuggestion" :loading="sourceLoading" :error="sourceError" @open-source="openBoundSource" @request-context="requestContext" @analyze-impact="previewImpact" @line-selected="sourceLine=$event"/>
     <p v-if="sourceDetail" class="v6-muted v6-small">计划改动按所选真实代码行匹配唯一的最内层源码符号；不执行修改。</p>
     <p v-if="contextLoading" role="status" class="v6-muted">读取固定快照上下文…</p><p v-if="contextError" role="alert" class="v6-inline-error">{{contextError}}</p>
     <p v-if="demoSourceError" class="v6-inline-error" role="alert">{{demoSourceError}}</p>
     <div v-if="!sourceDetail&&demoSelected&&demoSnapshot" class="v6-code-box"><div class="v6-code-meta">{{demoSnapshot.path}} · {{short(demoSnapshot.sha256)}}<br>预置公开夹具的已核验快照片段 · 高亮为参考片段起始行，不证明运行归因。</div><pre tabindex="0" aria-label="已核验的演示快照源码"><span v-for="line in demoSnapshot.lines" :key="line.line" :data-candidate="line.candidate" class="v6-code-line"><b>{{line.line}}</b><code>{{line.text}}</code></span></pre></div>
     <details :open="!sourceDetail&&!demoSnapshot"><summary>候选根据与切换源码（{{selectedReview.source_candidates.length}}）</summary>
     <div v-for="ref in selectedReview.source_candidates.slice(0,3)" :key="ref.ref_id" class="v6-subpanel"><button type="button" class="v6-link" :aria-pressed="selectedSource===ref.ref_id" @click="readSource(selectedReview,ref.ref_id)">{{ref.path}}:{{ref.start_line}}–{{ref.end_line}} · {{ref.symbol}}</button><p>{{ref.reason}}</p><small class="v6-muted">{{ref.source_binding||'未核验运行绑定'}} · {{ref.basis}}</small></div>
     <p v-if="data?.analysis_loaded&&!selectedReview.source_candidates.length" class="v6-muted">暂无可核验候选，不能指定代码级根因。</p>
     </details>
     <details><summary>技术详情 · 固定运行、版本及原始观察</summary><p class="v6-muted">运行 {{run.run_id}} · 版本 {{run.revision}}</p><p>状态 {{selectedReview.status_group}} / {{selectedReview.status}} · 用例 v{{selectedReview.case_version}} · 断言 {{selectedReview.assertion_id||'未知'}}</p><h3>复现步骤与已观察事实</h3><ol v-if="selectedReview.steps?.length"><li v-for="(step,i) in selectedReview.steps" :key="i">{{factSummary(step)}}</li></ol><p v-else class="v6-muted">暂无完整可核验的复现步骤。</p><ul v-if="selectedReview.observed_facts?.length"><li v-for="(fact,i) in importantFacts(selectedReview)" :key="i">{{factSummary(fact)}}</li></ul><details v-if="selectedReview.observed_facts?.length"><summary>全部原始观察字段</summary><pre class="v6-snippet">{{showItem(selectedReview.observed_facts)}}</pre></details></details>
     <button type="button" class="v6-link" @click="inspector='evidence'">查看测试证据（{{selectedReview.evidence.length}}）</button>
     <button type="button" class="v6-button" @click="exportReview(selectedReview)">导出此问题证据索引（JSON）</button>
    </article>
    <div v-show="!codeOnly" class="v6-resizer v6-resizer-right" role="separator" aria-label="调整右栏宽度" aria-orientation="vertical" :aria-valuenow="rightWidth" aria-valuemin="24" aria-valuemax="40" tabindex="0" @pointerdown="beginResize('right',$event)" @pointermove="moveResize" @pointerup="endResize" @lostpointercapture="endResize" @keydown="keyboardResize('right',$event)" @dblclick="rightWidth=30;saveWidths()"></div>
    <aside v-show="!codeOnly" class="v6-panel v6-recommendations v6-inspector" aria-label="建议、影响与人工判断">
     <header class="v6-panel-header"><h2>检查器</h2><div class="v6-ide-tabs v6-inspector-tabs" role="tablist" aria-label="检查器类别"><button v-for="tab in inspectorTabs" :id="'inspector-tab-'+tab.id" :key="tab.id" type="button" role="tab" :aria-selected="inspector===tab.id" :aria-controls="'inspector-'+tab.id" :tabindex="inspector===tab.id?0:-1" @click="inspector=tab.id" @keydown="keyboardTab($event,'inspector')">{{tab.label}}</button></div></header>
     <div v-show="inspector==='analysis'" id="inspector-analysis" role="tabpanel" aria-labelledby="inspector-tab-analysis" class="v6-inspector-content">
      <h3>{{selectedReview.title}}</h3><p>{{v6Label[selectedReview.status_group]}} · 严重程度待评估</p><p v-if="summaryLoading" class="v6-muted" role="status">读取只读问题摘要…</p><p v-if="summaryError" class="v6-muted">{{summaryError}}</p><template v-if="reviewSummary"><p>{{reviewSummary.headline}}</p><p>{{reviewSummary.phenomenon?.text}}</p><p class="v6-muted">{{reviewSummary.review_priority?.label}} · {{reviewSummary.evidence_grade?.label}}（核对优先级不等于严重程度）</p></template><p>实际：{{selectedReview.actual==null?'尚无可核验实际值':showItem(selectedReview.actual)}}</p><p>预期：{{selectedReview.expected==null?'尚未确认依据':showItem(selectedReview.expected)}}</p><h3>可能原因</h3><ul v-if="reviewSummary?.possible_causes.length"><li v-for="(cause,i) in reviewSummary.possible_causes" :key="i"><strong>{{cause.label}}</strong> {{cause.text}}<small v-if="cause.verify" class="v6-muted">验证方法：{{cause.verify}}</small></li></ul><ul v-else-if="selectedReview.inferences.length"><li v-for="(inf,i) in selectedReview.inferences" :key="i">{{showItem(inf)}}</li></ul><p v-else class="v6-muted">没有可核验的原因，不能据此归因。</p><h3>复现步骤</h3><ol v-if="reviewSummary?.reproduction_steps.length"><li v-for="(step,i) in reviewSummary.reproduction_steps" :key="i">{{step.text}}</li></ol><ol v-else-if="selectedReview.steps?.length"><li v-for="(step,i) in selectedReview.steps" :key="i">{{factSummary(step)}}</li></ol><p v-else class="v6-muted">缺少完整的复现步骤。</p><details open v-if="selectedReview.unverified_dimensions.length||selectedReview.limitations.length"><summary>未知范围与限制</summary><ul><li v-for="dim in selectedReview.unverified_dimensions" :key="dim.dimension">{{dim.dimension}}：{{dim.reason}}</li><li v-for="(l,i) in selectedReview.limitations" :key="i">{{l}}</li></ul></details>
     </div>
     <div v-show="inspector==='suggestion'" id="inspector-suggestion" role="tabpanel" aria-labelledby="inspector-tab-suggestion" class="v6-inspector-content">
     <p class="v6-muted">只读建议 · 不自动写入；需实测新版本才验证修复。</p>
     <article v-if="demoSelected" class="v6-subpanel"><span class="v6-pill" data-tone="warn">公开合成夹具 · 真实运行对照</span><p class="v6-muted">预置人工参考改动（不是 AI 生成）</p><small class="v6-muted">{{demoSelected.source_path}} · 公开夹具另一真实快照</small><V6Diff v-if="demoSnapshot||inlineSuggestion" :before="demoSelected.before" :after="demoSelected.after" label="预置人工参考改动" :start-line="demoReferenceStart??1"/><p v-else class="v6-muted">核对原版快照后展示参考差异。</p><button v-if="demoSnapshot||inlineSuggestion" type="button" class="v6-link" @click="copyReference(demoSelected.after)">复制参考改动</button><p v-if="copyNotice" role="status" class="v6-muted">{{copyNotice}}</p><p>{{demoSelected.suggestion}}</p><p class="v6-muted">实际行为对照见下方已核验运行；合成夹具不代表真实 AutoTest。</p></article>
     <p v-if="!selectedReview.suggestions.length&&!demoSelected" class="v6-muted">尚无本问题的具体经核验建议。先核对候选代码或明确授权后分析。</p>
     <article v-for="(suggestion,i) in selectedReview.suggestions" :key="i" class="v6-subpanel"><span class="v6-pill">{{suggestion.kind==='VALIDATED_MODEL_ADVICE'?'已核验 AI 建议 · 非执行':'确定性排查建议'}}</span><template v-for="ref in [suggestionSource(selectedReview,suggestion)]" :key="ref?.ref_id"><button v-if="ref" class="v6-link" type="button" @click="readSource(selectedReview,ref.ref_id)">{{ref.path}}:{{ref.start_line}} · {{ref.symbol}}</button></template><p>{{showItem(suggestion.change||suggestion.kind)}}</p><V6Diff v-if="verifiedAdvice(suggestion)" :before="String(suggestion.before)" :after="String(suggestion.after)" label="已核验建议（未执行）" :start-line="uniqueLine(sourceDetail,String(suggestion.before))??1"/><template v-else><div v-if="suggestion.before!=null"><small class="v6-muted">原片段</small><pre class="v6-snippet">{{showItem(suggestion.before)}}</pre></div><div v-if="suggestion.after!=null"><small class="v6-muted">建议片段（未自动应用）</small><pre class="v6-snippet">{{showItem(suggestion.after)}}</pre></div></template><p v-if="suggestion.side_effects">风险：{{riskText(suggestion.side_effects)}}</p></article>
     <details v-if="selectedReview.inferences.length"><summary>推断与待核对原因</summary><ul><li v-for="(inf,i) in selectedReview.inferences" :key="i">{{showItem(inf)}}</li></ul></details>
     <button v-if="!readOnlyDemo" class="v6-button" type="button" @click="emit('analyze',selectedReview.case_id)">打开按需 AI 分析（需授权）</button>
     </div>
     <div v-show="inspector==='impact'" id="inspector-impact" role="tabpanel" aria-labelledby="inspector-tab-impact" class="v6-inspector-content">
     <p v-if="impactBusy" class="v6-muted" role="status">正在分析所选计划改动的原版本静态依赖…</p><p v-if="impactError" role="alert" class="v6-inline-error">{{impactError}}</p>
     <template v-if="impactPreview"><h3>计划改动影响预览</h3><p>实际匹配：{{impactPreview.source.path}}:{{impactPreview.source.start_line}}–{{impactPreview.source.end_line}} · {{impactPreview.source.symbol||'唯一静态符号'}}</p><p v-if="impactPreview.source.ref_id!==sourceDetail?.ref_id" class="v6-muted">后端匹配到具体行内更精确的符号，不把外层候选当作实际影响点。</p><p class="v6-muted">未执行、未改变被测源文件；尚不能证明真实影响。</p><V6ImpactGraph :paths="impactPreview.impact_paths" :scope-key="scopeKey+':'+impactPreview.change.after_hash" :uncertain="impactPreview.status!=='STATIC_PREVIEW'" @open-source="graphSource"/><details><summary>预览的未知范围</summary><ul><li v-for="(item,i) in [...impactPreview.unknowns,...impactPreview.limitations]" :key="i">{{showItem(item)}}</li></ul></details></template>
     <h3>本轮问题已记录的静态影响候选</h3><V6ImpactGraph :paths="selectedReview.impact_paths" :scope-key="scopeKey" :uncertain="true" @open-source="graphSource"/>
     <details><summary>影响路径与回归详情</summary>
      <p v-if="!selectedReview.impact_paths.length" class="v6-muted">尚无可核验路径；不代表无影响。</p>
      <div v-for="path in selectedReview.impact_paths" :key="path.id" class="v6-subpanel"><strong>{{path.changed_object?.name||path.changed_object?.symbol||'候选对象'}} → {{path.behavior?.target_id||path.behavior?.kind||'待确认功能'}}</strong><small class="v6-muted">{{path.confidence}} · {{path.regression_scope}}</small><p>{{path.behavior?.description}}</p><ol><li v-for="(edge,j) in path.relation?.steps||[]" :key="edge.edge_id||j">{{edge.kind}} · {{edge.usage?.path}}:{{edge.usage?.line}} {{edge.usage?.symbol}}<small v-if="edge.basis"> · {{edge.basis}}</small></li></ol><p v-if="path.unknown_reason" class="v6-muted">{{path.unknown_reason}}</p><p>关联固定用例：{{Object.entries(path.regression_case_versions||{}).map(([id,v])=>(caseTitles.get(id)||id)+' v'+v).join('、')||'暂无已批准用例'}}</p></div>
      <p>精确候选 {{Object.keys(selectedReview.regression.precise_case_versions).length}} · 扩大候选 {{Object.keys(selectedReview.regression.expanded_case_versions).length}}（不自动执行扩大范围）</p><button v-if="!readOnlyDemo" class="v6-button" @click="emit('reviewRun')">打开固定版本复测入口</button>
     </details>
     </div>
     <div v-show="inspector==='suggestion'" class="v6-inspector-content"><details :open="!!demoSelected"><summary>修改前后 · 真实版本对照</summary><p class="v6-muted">选择用户已提供并执行的新版本，核验同一固定断言。未复测时只有预期变化。</p><template v-if="possibleRetests.length"><label>独立副本复测对照<select v-model="baseline"><option value="">未选择</option><option v-for="r in possibleRetests" :key="r.run_id" :value="r.run_id">{{short(r.revision)}} · {{short(r.run_id)}}</option></select></label><button type="button" class="v6-button" :disabled="!baseline||loading" @click="load(true)">核验选定复测</button></template><p v-if="baseline&&!matchesSelection(selectedReview)" class="v6-muted">当前选择没有匹配核验结果。</p><template v-if="matchesSelection(selectedReview)"><p>复测状态：{{retestStatus(selectedReview)}}</p><div v-if="selectedReview.observed_comparison&&verifiedBehavior(selectedReview)" class="v6-subpanel" data-testid="verified-behavior-comparison"><strong>已核验的实际行为对照</strong><p>原运行：{{showItem(selectedReview.observed_comparison.baseline_actual)}} → 所选运行：{{showItem(selectedReview.observed_comparison.current_actual)}}</p><p class="v6-muted">{{selectedReview.observed_comparison.limitation}} 不证明建议已证实有效或正式业务通过。</p></div><p v-if="verifiedRetest(selectedReview)" class="v6-muted">{{patchBoundToCard(selectedReview)?'副本字节与已保存建议一致。':'仅核验版本对照，未证明变化来自模型补丁。'}}</p><ul><li v-for="(row,i) in retestRows(selectedReview)" :key="i">{{caseTitles.get(String(row.case_id))||row.case_id}} · {{row.independent_rule_reverified===true?compareLabels[String(row.classification)]||'不可比较':'未完整复核'}}</li></ul></template></details>
     </div>
     <div v-if="inspector==='evidence'" id="inspector-evidence" role="tabpanel" aria-labelledby="inspector-tab-evidence" class="v6-inspector-content"><V6EvidenceViewer :card="selectedReview" :run="run" :comparison-target="verifiedBehavior(selectedReview)?retestTarget(baseline):undefined" :demo="!!demoSelected"/><button type="button" class="v6-button" @click="exportReview(selectedReview)">导出证据索引（JSON）</button></div>
     <V6Judgment ref="judgment" :key="selectedReview.problem_id" :project-id="selectedReview.project_id" :revision="selectedReview.revision" :run-id="selectedReview.run_id" :problem-id="selectedReview.problem_id"/>
    </aside>
   </template>
   <section v-else class="v6-panel v6-empty"><h2>{{loading?'正在准备事实与源码':'尚无可审阅问题详情'}}</h2><p class="v6-muted">不显示示意数据替代实测，也不声称所有功能通过。</p></section>
  </div>
 </section>
 <section v-else class="v2-panel problem-list" aria-label="可复现问题清单">
  <div class="v2-row v2-between"><div><p class="eyebrow">发现 · 定位 · 修改 · 回归</p><h3>可复现问题清单</h3></div><button v-if="compact" class="button button-main" @click="emit('full')">打开运行与问题详情</button><button v-else class="button button-quiet" :disabled="loading||active(run.status)" @click="load(!!data?.analysis_loaded)">重新核验证据</button></div>
  <p class="v2-muted">本地只读结果 · 固定版本 {{ short(run.revision) }} · 无需模型或企业文档即可查看客观异常。没有问题不等于所有功能都通过。</p>
  <p v-if="active(run.status)" class="v2-notice">测试运行中，完成后显示实际结果。</p>
  <p v-if="loading" role="status" class="v2-muted">{{data?'正在读取源码、影响与建议…':'正在核验运行证据…'}}</p>
  <p v-if="error" class="v2-error" role="alert">{{error}}</p>
  <div v-if="data" class="v2-row v2-actions problem-counts">
   <span class="badge" data-tone="fail">已证实 {{data.counts.CONFIRMED||0}}</span><span class="badge" data-tone="warn">已观察 {{data.counts.OBSERVED||0}}</span><span class="badge">待核验 {{data.counts.UNVERIFIED||0}}</span><span class="badge" data-tone="warn">受阻 {{data.counts.BLOCKED||0}}</span>
  </div>
  <p v-if="data&&!cards.length" class="v2-muted">当前运行没有可列出的问题卡。未测范围、未知及覆盖率请另行查看。</p>
  <article v-for="card in visible" :key="card.problem_id" class="v2-subpanel problem-card">
   <div class="v2-row v2-between"><div><span class="badge" :data-tone="statusTone(card)">{{label[card.status_group]}}</span><h4>{{card.title}}</h4><small class="v2-muted">用例 v{{card.case_version}} · {{card.assertion_id||card.observation_id||'运行异常'}}</small><small v-if="card.recorded_status==='FAIL'&&card.status_group!=='CONFIRMED'" class="v2-muted">本轮实测断言失败；正式独立业务结论未核验。</small></div><button v-if="!compact" class="button button-quiet" :aria-expanded="opened===card.problem_id" @click="show(card)">{{opened===card.problem_id?'收起':'查看问题与修复路径'}}</button></div>
   <dl class="v2-definition"><dt>预期</dt><dd>{{card.expected==null?'未确定独立预期':showItem(card.expected)}}</dd><dt>实际</dt><dd>{{card.actual==null?'没有可核验实际值':showItem(card.actual)}}</dd><template v-if="card.difference!=null"><dt>差额</dt><dd>{{showItem(card.difference)}}</dd></template></dl>
   <p v-if="card.limitations.length" class="v2-muted">{{card.limitations[0]}}</p>
   <div v-if="!compact&&opened===card.problem_id" class="problem-body">
    <nav class="v2-row v2-actions" aria-label="问题卡快速定位">
     <a v-for="section in ['源码','修改建议','影响路径','回归对照']" :key="section" class="button button-quiet" :href="'#'+card.problem_id+'-'+section" @click.prevent="jump(card,section)">{{section}}</a>
    </nav>
    <h4>1. 怎么复现</h4><p v-if="!card.steps?.length" class="v2-muted">没有可核验的完整复现步骤。</p><ol v-else><li v-for="(step,i) in card.steps" :key="i" class="v2-wrap">{{factSummary(step)}}</li></ol>
    <h4>2. 已观察事实</h4><ul v-if="card.observed_facts?.length"><li v-for="(fact,i) in importantFacts(card)" :key="i" class="v2-wrap">{{factSummary(fact)}}</li></ul><details v-if="card.observed_facts?.length"><summary>展开全部观察与复现技术字段</summary><ol><li v-for="(fact,i) in card.observed_facts" :key="i" class="v2-wrap">{{showItem(fact)}}</li></ol></details>
    <div class="v2-row v2-actions"><template v-for="e in card.evidence" :key="e.evidence_id"><a v-if="e.downloadable" :href="evidenceUrl(run.run_id,e.evidence_id)" target="_blank" rel="noopener" class="button button-quiet">{{evidenceLabels[e.kind]||e.kind}} · {{short(e.evidence_id)}}</a><span v-else class="badge">{{evidenceLabels[e.kind]||e.kind}} · {{short(e.evidence_id)}}</span></template></div>
    <h4 :id="card.problem_id+'-源码'" tabindex="-1">3. 可能原因与具体源码</h4><p class="v2-muted">静态候选不证明执行到此行，更不证明根因；每个候选都必须绑定本轮证据。</p>
    <p v-if="data?.analysis_loaded&&!card.source_candidates.length" class="v2-muted">尚无可核验候选，不能指定代码级根因。</p>
    <div v-for="ref in card.source_candidates" :key="ref.ref_id" class="v2-subpanel"><button class="v2-link-button" @click="readSource(card,ref.ref_id)">{{ref.path}}:{{ref.start_line}}–{{ref.end_line}} · {{ref.symbol}}</button><p>{{ref.reason}}</p><small class="v2-muted">{{ref.source_binding}} · {{ref.basis}}</small></div>
    <p v-if="sourceLoading" class="v2-muted">正在核对源码摘要…</p><p v-if="sourceError" class="v2-error">{{sourceError}}</p>
    <div v-if="sourceDetail" class="v2-code-view"><p>{{sourceDetail.path}} · {{sourceDetail.symbol}}</p><pre><span v-for="line in sourceDetail.lines" :key="line.line" class="v2-code-line"><b>{{line.line}}</b><code>{{line.text}}</code></span></pre></div>
    <ul v-if="card.inferences.length"><li v-for="(inf,i) in card.inferences" :key="i">{{showItem(inf)}}</li></ul>
    <h4 :id="card.problem_id+'-修改建议'" tabindex="-1">4. 修改建议</h4><p v-if="!card.suggestions.length" class="v2-muted">尚无本问题经核验的具体补丁。可先核对候选源码，或按需单独授权 AI 分析；不自动写入项目。</p>
    <article v-for="(suggestion,i) in card.suggestions" :key="i" class="v2-subpanel"><span class="badge" :data-tone="suggestion.kind==='VALIDATED_MODEL_ADVICE'?'pass':'muted'">{{suggestion.kind==='VALIDATED_MODEL_ADVICE'?'已核验AI建议 · 不自动执行':'确定性排查建议'}}</span><template v-for="ref in [suggestionSource(card,suggestion)]" :key="ref?.ref_id">
     <button v-if="ref" type="button" class="v2-link-button" @click="readSource(card,ref.ref_id);jump(card,'源码')">{{ref.path}}:{{ref.start_line}} · {{ref.symbol}}</button>
    </template><p>{{showItem(suggestion.change||suggestion.kind)}}</p><pre v-if="suggestion.before!=null" class="problem-snippet">原片段：{{showItem(suggestion.before)}}</pre><pre v-if="suggestion.after!=null" class="problem-snippet">建议片段：{{showItem(suggestion.after)}}</pre><p v-if="suggestion.side_effects && riskText(suggestion.side_effects)">风险：{{riskText(suggestion.side_effects)}}</p></article>
    <button class="button button-quiet" @click="emit('analyze',card.case_id)">按需 AI 分析本问题</button>
    <h4 :id="card.problem_id+'-影响路径'" tabindex="-1">5. 改动会牵动什么</h4><p v-if="!card.impact_paths.length" class="v2-muted">尚无可核验路径；不能据此认定没有影响。</p>
    <details v-for="p in card.impact_paths" :key="p.id" class="v2-subpanel"><summary>{{p.changed_object?.name||p.changed_object?.symbol||'候选改动'}} → {{p.behavior?.target_id||p.behavior?.kind||'待确认功能'}}</summary><p class="v2-muted">{{p.confidence}} · {{p.regression_scope}}</p><p>{{p.behavior?.description}}</p><ul><li v-for="(edge,j) in p.relation?.steps||[]" :key="edge.edge_id||j">{{edge.kind}}：{{edge.usage?.path}}:{{edge.usage?.line}} {{edge.usage?.symbol}}</li></ul><p v-if="p.usage">使用位置：{{p.usage.path}}:{{p.usage.line}} · {{p.usage.symbol}}</p><p v-if="p.unknown_reason" class="v2-muted">{{p.unknown_reason}}</p><p>关联固定用例：{{Object.entries(p.regression_case_versions||{}).map(([id,v])=>(caseTitles.get(id)||id)+' v'+v).join('、')||'暂无已批准用例'}}</p></details>
    <details v-if="card.unverified_dimensions.length"><summary>待确认的参数、数据及依赖</summary><ul><li v-for="(dim,i) in card.unverified_dimensions" :key="i">{{dim.dimension}}：{{dim.reason}}</li></ul></details>
    <h4 :id="card.problem_id+'-回归对照'" tabindex="-1">6. 改完测什么</h4><p>精确候选 {{Object.keys(card.regression.precise_case_versions).length}} · 扩大候选 {{Object.keys(card.regression.expanded_case_versions).length}}（不自动执行扩大范围）</p>
    <ul><li v-for="(v,id) in card.regression.precise_case_versions" :key="id">{{caseTitles.get(id)||id}} · 固定 v{{v}}</li></ul>
    <button class="button button-main" :disabled="busy||!targetRevision?.can_run||!Object.keys(regression(card)).length||Object.keys(regression(card)).length>30" @click="runRegression(card)">在当前目标快照运行 {{Object.keys(regression(card)).length}} 个精确关联用例</button>
    <p class="v2-muted">仅用户明确点击才运行已批准版本；当前目标 {{targetRevision?.revision||'未选择'}}；不应用任何修改。</p>
    <button class="button button-quiet" @click="emit('drafts')">从场景中心生成关联回归草稿</button><small class="v2-muted">未覆盖关系只能作为探索或草稿，独立预期需按现有流程确认。</small>
    <div v-if="possibleRetests.length" class="v2-row v2-actions"><label>独立副本复测对照 <select v-model="baseline"><option value="">未选择</option><option v-for="r in possibleRetests" :key="r.run_id" :value="r.run_id">{{short(r.revision)}} · {{short(r.run_id)}}</option></select></label><button class="button button-quiet" :disabled="!baseline||loading" @click="load(true)">核验选定复测</button></div>
    <p v-if="baseline&&!matchesSelection(card)" class="v2-muted" role="status">{{loading?'正在核验所选复测…':'当前选择没有匹配的核验结果，请核验选定复测。'}}</p>
    <template v-if="matchesSelection(card)">
    <small class="v2-muted">所选运行 {{short(baseline)}}</small>
    <p>复测状态：{{retestStatus(card)}}</p>
    <div v-for="(r,i) in retestRows(card)" :key="i" class="v2-list-row"><div><strong>{{caseTitles.get(String(r.case_id))||r.case_id}}</strong><small>{{r.purpose==='original_failure'?'原失败用例':r.purpose==='related'?'关联用例':'其他控制'}}</small></div><span class="badge" :data-tone="r.classification==='FAIL_TO_PASS'||r.classification==='UNCHANGED_PASS'?'pass':'warn'">{{r.independent_rule_reverified===true?(compareLabels[String(r.classification)]||'不可比较'):'规则或证据未完整复核'}}</span></div>
    <p v-if="verifiedRetest(card)" class="v2-muted">{{patchBoundToCard(card)?'副本字节与本问题已保存建议一致。':'仅核验版本对照，未证明该变化来自本问题模型补丁。'}}</p><div v-if="card.observed_comparison&&verifiedBehavior(card)" class="v2-subpanel" data-testid="verified-behavior-comparison"><strong>已核验的实际行为对照</strong><p>固定断言：{{card.assertion_id}} · 用例 v{{card.case_version}} · 预期 {{showItem(card.observed_comparison.expected)}}</p><p>原运行：{{card.observed_comparison.baseline_status==='FAIL'?'断言失配':'断言匹配'}} · {{showItem(card.observed_comparison.baseline_actual)}} → 所选运行：{{card.observed_comparison.current_status==='PASS'?'断言匹配':'断言失配'}} · {{showItem(card.observed_comparison.current_actual)}}</p><p class="v2-muted">仅说明固定断言的实际观察变化，不代表正式业务通过或修改建议已证实有效。{{card.observed_comparison.limitation}}</p></div><details v-if="verifiedRetest(card)"><summary>复测明细</summary><pre class="problem-snippet">{{showItem(retestDetails(card))}}</pre></details>
    </template>
    <details v-if="card.limitations.length"><summary>其余限制与未知</summary><ul><li v-for="(l,i) in card.limitations" :key="i">{{l}}</li></ul></details>
   </div>
  </article>
  <p v-if="compact&&cards.length>visible.length" class="v2-muted">另有 {{cards.length-visible.length}} 条，请打开运行详情。</p>
  <details v-if="data?.limitations.length"><summary>本轮证据范围与限制</summary><ul><li v-for="(l,i) in data.limitations" :key="i">{{l}}</li></ul></details>
 </section>
</template>

<style scoped>
.problem-list{min-width:0}
.problem-card h4{margin:.45rem 0}
.problem-body{margin-top:1rem;border-top:1px solid var(--line,#ddd);padding-top:.7rem;min-width:0}
.problem-body h4{margin-top:1.1rem;scroll-margin-top:5rem}
.problem-snippet{white-space:pre-wrap;overflow-wrap:anywhere;max-width:100%;font-size:.82rem}
.problem-card dd,.problem-card li,.problem-card summary{overflow-wrap:anywhere}
.problem-card select{max-width:100%}
</style>
