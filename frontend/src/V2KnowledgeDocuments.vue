<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { errorText, query, read, v2, write } from './v2Api'
import type { ProjectRevision } from './v2Api'
interface SourceRef {document_id:string;version:number;segment_id:string;document_sha256:string;text_sha256:string}
interface Suggestion {kind:string;input:string;expected:null;note:string}
interface Source {document:string;paragraph:string;text:string;document_ref:SourceRef}
interface Segment {reference:SourceRef;source:Source;locator:Record<string,unknown>;suggestions:Suggestion[]}
interface Doc {document_id:string;version:number;revision:string;filename:string;sha256:string;status:string;segment_count:number;is_latest:boolean;latest_version:number;ocr_required_pages:number[];limitations:string[];versions?:Doc[];segments?:Segment[];affected:{requirements:{reference:string;title:string;document_version:number}[];cases:{case_id:string;case_version:number;title:string}[]}}
interface DraftChoice {segment:Segment;title:string;expected:string;scope:string;roles:string;conditions:string;limitations:string;exceptions:string;selected_suggestions:number[]}
const props=defineProps<{project:ProjectRevision}>()
const emit=defineEmits<{changed:[]}>()
const base=computed(()=>v2+'/knowledge/projects/'+encodeURIComponent(props.project.project_id)+'/documents')
const docs=ref<Doc[]>([]),current=ref<Doc>(),hits=ref<Segment[]>([]),searching=ref(false),keyword=ref(''),error=ref(''),notice=ref(''),busy=ref(false),loading=ref(false)
const files=ref<File[]>([]),input=ref<HTMLInputElement>(),updateId=ref(''),chosen=ref<Record<string,DraftChoice>>({}),focus=ref('')
let scope=0,loadSeq=0,detailSeq=0,searchSeq=0
const activeUpdate=computed(()=>docs.value.find(d=>d.document_id===updateId.value&&d.is_latest))
const segmentKey=(s:Segment)=>s.reference.document_id+'@'+s.reference.version+':'+s.reference.segment_id
const selected=computed(()=>Object.values(chosen.value))
const noteLines=(s:string)=>s.split('\n').map(x=>x.trim()).filter(Boolean)
const labels:Record<string,string>={TEXT_EXTRACTED:'文本已提取',PARTIAL_OCR_REQUIRED:'部分页面需 OCR',OCR_REQUIRED:'需要 OCR'}
async function load() {
 const token=scope,seq=++loadSeq;loading.value=true
 try{const list=await read<Doc[]>(base.value+query({revision:props.project.revision}));if(token===scope&&seq===loadSeq)docs.value=list}
 catch(e){if(token===scope&&seq===loadSeq)error.value=errorText(e)}
 finally{if(token===scope&&seq===loadSeq)loading.value=false}
}
function selectFile(e:Event){files.value=Array.from((e.target as HTMLInputElement).files||[])}
function toB64(buffer:ArrayBuffer):string{const bytes=new Uint8Array(buffer);let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(binary)}
async function upload(){
 if(busy.value||!files.value.length)return
 const token=scope;busy.value=true;error.value='';notice.value=''
 try{
  const picked=files.value, old=activeUpdate.value
  if(picked.length>8||picked.some(f=>f.size>1024*1024)||picked.reduce((a,f)=>a+f.size,0)>1200*1024)throw new Error('每份 ≤1 MiB，每批 ≤8 份且总大小 ≤1200 KiB。')
  if(updateId.value&&(!old||picked.length!==1))throw new Error('修订现有文档必须只选一个文件，且基准为当前版本。')
  const encoded=await Promise.all(picked.map(async f=>({filename:f.name,content_base64:toB64(await f.arrayBuffer()),...(old?{document_id:old.document_id,base_version:old.version}:{})})))
  if(token!==scope)return
  const result=await write<{documents:Doc[]}>(base.value+'/import',{revision:props.project.revision,files:encoded},'POST',60000)
  if(token===scope){files.value=[];if(input.value)input.value.value='';updateId.value='';chosen.value={};hits.value=[];notice.value='已在本项目保存 '+result.documents.length+' 个固定文档版本；没有运行用例或模型。';await load();if(result.documents.length===1)await showDoc(result.documents[0]);emit('changed')}
 }catch(e){if(token===scope)error.value=errorText(e)}
 finally{if(token===scope)busy.value=false}
}
async function showDoc(d:Pick<Doc,'document_id'|'version'>,segment=''){
 const token=scope,seq=++detailSeq;error.value=''
 try{
  const out=await read<Doc>(base.value+'/'+encodeURIComponent(d.document_id)+query({version:String(d.version)}))
  if(token===scope&&seq===detailSeq){current.value=out;focus.value=segment;chosen.value={};hits.value=[];if(segment)await new Promise<void>(r=>requestAnimationFrame(()=>r()));if(segment&&token===scope)document.getElementById('sr-doc-'+segment)?.scrollIntoView({block:'nearest'})}
 }catch(e){if(token===scope&&seq===detailSeq)error.value=errorText(e)}
}
function showRef(r:SourceRef){void showDoc({document_id:r.document_id,version:r.version},r.segment_id)}
defineExpose({showRef})
async function search(){
 if(!keyword.value.trim())return
 const token=scope,seq=++searchSeq;searching.value=true;error.value=''
 try{const out=await read<{results:Segment[]}>(base.value+'/search'+query({revision:props.project.revision,q:keyword.value.trim()}));if(token===scope&&seq===searchSeq){hits.value=out.results;current.value=undefined;chosen.value={};notice.value='当前版本本地匹配 '+out.results.length+' 条原文。'}}
 catch(e){if(token===scope&&seq===searchSeq)error.value=errorText(e)}
 finally{if(token===scope&&seq===searchSeq)searching.value=false}
}
function toggle(s:Segment, checked:boolean){
 const k=segmentKey(s)
 if(checked){if(selected.value.length>=20){error.value='每批最多选择 20 段。';return}chosen.value[k]={segment:s,title:s.source.text.trim().split('\n')[0].slice(0,160),expected:'',scope:'',roles:'',conditions:'',limitations:'',exceptions:'',selected_suggestions:[]}}
 else delete chosen.value[k]
}
async function saveDrafts(){
 if(busy.value||!selected.value.length)return
 const token=scope;busy.value=true;error.value='';notice.value=''
 try{const payload=selected.value.map(c=>({reference:c.segment.reference,title:c.title.trim(),expected:c.expected.trim()||null,scope:c.scope.trim()||null,roles:noteLines(c.roles),conditions:noteLines(c.conditions),limitations:noteLines(c.limitations),exceptions:noteLines(c.exceptions),selected_suggestions:c.selected_suggestions}))
  const result=await write<{drafts:{case_drafts:unknown[];conflict_hints:unknown[]}[]}>(base.value+'/drafts',{revision:props.project.revision,items:payload})
  if(token===scope){notice.value='已创建 '+result.drafts.length+' 条规则草稿、'+result.drafts.reduce((n,d)=>n+d.case_drafts.length,0)+' 条未批准的关联用例草稿。所有预期仍需人工核对。冲突提示 '+result.drafts.reduce((n,d)=>n+d.conflict_hints.length,0)+' 项。';chosen.value={};emit('changed')}
 }catch(e){if(token===scope)error.value=errorText(e)}
 finally{if(token===scope)busy.value=false}
}
watch(()=>[props.project.project_id,props.project.revision],()=>{++scope;++detailSeq;++searchSeq;docs.value=[];current.value=undefined;hits.value=[];files.value=[];updateId.value='';keyword.value='';chosen.value={};error.value='';notice.value='';busy.value=false;searching.value=false;if(input.value)input.value.value='';void load()},{immediate:true})
onUnmounted(()=>{++scope})
</script>
<template>
 <section class="v2-subpanel" aria-label="项目知识文档">
  <div class="v2-row v2-between"><h3>项目文档与原文检索</h3><button class="button button-quiet" :disabled="loading" @click="load">刷新文档</button></div>
  <p class="v2-muted">文档可选，全部留在本地项目内。支持 UTF-8 TXT、Markdown、DOCX 正文及文本型 PDF；扫描页明确标记需 OCR。只提取文字，不执行文档内指令、不访问链接、不调用 AI。</p>
  <div v-if="error" role="alert" class="v2-error">{{error}}</div><div v-if="notice" role="status" class="v2-notice">{{notice}}</div>
  <form class="v2-form-grid" @submit.prevent="upload">
   <label>批量文档（每份 ≤1 MiB、8 份/批、总量 ≤1200 KiB）<input ref="input" aria-label="批量导入文档" type="file" multiple accept=".txt,.md,.markdown,.docx,.pdf" @change="selectFile"/></label>
   <label>导入方式<select v-model="updateId"><option value="">新增文档</option><option v-for="d in docs.filter(d=>d.is_latest)" :key="d.document_id" :value="d.document_id">修订 {{d.filename}} v{{d.version}}</option></select></label>
   <button class="button button-main" :disabled="busy||!files.length">导入并提取原文</button>
  </form>
  <form class="v2-row" @submit.prevent="search"><label>本地全文检索<input v-model="keyword" placeholder="输入业务关键词" maxlength="120"/></label><button class="button button-quiet" :disabled="searching||!keyword.trim()">搜索原文</button></form>
  <p v-if="!docs.length&&!loading" class="v2-muted">无文档也可以探索；未登记规则不得自动判为业务缺陷。</p>
  <article v-for="d in docs" :key="d.document_id" class="v2-list-row"><div><strong>{{d.filename}} · v{{d.version}}</strong><small>{{labels[d.status]||d.status}} · {{d.segment_count}} 段 · {{d.is_latest?'当前版本':'已有新版本'}}</small><small v-if="d.ocr_required_pages.length">需要 OCR 页码：{{d.ocr_required_pages.join('、')}}</small><small v-if="d.affected.cases.length">旧版影响用例 {{d.affected.cases.length}} 条 · 历史结果不修改</small></div><div><button class="button button-quiet" @click="showDoc(d)">查看原文</button><details v-if="(d.versions||[]).length>1"><summary>版本历史</summary><button v-for="old in d.versions" :key="old.version" class="button button-quiet" @click="showDoc(old)">v{{old.version}}</button></details></div></article>
  <article v-if="current" class="v2-subpanel" aria-label="原文定位">
   <h4>{{current.filename}} · v{{current.version}} · {{labels[current.status]}}</h4><p class="v2-muted doc-wrap">原件 SHA-256 {{current.sha256}}</p><p v-for="item in current.limitations" :key="item" class="v2-muted">{{item}}</p>
   <p v-if="!current.is_latest" class="v2-notice">此旧版仅供历史定位，禁止新批准或运行。</p><details v-if="current.affected.requirements.length||current.affected.cases.length"><summary>旧版受影响规则/用例（原记录保留）</summary><p v-for="r in current.affected.requirements" :key="r.reference">{{r.title}} · {{r.reference}}</p><p v-for="c in current.affected.cases" :key="c.case_id+'@'+c.case_version">{{c.title}} · {{c.case_id}}@{{c.case_version}}</p></details>
  </article>
  <div v-for="s in (current?.segments||hits)" :id="'sr-doc-'+s.reference.segment_id" :key="segmentKey(s)" class="v2-subpanel" :class="{'doc-focus':focus===s.reference.segment_id}">
   <div class="v2-row v2-between"><strong>{{s.source.document}} · {{s.source.paragraph}}</strong><small>v{{s.reference.version}} · {{s.reference.segment_id}}</small></div>
   <p class="doc-wrap">{{s.source.text}}</p><small class="doc-wrap">原文摘要 {{s.reference.text_sha256}}</small>
   <label class="v2-check"><input type="checkbox" :checked="!!chosen[segmentKey(s)]" :disabled="busy||current?.is_latest===false||current?.revision!==undefined&&current.revision!==project.revision" @change="toggle(s,($event.target as HTMLInputElement).checked)"/>选为规则草稿</label>
   <div v-if="chosen[segmentKey(s)]" class="v2-form-grid">
    <label>草稿标题<input v-model="chosen[segmentKey(s)].title" maxlength="160"/></label>
    <label>人工确认独立预期（可空，待后审）<textarea v-model="chosen[segmentKey(s)].expected" rows="2"/></label>
    <label>适用范围<textarea v-model="chosen[segmentKey(s)].scope" rows="2"/></label>
    <label>适用角色（每行一项）<textarea v-model="chosen[segmentKey(s)].roles" rows="2"/></label>
    <label>条件（每行一项）<textarea v-model="chosen[segmentKey(s)].conditions" rows="2"/></label>
    <label>限制（每行一项）<textarea v-model="chosen[segmentKey(s)].limitations" rows="2"/></label>
    <label>例外（每行一项）<textarea v-model="chosen[segmentKey(s)].exceptions" rows="2"/></label>
    <div><strong>建议测试输入 · 尚无确认预期</strong><label v-for="(suggestion,i) in s.suggestions" :key="i" class="v2-check"><input type="checkbox" v-model="chosen[segmentKey(s)].selected_suggestions" :value="i"/>{{suggestion.kind}}：{{suggestion.input}} · {{suggestion.note}}</label></div>
   </div>
  </div>
  <button v-if="selected.length" class="button button-main" :disabled="busy" @click="saveDrafts">确认保存 {{selected.length}} 条规则及关联用例草稿（不批准）</button>
 </section>
</template>
<style scoped>.doc-wrap{white-space:pre-wrap;overflow-wrap:anywhere}.doc-focus{outline:2px solid var(--accent,#4879db)}</style>
