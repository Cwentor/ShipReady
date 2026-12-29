<script setup lang="ts">
import { computed,nextTick,onMounted,onUnmounted,ref,watch } from 'vue'
import V2ProblemCards from './V2ProblemCards.vue'
import V6Import from './V6Import.vue'
import V62QAFlow from './V62QAFlow.vue'
import V6FeatureTree from './V6FeatureTree.vue'
import V6ModelProfile from './V6ModelProfile.vue'
import V6StaticReview from './V6StaticReview.vue'
import { active,errorText,formatDate,modes,query,read,short,statusLabel,v2,v2Project,v2Run,write } from './v2Api'
import type { CaseVersion,ProjectRevision,Run,ProblemCard,ProblemCards } from './v2Api'
import { ApiError } from './api'
import type { AuthMode } from './v6Auth'
import type { DemoGuide,FeatureTree,ReviewScope } from './v6Types'
const props=defineProps<{mode:AuthMode;preferenceScope?:string}>()
const emit=defineEmits<{advanced:[scope:ReviewScope]}>()
const projects=ref<ProjectRevision[]>([]),revisions=ref<ProjectRevision[]>([]),runs=ref<Run[]>([]),cases=ref<CaseVersion[]>([])
const projectId=ref(''),revisionId=ref(''),runId=ref(''),run=ref<Run>(),tree=ref<FeatureTree>()
const loading=ref(false),scopeLoading=ref(false),runLoading=ref(false),treeLoading=ref(false),error=ref(''),runError=ref(''),treeError=ref('')
const review=ref<InstanceType<typeof V2ProblemCards>>(),staticReview=ref<InstanceType<typeof V6StaticReview>>(),staticFeatures=ref<InstanceType<typeof V6FeatureTree>&{confirmLeave?:()=>boolean}>()
const demoGuide=ref<DemoGuide>(),demoGuideError=ref('')
const importer=ref<InstanceType<typeof V6Import>>(),importNotice=ref(''),importRecheck=ref(false)
const stopBusy=ref(false),showLogs=ref(false),modelSummary=ref('未读取'),reviewSummary=ref<{count:number|null;path:string;line:number|null}>({count:null,path:'',line:null})
let modelSeq=0,pollToken=0
let pollTimer:ReturnType<typeof setInterval>|undefined
const showTree=ref(false),solSetup=ref(true),briefRequested=ref(false)
const showSettings=ref(false),featureText=ref(''),featureScope=ref('all')
type Entrance='analysis'|'problems'|'map'|'report'|'qa'
type PlainDoubt={id:string;problem:string;possible_impact:string;possible_cause:string;suggested_change:string;related_impact:string[];how_to_verify:string[];source_ref:{ref_id:string;path:string;snippet_hash:string;source_file_sha256:string};evidence_kind:'STATIC_HYPOTHESIS';confirmed_defect:false;runtime_execution_confirmed:false;screenshot_status:'NOT_OBSERVED'}
type ProjectAnalysis={schema:string;project_id:string;revision:string;content_digest:string;status:string;scope:string;profile:{label:string;stacks:string[];layers:string[];can_run:boolean;readiness:string};modules:{id:string;label:string;path:string|null;function_count:number;feature_count:number; test_status:string;priority:string;priority_reason:string}[];doubts:PlainDoubt[];test_coverage:{status:string;runtime_coverage_confirmed:boolean;known_functions:number;unverified_functions:number;known_features:number;unverified_features:number};coverage:{unscanned_source_count:number;omitted_doubt_count:number;omitted_module_count:number};limitations:string[];model_calls:number;target_execution:boolean;auto_apply:boolean}
type RunSummary={schema:string;project_id:string;revision:string;run_id:string;problem_id:string;case_id:string;case_version:number;status_group:string;headline:string;phenomenon:{text:string;measured:boolean};possible_causes:{text:string;verify:string;root_cause_verified:false}[];suggestions:{change:string;expected_change:string;applied:false}[];impacts:{text:string;runtime_execution_confirmed:false}[];reproduction_steps:{text:string}[];unknowns:string[];model_calls:number;auto_apply:boolean;runtime_root_cause_confirmed:boolean}
const entrance=ref<Entrance>(props.mode==='demo'?'qa':'analysis'),runAdvanced=ref(false),runtimePanel=ref<'analysis'|'suggestion'|'impact'|'evidence'>('suggestion')
const projectAnalysis=ref<ProjectAnalysis>(),analysisBusy=ref(false),analysisError=ref('')
const runtimeCards=ref<ProblemCard[]>([]),runtimeSelected=ref(''),runtimeSummary=ref<RunSummary>(),runtimeBusy=ref(false),runtimeError=ref('')
let analysisSeq=0,cardSeq=0,summarySeq=0
const problemLabels:Record<ProblemCard['status_group'],string>={CONFIRMED:'已证实问题',OBSERVED:'疑似问题',UNVERIFIED:'待补证据',BLOCKED:'当前无法测试'}
const currentCard=computed(()=>runtimeCards.value.find(c=>c.problem_id===runtimeSelected.value))
const priorityOrder={CONFIRMED:0,OBSERVED:1,UNVERIFIED:2,BLOCKED:3}
const runtimePref=()=>props.mode==='personal'&&props.preferenceScope&&chosenRun.value?'shipready:v61:problem:'+props.preferenceScope+':'+chosenRun.value.project_id+':'+chosenRun.value.revision+':'+chosenRun.value.run_id:''
const pagePref=()=>props.mode==='personal'&&props.preferenceScope?'shipready:v61:page:'+props.preferenceScope:''
function rememberPage(){const key=pagePref();if(key)try{localStorage.setItem(key,entrance.value)}catch{/* optional */}}
function restorePage(){const key=pagePref();if(key)try{const page=localStorage.getItem(key);if(page==='analysis'||page==='problems'||page==='map'||page==='report'||page==='qa')entrance.value=page}catch{/* optional */}}
function selectEntrance(next:Entrance){if(!confirmLeave())return;entrance.value=next;rememberPage();if(next==='problems')runAdvanced.value=false}
const count=(value:unknown)=>typeof value==='number'&&Number.isInteger(value)&&value>=0
const plainText=(value:unknown)=>typeof value==='string'&&!!value.trim()
async function loadProjectAnalysis(){
 const p=project.value,seq=++analysisSeq
 projectAnalysis.value=undefined;analysisBusy.value=!!p;analysisError.value=''
 if(!p)return
 try{
  const res=await read<ProjectAnalysis>('/api/v6/projects/'+encodeURIComponent(p.project_id)+'/revisions/'+encodeURIComponent(p.revision)+'/project-analysis')
  if(seq!==analysisSeq||project.value?.project_id!==p.project_id||project.value?.revision!==p.revision)return
  if(res.schema!=='shipready.project-analysis.v1'||res.project_id!==p.project_id||res.revision!==p.revision||res.content_digest!==p.content_digest||res.scope!=='all'||res.model_calls!==0||res.target_execution!==false||res.auto_apply!==false||!['READY','PARTIAL','UNSUPPORTED'].includes(res.status)||!plainText(res.profile?.label)||!Array.isArray(res.profile?.stacks)||!Array.isArray(res.modules)||!res.modules.every(m=>plainText(m.id)&&plainText(m.label)&&m.test_status==='NOT_MEASURED'&&count(m.function_count)&&count(m.feature_count))||!Array.isArray(res.doubts)||!res.doubts.every(d=>plainText(d.id)&&d.evidence_kind==='STATIC_HYPOTHESIS'&&d.confirmed_defect===false&&d.runtime_execution_confirmed===false&&d.screenshot_status==='NOT_OBSERVED'&&p.files.some(f=>f.path===d.source_ref?.path&&f.sha256===d.source_ref.source_file_sha256)&&[d.problem,d.possible_impact,d.possible_cause,d.suggested_change].every(plainText)&&Array.isArray(d.related_impact)&&d.related_impact.every(plainText)&&Array.isArray(d.how_to_verify)&&d.how_to_verify.every(plainText))||res.test_coverage?.status!=='NOT_EVALUATED'||res.test_coverage.runtime_coverage_confirmed!==false||![res.test_coverage.unverified_functions,res.test_coverage.unverified_features,res.coverage?.unscanned_source_count].every(count)||!Array.isArray(res.limitations))throw new Error('项目分析的范围尚未核验。')
  projectAnalysis.value=res
 }catch(e){if(seq===analysisSeq)analysisError.value='暂时无法读取项目概览，可继续查看下方已核验的源码检查。'+errorText(e)}
 finally{if(seq===analysisSeq)analysisBusy.value=false}
}
function sameRun(value:{project_id:string;revision:string;run_id:string},r:Run){return value.project_id===r.project_id&&value.revision===r.revision&&value.run_id===r.run_id}
async function loadRunSummary(id:string){
 const r=chosenRun.value,c=runtimeCards.value.find(x=>x.problem_id===id),seq=++summarySeq
 runtimeSummary.value=undefined;runtimeError.value=''
 if(!r||!c||!sameRun(c,r))return
 runtimeSelected.value=id
 const key=runtimePref();if(key)try{localStorage.setItem(key,id)}catch{/* optional */}
 try{
  const res=await read<RunSummary>('/api/v6/runs/'+encodeURIComponent(r.run_id)+'/problem-summary'+query({project_id:r.project_id,revision:r.revision,problem_id:id}))
  if(seq!==summarySeq||runtimeSelected.value!==id||!chosenRun.value||!sameRun(res,chosenRun.value))return
  if(res.schema!=='shipready.problem-summary/v1'||res.problem_id!==id||res.case_id!==c.case_id||res.case_version!==c.case_version||res.status_group!==c.status_group||res.auto_apply!==false||res.model_calls!==0||res.runtime_root_cause_confirmed!==false||!plainText(res.phenomenon?.text)||!Array.isArray(res.possible_causes)||!res.possible_causes.every(x=>x.root_cause_verified===false&&plainText(x.text))||!Array.isArray(res.suggestions)||!res.suggestions.every(x=>x.applied===false&&plainText(x.change))||!Array.isArray(res.impacts)||!res.impacts.every(x=>x.runtime_execution_confirmed===false&&plainText(x.text))||!Array.isArray(res.reproduction_steps)||!Array.isArray(res.unknowns))throw new Error('问题摘要未匹配当前证据。')
  runtimeSummary.value=res
 }catch(e){if(seq===summarySeq)runtimeError.value='通俗说明暂不可用，原有运行证据仍可在技术详情中查看。'}
}
async function loadRuntimeCards(){
 const r=chosenRun.value,seq=++cardSeq;++summarySeq
 runtimeSelected.value='';runtimeCards.value=[];runtimeSummary.value=undefined;runtimeError.value='';runtimeBusy.value=false
 if(!r||active(r.status))return
 runtimeBusy.value=true
 try{
  const res=await read<ProblemCards>(v2Run(r.run_id)+'/problem-cards'+query({include_analysis:'false'}))
  if(seq!==cardSeq||!chosenRun.value||!sameRun(r,chosenRun.value))return
  if(res.schema!=='shipready.problem-cards/v1'||!sameRun(res,r)||res.model_calls!==0||!Array.isArray(res.cards)||!res.cards.every(c=>sameRun(c,r)&&plainText(c.problem_id)&&Object.prototype.hasOwnProperty.call(problemLabels,c.status_group)&&c.auto_apply===false&&c.runtime_root_cause_confirmed===false))throw new Error('问题清单未匹配所选运行。')
  runtimeCards.value=[...res.cards].sort((a,b)=>priorityOrder[a.status_group]-priorityOrder[b.status_group])
  const key=runtimePref();let saved='';if(key)try{saved=localStorage.getItem(key)||''}catch{/* optional */}
  const first=runtimeCards.value.find(c=>c.problem_id===saved)||runtimeCards.value.find(c=>c.problem_id===demoGuide.value?.problem_id)||runtimeCards.value[0]
  if(first)void loadRunSummary(first.problem_id)
 }catch(e){if(seq===cardSeq)runtimeError.value='暂时无法读取问题清单。'+errorText(e)}
 finally{if(seq===cardSeq)runtimeBusy.value=false}
}
function openRuntimeDetails(panel:'analysis'|'suggestion'|'impact'|'evidence'='suggestion'){
 if(!chosenRun.value)return
 runtimePanel.value=panel;runAdvanced.value=true
}
function closeRuntimeDetails(){if(confirmLeave())runAdvanced.value=false}
async function analyzeProject(){
 if(!project.value||!confirmLeave())return
 entrance.value='analysis';rememberPage()
 if(props.mode==='demo'){runAdvanced.value=false;return}
 runAdvanced.value=false;showTree.value=false
 const hadRun=!!runId.value
 if(hadRun)await chooseRun('',true)
 if(featureScope.value!=='all')await loadTree('all')
 else if(!hadRun)staticReview.value?.reanalyze()
 void loadProjectAnalysis()
}
function exportStatic(){
 const a=projectAnalysis.value,p=project.value
 if(!a||!p||a.project_id!==p.project_id||a.revision!==p.revision)return
 const body=['ShipReady 源码分析说明（未实际运行；非验收通过报告）',p.name,'项目类型：'+a.profile.label,'检查出的疑点：'+a.doubts.length,'未知功能：'+a.test_coverage.unverified_functions+' 个候选函数 / '+a.test_coverage.unverified_features+' 个功能','未扫描源码：'+a.coverage.unscanned_source_count,'',...a.doubts.flatMap((d,i)=>[(i+1)+'. '+d.problem,'可能影响：'+d.possible_impact,'可能原因：'+d.possible_cause,'建议修改：'+d.suggested_change,'关联影响：'+d.related_impact.join('；'),'如何验证：'+d.how_to_verify.join('；'),'']),'范围限制：',...a.limitations].join('\n')
 const url=URL.createObjectURL(new Blob([body],{type:'text/plain;charset=utf-8'}))
 const link=document.createElement('a');link.href=url;link.download='ShipReady-源码分析说明.txt';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}

let scopeSeq=0,projectSeq=0,runSeq=0,treeSeq=0
const scopePrefKey=()=>props.mode==='personal'&&props.preferenceScope?'shipready:v6:scope:'+props.preferenceScope:''
function previousScope():ReviewScope|undefined{
 const key=scopePrefKey();if(!key)return
 try{const p=JSON.parse(localStorage.getItem(key)||'null');if(p&&typeof p.projectId==='string'&&typeof p.revision==='string'&&typeof p.runId==='string')return {projectId:p.projectId,revision:p.revision,runId:p.runId}}catch{/* defaults */}
}
function rememberScopeIntent(pid:string,rev='',rid=''){
 const key=scopePrefKey(),known=projects.value.find(p=>p.project_id===pid)
 if(!key||!known||rev&&known.revision!==rev&&!revisions.value.some(r=>r.project_id===pid&&r.revision===rev)||rid&&(!rev||!runs.value.some(r=>r.project_id===pid&&r.revision===rev&&r.run_id===rid)))return
 // Record only the chosen identifiers already present in a verified project /
 // revision / run list. Reopening always fetches their current server state.
 // This prevents an immediate refresh during loading losing the new choice.
 try{localStorage.setItem(key,JSON.stringify({projectId:pid,revision:rev,runId:rid}))}catch{/* defaults */}
}
function saveScope(){
 if(!project.value||project.value.project_id!==projectId.value||runId.value&&!chosenRun.value)return
 rememberScopeIntent(projectId.value,revisionId.value,runId.value)
}

const project=computed(()=>revisions.value.find(r=>r.project_id===projectId.value&&r.revision===revisionId.value))
const scopedRuns=computed(()=>runs.value.filter(r=>r.project_id===projectId.value&&r.revision===revisionId.value))
const chosenRun=computed(()=>run.value&&run.value.project_id===projectId.value&&run.value.revision===revisionId.value&&run.value.run_id===runId.value?run.value:undefined)
watch(()=>[project.value?.project_id,project.value?.revision],()=>void loadProjectAnalysis())
watch(()=>[chosenRun.value?.run_id,chosenRun.value?.revision,active(chosenRun.value?.status)],()=>{runAdvanced.value=false;void loadRuntimeCards()})
function confirmLeave(){return importer.value?.confirmLeave()!==false&&review.value?.confirmLeave()!==false&&staticReview.value?.confirmLeave()!==false&&staticFeatures.value?.confirmLeave?.()!==false}
defineExpose({confirmLeave})
function clearRun(){++runSeq;++pollToken;run.value=undefined;runId.value='';runLoading.value=false;runError.value='';reviewSummary.value={count:null,path:'',line:null};showLogs.value=false}
function clearTree(){showTree.value=props.mode==='demo';briefRequested.value=false;++treeSeq;tree.value=undefined;treeError.value='';treeLoading.value=false;featureScope.value='all';featureText.value=''}
async function loadProjects(initial=false,created?:ProjectRevision){
 if(!initial&&!created&&!confirmLeave())return
 const token=++projectSeq
 loading.value=true;error.value=''
 try{
  if(props.mode==='demo'&&initial){
   try{
    const guide=await read<DemoGuide>('/api/v6/demo/guide')
    if(token!==projectSeq)return
    if(guide.kind!=='SYNTHETIC_PUBLIC_FIXTURE_REAL_RUN'||guide.model_calls!==0||guide.auto_apply!==false||
       ![guide.project_id,guide.baseline_revision,guide.current_revision,guide.baseline_run_id,guide.current_run_id,guide.problem_id].every(v=>typeof v==='string'&&v))throw new Error('演示指引未通过范围校验。')
    demoGuide.value=guide
   }catch(e){if(token===projectSeq)demoGuideError.value=errorText(e)}
  }
  const data=await read<ProjectRevision[]>(v2+'/projects')
  if(token!==projectSeq)return
  if(!Array.isArray(data))throw new Error('项目清单格式不匹配。')
  projects.value=data;importRecheck.value=false
  const saved=initial?previousScope():undefined
  const chosen=(created?data.find(x=>x.project_id===created.project_id):undefined)||data.find(x=>x.project_id===projectId.value)||data.find(x=>x.project_id===demoGuide.value?.project_id)||data.find(x=>x.project_id===saved?.projectId)||data[0]
  if(created&&chosen?.project_id!==created.project_id)throw new Error('已保存导入响应，但尚未在项目列表找到对应项目。请刷新记录核对，不要重复提交。')
  if(chosen)await selectProject(chosen.project_id,true,created?.revision||undefined,saved?.projectId===chosen.project_id?saved:undefined)
  else{++scopeSeq;projectId.value='';revisionId.value='';revisions.value=[];runs.value=[];cases.value=[];clearRun();clearTree()}
 }catch(e){if(token===projectSeq)error.value=errorText(e)}
 finally{if(token===projectSeq)loading.value=false}
}
async function selectProject(id:string,force=false,preferredRevision?:string,saved?:ReviewScope){
 if(!force&&(!confirmLeave()||id===projectId.value))return
 const known=projects.value.find(p=>p.project_id===id);if(!known)return
 if(!saved&&(id!==projectId.value||preferredRevision)){const requested=preferredRevision&&(preferredRevision===known.revision||revisions.value.some(r=>r.project_id===id&&r.revision===preferredRevision))?preferredRevision:'';rememberScopeIntent(id,requested)}
 const rev=preferredRevision||saved?.revision||(force&&id===projectId.value?revisionId.value:demoGuide.value?.project_id===id?demoGuide.value.baseline_revision:'')
 const previousRun=preferredRevision?'':force&&id===projectId.value?runId.value:undefined
 const token=++scopeSeq;projectId.value=id;revisionId.value='';revisions.value=[];runs.value=[];cases.value=[];clearRun();clearTree();showSettings.value=false;error.value=''
 if(!id){modelSummary.value='未读取';return}
 void loadModelSummary(id)
 scopeLoading.value=true
 try{
  const [vers,logs,cs]=await Promise.all([read<ProjectRevision[]>(v2Project(id)+'/revisions'),read<Run[]>(v2+'/runs'+query({project_id:id})),read<CaseVersion[]>(v2+'/cases'+query({project_id:id}))])
  if(token!==scopeSeq||id!==projectId.value)return
  if(!Array.isArray(vers)||!Array.isArray(logs)||!Array.isArray(cs)||vers.some(r=>r.project_id!==id)||logs.some(r=>r.project_id!==id)||cs.some(c=>c.project_id!==id))throw new Error('项目、运行或用例范围不匹配，已拒绝加载。')
  revisions.value=vers;runs.value=logs;cases.value=cs
  if(preferredRevision&&!vers.some(r=>r.revision===preferredRevision))throw new Error('已保存导入响应，但版本清单暂无此快照。请刷新记录核对。')
  const chosen=vers.find(r=>r.revision===rev)||vers[0]
  if(chosen)await selectRevision(chosen.revision,true,chosen.revision===rev?(saved?.runId??previousRun):undefined)
 }catch(e){if(token===scopeSeq)error.value=errorText(e)}
 finally{if(token===scopeSeq)scopeLoading.value=false}
}
async function selectRevision(rev:string,force=false,preferredRun?:string){
 if(!force&&(!confirmLeave()||rev===revisionId.value))return
 if(!revisions.value.some(r=>r.revision===rev&&r.project_id===projectId.value))return
 revisionId.value=rev;clearRun();clearTree()
 // Undefined means a genuinely new scope. An explicit saved run (or
 // explicit static choice) must not silently resolve to a different run.
 const initial=preferredRun!==undefined
  ? (preferredRun?scopedRuns.value.find(r=>r.run_id===preferredRun):undefined)
  : scopedRuns.value.find(r=>r.run_id===demoGuide.value?.baseline_run_id)||scopedRuns.value.find(r=>!active(r.status))||scopedRuns.value[0]
 rememberScopeIntent(projectId.value,rev,initial?.run_id||'')
 // Source inventory is read-only. It does not start or execute imported code.
 void loadTree('all')
 if(initial)await chooseRun(initial.run_id,true)
 else{
  saveScope()
  if(preferredRun)runError.value='上次选中的运行已不存在于当前版本的运行列表。已保留项目和版本，仅查看静态源码；请重新选择运行。'
 }
}
async function chooseRun(id:string,force=false){
 if(!force&&(!confirmLeave()||id===runId.value))return
 const selected=scopedRuns.value.find(r=>r.run_id===id)
 clearRun()
 if(!selected){saveScope();return}
 const token=++runSeq,pid=projectId.value,rev=revisionId.value
 runId.value=id;runLoading.value=true;rememberScopeIntent(pid,rev,id)
 try{
  const actual=await read<Run>(v2Run(id))
  if(token!==runSeq||pid!==projectId.value||rev!==revisionId.value)return
  if(actual.run_id!==id||actual.project_id!==pid||actual.revision!==rev)throw new Error('运行记录与当前项目快照不匹配。')
  run.value=actual;saveScope()
 }catch(e){
  if(token!==runSeq||pid!==projectId.value||rev!==revisionId.value||id!==runId.value)return
  if(e instanceof ApiError&&e.status===404){
   // The verified list may have become stale before the detail GET. Drop
   // only this exact visible list entry, never delete a stored run or pick
   // a different one. An explicit refresh can fetch a fresh list later.
   runs.value=runs.value.filter(r=>r.run_id!==id||r.project_id!==pid||r.revision!==rev)
   clearRun()
   rememberScopeIntent(pid,rev,'')
   runError.value='所选运行仍在列表中，但运行详情已不存在（404）。已保留项目和版本，仅查看静态源码；请刷新记录后重新选择运行。'
  }else runError.value=errorText(e)
 }
 finally{if(token===runSeq)runLoading.value=false}
}
async function loadTree(scope=featureScope.value){
 if(!project.value)return
 const token=++treeSeq,pid=projectId.value,rev=revisionId.value,digest=project.value.content_digest
 featureScope.value=scope;tree.value=undefined;treeLoading.value=true;treeError.value=''
 try{
  const data=await read<FeatureTree>('/api/v6/projects/'+encodeURIComponent(pid)+'/revisions/'+encodeURIComponent(rev)+'/feature-tree'+query({scope}))
  if(token!==treeSeq||pid!==projectId.value||rev!==revisionId.value)return
  if(data.project_id!==pid||data.revision!==rev||digest&&data.content_digest!==digest||!Array.isArray(data.nodes))throw new Error('功能索引与当前项目版本不匹配。')
  tree.value=data
 }catch(e){if(token===treeSeq)treeError.value=errorText(e)}
 finally{if(token===treeSeq)treeLoading.value=false}
}
function treeScope(scope:string){if(scope!==featureScope.value&&confirmLeave())void loadTree(scope)}
function searchTree(){const cleaned=featureText.value.trim();if(cleaned)treeScope('text:'+cleaned);else treeScope('all')}
function selectionChanged(event:Event,current:string,fn:(value:string,force:boolean)=>Promise<void>){
 const control=event.target as HTMLSelectElement,value=control.value
 if(!confirmLeave()){control.value=current;return}
 void fn(value,true)
}
function refreshSelectedRun(){if(confirmLeave())void chooseRun(runId.value,true)}
function openImport(){if(props.mode!=='demo'&&!loading.value&&!scopeLoading.value&&!importRecheck.value&&confirmLeave()){importNotice.value='';void importer.value?.open(projects.value.find(p=>p.project_id===projectId.value))}}
function imported(item:ProjectRevision){entrance.value='analysis';rememberPage();importNotice.value='已保存只读快照：'+item.name+'。未执行工程代码。';void loadProjects(false,item)}
function openExisting(item:ProjectRevision){entrance.value='analysis';rememberPage();importNotice.value='已打开已有只读快照：'+item.name+'。没有重复导入。';void loadProjects(false,item)}
function recheckImport(){importRecheck.value=true;importNotice.value='上次导入未能确认，请先刷新项目记录核对是否已保存，避免重复导入。'}
async function loadModelSummary(pid=projectId.value){
 const token=++modelSeq
 if(props.mode==='demo'){modelSummary.value='离线演示 · 0 模型调用';return}
 modelSummary.value='读取配置…';solSetup.value=true
 try{
  const value=await read<{project_id:string;channel:string;legacy_compatibility:boolean;authorization?:{project_authorized:boolean;document_local_only:boolean};model_status:{mode:string;channel:string;state:string;selected:boolean;probe_status:string}[]}>('/api/v6/projects/'+encodeURIComponent(pid)+'/model-profile')
  if(token!==modelSeq||pid!==projectId.value)return
  if(value.project_id!==pid||!Array.isArray(value.model_status))throw new Error('模型配置范围不匹配')
  const names:Record<string,string>={OFFLINE:'关闭 AI',LOCAL_QWEN:'本地千问',API:'API',SOL:'SOL'}
  const cli=value.model_status.find(row=>row.mode==='CODEX_CLI')
  const ready=cli?.state==='CONFIGURED_UNVERIFIED'||cli?.state==='AVAILABLE'
  const localOnly=value.authorization?.document_local_only
  const preferred=value.legacy_compatibility&&ready&&!localOnly?'SOL':value.channel
  solSetup.value=!(ready&&!localOnly&&value.channel==='SOL'&&!value.legacy_compatibility&&value.authorization?.project_authorized)
  modelSummary.value=localOnly?'仅本地':preferred==='SOL'?(!ready?'SOL 未连接':solSetup.value?'SOL 待授权':'SOL · 按需使用'):(names[preferred]||'未设置')
 }catch(e){if(token===modelSeq)modelSummary.value='配置状态未知 · 可打开设置核对'}
}
function settings(){briefRequested.value=false;showSettings.value=!showSettings.value;if(!showSettings.value)void loadModelSummary()}
function configureBrief(){
 briefRequested.value=true
 showSettings.value=true
 void nextTick(()=>document.getElementById('sr-model-settings')?.scrollIntoView({block:'nearest'}))
}
async function modelReady(){
 const resume=briefRequested.value, current=staticReview.value
 briefRequested.value=false;showSettings.value=false
 await loadModelSummary()
 await nextTick()
 if(resume&&current&&staticReview.value===current&&!solSetup.value)void current.startBrief()
}
function updateRunSummary(value:Run){run.value=value;runs.value=runs.value.map(r=>r.run_id===value.run_id?value:r)}
async function pollRun(){
 if(!chosenRun.value||!active(chosenRun.value.status)||runLoading.value||stopBusy.value)return
 const token=++pollToken,scope=scopeSeq,runToken=runSeq,id=runId.value,pid=projectId.value,rev=revisionId.value
 try{const value=await read<Run>(v2Run(id));if(token===pollToken&&scope===scopeSeq&&runToken===runSeq&&id===runId.value&&value.run_id===id&&value.project_id===pid&&value.revision===rev)updateRunSummary(value)}
 catch(e){if(token===pollToken&&scope===scopeSeq&&runToken===runSeq)runError.value='当前运行状态暂不可核对。可重试刷新；不推断停止。'}
}
async function stop(){
 const current=chosenRun.value
 if(props.mode==='demo'||!current||!active(current.status)||stopBusy.value||!window.confirm('停止当前选中运行？已保存的观测与结果保留。'))return
 const scope=scopeSeq,token=runSeq
 stopBusy.value=true;runError.value=''
 try{
  const result=await write<Run>(v2Run(current.run_id)+'/cancel',{})
  if(scope!==scopeSeq||token!==runSeq)return
  if(result.run_id!==current.run_id||result.project_id!==current.project_id||result.revision!==current.revision)throw new Error('停止回执范围不匹配，请刷新当前运行。')
  updateRunSummary(result)
 }catch(e){if(scope===scopeSeq&&token===runSeq)runError.value='停止请求未确认：'+errorText(e)}
 finally{stopBusy.value=false}
}
async function openStaticFile(path:string){
 if(!project.value?.files.some(f=>f.path===path)||!confirmLeave())return
 await chooseRun('',true);await loadTree('file:'+path)
}
const completedCount=computed(()=>chosenRun.value?.cases.filter(c=>c.status&&!active(c.status)&&['PASS','FAIL','BLOCKED','CANCELLED','UNVERIFIED','COMPLETE'].includes(c.status.toUpperCase())).length??null)
const plannedCount=computed(()=>chosenRun.value?.planned_cases?.length??null)

function advanced(section:ReviewScope['section']='project',openImport=false,caseId?:string){
 if(props.mode==='demo')return
 emit('advanced',{projectId:projectId.value,revision:revisionId.value,runId:runId.value,section,openImport,caseId})
}
onMounted(()=>{restorePage();void loadProjects(true);pollTimer=setInterval(()=>void pollRun(),2500)})
onUnmounted(()=>{++analysisSeq;++cardSeq;++summarySeq;++scopeSeq;++projectSeq;++runSeq;++treeSeq;++modelSeq;++pollToken;if(pollTimer)clearInterval(pollTimer)})
</script>
<template>
 <main class="v6-workspace sr61-workspace" aria-label="问题审阅工作台">
  <section class="sr61-start" aria-label="工作台主要入口">
   <div class="sr61-intro"><div><h1>软件验收工作台</h1><p>导入项目，找到值得检查的问题，再决定如何修改与验证。</p></div><small v-if="mode==='demo'">独立演示 · 不修改个人数据</small></div>
   <nav class="sr61-nav" aria-label="工作台主要入口">
    <button type="button" class="v6-button" :disabled="mode==='demo'||loading||scopeLoading||importRecheck" :title="mode==='demo'?'演示不导入项目，请在个人入口使用':'导入目录、ZIP 或新版本'" @click="openImport">导入项目</button>
    <button type="button" class="v6-button" :class="{'v6-primary':entrance==='analysis'}" :disabled="!project||scopeLoading||analysisBusy" title="只读检查源码，不执行项目或自动调用模型" @click="analyzeProject">一键分析</button>
    <button type="button" class="v6-button" :class="{'v6-primary':entrance==='problems'}" :disabled="!project||scopeLoading" @click="selectEntrance('problems')">问题清单</button>
    <button type="button" class="v6-button" :class="{'v6-primary':entrance==='map'}" :disabled="!project||scopeLoading" @click="selectEntrance('map')">项目功能地图</button>
    <button type="button" class="v6-button" :class="{'v6-primary':entrance==='report'}" :disabled="!project||scopeLoading" @click="selectEntrance('report')">验收报告</button>
    <button type="button" class="v6-button" :class="{'v6-primary':entrance==='qa'}" :disabled="mode!=='demo'&&!project" @click="selectEntrance('qa')">需求与自动测试</button>
   </nav>
   <p v-if="!project&&!loading&&!scopeLoading" class="v6-muted">请先导入项目，其余入口会自动可用。</p>
   <details class="sr61-guide" :open="!projects.length"><summary>第一次使用？三步开始</summary><ol><li>导入源码目录或 ZIP。</li><li>导入后自动做本地只读分析，无需输入函数名。</li><li>查看问题、修改建议和关联影响。确认需求与测试条件后再实跑、导出报告。</li></ol><p>静态疑点不等于缺陷；SOL 只解释已经准备好的分析，需要明确确认才会调用。</p></details>
  </section>
  <section class="v6-scope-panel v6-compact-scope" aria-label="项目与版本范围">
   <div v-if="projects.length" class="v6-scope-controls">
    <label><span>项目</span><select :value="projectId" aria-label="当前项目" :disabled="loading||scopeLoading" @change="selectionChanged($event,projectId,selectProject)"><option v-for="item in projects" :value="item.project_id" :key="item.project_id">{{item.name}}</option></select></label>
    <details class="sr61-scope-more"><summary>版本与历史运行</summary><div><label><span>版本</span><select :value="revisionId" aria-label="当前目标版本" :disabled="scopeLoading" @change="selectionChanged($event,revisionId,selectRevision)"><option v-for="(item,i) in revisions" :value="item.revision" :key="item.revision">{{i===0?'最新版本':'历史版本'}} · {{formatDate(item.created_at)}}</option></select></label>
    <label><span>运行</span><select :value="runId" aria-label="当前运行" :disabled="scopeLoading" @change="selectionChanged($event,runId,chooseRun)"><option value="">仅静态审阅</option><option v-for="r in scopedRuns" :value="r.run_id" :key="r.run_id">{{statusLabel(r.functional_status)}} · {{formatDate(r.created_at)}}</option></select></label></div></details>
    <div class="v6-row v6-scope-actions"><button type="button" class="v6-button" :disabled="loading||scopeLoading" @click="loadProjects()">刷新记录</button><button v-if="runId" type="button" class="v6-button" :disabled="!runId||runLoading" @click="refreshSelectedRun">刷新运行</button><button v-if="mode!=='demo'" type="button" class="v6-button v6-primary" :disabled="loading||scopeLoading||importRecheck" @click="openImport">导入 / 新版本</button></div>
   </div>
   <div v-else class="v6-scope-title"><h1>个人验收工作台</h1><div class="v6-row"><button type="button" class="v6-button" :disabled="loading||scopeLoading" @click="loadProjects()">刷新记录</button><button v-if="mode!=='demo'" type="button" class="v6-button v6-primary" :disabled="loading||scopeLoading||importRecheck" @click="openImport">导入项目 / 新版本</button></div></div>
   <div v-if="project" class="v6-row v6-scope-status">
    <span class="v6-status-dot" :data-state="chosenRun&&active(chosenRun.status)?'active':undefined"></span><strong>{{chosenRun?statusLabel(chosenRun.status):'未运行 · 静态审阅'}}</strong><span v-if="mode==='demo'" class="v6-muted">独立公开演示 · 不连接正式库</span>
    <template v-else><button v-if="!chosenRun" type="button" class="v6-link" :aria-expanded="showTree" @click="showTree=!showTree">{{showTree?'收起功能列表':'浏览功能'}}</button><button v-if="!chosenRun&&featureScope!=='all'" class="v6-link" @click="treeScope('all');featureText=''">已筛选 · 返回全项目</button><button v-if="project.can_run" class="v6-button" type="button" :disabled="scopeLoading||!project.can_run" :title="project.can_run?'打开固定版本与已批准用例选择，不直接运行':'当前快照无已登记可执行目标'" @click="advanced('run')">开始测试…</button><button v-if="chosenRun&&active(chosenRun.status)" class="v6-button" type="button" :disabled="!chosenRun||!active(chosenRun.status)||stopBusy" @click="stop">停止</button><button class="v6-link" :aria-expanded="showSettings" @click="settings">模型：{{modelSummary}}</button></template>
    <details class="v6-project-details"><summary>项目详情</summary><div class="v6-project-details-pop"><strong>{{project.name}}</strong><p>{{modes[project.mode]}} · {{project.can_run?'登记为可执行':'仅静态 / 受阻'}}</p><p>源绑定：{{project.source_binding==='verified'?'已验证快照':project.source_binding==='mismatch'?'不匹配':'未核验'}} · {{project.files.length}} 文件 · 忽略 {{project.ignored.length}} 路径</p><p>版本 {{project.revision}}</p><p v-if="chosenRun">运行 {{chosenRun.run_id}}</p><p v-if="project.missing?.length" class="v6-muted">{{project.missing.join('；')}}</p><template v-if="mode!=='demo'"><button class="v6-link" @click="advanced('project',true)">高级导入 / 登记服务</button><button class="v6-link" @click="advanced('knowledge')">知识库（可选）</button><button class="v6-link" @click="advanced('cases')">探索与用例</button><button class="v6-link" @click="advanced('run')">执行与历史</button></template></div></details>
   </div>
   <p v-if="error" class="v6-inline-error" role="alert">{{error}}</p><p v-if="demoGuideError" class="v6-inline-error" role="alert">演示指引不可核验：{{demoGuideError}}；不以示意数据代替。</p>
   <p v-if="loading||scopeLoading" class="v6-muted" role="status">正在读取项目及运行范围…</p>
  </section>
  <V6Import v-if="mode!=='demo'" ref="importer" @created="imported" @existing="openExisting" @recheck="recheckImport"/>
  <V62QAFlow v-if="entrance==='qa'" :mode="mode" :project="project" @advanced="advanced('cases')"/>
  <p v-if="importNotice" class="v6-inline-notice" role="status">{{importNotice}}</p>
  <V6ModelProfile v-if="showSettings&&project" :key="project.project_id" :project-id="project.project_id" :for-brief="briefRequested" @ready="modelReady" @changed="loadModelSummary()" @close="settings"/>
  <section v-if="!project&&!loading&&!scopeLoading" class="v6-panel v6-empty"><h2>尚无可审阅项目</h2><p class="v6-muted">选一个源码目录或 ZIP，导入后会自动找出值得排查的地方。只读分析，不运行你的程序。</p><template v-if="mode!=='demo'"><button class="v6-button v6-primary" :disabled="scopeLoading||loading||importRecheck" @click="openImport">导入第一个项目</button><button class="v6-link" @click="advanced('project')">查看高级工作台和原有数据</button></template><p v-else class="v6-muted">演示种子不可用，请重置演示或检查本地安装。</p></section>
  <p v-if="runLoading" class="v6-inline-notice" role="status">正在核对所选运行与目标版本…</p><p v-if="runError" class="v6-inline-error" role="alert">{{runError}}</p>
  <V2ProblemCards v-if="chosenRun&&runAdvanced&&['analysis','problems'].includes(entrance)" :initial-problem-id="runtimeSelected" :initial-inspector="runtimePanel" ref="review" :key="chosenRun.run_id+':'+chosenRun.revision" :run="chosenRun" :runs="runs" :project-cases="cases" :target-revision="project" review-layout :preference-scope="preferenceScope" :read-only-demo="mode==='demo'" :demo-guide="demoGuide" :feature-tree="tree" :feature-loading="treeLoading" :feature-error="treeError" @feature-scope="treeScope" @open-static-file="openStaticFile" @review-summary="reviewSummary=$event" @knowledge="advanced('knowledge')" @drafts="advanced('cases')" @analyze="id=>advanced('analysis',false,id)" @review-run="advanced('run')"/>
  <template v-if="project&&entrance==='analysis'&&!runAdvanced&&!runLoading">
   <section class="v6-panel sr61-overview" aria-label="项目概览">
    <h2>项目概况</h2><p v-if="analysisBusy" role="status" class="v6-muted">正在识别项目组成和可疑代码…</p><p v-if="analysisError" role="status" class="v6-muted">{{analysisError}}</p>
    <template v-if="projectAnalysis"><div class="sr61-metrics"><div><strong>{{projectAnalysis.profile.label}}</strong><span>识别到的项目类型</span></div><div><strong>{{projectAnalysis.modules.length}}</strong><span>已列出模块</span></div><div><strong>{{projectAnalysis.doubts.length}}</strong><span>静态疑点</span></div><div><strong>{{projectAnalysis.test_coverage.unverified_features}}</strong><span>功能候选尚未验证</span></div></div><p>本次仅为源码检查； {{projectAnalysis.coverage.unscanned_source_count}} 个源码文件尚未扫描。没有进行真实功能验收。</p><div class="sr6-plain-actions"><button class="v6-button" @click="selectEntrance('map')">查看功能地图</button><button class="v6-button" @click="selectEntrance('problems')">查看问题清单</button></div><details><summary>检查范围与未覆盖内容</summary><ul><li v-for="(l,i) in projectAnalysis.limitations" :key="i">{{l}}</li></ul></details></template>
   </section>
  </template>
  <template v-if="chosenRun&&['analysis','problems'].includes(entrance)&&!runAdvanced">
   <section class="v6-panel sr6-brief sr61-run-summary" aria-label="运行问题概览">
    <header class="sr6-brief-head"><div><h2>本轮问题清单</h2><p class="v6-muted">已保存的运行结果；事实、推断和待验证建议分开。</p></div><button class="v6-button" @click="openRuntimeDetails('suggestion')">专业工作台 / 详细证据</button></header>
    <p v-if="active(chosenRun.status)">测试进行中。请等待运行结束后查看问题。</p><p v-if="runtimeBusy" role="status">正在核对问题证据…</p><p v-if="runtimeError" role="status" class="v6-muted">{{runtimeError}}</p>
    <div v-if="currentCard" class="sr6-brief-content"><nav aria-label="本轮问题列表"><button v-for="c in runtimeCards" :key="c.problem_id" type="button" class="sr6-choice" :aria-pressed="runtimeSelected===c.problem_id" @click="loadRunSummary(c.problem_id)"><small>{{problemLabels[c.status_group]}}</small><strong>{{c.title}}</strong></button></nav><article class="sr6-explanation">
     <div class="sr6-plain-sections"><section><h4>问题</h4><h3>{{currentCard.title}}</h3><p>{{runtimeSummary?.phenomenon.text||problemLabels[currentCard.status_group]+'。请查看原证据确认具体事实。'}}</p></section><section><h4>可能影响</h4><p>本轮只验证了所选用例，其他业务影响仍待核对。</p></section><section><h4>可能原因</h4><p>{{runtimeSummary?.possible_causes.map(c=>c.text).join('；')||'目前没有已证实的代码根因。'}}</p></section><section><h4>建议修改</h4><p>{{runtimeSummary?.suggestions.map(c=>c.change).join('；')||'先核对实际输入与预期，再决定最小修改范围。'}}</p></section><section><h4>关联影响</h4><p>{{runtimeSummary?.impacts.map(c=>c.text).join('；')||'现有证据不足以确定其他受影响功能。'}}</p></section><section><h4>如何验证</h4><p>{{runtimeSummary?.possible_causes.map(c=>c.verify).filter(Boolean).join('；')||runtimeSummary?.reproduction_steps.map(c=>c.text).join('；')||'对照原始证据，在固定版本复现并再次执行相关用例。'}}</p></section></div>
     <div class="sr6-plain-actions"><button class="v6-button" @click="openRuntimeDetails('suggestion')">查看源码与修改前后</button><button class="v6-button" @click="openRuntimeDetails('impact')">影响关系</button><button class="v6-button" @click="openRuntimeDetails('evidence')">截图与证据</button><button class="v6-button" @click="openRuntimeDetails('analysis')">人工确认 / 暂不处理</button><button v-if="mode!=='demo'" class="v6-button" @click="advanced('analysis',false,currentCard.case_id)">进一步 AI 解释</button></div><p class="v6-muted">未取得证据或已保存的参考改动时，技术详情会说明原因；不会生成或自动应用补丁。</p>
    </article></div>
    <p v-else-if="!runtimeBusy&&!active(chosenRun.status)&&!runtimeError" class="v6-muted">当前运行没有可列出的问题，这不代表整个项目没有缺陷。</p>
   </section>
  </template>
  <button v-if="chosenRun&&runAdvanced&&['analysis','problems'].includes(entrance)" class="v6-button" type="button" @click="closeRuntimeDetails">返回简明问题概览</button>
  <template v-if="project&&entrance==='map'">
   <section class="v6-panel sr61-overview" aria-label="项目功能地图"><h2>项目功能地图</h2><p>这里列出从源码识别到的模块和功能线索；不是运行覆盖率。</p><p v-if="analysisBusy">正在读取项目概览…</p><p v-if="analysisError" class="v6-muted">{{analysisError}}</p><div v-if="projectAnalysis" class="sr61-module-list"><article v-for="m in projectAnalysis.modules" :key="m.id"><h3>{{m.label}}</h3><p>{{m.function_count}} 个候选函数 · {{m.feature_count}} 个功能线索</p><small>尚未验证 · {{m.priority_reason}}</small></article></div><V6FeatureTree v-if="tree" ref="staticFeatures" :read-only="mode==='demo'" :tree="tree" @scope="scope=>{treeScope(scope);selectEntrance('problems')}"/><p v-else class="v6-muted">{{treeError||'功能索引尚未就绪。'}}</p></section>
  </template>
  <template v-if="project&&entrance==='report'">
   <section class="v6-panel sr61-overview" aria-label="验收报告"><h2>验收报告</h2><p v-if="chosenRun&&!active(chosenRun.status)">当前选中运行：{{statusLabel(chosenRun.functional_status)}}。报告只包含这次运行的真实记录。</p><div v-if="chosenRun&&!active(chosenRun.status)" class="sr6-plain-actions"><a class="v6-button" :href="v2Run(chosenRun.run_id)+'/report.html'" target="_blank" rel="noopener">查看 HTML 报告</a><a class="v6-button" :href="v2Run(chosenRun.run_id)+'/report.pdf'" download>导出 PDF</a><a class="v6-button" :href="v2Run(chosenRun.run_id)+'/report.json'" download>导出 JSON</a></div><p v-else>还没有已完成的运行，不能生成实测验收报告。可以导出已核验的静态源码分析说明，明确标记未运行。</p><button class="v6-button" :disabled="!projectAnalysis" @click="exportStatic">导出源码分析说明</button><p v-if="!projectAnalysis" class="v6-muted">等待项目分析完成或重新分析。</p><button v-if="mode!=='demo'&&project.can_run" class="v6-link" @click="advanced('run')">选择已批准用例并开始真实测试</button><p v-else-if="mode!=='demo'" class="v6-muted">当前没有已登记的测试目标，请在高级设置中登记后再测试。</p></section>
  </template>
  <template v-if="project&&!chosenRun&&!runLoading&&!scopeLoading&&['analysis','problems'].includes(entrance)">
   <div class="v6-grid" :class="showTree?'sr6-with-tree':'sr6-no-tree'">
    <section v-show="showTree" class="v6-panel v6-sidebar"><h2>资源管理器</h2><div v-if="mode!=='demo'" class="v6-row"><button class="v6-link" @click="advanced('cases')">测试用例</button><button class="v6-link" @click="advanced('knowledge')">知识库</button></div><h3>功能范围</h3><label>缩小范围<input v-model="featureText" maxlength="120" placeholder="输入功能关键词" @keydown.enter.prevent="searchTree"/></label><div class="v6-row"><button class="v6-button" @click="searchTree">本地检索</button><button class="v6-button" @click="treeScope('all')">全项目</button></div><p v-if="treeLoading" class="v6-muted">读取静态索引…</p><p v-if="treeError" class="v6-inline-error">{{treeError}}</p><V6FeatureTree v-if="tree" ref="staticFeatures" :read-only="mode==='demo'" :tree="tree" @scope="treeScope"/><p v-else-if="!treeLoading&&!treeError" class="v6-muted">没有已核验的功能索引。</p></section>
    <V6StaticReview ref="staticReview" :sol-setup="solSetup" :preference-scope="preferenceScope" :plain-doubts="featureScope==='all'?projectAnalysis?.doubts:undefined" @model="configureBrief" :key="project.project_id+':'+project.revision+':'+featureScope" :project="project" :scope="featureScope" :read-only-demo="mode==='demo'" @advanced="advanced('project')"/>
   </div>
  </template>
  <div v-if="showLogs&&chosenRun" class="v6-panel v6-console" aria-label="当前运行日志"><div class="v6-row"><h2>测试日志</h2><button class="v6-link" @click="showLogs=false">收起</button></div><p v-if="!chosenRun.events?.length" class="v6-muted">当前记录没有可显示日志。</p><ol v-else><li v-for="event in chosenRun.events.slice(-100)" :key="event.seq"><small>{{formatDate(event.ts)}} · {{event.type}}</small> {{event.message}}</li></ol><p v-if="chosenRun.events?.length>100" class="v6-muted">仅展示最近100条。完整记录请查看原运行。</p></div>
  <footer class="v6-statusbar" aria-label="工作区状态栏"><span>{{project?(revisions[0]?.revision===project.revision?'最新版本':'历史版本')+' · '+formatDate(project.created_at):'尚未选择项目'}}</span><span>{{chosenRun?statusLabel(chosenRun.status):'未运行'}}<template v-if="chosenRun&&plannedCount!=null"> · 已记录 {{completedCount}}/{{plannedCount}} 项</template></span><span v-if="chosenRun">问题 {{reviewSummary.count==null?'未知':reviewSummary.count+' 项'}}</span><span>模型 {{modelSummary}}</span><span v-if="reviewSummary.path" class="v6-statusfile" :title="reviewSummary.path">{{reviewSummary.path}}<template v-if="reviewSummary.line"> : {{reviewSummary.line}}</template></span><span>本地工作台</span><button class="v6-link" :disabled="!chosenRun" :aria-expanded="showLogs" @click="showLogs=!showLogs">测试日志</button></footer>
 </main>
</template>

