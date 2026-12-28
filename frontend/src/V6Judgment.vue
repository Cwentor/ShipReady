<script setup lang="ts">
import { computed,onUnmounted,ref,watch } from 'vue'
import { read,write,query,errorText } from './v2Api'
const props=defineProps<{projectId:string;revision:string;runId:string;problemId:string;scope?:string}>()
type Decision='PENDING'|'CONFIRMED'|'NEEDS_EVIDENCE'|'DEFERRED'
interface Judgment {decision:Decision;note:string;version:number;updated_at:string|null;project_id:string;revision:string;run_id:string;problem_id:string;evidence_available:boolean;alters_evidence:false;record_kind:'HUMAN_JUDGMENT'}
const labels:Record<Decision,string>={PENDING:'待人工判断',CONFIRMED:'确认问题',NEEDS_EVIDENCE:'需要更多证据',DEFERRED:'暂不处理'}
const accepted=ref<Judgment>(),decision=ref<Decision>('PENDING'),note=ref(''),busy=ref(false),loading=ref(false),error=ref(''),notice=ref(''),history=ref<Judgment[]>(),historyError=ref('')
let token=0
const scopeParams=computed(()=>({run_id:props.runId,...(props.runId==='static'&&props.scope?{scope:props.scope}:{})}))
const path=computed(()=>'/api/v6/projects/'+encodeURIComponent(props.projectId)+'/revisions/'+encodeURIComponent(props.revision)+'/judgments/'+encodeURIComponent(props.problemId))
const dirty=computed(()=>!!accepted.value&&(accepted.value.decision!==decision.value||accepted.value.note!==note.value))
function valid(raw:unknown):Judgment{
 if(!raw||typeof raw!=='object')throw new Error('人工判断记录格式不匹配。')
 const d=raw as Partial<Judgment>
 if(d.project_id!==props.projectId||d.revision!==props.revision||d.run_id!==props.runId||d.problem_id!==props.problemId||typeof d.evidence_available!=='boolean'||d.alters_evidence!==false||d.record_kind!=='HUMAN_JUDGMENT'||!Object.prototype.hasOwnProperty.call(labels,d.decision||'')||typeof d.note!=='string'||!Number.isInteger(d.version)||Number(d.version)<0||!(d.updated_at===null||typeof d.updated_at==='string'))throw new Error('人工判断记录格式不匹配。')
 return d as Judgment
}
function install(d:Judgment){accepted.value=d;decision.value=d.decision;note.value=d.note}
function confirmLeave(){if(busy.value){notice.value='判断正在保存，完成后再切换范围。';return false}return !dirty.value||window.confirm('当前问题有尚未保存的人工判断或备注。放弃这些未保存修改？')}
async function load(force=false){
 if(force&&!confirmLeave())return
 const seq=++token,route=path.value+query(scopeParams.value)
 accepted.value=undefined;decision.value='PENDING';note.value='';loading.value=true;busy.value=false;notice.value='';error.value='';history.value=undefined;historyError.value=''
 try{const d=valid(await read<unknown>(route));if(seq===token)install(d)}
 catch(e){if(seq===token)error.value=errorText(e)}
 finally{if(seq===token)loading.value=false}
}
async function save(){
 if(!accepted.value?.evidence_available||busy.value||!dirty.value)return
 const seq=token,body={run_id:props.runId,decision:decision.value,note:note.value,base_version:accepted.value.version}
 busy.value=true;error.value='';notice.value=''
 try{const d=valid(await write<unknown>(path.value+query(scopeParams.value),body,'PUT'))
  if(seq!==token)return
  if(d.version<=body.base_version||d.decision!==body.decision||d.note!==body.note)throw new Error('服务未返回预期的新判断版本。请重新读取。')
  install(d);history.value=undefined;notice.value='人工判断已保存。原运行证据和模型原意见不变。'
 }catch(e){if(seq===token)error.value=errorText(e)+' 若记录已更新，先重新读取再修改。'}
 finally{if(seq===token)busy.value=false}
}
async function loadHistory(){
 const seq=token
 historyError.value=''
 try{const raw=await read<unknown>(path.value+'/history'+query(scopeParams.value))
  if(seq!==token)return
  const list=raw&&typeof raw==='object'&&Array.isArray((raw as {rows?:unknown[]}).rows)?(raw as {rows:unknown[]}).rows:undefined
  if(!list)throw new Error('尚不能读取版本历史格式。')
  history.value=list.map(valid)
 }catch(e){if(seq===token)historyError.value=errorText(e)}
}
const beforeUnload=(e:BeforeUnloadEvent)=>{if(dirty.value){e.preventDefault();e.returnValue=''}}
watch(dirty,value=>{if(value)window.addEventListener('beforeunload',beforeUnload);else window.removeEventListener('beforeunload',beforeUnload)})
watch(()=>[props.projectId,props.revision,props.runId,props.problemId,props.scope],()=>void load(),{immediate:true,flush:'sync'})
onUnmounted(()=>{++token;window.removeEventListener('beforeunload',beforeUnload)})
defineExpose({confirmLeave})
</script>
<template>
 <section class="v6-subpanel v6-judgment" aria-label="人工判断">
  <h3>我的判断</h3><p class="v6-muted">判断与备注保存在本项目、本版本、本问题的独立记录中。不替换原始证据或 AI 建议。</p>
  <p v-if="loading" class="v6-muted" role="status">正在读取判断…</p>
  <p v-if="error" class="v6-inline-error" role="alert">{{error}}</p>
  <template v-if="accepted">
   <p v-if="!accepted.evidence_available" class="v6-inline-notice">问题证据现不可复验；仅保留历史判断，禁止新写入。</p><label>处理决定<select v-model="decision" :disabled="busy||!accepted.evidence_available" aria-label="处理决定"><option v-for="(label,key) in labels" :key="key" :value="key">{{label}}</option></select></label>
   <label>本地备注<textarea v-model="note" :disabled="busy||!accepted.evidence_available" maxlength="2000" rows="3" placeholder="记录判断依据或还需确认的证据。勿填写密码或令牌。"/></label>
   <p v-if="dirty" class="v6-muted" role="status">有未保存修改</p><p v-else class="v6-muted">已保存版本 v{{accepted.version}}<span v-if="accepted.updated_at"> · {{new Date(accepted.updated_at).toLocaleString('zh-CN')}}</span></p>
   <button type="button" class="v6-button v6-primary" :disabled="!dirty||busy||!accepted.evidence_available" @click="save">{{busy?'正在保存…':'保存判断'}}</button>
   <p v-if="notice" class="v6-inline-notice" role="status">{{notice}}</p>
   <div class="v6-row"><button type="button" class="v6-link" :disabled="busy" @click="load(true)">重新读取已保存判断</button><button type="button" class="v6-link" :disabled="busy" @click="loadHistory">查看判断历史</button></div>
   <p v-if="historyError" class="v6-inline-error" role="alert">{{historyError}}</p><ul v-if="history"><li v-for="d in history" :key="d.version"><strong>v{{d.version}} · {{labels[d.decision]}}</strong><p>{{d.note||'无备注'}}</p></li><li v-if="!history.length">尚无历史修改。</li></ul>
  </template>
  <button v-else-if="!loading" type="button" class="v6-button" @click="load()">重新读取判断</button>
 </section>
</template>
