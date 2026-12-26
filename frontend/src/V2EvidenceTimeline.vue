<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { errorText, evidenceUrl, query, read, short, v2Run } from './v2Api'
import type { Run } from './v2Api'

interface EventNode { event_id:string; seq:number; kind:string; basis:string; status?:number|string; method?:string; span_kind?:string }
interface Edge { kind:string; basis:string; event_ids:string[]; evidence_ids:string[]; screenshot_evidence_ids?:string[]; source_ref_id?:string }
interface Timeline {run_id:string;project_id:string;revision:string;events:EventNode[];relations:Edge[];limitations:string[];status:string;truncated:boolean;missing_case_ids:string[]}
const props=defineProps<{ run:Run; caseId?:string }>()
const emit=defineEmits<{ choose:[eventId:string] }>()
const value=ref<Timeline>(), loading=ref(false), error=ref(''), limit=ref(10)
let request=0
const viewKey=computed(()=>[props.run.project_id,props.run.revision,props.run.run_id,props.caseId].join(':'))
watch(viewKey,()=>{++request;value.value=undefined;error.value='';loading.value=false;limit.value=10})
onUnmounted(()=>{++request})
const nodes = computed(()=>new Map(value.value?.events.map(e=>[e.event_id,e])||[]))
const names:Record<string,string>={
 assertion_evidence:'断言 → 已保存证据',dom_read_then_sealed_observation:'DOM 读取 → 已封存观察',
 request_observed_in_step_context:'步骤上下文 → 观测到请求',request_response_sequence:'请求与响应',response_after_step_change:'步骤切换后的响应',
 out_of_order_response:'后发请求先收到响应',response_before_dom_read:'响应后观测到 DOM 读取',
 response_before_assertion_seal:'响应后封存断言（实际读取顺序未确认）',service_reported_span:'实际 HTTP 响应中的服务自报片段',
 static_candidate:'静态候选（非执行证明）'
}
const kinds:Record<string,string>={dom_read:'DOM 读取',assertion:'断言',step_start:'步骤开始',step_end:'步骤结束',
 request_start:'浏览器请求',request_response:'浏览器响应',api_request:'接口请求',api_response:'接口响应',
 upstream_response:'上游响应',backend_span:'服务自报',backend_trace_received:'收到自报'}
const basis:Record<string,string>={client_observed:'客户端直接观察',service_reported:'授权服务自报',static_candidate:'静态候选'}
const ordered=computed(()=>{
 const rank=(e:Edge)=>e.event_ids.some(id=>nodes.value.get(id)?.status==='FAIL')?0:
  e.kind==='out_of_order_response'?1:e.kind==='service_reported_span'?2:e.kind==='static_candidate'?4:3
 return [...(value.value?.relations||[])].sort((a,b)=>rank(a)-rank(b))
})
async function load(){
 const token=++request;loading.value=true;error.value='';value.value=undefined;limit.value=10
 try{
  const suffix=props.caseId?query({case_id:props.caseId}):''
  const result=await read<Timeline>(v2Run(props.run.run_id)+'/runtime-timeline'+suffix)
  if(token!==request)return
  if(result.run_id!==props.run.run_id||result.project_id!==props.run.project_id||result.revision!==props.run.revision)throw new Error('证据链不属于当前运行。')
  value.value=result
 }catch(e){if(token===request)error.value=errorText(e)}
 finally{if(token===request)loading.value=false}
}
</script>
<template>
 <section class="v2-subpanel evidence-timeline" aria-label="跨层证据链">
  <div class="v2-row v2-between"><h4>跨层证据链</h4><button type="button" class="button button-quiet" :disabled="loading" @click="load">{{loading?'正在核验…':value?'刷新证据链':'查看证据链'}}</button></div>
  <p class="v2-muted">按实际步骤、请求、服务自报、DOM 读取与独立断言串起已保存的证据。顺序和静态候选都不是因果证明。</p>
  <p v-if="error" class="v2-error" role="alert">{{error}}</p>
  <template v-if="value">
   <p class="v2-muted" role="status">{{value.events.length}} 条事件 · {{value.relations.length}} 条关联 · {{value.missing_case_ids.length}} 个用例缺少追踪</p>
   <p v-if="!ordered.length" class="v2-notice">没有可独立核验的关联。未记录部分保持未知。</p>
   <article v-for="(rel,i) in ordered.slice(0,limit)" :key="i" class="v2-list-row evidence-chain">
    <div><strong>{{names[rel.kind]||rel.kind}}</strong><p class="v2-muted">{{basis[rel.basis]||'关联来源未知'}}</p>
    <div class="v2-row v2-actions"><button v-for="id in rel.event_ids" :key="id" type="button" class="button button-quiet evidence-chain-node" @click="emit('choose',id)">
     #{{nodes.get(id)?.seq}} {{kinds[nodes.get(id)?.kind||'']||nodes.get(id)?.kind}} {{nodes.get(id)?.span_kind||''}} {{nodes.get(id)?.status??''}}
    </button></div>
    <a v-for="id in rel.evidence_ids" :key="id" class="text-link v2-evidence-id" :href="evidenceUrl(run.run_id,id)" target="_blank" rel="noopener">{{rel.screenshot_evidence_ids?.includes(id)?'截图':'证据'}} {{short(id)}}</a>
    <span v-if="rel.source_ref_id" class="v2-muted">候选 {{short(rel.source_ref_id)}}</span></div>
   </article>
   <button v-if="limit<ordered.length" type="button" class="button button-quiet" @click="limit+=10">更多关联（{{limit}} / {{ordered.length}}）</button>
   <ul class="v2-muted"><li v-for="tip in value.limitations" :key="tip">{{tip}}</li></ul>
  </template>
 </section>
</template>
<style scoped>
.evidence-chain{overflow-wrap:anywhere}.evidence-chain>div{min-width:0}.evidence-chain-node{white-space:normal;text-align:left}
</style>
