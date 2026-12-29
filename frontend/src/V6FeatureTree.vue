<script setup lang="ts">
import { computed, onUnmounted, ref, shallowRef, watch } from 'vue'
import { api,ApiError } from './api'
import type {FeatureTree,FeatureNode} from './v6Types'

const props=defineProps<{tree:FeatureTree;readOnly?:boolean}>()
const emit=defineEmits<{scope:[scope:string]}>()
const labels:Record<string,string>={RUNNABLE:'登记可运行',STATIC_ONLY:'仅静态',BLOCKED:'当前无法测试',UNTESTED:'未测试'}
const featureID=/^ft_[0-9a-f]{32}$/
type LabelNode=Omit<FeatureNode,'children'>&{
 auto_label?:string;auto_parent?:string|null;manual_label?:string|null;manual_parent?:string|null
 effective_label?:string;effective_parent?:string|null;manual_parent_available?:boolean|null
 label_version?:number;label_updated_at?:string|null;children:LabelNode[]
}
interface ParentChoice {id:string;label:string;auto_label:string;path:string|null}
interface LabelRecord {
 schema:'shipready.feature-label.v1';project_id:string;revision:string;feature_id:string;kind:'module'|'feature'
 auto_label:string;auto_parent:string|null;manual_label:string|null;manual_parent:string|null
 effective_label:string;effective_parent:string|null;manual_parent_available?:boolean|null
 version:number;updated_at:string|null;parent_choices:ParentChoice[];record_kind:'MANUAL_DISPLAY_ORGANIZATION'
 alters_source:false;alters_execution_scope:false
}
interface LabelHistory {version:number;manual_label:string|null;manual_parent:string|null;updated_at:string|null}

const localTree=shallowRef<FeatureTree>(),overrides=shallowRef<Record<string,LabelRecord>>({})
const expanded=ref<Set<string>>(new Set())
function toggleModule(e:Event,n:LabelNode){
 const next=new Set(expanded.value)
 if((e.currentTarget as HTMLDetailsElement).open)next.add(n.id);else next.delete(n.id)
 expanded.value=next
}
const editing=ref<{id:string;kind:'module'|'feature';project:string;revision:string;key:string}>()
const accepted=ref<LabelRecord>(),draftName=ref(''),draftParent=ref('')
const loading=ref(false),saving=ref(false),needsReload=ref(false),error=ref(''),notice=ref('')
const history=ref<LabelHistory[]>(),historyError=ref(''),historyLoading=ref(false)
let sequence=0,controller:AbortController|undefined,timer:ReturnType<typeof setTimeout>|undefined
const key=computed(()=>JSON.stringify([props.tree.project_id,props.tree.revision,props.tree.content_digest,props.tree.scope]))
const actualTree=computed(()=>localTree.value||props.tree)
function title(n:LabelNode){return n.effective_label||n.label}
function manuallyOrganized(n:LabelNode){return n.manual_label!=null||n.manual_parent!=null}
function changeable(n:LabelNode){return !props.readOnly&&featureID.test(n.id)&&Number.isInteger(n.label_version)}
function apply(n:LabelNode):LabelNode{
 const latest=overrides.value[n.id]
 if(!latest||latest.version<(n.label_version??0))return n
 return {...n,auto_label:latest.auto_label,auto_parent:latest.auto_parent,manual_label:latest.manual_label,
   manual_parent:latest.manual_parent,effective_label:latest.effective_label,effective_parent:latest.effective_parent,
   manual_parent_available:latest.manual_parent_available,label_version:latest.version,label_updated_at:latest.updated_at}
}
// Display reparenting is purely local organization. Underlying source IDs,
// original hierarchy, exact scope and evidence returned by the backend remain
// unchanged. In a narrowed scope do not pull an unrelated module into view.
const modules=computed(()=>{
 const original=(actualTree.value.nodes as LabelNode[])
 const result=original.map(n=>({...apply(n),children:[] as LabelNode[]}))
 const byId=new Map(result.map(n=>[n.id,n]))
 for(const originalModule of original)for(const raw of originalModule.children||[]){
   const n=apply(raw)
   const parent=n.effective_parent&&n.manual_parent_available!==false?byId.get(n.effective_parent):undefined
   ;(parent||byId.get(originalModule.id))?.children.push(n)
 }
 return result
})
const moduleIds=computed(()=>new Set(modules.value.map(n=>n.id)))
const desiredName=computed(()=>accepted.value&&draftName.value.trim().normalize('NFC')===accepted.value.auto_label?null:draftName.value.trim().normalize('NFC'))
const desiredParent=computed(()=>draftParent.value||null)
const dirty=computed(()=>!!accepted.value&&(desiredName.value!==accepted.value.manual_label||desiredParent.value!==accepted.value.manual_parent))
const parentOptions=computed(()=>accepted.value?.parent_choices.filter(c=>c.id!==accepted.value?.auto_parent)||[])
const autoParentLabel=computed(()=>accepted.value?.parent_choices.find(c=>c.id===accepted.value?.auto_parent)?.label||'原自动模块')
const savedOverride=computed(()=>!!accepted.value&&(accepted.value.manual_label!==null||accepted.value.manual_parent!==null))
function cancelRequest(){++sequence;controller?.abort();controller=undefined;if(timer!==undefined)clearTimeout(timer);timer=undefined}
function startRequest(timeout=18000){cancelRequest();const seq=sequence;controller=new AbortController();const own=controller;timer=setTimeout(()=>own.abort(),timeout);return {seq,signal:own.signal}}
function finishRequest(seq:number){if(seq!==sequence)return;if(timer!==undefined)clearTimeout(timer);timer=undefined;controller=undefined}
function current(seq:number,ctx:NonNullable<typeof editing.value>){return seq===sequence&&editing.value?.id===ctx.id&&key.value===ctx.key&&!props.readOnly}
function clearEditor(){cancelRequest();editing.value=undefined;accepted.value=undefined;draftName.value='';draftParent.value='';error.value='';notice.value='';loading.value=false;saving.value=false;needsReload.value=false;history.value=undefined;historyError.value='';historyLoading.value=false}
function confirmLeave(){
 if(saving.value){notice.value='功能标注正在保存，请完成后再切换。';return false}
 if(dirty.value&&!window.confirm('功能名称或归属尚未保存。放弃这些修改？'))return false
 clearEditor();return true
}
function scope(n:LabelNode){if(confirmLeave())emit('scope','feature:'+n.id)}
function route(ctx:NonNullable<typeof editing.value>){
 return '/api/v6/projects/'+encodeURIComponent(ctx.project)+'/revisions/'+encodeURIComponent(ctx.revision)+'/feature-labels/'+encodeURIComponent(ctx.id)
}
function baseRoute(ctx:NonNullable<typeof editing.value>){
 return '/api/v6/projects/'+encodeURIComponent(ctx.project)+'/revisions/'+encodeURIComponent(ctx.revision)+'/feature-tree'
}
function nullableId(v:unknown){return v===null||typeof v==='string'&&featureID.test(v)}
function nullableText(v:unknown){return v===null||typeof v==='string'}
function checked(raw:unknown,ctx:NonNullable<typeof editing.value>):LabelRecord{
 if(!raw||typeof raw!=='object')throw new Error('功能标注记录格式不匹配。')
 const d=raw as Partial<LabelRecord>
 if(d.schema!=='shipready.feature-label.v1'||d.project_id!==ctx.project||d.revision!==ctx.revision||d.feature_id!==ctx.id||d.kind!==ctx.kind||
   d.alters_source!==false||d.alters_execution_scope!==false||d.record_kind!=='MANUAL_DISPLAY_ORGANIZATION'||
   typeof d.auto_label!=='string'||typeof d.effective_label!=='string'||!nullableText(d.manual_label)||!nullableId(d.manual_parent)||
   !nullableId(d.auto_parent)||!nullableId(d.effective_parent)||!Number.isSafeInteger(d.version)||Number(d.version)<0||!nullableText(d.updated_at)||
   !Array.isArray(d.parent_choices)||d.parent_choices.length>2000||
   !d.parent_choices.every(c=>c&&featureID.test(c.id)&&typeof c.label==='string'&&typeof c.auto_label==='string'&&(c.path===null||typeof c.path==='string'))||
   new Set(d.parent_choices.map(c=>c.id)).size!==d.parent_choices.length||
   (ctx.kind==='module'&&(d.manual_parent!==null||d.auto_parent!==null||d.parent_choices.length!==0)))
  throw new Error('标注不属于当前项目、版本或功能，请重新选择。')
 return d as LabelRecord
}
function install(d:LabelRecord){
 accepted.value=d;draftName.value=d.manual_label??d.auto_label;draftParent.value=d.manual_parent??''
 needsReload.value=false;overrides.value={...overrides.value,[d.feature_id]:d}
}
async function readEditor(keepDraft=false){
 const ctx=editing.value;if(!ctx||props.readOnly||saving.value)return
 const oldDraft={name:draftName.value,parent:draftParent.value}
 const {seq,signal}=startRequest()
 loading.value=true;error.value='';notice.value='';history.value=undefined;historyError.value='';historyLoading.value=false
 try{
   const d=checked(await api<unknown>(route(ctx),{signal}),ctx)
   if(!current(seq,ctx))return
   install(d)
   if(keepDraft){draftName.value=oldDraft.name;draftParent.value=oldDraft.parent;notice.value='已重新读取最新记录。请核对保留的输入，确认后再保存。'}
 }catch(e){if(current(seq,ctx)){error.value=e instanceof Error?e.message:'无法读取功能标注。';needsReload.value=true}}
 finally{if(current(seq,ctx)){loading.value=false;finishRequest(seq)}}
}
function openEdit(n:LabelNode){
 if(!changeable(n)||!confirmLeave())return
 editing.value={id:n.id,kind:n.kind,project:props.tree.project_id,revision:props.tree.revision,key:key.value}
 void readEditor()
}
async function refreshTree(ctx:NonNullable<typeof editing.value>,seq:number,signal:AbortSignal){
 const scopeValue=typeof props.tree.scope==='string'?props.tree.scope:undefined
 if(!scopeValue)return
 try{
   const raw=await api<FeatureTree>(baseRoute(ctx)+'?'+new URLSearchParams({scope:scopeValue}),{signal})
   if(!current(seq,ctx))return
   if(raw.schema!=='shipready.feature-tree.v1'||raw.project_id!==ctx.project||raw.revision!==ctx.revision||
      raw.scope!==scopeValue||raw.content_digest!==props.tree.content_digest||!Array.isArray(raw.nodes))
     throw new Error('功能树范围已改变。')
   localTree.value=raw
 }catch(e){if(current(seq,ctx))notice.value='标注已保存；树刷新暂时失败，重新读取项目可恢复。'}
}
async function save(){
 const ctx=editing.value,old=accepted.value
 if(!ctx||!old||props.readOnly||loading.value||saving.value||needsReload.value||!dirty.value)return
 if(!draftName.value.trim()||draftName.value.trim().length>120){error.value='请输入1至120个字符的名称，或选择恢复自动。';return}
 if(draftParent.value&&draftParent.value!==old.manual_parent&&!old.parent_choices.some(c=>c.id===draftParent.value)){
   error.value='所选归属不在当前版本，请重新读取。';needsReload.value=true;return
 }
 const body={expected_version:old.version,manual_label:desiredName.value,manual_parent:desiredParent.value}
 const {seq,signal}=startRequest(25000)
 saving.value=true;error.value='';notice.value='';historyLoading.value=false;historyError.value=''
 try{
   const d=checked(await api<unknown>(route(ctx),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal}),ctx)
   if(!current(seq,ctx))return
   if(d.version!==old.version+1||d.manual_label!==body.manual_label||d.manual_parent!==body.manual_parent)
     throw new Error('服务未返回预期的新标注版本，请重新读取。')
   install(d);notice.value='已保存本地显示调整，原始源码、功能候选和测试范围不变。';history.value=undefined
   if(d.effective_parent&&moduleIds.value.has(d.effective_parent))expanded.value=new Set([...expanded.value,d.effective_parent])
   await refreshTree(ctx,seq,signal)
 }catch(e){if(current(seq,ctx)){
   error.value=e instanceof ApiError&&e.status===409?'已有较新标注。请重新读取、核对草稿后再保存。':e instanceof Error?e.message:'保存结果未确认。'
   needsReload.value=true
 }}
 finally{if(current(seq,ctx)){saving.value=false;finishRequest(seq)}}
}
async function resetAutomatic(){
 if(!accepted.value||needsReload.value||saving.value||loading.value)return
 draftName.value=accepted.value.auto_label;draftParent.value='';await save()
}
async function loadHistory(){
 const ctx=editing.value;if(!ctx||!accepted.value||saving.value||loading.value||historyLoading.value)return
 const {seq,signal}=startRequest()
 historyLoading.value=true;historyError.value=''
 try{
   const raw=await api<{schema:string;project_id:string;revision:string;feature_id:string;rows:LabelHistory[]}>(route(ctx)+'/history',{signal})
   if(!current(seq,ctx))return
   if(raw.schema!=='shipready.feature-label.v1'||raw.project_id!==ctx.project||raw.revision!==ctx.revision||raw.feature_id!==ctx.id||
     !Array.isArray(raw.rows)||!raw.rows.every(r=>Number.isSafeInteger(r.version)&&r.version>0&&nullableText(r.manual_label)&&nullableId(r.manual_parent)&&nullableText(r.updated_at)))
     throw new Error('标注历史格式或范围不匹配。')
   history.value=raw.rows
 }catch(e){if(current(seq,ctx))historyError.value=e instanceof Error?e.message:'无法读取标注历史。'}
 finally{if(current(seq,ctx)){historyLoading.value=false;finishRequest(seq)}}
}
function beforeUnload(e:BeforeUnloadEvent){if(dirty.value||saving.value){e.preventDefault();e.returnValue=''}}
watch(()=>[dirty.value,saving.value],([d,s])=>{if(d||s)window.addEventListener('beforeunload',beforeUnload);else window.removeEventListener('beforeunload',beforeUnload)})
watch([key,()=>props.readOnly],()=>{clearEditor();localTree.value=undefined;overrides.value={};expanded.value=new Set()},{flush:'sync'})
watch(()=>props.tree,()=>{localTree.value=undefined},{flush:'sync'})
onUnmounted(()=>{cancelRequest();window.removeEventListener('beforeunload',beforeUnload)})
defineExpose({confirmLeave})
</script>

<template>
 <div class="v6-feature-tree">
  <p class="v6-muted">静态功能候选 · 未测试，非业务确认</p>
  <p v-if="readOnly" class="v6-muted">演示功能树只读</p>
  <section v-if="editing&&!readOnly" class="feature-edit" data-testid="feature-label-editor" aria-label="调整功能名称和归属">
   <div class="feature-edit-head"><strong>调整功能显示</strong><button type="button" class="v6-link" aria-label="关闭功能标注编辑" :disabled="saving" @click="confirmLeave()">关闭</button></div>
   <p v-if="loading" class="v6-muted" role="status">读取当前标注…</p>
   <template v-if="accepted">
    <label>显示名称<input v-model="draftName" maxlength="120" data-testid="feature-label-name" :disabled="saving||loading" /></label>
    <small>自动名称：{{accepted.auto_label}}</small>
    <label v-if="accepted.kind==='feature'">归属模块
     <select v-model="draftParent" data-testid="feature-label-parent" :disabled="saving||loading">
      <option value="">自动归属 · {{autoParentLabel}}</option>
      <option v-if="accepted.manual_parent&&!parentOptions.some(c=>c.id===accepted?.manual_parent)" :value="accepted.manual_parent" disabled>已保存归属 · 当前不可确认</option>
      <option v-for="choice in parentOptions" :key="choice.id" :value="choice.id">{{choice.label}}{{choice.path?' · '+choice.path:''}}</option>
     </select>
    </label>
    <small>仅改变本地显示与组织，不改变源码或原测试范围。</small>
    <div class="feature-edit-actions">
     <button type="button" class="v6-button v6-primary" data-testid="feature-label-save" :disabled="!dirty||saving||loading||needsReload" @click="save()">{{saving?'保存中…':'保存'}}</button>
     <button type="button" class="v6-button" data-testid="feature-label-reset" :disabled="!savedOverride||saving||loading||needsReload" @click="resetAutomatic()">恢复自动</button>
     <button type="button" class="v6-link" :disabled="saving||loading||historyLoading" @click="loadHistory()">历史</button>
    </div>
   </template>
   <p v-if="dirty&&!saving" class="v6-muted" data-testid="feature-label-dirty">有未保存修改</p>
   <p v-if="error" role="alert" class="v6-inline-error">{{error}}</p>
   <button v-if="needsReload&&!loading&&!saving" type="button" class="v6-button" data-testid="feature-label-reload" @click="readEditor(!!accepted)">重新读取{{accepted?'（保留草稿）':''}}</button>
   <p v-if="notice" role="status" class="v6-inline-notice">{{notice}}</p>
   <p v-if="historyLoading" role="status" class="v6-muted">读取历史…</p>
   <p v-if="historyError" role="alert" class="v6-inline-error">{{historyError}}</p>
   <ul v-if="history" class="feature-history" aria-label="功能名称修改历史"><li v-for="row in history" :key="row.version">v{{row.version}} · {{row.manual_label??'自动名称'}} · {{row.manual_parent?'手工归属':'自动归属'}}</li><li v-if="!history.length">尚无修改历史。</li></ul>
  </section>
  <details v-for="n in modules" :key="n.id" :data-feature-module="n.id" :open="expanded.has(n.id)" @toggle="toggleModule($event,n)">
   <summary><span :title="n.path||n.label">{{title(n)}}</span><small v-if="manuallyOrganized(n)"> · 已调整</small><small> · {{labels[n.capability]||n.capability}}</small></summary>
   <template v-if="expanded.has(n.id)">
   <div class="feature-module-actions">
    <button type="button" class="v6-link" @click="scope(n)">查看此范围</button>
    <button v-if="changeable(n)" type="button" class="v6-link feature-edit-button" :data-testid="'feature-edit-'+n.id" :aria-label="'编辑 '+title(n)" :disabled="saving" @click="openEdit(n)">调整</button>
   </div>
   <div v-for="c in n.children||[]" :key="c.id" class="feature-item" :data-feature-id="c.id">
     <div class="feature-item-top"><button class="v6-link feature-name" type="button" :title="c.path||c.label" @click="scope(c)">{{title(c)}}</button>
       <button v-if="changeable(c)" type="button" class="v6-link feature-edit-button" :data-testid="'feature-edit-'+c.id" :aria-label="'编辑 '+title(c)" :disabled="saving" @click="openEdit(c)">调整</button>
     </div>
     <small>{{labels[c.capability]||c.capability}} · 未测 · 问题数未知<span v-if="manuallyOrganized(c)"> · 已调整</span></small>
     <small v-if="c.manual_parent&&!moduleIds.has(c.manual_parent)">当前范围仍保留原文件；其他归属未展开。</small>
   </div>
   </template>
  </details>
  <p v-if="!modules.length" class="v6-muted">所选范围没有静态功能候选。</p>
  <details v-if="actualTree.limitations?.length"><summary>识别限制</summary><ul><li v-for="(l,i) in actualTree.limitations" :key="i">{{typeof l==='string'?l:l.detail}}</li></ul></details>
 </div>
</template>

<style scoped>
.feature-edit{padding:9px;border:1px solid var(--v6-rule);border-radius:8px;background:var(--v6-surface);display:grid;gap:5px;min-width:0;overflow-wrap:anywhere}
.feature-edit-head,.feature-edit-actions,.feature-module-actions,.feature-item-top{display:flex;align-items:center;gap:5px}
.feature-edit-head{justify-content:space-between}.feature-edit-actions{flex-wrap:wrap}
.feature-edit label{display:grid;gap:4px;font-size:.8rem}
.feature-edit input,.feature-edit select{width:100%;min-width:0;max-width:100%;font:inherit}
.feature-edit small{overflow-wrap:anywhere}.feature-edit-button{margin-left:auto;white-space:nowrap}
.feature-module-actions{padding:2px 2px 5px 12px;font-size:.8rem}
.feature-item{margin-left:13px;border-left:1px solid var(--v6-rule);padding:5px 0 4px 9px;min-width:0}
.feature-item-top{justify-content:space-between;align-items:flex-start}
.feature-name{text-align:left;min-width:0;max-width:100%;overflow-wrap:anywhere;white-space:normal}
.feature-item small{display:block;overflow-wrap:anywhere;font-size:.69rem}
.feature-history{font-size:.75rem;padding-left:1.2rem;margin:3px 0;max-height:160px;overflow:auto}
.v6-feature-tree summary{overflow-wrap:anywhere;min-width:0}
</style>
