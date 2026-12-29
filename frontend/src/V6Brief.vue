<script setup lang="ts">
import {computed, onUnmounted, ref, watch} from 'vue'
import {write, errorText} from './v2Api'

type Issue = {id:string; rule_id:string; title:string; severity:string; reason?:string; hypothesis_conditions?:string[]; recommendation?:{description?:string;expected_effect?:string}; impact_paths?:{behavior?:{description?:string}}[]; source:{path:string;symbol:string;start_line:number;ref_id?:string;snippet_hash?:string;source_file_sha256?:string}}
type PlainDoubt={id:string;problem:string;possible_impact:string;possible_cause:string;suggested_change:string;related_impact:string[];how_to_verify:string[];source_ref:{ref_id:string;path:string;snippet_hash:string;source_file_sha256:string};evidence_kind:'STATIC_HYPOTHESIS';confirmed_defect:false;runtime_execution_confirmed:false;screenshot_status:'NOT_OBSERVED'}
type Binding = {project_id:string;revision:string;scope:string;finding_ids:string[]}
type BriefItem={finding_id:string;rule_id:string;summary:string;impact:string;next_step:string;problem?:string;cause?:string;suggested_change?:string;related_impact?:string|string[];how_verify?:string|string[];evidence_kind:'STATIC_HYPOTHESIS';advisory_only:true;observed_fact:false;runtime_verified?:false;source_ref_digest:string}
type TextSummary={summary:string;impact:string;next_step:string;items?:BriefItem[]}
type Preview = Binding & {allowed:boolean;reason:string;token:string|null;payload:string;model:string;needs_profile:boolean;needs_authorization:boolean;configured:boolean;local_summary?:TextSummary}
type Result = Binding & TextSummary & {advisory_only:true;model:string|null;status?:'SOL_ADVISORY'|'LOCAL_FALLBACK';model_attempted?:boolean;model_used?:boolean;reason_code?:string}
const props=defineProps<{projectId:string;revision:string;scope:string;items:Issue[];selected?:Issue;status:string;demo?:boolean;sourceError:string;solSetup?:boolean;plainDoubts?:PlainDoubt[]}>()
const emit=defineEmits<{model:[];select:[id:string];details:[tab?:'problem'|'suggestion'|'impact'|'evidence'];reload:[];advanced:[]}>()

const explanations:Record<string,[string,string,string,string]>={
 ASYNC_MISSING_ERROR_SCOPE:['切换后可能看到上一条记录的报错','已经打开新记录，上一条记录的加载失败提示却可能留在页面上。','先打开一条记录，再迅速切到另一条。让第一次加载稍后失败，观察新页面是否出现旧报错。','显示错误前，确认失败的请求仍属于当前记录，且是最近一次加载。'],
 ASYNC_IDENTITY_ONLY_SUCCESS:['连续刷新后可能又看到旧数据','同一条记录刷新两次，第一次的结果如果更晚返回，可能把新内容盖掉。','连续刷新同一条记录，让第二次先返回。等两次都结束后，检查页面是否仍显示最新结果。','给每次刷新编号，只让最新一次请求更新当前记录。'],
 ASYNC_MISSING_SUCCESS_SCOPE:['切换记录后可能显示上一条的内容','选中的是新记录，页面详情却可能被上一条记录迟到的数据覆盖。','先打开一条记录，再迅速切到另一条。让第一次加载更晚完成，核对详情和当前选择是否一致。','显示结果前，同时核对当前记录和最新请求编号。'],
 ASYNC_IDENTITY_ONLY_ERROR:['刷新成功后可能仍然提示失败','同一条记录已经重新加载成功，先前的失败提示却可能稍后出现。','连续刷新两次，让第二次先成功、第一次后失败。观察是否出现过时的报错。','更新错误提示前，核对记录和请求编号，保留最新一次的真实错误。']
}
const explain=(f:Issue)=>explanations[f.rule_id]??[f.title,'当前代码值得复核，具体影响还不明确。','展开源码与建议，对照实际操作检查结果。','先在副本里验证，再决定是否修改。']
const causes:Record<string,string>={
 ASYNC_MISSING_ERROR_SCOPE:'旧请求的失败处理可能没有核对当前选中的记录。',
 ASYNC_IDENTITY_ONLY_SUCCESS:'仅核对记录身份，不能区分同一记录的两次请求。',
 ASYNC_MISSING_SUCCESS_SCOPE:'请求完成时可能没有核对当前选择或最新请求。',
 ASYNC_IDENTITY_ONLY_ERROR:'错误处理可能未区分同一记录的新旧请求。'
}
const active=computed(()=>props.selected && explain(props.selected))
const related=computed(()=>props.selected?.impact_paths||[])
const selectedCause=computed(()=>props.selected?(causes[props.selected.rule_id]||'本地检查发现了可疑结构，尚不能确定真实原因。'):'')
const validText=(value:unknown):value is string=>typeof value==='string'&&!!value.trim()
const plain=computed(()=>{const f=props.selected;if(!f)return;const d=props.plainDoubts?.find(x=>x.id===f.id);return d&&d.evidence_kind==='STATIC_HYPOTHESIS'&&d.confirmed_defect===false&&d.runtime_execution_confirmed===false&&d.screenshot_status==='NOT_OBSERVED'&&d.source_ref.ref_id===f.source.ref_id&&d.source_ref.path===f.source.path&&d.source_ref.snippet_hash===f.source.snippet_hash&&d.source_ref.source_file_sha256===f.source.source_file_sha256&&[d.problem,d.possible_impact,d.possible_cause,d.suggested_change].every(validText)&&Array.isArray(d.related_impact)&&d.related_impact.every(validText)&&Array.isArray(d.how_to_verify)&&d.how_to_verify.every(validText)?d:undefined})
function validSummary(value:TextSummary|undefined){
 if(!value||![value.summary,value.impact,value.next_step].every(validText))return false
 if(value.items===undefined)return true
 return Array.isArray(value.items)&&value.items.length===props.items.length&&
   new Set(value.items.map(x=>x.finding_id)).size===value.items.length&&value.items.every(x=>
   props.items.some(f=>f.id===x.finding_id&&f.rule_id===x.rule_id)&&x.evidence_kind==='STATIC_HYPOTHESIS'&&
   x.advisory_only===true&&x.observed_fact===false&&x.runtime_verified===false&&/^[a-f0-9]{64}$/.test(x.source_ref_digest)&&
   [x.summary,x.impact,x.next_step].every(validText))
}
const localSummary=computed(()=>preview.value?.local_summary&&validSummary(preview.value.local_summary)?preview.value.local_summary:undefined)
const itemSummary=computed(()=>result.value?.items?.find(item=>item.finding_id===props.selected?.id))
const listAll=ref(false)
const shown=computed(()=>listAll.value||props.items.findIndex(item=>item.id===props.selected?.id)>=4?props.items:props.items.slice(0,4))
const request=computed(()=>({scope:props.scope,finding_ids:props.items.map(i=>i.id)}))
const base=computed(()=>'/api/v6/projects/'+encodeURIComponent(props.projectId)+'/revisions/'+encodeURIComponent(props.revision)+'/sol-brief/')
const busy=ref<''|'preview'|'confirm'>(''), notice=ref(''), preview=ref<Preview>(), result=ref<Result>()
let seq=0
function reset(){++seq;busy.value='';notice.value='';preview.value=undefined;result.value=undefined;listAll.value=false}
watch(()=>[props.projectId,props.revision,props.scope,props.items,props.demo],reset,{flush:'sync'})
onUnmounted(reset)
function matches(value:Binding){
 return !!value&&value.project_id===props.projectId&&value.revision===props.revision&&value.scope===props.scope&&
  Array.isArray(value.finding_ids)&&JSON.stringify(value.finding_ids)===JSON.stringify(request.value.finding_ids)
}
function startBrief(){
 if(!busy.value&&!preview.value)void summarize()
}
defineExpose({startBrief})
function requestBrief(){
 if(props.solSetup)emit('model')
 else startBrief()
}
async function summarize(){
 if(busy.value||props.demo||!props.items.length)return
 const prior=preview.value, stage=prior?.allowed?'confirm':'preview'
 if(stage==='confirm'&&(!prior?.token||!matches(prior)))return
 const current=++seq
 busy.value=stage;notice.value='';preview.value=undefined
 try{
  if(stage==='preview'){
   const p=await write<Preview>(base.value+stage,request.value)
   if(current!==seq)return
   if(!matches(p)||typeof p.allowed!=='boolean'||(p.allowed&&(!p.token||!p.payload||!p.model))||(p.local_summary!==undefined&&!validSummary(p.local_summary)))throw new Error('预览与当前检查范围不符，请重新检查。')
   preview.value=p
  }else{
   const res=await write<Result>(base.value+stage,{...request.value,token:prior?.token,cloud_consent:true},'POST',210000)
   if(current!==seq)return
   if(!matches(res)||res.advisory_only!==true||!validSummary(res)||!(res.status==='LOCAL_FALLBACK'?res.model_used===false:res.status==='SOL_ADVISORY'?res.model_used===true&&res.model===prior?.model:res.status===undefined&&res.model===prior?.model))throw new Error('未能核对本次摘要，已保留本地分析。')
   result.value=res
  }
 }catch(e){
  if(current===seq)notice.value=(stage==='confirm'?'未取得有效概括，本地分析仍可查看。':'暂时无法预览。')+errorText(e)
 }finally{if(current===seq)busy.value=''}
}
</script>
<template>
 <section class="v6-panel sr6-brief" aria-label="问题概览" data-testid="v6-brief">
  <header class="sr6-brief-head">
   <div><h2>{{scope==='all'?'项目分析结果':'当前范围'}} · {{items.length}} 个疑点</h2>
    <p class="v6-muted">{{status==='PARTIAL'?'部分代码还无法判断。':''}}这是源码排查建议，不是已经确认的缺陷。项目尚未实际运行。</p></div>
   <button v-if="!demo&&items.length" class="v6-button v6-primary" type="button" :disabled="!!busy||!!preview" @click="requestBrief">{{busy==='confirm'?'SOL 正在概括…':busy==='preview'?'正在核对…':result?'重新概括':'用 SOL 概括'}}</button>
  </header>
  <p v-if="notice" class="v6-inline-error" role="alert">{{notice}}</p>
  <section v-if="preview" class="sr6-brief-confirm" aria-label="SOL 发送预览">
   <template v-if="preview.allowed">
    <h3>确认要发给 {{preview.model}} 的内容</h3>
    <p>只发送本次检查的规则与统计，不发送源码和文件路径。确认后会消耗一次模型调用额度。</p>
    <pre tabindex="0">{{preview.payload}}</pre>
    <button type="button" class="v6-button v6-primary" @click="summarize">确认发送并概括</button>
   </template>
   <template v-else>
    <strong>暂时不能使用 SOL</strong>
    <p>{{!preview.configured?'请检查 Codex 登录状态和 SOL 启动配置。':preview.needs_profile||preview.needs_authorization?'请在模型设置中选择 SOL 并授权当前项目，再回来点击「用 SOL 概括」。':'请检查当前项目的外发限制。'}}</p>
    <button type="button" class="v6-button" @click="preview=undefined;$emit('model')">前往模型设置</button>
    <small v-if="preview.reason" class="v6-muted"> {{preview.reason}}</small>
   </template>
   <details v-if="localSummary"><summary>不调用模型也能查看的本地概括</summary><p>{{localSummary.summary}}</p><p>{{localSummary.impact}}</p><p>{{localSummary.next_step}}</p></details>
   <button type="button" class="v6-link" @click="preview=undefined">取消</button>
  </section>
  <section v-if="result" class="sr6-brief-confirm" aria-label="SOL 概括" role="status">
   <h3>{{result.status==='LOCAL_FALLBACK'?'本地概括 · SOL 暂不可用':'SOL 概括'}} · 共 {{items.length}} 个疑点</h3>
   <p>{{result.summary}}</p><p><strong>可能影响　</strong>{{result.impact}}</p><p><strong>建议先做　</strong>{{result.next_step}}</p>
   <small class="v6-muted">{{result.status==='LOCAL_FALLBACK'?'本地排查说明，未获得可接受的 SOL 回复。':(result.model||'SOL')+' 的建议仅供参考，未经实测。'}}</small>
  </section>
  <div v-if="selected&&active" class="sr6-brief-content">
   <nav aria-label="待核对的疑点">
    <button v-for="(f,i) in shown" type="button" class="sr6-choice" :key="f.id" :aria-pressed="selected.id===f.id" @click="$emit('select',f.id)">
     <small>{{i+1}} · {{f.severity==='HIGH'?'优先检查':'建议检查'}}</small>
     <strong>{{explain(f)[0]}}</strong>
    </button>
    <button v-if="shown.length<items.length" type="button" class="v6-link" @click="listAll=true">查看全部 {{items.length}} 个疑点</button>
   </nav>
   <article :key="selected.id" class="sr6-explanation">
    <div class="v6-row"><span class="v6-pill" data-tone="warn">疑似问题 · 待验证</span><small class="v6-muted">本地检查，非实际运行</small></div>
    <div class="sr6-plain-sections">
     <section><h4>问题</h4><h3>{{plain?.problem||active[0]}}</h3></section>
     <section><h4>可能影响</h4><p>{{plain?.possible_impact||active[1]}}</p></section>
     <section><h4>可能原因</h4><p>{{plain?.possible_cause||selectedCause}}</p></section>
     <section><h4>建议修改</h4><p>{{plain?.suggested_change||active[3]}}</p><small class="v6-muted">是排查方向，不是已验证的补丁。</small></section>
     <section><h4>关联影响</h4><p>{{plain?.related_impact?.join('；')||(related.length?'找到 '+related.length+' 条静态关联线索，需核对调用方及相关功能。':'现有证据不足以确定其他受影响功能。')}}</p></section>
     <section><h4>如何验证</h4><p>{{plain?.how_to_verify?.join('；')||active[2]}}</p></section>
    </div>
    <section v-if="itemSummary" class="sr6-brief-confirm"><h4>{{result?.status==='LOCAL_FALLBACK'?'本地补充说明':'SOL 补充说明（待验证）'}}</h4><p>{{itemSummary.problem||itemSummary.summary}}</p><p>{{itemSummary.impact}}</p><p v-if="itemSummary.cause">{{itemSummary.cause}}</p><p v-if="itemSummary.suggested_change">{{itemSummary.suggested_change}}</p><p v-if="itemSummary.related_impact">{{Array.isArray(itemSummary.related_impact)?itemSummary.related_impact.join('；'):itemSummary.related_impact}}</p><p>{{itemSummary.next_step}}</p></section>
    <p v-if="sourceError" class="v6-inline-error" role="alert">源码暂无法核验：{{sourceError}}</p>
    <div class="sr6-plain-actions"><button type="button" class="v6-button" @click="$emit('details','suggestion')">查看源码与建议</button><button type="button" class="v6-button" @click="$emit('details','suggestion')">查看修改前后</button><button type="button" class="v6-button" @click="$emit('details','impact')">查看关联影响</button><button type="button" class="v6-button" @click="$emit('details','evidence')">查看证据状态</button><button type="button" class="v6-button" @click="$emit('details','problem')">人工确认 / 暂不处理</button></div>
    <p class="v6-muted sr6-action-note">尚未运行，没有截图或实测修改效果。展开技术详情可定位源码、预览计划改动。</p>
   </article>
  </div>
  <div v-else>
   <h3>{{status==='UNSUPPORTED'?'这个范围暂不支持自动检查':'当前规则没有找到疑点'}}</h3>
   <p>这不代表所有功能都正常。可以换个范围，或根据需求安排实际测试。</p>
   <button type="button" class="v6-link" @click="$emit('details')">查看检查范围与限制</button>
  </div>
  <footer class="v6-row">
   <button type="button" class="v6-link" :disabled="!!busy" @click="$emit('reload')">重新检查</button>
   <button v-if="!demo" type="button" class="v6-link" @click="$emit('advanced')">探索与测试</button>
  </footer>
 </section>
</template>
