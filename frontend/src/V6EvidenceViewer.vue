<script setup lang="ts">
import { computed,onMounted,onUnmounted,ref,watch } from 'vue'
import {read,query,v2Run,formatDate,short} from './v2Api'
import type {ProblemCard,Run} from './v2Api'
import {comparisonMatches,sameEvidenceScope,screenshotRefs,sensitiveCard,verifiedPng,verifiedReadbackCount,verifiedTimeline,safeEvidenceValue,verifiedObservationSummary} from './v6Evidence'
import type {EvidenceScope,ScreenshotRef,TimelineItem} from './v6Evidence'
import './v6EvidenceViewer.css'

const props=defineProps<{card?:ProblemCard|null;run:Run;comparisonTarget?:EvidenceScope|null;demo?:boolean}>()
const emit=defineEmits<{event:[eventId:string]}>()
type Picture={ref:ScreenshotRef;url:string}
type Mark={sha256:string;evidence_id:string;run_id:string;x:number;y:number;w:number;h:number}
const pictures=ref<Picture[]>([]),after=ref<Picture[]>([]),timeline=ref<TimelineItem[]>([]),selected=ref<TimelineItem>(),error=ref(''),timelineError=ref(''),comparisonError=ref('')
const loading=ref(false),timerLoading=ref(false),compareReady=ref(false),expanded=ref(false),zoom=ref(100),lightbox=ref<Picture>(),markMode=ref(false),marks=ref<Mark[]>([]),showAll=ref(false),tech=ref(false)
const dialog=ref<HTMLDialogElement>(),closeButton=ref<HTMLButtonElement>()
let generation=0,controller:AbortController|undefined,returnTo:HTMLElement|null=null,drag:{x:number;y:number}|null=null
const card=computed(()=>props.card&&sameEvidenceScope(props.card,props.run)?props.card:undefined)
const privacy=computed(()=>!!card.value&&sensitiveCard(card.value,props.run))
const comparison=computed(()=>!privacy.value&&!!card.value&&comparisonMatches(card.value,props.run,props.comparisonTarget))
const readbacks=computed(()=>card.value?verifiedReadbackCount(props.run,card.value):0)
const observationSummary=computed(()=>card.value?verifiedObservationSummary(props.run,card.value):undefined)
const provenance=computed(()=>props.demo?'合成演示 · 实际执行（不是用户真实项目）':'本次运行保存的实际记录；目标来源和代码原因仍需核对')
const key=computed(()=>JSON.stringify([props.run.project_id,props.run.revision,props.run.run_id,props.card?.problem_id,props.card?.case_id,props.card?.case_version,props.card?.assertion_id,props.card?.title,props.card?.steps,props.card?.observed_facts,props.card?.evidence,props.run.evidence,props.run.observations,props.comparisonTarget,props.card?.observed_comparison,props.demo]))
const LABELS:Record<string,string>={step_start:'步骤开始',step_end:'步骤完成',client_operation:'实际操作',request_start:'发出请求',api_request:'发出接口请求',request_response:'收到响应',upstream_response:'服务响应',api_response:'接口响应',request_finished:'请求完成',request_failed:'请求失败',api_failed:'接口失败',dom_read:'读取页面',assertion:'核对结果',console:'控制台',page_error:'页面异常',backend_span:'服务自报',independent_readback:'独立回读'}
const ACTIONS:Record<string,string>={open:'打开',click:'点击',fill:'填写（内容不显示）',select:'选择',reload:'刷新',wait:'等待',api:'接口操作',observe:'观察'}
const BASIS:Record<string,string>={client_observed:'直接观察',service_reported:'服务自报，非独立验证',unknown:'需要进一步验证',static_candidate:'静态候选'}
const visibleEvents=computed(()=>showAll.value?timeline.value:timeline.value.slice(0,14))
const consoleErrors=computed(()=>timeline.value.filter(e=>e.kind==='page_error'||(e.kind==='console'&&['error','warning','warn'].includes(e.level||''))))
const arrivals=computed(()=>timeline.value.filter(e=>['request_start','api_request','request_response','api_response','upstream_response','request_failed','api_failed'].includes(e.kind)))
function clear(){
 ++generation;controller?.abort();controller=undefined
 for(const p of [...pictures.value,...after.value])URL.revokeObjectURL(p.url)
 pictures.value=[];after.value=[];timeline.value=[];selected.value=undefined;marks.value=[];compareReady.value=false;comparisonError.value='';error.value='';timelineError.value='';showAll.value=false;tech.value=false;loading.value=false;timerLoading.value=false;closeBox(false)
}
async function load(){
 clear();const c=card.value;if(!c)return
 const token=generation,run=props.run,chosen=props.comparisonTarget;controller=new AbortController();const signal=controller.signal
 loading.value=true;timerLoading.value=true
 async function acquire(refs:ScreenshotRef[],target:'base'|'current'){
  for(const proof of refs){
   try{
    const img=await verifiedPng(proof,signal)
    if(token!==generation||signal.aborted)return
    const url=URL.createObjectURL(img),item={ref:proof,url}
    if(target==='base')pictures.value=[...pictures.value,item];else after.value=[...after.value,item]
   }catch{if(token===generation){if(target==='base')error.value='部分原始截图无法核对，未展示。';else comparisonError.value='复测截图无法核对，未展示。'}}
  }
 }
 const timelineJob=(async()=>{
   try{
    const result=await read<unknown>(v2Run(run.run_id)+'/runtime-timeline'+query({case_id:c.case_id,limit:'350'}))
    if(token!==generation)return
    timeline.value=verifiedTimeline(result,run,c)
    if(!timeline.value.length)timelineError.value='本轮没有可核验的运行轨迹。'
   }catch{if(token===generation)timelineError.value='运行轨迹当前不可用，请重新验证。'}
   finally{if(token===generation)timerLoading.value=false}
 })()
 try{
  await acquire(screenshotRefs(run,c),'base')
  if(chosen&&!sensitiveCard(c,run)&&comparisonMatches(c,run,chosen)){
   try{
    const current=await read<Run>(v2Run(chosen.run_id))
    if(token!==generation)return
    if(!comparisonMatches(c,run,chosen,current)){comparisonError.value='复测记录与所选固定断言不一致，未展示。';return}
    compareReady.value=true
    await acquire(screenshotRefs(current,c,{baseline:run,target:chosen}),'current')
   }catch{if(token===generation)comparisonError.value='复测证据当前不可用。'}
  }
 }finally{if(token===generation)loading.value=false;await timelineJob}
}
watch(key,()=>void load(),{immediate:true,flush:'sync'})
function authLost(){clear();error.value='会话已失效，证据已清除。'}
onMounted(()=>window.addEventListener('shipready:auth-lost',authLost))
onUnmounted(()=>{window.removeEventListener('shipready:auth-lost',authLost);clear()})
function openBox(p:Picture){
 returnTo=document.activeElement as HTMLElement;lightbox.value=p;expanded.value=true;zoom.value=100;markMode.value=false
 requestAnimationFrame(()=>{if(expanded.value&&dialog.value&&!dialog.value.open){dialog.value.showModal();closeButton.value?.focus()}})
}
function closeBox(restore=true){
 if(dialog.value?.open)dialog.value.close()
 expanded.value=false;lightbox.value=undefined;markMode.value=false;drag=null
 if(restore)returnTo?.focus()
 returnTo=null
}
function coords(e:PointerEvent){const b=(e.currentTarget as HTMLElement).getBoundingClientRect();return{x:Math.max(0,Math.min(1,(e.clientX-b.left)/b.width)),y:Math.max(0,Math.min(1,(e.clientY-b.top)/b.height))}}
function startMark(e:PointerEvent){if(markMode.value){drag=coords(e);(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)}}
function endMark(e:PointerEvent){
 if(!markMode.value||!drag||!lightbox.value)return
 const to=coords(e),from=drag,p=lightbox.value.ref;drag=null;markMode.value=false
 if(Math.abs(to.x-from.x)<.01||Math.abs(to.y-from.y)<.01)return
 marks.value=[...marks.value,{sha256:p.sha256,evidence_id:p.evidence_id,run_id:p.run_id,x:Math.min(from.x,to.x),y:Math.min(from.y,to.y),w:Math.abs(to.x-from.x),h:Math.abs(to.y-from.y)}].slice(-8)
}
function markStyle(m:Mark){return{left:100*m.x+'%',top:100*m.y+'%',width:100*m.w+'%',height:100*m.h+'%'}}
const visibleMarks=computed(()=>lightbox.value?marks.value.filter(m=>m.sha256===lightbox.value!.ref.sha256&&m.evidence_id===lightbox.value!.ref.evidence_id&&m.run_id===lightbox.value!.ref.run_id):[])
function chooseEvent(e:TimelineItem){selected.value=e;emit('event',e.event_id)}
function download(p:Picture){const a=document.createElement('a');a.href=p.url;a.download='shipready-'+p.ref.evidence_id+'.png';a.click()}
</script>

<template>
 <section class="sr-evidence-view" aria-label="测试证据">
  <div v-if="!card" class="sr-evidence-empty">请选择本轮问题，查看保留下来的实际证据。</div>
  <template v-else>
   <header class="sr-evidence-header"><div><strong>测试证据</strong><p>{{provenance}}</p></div><button type="button" class="sr-evidence-tool" :disabled="loading||timerLoading" @click="load">重新验证</button></header>
   <div class="sr-evidence-meta"><span>{{formatDate(run.finished_at||run.created_at)}}</span><span>测试用例 v{{card.case_version}}</span></div>
   <div class="sr-evidence-readable" aria-label="判断依据">
    <strong>为什么这样判断</strong>
    <template v-if="observationSummary">
     <div class="sr-evidence-values"><div><small>本轮记录的预期</small><b>{{observationSummary.expected}}</b></div><div><small>本轮记录的实际结果</small><b>{{observationSummary.actual}}</b></div></div>
     <p>{{observationSummary.conclusion==='VERIFIED_FAILURE'?'实际结果未满足本次核对要求。':'已记录实际结果，但还不足以确定存在缺陷。'}} 源码原因仍需独立验证。</p>
    </template>
    <p v-else>{{privacy?'此问题涉及登录或凭据，记录值和截图不展示。':'目前没有可完整核对的预期与实际结果，先查看下面已有记录；不足部分需重新验证。'}}</p>
   </div>
   <div v-if="privacy" class="sr-evidence-note">登录或凭据相关操作：默认不显示原始截图，不保存或展示输入内容。</div>
   <div v-else class="sr-evidence-section">
    <h3>现场截图 <small>{{pictures.length?'已核对 '+pictures.length+' 张原图':''}}</small></h3>
    <div v-if="loading&&!pictures.length" class="sr-evidence-empty" role="status">正在核对实际截图…</div>
    <div v-else-if="!pictures.length" class="sr-evidence-empty">没有当前问题可核验的截图；未使用示意图片替代。</div>
    <div v-if="pictures.length" class="sr-evidence-grid">
     <button v-for="p in pictures" :key="p.ref.evidence_id" type="button" class="sr-evidence-thumb" @click="openBox(p)" aria-label="放大原始问题截图"><img :src="p.url" alt="本轮问题实际原始截图" loading="lazy" /><span>查看原图 · {{Math.round(p.ref.bytes/1024)}} KB</span></button>
    </div>
    <p v-if="error" class="sr-evidence-note" role="status">{{error}}</p>
   </div>
   <div v-if="comparison" class="sr-evidence-section">
    <h3>修改前后实测对比</h3>
    <p class="sr-evidence-caption">同一固定断言的两轮实际结果；不证明根因、补丁执行或整体通过。</p>
    <p v-if="comparisonError" class="sr-evidence-note">{{comparisonError}}</p>
    <div v-if="compareReady" class="sr-evidence-compare">
     <div><span>原运行</span><strong>{{safeEvidenceValue(card.observed_comparison?.baseline_actual)}}</strong><button v-if="pictures.length" type="button" class="sr-evidence-thumb" @click="openBox(pictures[0])"><img :src="pictures[0].url" alt="原运行截图" /></button><p v-else>无核验截图</p></div>
     <div><span>复测运行</span><strong>{{safeEvidenceValue(card.observed_comparison?.current_actual)}}</strong><button v-if="after.length" type="button" class="sr-evidence-thumb" @click="openBox(after[0])"><img :src="after[0].url" alt="复测运行截图" /></button><p v-else>无核验截图</p></div>
    </div>
   </div>
   <div class="sr-evidence-section">
    <h3>本轮操作记录 <small>{{timeline.length}} 条</small></h3>
    <p v-if="timerLoading" class="sr-evidence-caption">正在核验运行记录…</p>
    <p v-else-if="timelineError" class="sr-evidence-empty">{{timelineError}}</p>
    <template v-if="timeline.length">
     <div class="sr-evidence-count"><span>网络记录 {{arrivals.length}}</span><span>控制台异常 {{consoleErrors.length}}</span></div>
     <details :key="key" class="sr-evidence-timeline-detail"><summary>查看操作与请求的详细顺序</summary>
     <div class="sr-evidence-timeline">
      <button v-for="e in visibleEvents" :key="e.event_id" type="button" :class="{'sr-evidence-selected':selected?.event_id===e.event_id}" @click="chooseEvent(e)">
       <span class="sr-evidence-seq">{{e.elapsed_ms!=null?'+'+Math.round(e.elapsed_ms)+' ms':'#'+e.seq}}</span><span><strong>{{LABELS[e.kind]||'运行记录'}}</strong><small>{{e.method||ACTIONS[e.action||'']||BASIS[e.basis]}} {{e.status??e.level??''}}</small></span><span aria-hidden="true">›</span>
      </button>
     </div>
     <button v-if="timeline.length>14" type="button" class="sr-evidence-tool" @click="showAll=!showAll">{{showAll?'收起时间线':'查看全部 '+timeline.length+' 条'}}</button>
     <div v-if="selected" class="sr-evidence-event-detail"><strong>{{LABELS[selected.kind]||'运行记录'}}</strong><span>{{BASIS[selected.basis]}}</span><span v-if="selected.request_id">请求 {{short(selected.request_id)}}</span><span v-if="selected.status!=null">状态 {{selected.status}}</span><small>只展示已记录顺序，不推断因果。请求体、请求头、凭据与控制台原文不在此展示。</small></div>
     <p class="sr-evidence-caption">这些记录表示请求与响应出现的先后，不证明它们一定造成问题。</p></details>
    </template>
   </div>
   <div class="sr-evidence-section"><h3>数据是否真的保存了</h3><p v-if="readbacks" class="sr-evidence-caption">已核对 {{readbacks}} 项独立读取记录；只有实际独立读取才能作为相关数据证据。</p><p v-else class="sr-evidence-empty">本问题尚无可核验的独立回读，数据库结果保持未知。</p></div>
   <details class="sr-evidence-technical"><summary>高级：运行编号、源码版本与原图摘要</summary><dl><dt>原运行</dt><dd>{{run.run_id}}</dd><dt>版本</dt><dd>{{run.revision}}</dd><dt>用例 / 断言</dt><dd>{{card.case_id}} / {{card.assertion_id||'未记录'}}</dd></dl><div v-for="p in [...pictures,...after]" :key="p.ref.run_id+p.ref.evidence_id"><small>原图 SHA-256（核验）</small><code>{{p.ref.sha256}}</code><button type="button" class="sr-evidence-tool" @click="download(p)">下载原始证据</button></div></details>
  </template>
  <dialog ref="dialog" class="sr-evidence-dialog" aria-label="原始证据截图" @cancel.prevent="closeBox()">
   <template v-if="lightbox">
    <header><div><strong>原始截图</strong><p>SHA-256 已核对 · 人工标注不修改原图</p></div><button ref="closeButton" type="button" class="sr-evidence-tool" @click="closeBox()">关闭</button></header>
    <div class="sr-evidence-dialog-tools"><label>缩放 <input v-model.number="zoom" type="range" min="100" max="200" step="25" aria-label="截图缩放" /> {{zoom}}%</label><button type="button" :aria-pressed="markMode" class="sr-evidence-tool" @click="markMode=!markMode">{{markMode?'取消标注':'人工标注区域'}}</button><button type="button" class="sr-evidence-tool" :disabled="!visibleMarks.length" @click="marks=marks.filter(m=>!visibleMarks.includes(m))">清除标注</button><button type="button" class="sr-evidence-tool" @click="download(lightbox)">下载原图</button></div>
    <p v-if="markMode" class="sr-evidence-caption" role="status">在图片上拖动框选异常区域（仅当前页面人工标注）。</p>
    <div class="sr-evidence-scroll">
     <div :class="['sr-evidence-image-frame',{'sr-evidence-mark-mode':markMode}]" :style="{width:zoom+'%'}" @pointerdown="startMark" @pointerup="endMark" @pointercancel="drag=null"><img :src="lightbox.url" alt="已核验原始截图" draggable="false" /><div v-for="(m,i) in visibleMarks" :key="i" class="sr-evidence-mark" :style="markStyle(m)"><span>人工标注</span></div></div>
    </div>
    <p v-if="visibleMarks.length" role="status" class="sr-evidence-caption">{{visibleMarks.length}} 个人工标注，仅本次查看、绑定原图摘要；下载仍为未改动原图。</p>
   </template>
  </dialog>
 </section>
</template>
