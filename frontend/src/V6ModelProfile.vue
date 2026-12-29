<script setup lang="ts">
import { computed,onUnmounted,ref,watch } from 'vue'
import { errorText,read,write } from './v2Api'
type Channel='OFFLINE'|'LOCAL_QWEN'|'API'|'SOL'
type Network='LOCAL_ONLY'|'EXTERNAL_EXPLICIT'
interface Row {mode:string;channel:Channel;state:string;reason_code:string;model:string|null;dispatch:string;selected:boolean;policy_permitted:boolean;probe_status:string;reachable:null;statistics?:Record<string,number|null>}
interface Profile {schema:string;project_id:string;recommended_channel?:Channel;recommended_network_policy?:Network;recommendation_reason?:string;sol_startup_status?:string;recommendation_is_authorization?:false;channel:Channel;network_policy:Network;profile_version:number;legacy_compatibility:boolean;model_status:Row[];authorization:{project_authorized:boolean;document_local_only:boolean;profile_selection_is_authorization:false};limitations:unknown[]}
const props=defineProps<{projectId:string;forBrief?:boolean}>()
const emit=defineEmits<{ready:[];close:[];changed:[]}>()
const profile=ref<Profile>(),channel=ref<Channel>('OFFLINE'),network=ref<Network>('LOCAL_ONLY'),loading=ref(false),busy=ref(false),error=ref(''),notice=ref('')
let token=0
const path=computed(()=>'/api/v6/projects/'+encodeURIComponent(props.projectId)+'/model-profile')
const names:Record<Channel,string>={OFFLINE:'关闭 AI / 确定性',LOCAL_QWEN:'本地千问',API:'API 通道',SOL:'SOL 通道'}
const states:Record<string,string>={DISABLED:'未启用',BLOCKED:'受阻',CONFIGURED_UNVERIFIED:'已配置 · 未试连',OPERATOR_REQUIRED:'需人工授权或接入',AVAILABLE:'通道可用（非实时连接证明）'}
const dirty=computed(()=>profile.value&&(profile.value.channel!==channel.value||profile.value.network_policy!==network.value||profile.value.legacy_compatibility))
const solConfigured=computed(()=>profile.value?.model_status.some(r=>r.mode==='CODEX_CLI'&&['CONFIGURED_UNVERIFIED','AVAILABLE'].includes(r.state)))
const detected=computed(()=>profile.value?.sol_startup_status==='CHATGPT_SIGNED_IN')
const prepared=computed(()=>profile.value?.channel==='SOL'&&!profile.value.legacy_compatibility&&profile.value.network_policy==='EXTERNAL_EXPLICIT'&&profile.value.authorization.project_authorized)
function accepted(raw:Profile,id:string){
 if(!raw||raw.project_id!==id||!Object.keys(names).includes(raw.channel)||!['LOCAL_ONLY','EXTERNAL_EXPLICIT'].includes(raw.network_policy)||!Number.isInteger(raw.profile_version)||!Array.isArray(raw.model_status)||raw.authorization?.profile_selection_is_authorization!==false)throw new Error('模型配置返回与当前项目或安全契约不一致。')
 profile.value=raw
 const suggested=raw.legacy_compatibility&&raw.recommendation_is_authorization===false&&raw.recommended_channel&&Object.keys(names).includes(raw.recommended_channel)&&raw.recommended_network_policy&&['LOCAL_ONLY','EXTERNAL_EXPLICIT'].includes(raw.recommended_network_policy)
 channel.value=suggested?raw.recommended_channel!:raw.channel;network.value=suggested?raw.recommended_network_policy!:raw.network_policy
}
async function load(){
 const seq=++token,id=props.projectId;profile.value=undefined;loading.value=true;error.value='';notice.value=''
 try{const raw=await read<Profile>(path.value);if(seq===token)accepted(raw,id)}
 catch(e){if(seq===token)error.value=errorText(e)}
 finally{if(seq===token)loading.value=false}
}
function selectChannel(){network.value=channel.value==='SOL'?'EXTERNAL_EXPLICIT':'LOCAL_ONLY'}
async function setSol(enabled:boolean){
 const initial=profile.value,seq=token,id=props.projectId
 if(!initial||busy.value||loading.value||enabled&&(!solConfigured.value||initial.authorization.document_local_only))return
 busy.value=true;error.value='';notice.value=''
 try{
  if(enabled&&(initial.channel!=='SOL'||initial.legacy_compatibility||initial.network_policy!=='EXTERNAL_EXPLICIT')){
   const updated=await write<Profile>(path.value,{channel:'SOL',network_policy:'EXTERNAL_EXPLICIT',expected_version:initial.profile_version},'PUT')
   if(seq!==token)return
   accepted(updated,id)
   if(updated.channel!=='SOL'||updated.legacy_compatibility||updated.authorization.document_local_only)throw new Error('当前项目设置已变化，请刷新核对。')
  }
  if(profile.value?.authorization.project_authorized!==enabled){
   const auth=await write<{project_id:string;authorized:boolean}>('/api/v2/projects/'+encodeURIComponent(id)+'/analysis-authorization',{authorized:enabled},'PUT')
   if(seq!==token)return
   if(auth.project_id!==id||auth.authorized!==enabled)throw new Error('无法核对项目授权，请刷新。')
  }
  const fresh=await read<Profile>(path.value)
  if(seq!==token)return
  accepted(fresh,id)
  if(enabled&&prepared.value){emit('ready');return}
  notice.value=enabled?'请重新核对项目权限。':'已撤销项目分析授权。'
  emit('changed')
 }catch(e){if(seq===token){error.value=errorText(e)+' 请刷新设置核对当前状态。';emit('changed')}}
 finally{if(seq===token)busy.value=false}
}
async function save(){
 if(!profile.value||busy.value||!dirty.value)return
 const seq=token,id=props.projectId
 busy.value=true;error.value='';notice.value=''
 try{
  const r=await write<Profile>(path.value,{channel:channel.value,network_policy:network.value,expected_version:profile.value.profile_version},'PUT')
  if(seq===token){accepted(r,id);emit('changed');notice.value='已保存项目通道偏好。尚未试连、派发或调用模型。'}
 }catch(e){if(seq===token)error.value=errorText(e)}
 finally{if(seq===token)busy.value=false}
}
const detail=(v:unknown)=>typeof v==='string'?v:v&&typeof v==='object'&&'detail' in v?String(v.detail):JSON.stringify(v)
watch(()=>props.projectId,()=>void load(),{immediate:true})
onUnmounted(()=>{++token})
</script>
<template>
 <section id="sr-model-settings" class="v6-panel" aria-label="项目模型通道">
  <div class="v6-row"><h2>AI 助手</h2><button type="button" class="v6-link" :disabled="busy" @click="load">刷新配置状态</button><button class="v6-link" type="button" :disabled="busy" @click="emit('close')">收起</button></div>
  <p v-if="loading" role="status">正在读取本机配置…</p>
  <p v-if="error" class="v6-inline-error" role="alert">{{error}}</p>
  <template v-if="profile">
   <p v-if="profile.authorization.document_local_only">这个项目有仅限本地处理的文档，已保留本地分析，不能发给 SOL。</p>
   <p v-else-if="!solConfigured">SOL 暂不可用，仍可查看本地概括、源码排查和证据。若需要 SOL，请检查本机 Codex 登录及网络后重新打开工作台；不会自动切换其他云端模型。</p>
   <template v-else>
    <p v-if="detected" class="v6-muted">已观察到本机 Codex 使用 ChatGPT 登录；{{'gpt-6.2-sol'}} 尚未在此页面试连，只有确认发送后才尝试模型。</p>
    <p v-if="prepared">已选择 SOL。每次概括前都可以先查看将要发送的内容；无法获得合格回复时保留本地概括。</p>
    <template v-else>
     <p><strong>用 SOL 解释这些疑点</strong>　概括只发送固定风险类别、临时编号、规则描述及覆盖统计，不发送源码、文件名、项目名称、截图或业务数据。</p>
     <p class="v6-muted">此操作会{{!profile.legacy_compatibility&&profile.channel!=='SOL'?'把本项目从“'+names[profile.channel]+'”切换到 SOL，取消原通道待处理的任务，':'为本项目选择 SOL，'}}并登记项目分析授权。每次外发仍需你单独确认。</p>
    </template>
    <button v-if="!prepared||forBrief" type="button" class="v6-button v6-primary" :disabled="busy" @click="setSol(true)">{{busy?'正在核对…':prepared?'查看发送预览':forBrief?'授权本项目并查看预览':'为本项目授权并选择 SOL'}}</button>
   </template>
   <p v-if="notice" class="v6-inline-notice" role="status">{{notice}}</p>
   <details class="sr-more-settings"><summary>其他模型和高级设置</summary>
   <p class="v6-muted">保存偏好不会发出请求。模型配置状态不代表已经联网验证。</p>
   <div class="v6-row"><label>分析通道<select v-model="channel" @change="selectChannel"><option v-for="(label,key) in names" :key="key" :value="key">{{label}}</option></select></label><label>网络策略<select v-model="network" :disabled="channel==='OFFLINE'||channel==='LOCAL_QWEN'"><option value="LOCAL_ONLY">仅本地 / 禁止云端回退</option><option value="EXTERNAL_EXPLICIT">仅明确授权的外部派发</option></select></label><button class="v6-button v6-primary" :disabled="busy||!dirty" @click="save">保存通道偏好</button></div>
   <p>项目授权：{{profile.authorization.project_authorized?'已登记（仍需本次预览与授权）':'未授权外部派发'}} · 企业原文：{{profile.authorization.document_local_only?'仅本地':'尚无本地文档限制记录'}}</p>
   <details v-for="row in profile.model_status" :key="row.mode"><summary>{{names[row.channel]||row.mode}} · {{row.mode}} · {{states[row.state]||row.state}}</summary><p class="v6-muted">已选偏好：{{row.selected?'是':'否'}} · 策略允许：{{row.policy_permitted?'是':'否'}} · 试连：{{row.probe_status==='NOT_PERFORMED'?'未执行试连':row.probe_status}}</p><p v-if="row.model">登记标签：{{row.model}}</p><p class="v6-muted">{{row.reason_code}} · {{row.dispatch}}</p><p class="v6-muted">历史已记录尝试 {{row.statistics?.platform_attempts_recorded??'未知'}} · 响应回执 {{row.statistics?.recorded_response_receipts??'未知'}} · 独立验证成功 {{row.statistics?.recorded_validation_successes??'未知'}}</p></details>
   <details v-if="profile.limitations?.length"><summary>限制</summary><ul><li v-for="(l,i) in profile.limitations" :key="i">{{detail(l)}}</li></ul></details>
   <button v-if="profile.authorization.project_authorized" class="v6-link" :disabled="busy" type="button" @click="setSol(false)">撤销项目分析授权并取消相关任务</button>
   </details>
  </template>
 </section>
</template>

<style scoped>
#sr-model-settings{padding:16px 20px;scroll-margin-block:24px}
#sr-model-settings p{line-height:1.6;margin:8px 0}
.sr-more-settings{margin-top:12px}
.sr-more-settings summary{cursor:pointer;padding:5px 0}
</style>
