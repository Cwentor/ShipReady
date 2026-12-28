<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { errorText, query, read, v2, write } from './v2Api'
import type { ProjectRevision } from './v2Api'

type Reference={document_id:string;version:number;segment_id:string;document_sha256:string;text_sha256:string}
type Segment={reference:Reference;source:{document:string;paragraph:string;text:string;format:string;document_ref:Reference};locator:Record<string,unknown>}
type Document={project_id:string;revision:string;document_id:string;version:number;filename:string;sha256:string;segment_count:number;status:string;is_latest:boolean;limitations:string[];ocr_required_pages:number[];segments?:Segment[]}
const props=defineProps<{project:ProjectRevision}>()
const emit=defineEmits<{changed:[];imported:[documents:Document[]];analyze:[documentId:string,version:number]}>()
const base=computed(()=>v2+'/knowledge/projects/'+encodeURIComponent(props.project.project_id)+'/documents')
const files=ref<File[]>([]), picker=ref<HTMLInputElement>(), documents=ref<Document[]>([]), active=ref<Document>(), busy=ref(false), loading=ref(false), notice=ref(''), error=ref('')
const labels:Record<string,string>={TEXT_EXTRACTED:'文字已提取',PARTIAL_OCR_REQUIRED:'部分页面需 OCR',OCR_REQUIRED:'扫描件需 OCR'}
let scope=0, detailSeq=0, listSeq=0
const current=(doc:Document)=>doc.project_id===props.project.project_id&&doc.revision===props.project.revision
const toBase64=(buffer:ArrayBuffer)=>{const a=new Uint8Array(buffer);let b='';for(let i=0;i<a.length;i+=8192)b+=String.fromCharCode(...a.subarray(i,i+8192));return btoa(b)}
function choose(e:Event){files.value=Array.from((e.target as HTMLInputElement).files||[]);notice.value='';error.value=''}
async function load(){const token=scope, seq=++listSeq;loading.value=true
 try{const rows=await read<Document[]>(base.value+query({revision:props.project.revision}));if(token===scope&&seq===listSeq){documents.value=rows.filter(current);if(active.value&&!documents.value.some(d=>d.document_id===active.value?.document_id&&d.version===active.value?.version&&d.is_latest))active.value=undefined}}
 catch(e){if(token===scope&&seq===listSeq)error.value=errorText(e)}finally{if(token===scope&&seq===listSeq)loading.value=false}
}
async function show(doc:Document){const token=scope,seq=++detailSeq;error.value='';active.value=undefined
 try{const result=await read<Document>(base.value+'/'+encodeURIComponent(doc.document_id)+query({version:String(doc.version)}));if(token===scope&&seq===detailSeq){if(!current(result)||result.document_id!==doc.document_id||result.version!==doc.version||result.segments?.length!==result.segment_count)throw new Error('文档版本或原文段落不一致，请刷新。');active.value=result}}
 catch(e){if(token===scope&&seq===detailSeq)error.value=errorText(e)}
}
async function importFiles(){if(busy.value||!files.value.length)return;const token=scope,id=props.project.project_id, revision=props.project.revision,url=base.value;busy.value=true;notice.value='';error.value=''
 try{const selected=files.value.slice();if(selected.length>8||selected.some(f=>f.size>1024*1024)||selected.reduce((n,f)=>n+f.size,0)>1200*1024)throw new Error('每份不超过 1 MiB，每批最多 8 份，总大小不超过 1200 KiB。');if(selected.some(f=>!/^.+\.(txt|md|markdown|docx|pdf)$/i.test(f.name)))throw new Error('仅支持 TXT、Markdown、DOCX、PDF。');const encoded=await Promise.all(selected.map(async f=>({filename:f.name,content_base64:toBase64(await f.arrayBuffer())})));if(token!==scope)return;const result=await write<{project_id:string;revision:string;documents:Document[];model_calls:number}>(url+'/import',{revision,files:encoded},'POST',60000);if(token!==scope)return;if(result.project_id!==id||result.revision!==revision||result.model_calls!==0||!result.documents.every(current))throw new Error('导入响应范围不一致，请刷新确认。');files.value=[];if(picker.value)picker.value.value='';notice.value=`已导入 ${result.documents.length} 份需求文档，提取 ${result.documents.reduce((n,d)=>n+d.segment_count,0)} 段原文。没有使用模型，也没有执行项目。`;await load();if(token!==scope)return;const first=result.documents[0];if(first)await show(first);if(token===scope){emit('changed');emit('imported',result.documents)}}
 catch(e){if(token===scope)error.value=errorText(e)}finally{if(token===scope)busy.value=false}
}
watch(()=>[props.project.project_id,props.project.revision],()=>{++scope;++detailSeq;++listSeq;files.value=[];documents.value=[];active.value=undefined;notice.value='';error.value='';busy.value=false;if(picker.value)picker.value.value='';void load()},{immediate:true})
onUnmounted(()=>{++scope})
</script>
<template>
 <section class="requirements" aria-label="需求文档导入">
  <div class="heading"><div><h3>需求文档</h3><p>上传项目需求，保留可追溯的原文。所有文档只在本机解析，不访问外部链接，不发送给 AI。</p></div><button type="button" class="v6-button" :disabled="loading||busy" @click="load">刷新</button></div>
  <form @submit.prevent="importFiles" class="upload"><label>选择需求文件<input ref="picker" type="file" multiple accept=".txt,.md,.markdown,.docx,.pdf" aria-label="选择需求文档" @change="choose" :disabled="busy"/><small>TXT / Markdown / DOCX / 文本型 PDF · 每份 ≤ 1 MiB · 每批 ≤ 8 份且总量 ≤ 1200 KiB</small></label><button class="v6-button v6-primary" type="submit" :disabled="busy||!files.length">{{busy?'正在提取文字…':'导入并提取原文'}}</button></form>
  <p v-if="error" role="alert" class="error">{{error}}</p><p v-if="notice" role="status" class="notice">{{notice}}</p>
  <p v-if="!documents.length&&!loading" class="muted">暂未导入需求；没有独立预期的功能不可据此认定通过或失败。</p>
  <div class="documents"><article v-for="d in documents" :key="d.document_id+'@'+d.version" class="doc"><div><strong>{{d.filename}}</strong><small>v{{d.version}} · {{d.segment_count}} 段 · {{labels[d.status]||d.status}} · {{d.is_latest?'当前版本':'已有新版'}}</small><small v-if="d.ocr_required_pages?.length">需 OCR 页：{{d.ocr_required_pages.join('、')}}（这些页未覆盖）</small></div><button type="button" class="v6-button" :disabled="busy" @click="show(d)">查看原文</button></article></div>
  <article v-if="active" aria-label="需求文档原文" class="original"><div class="heading"><div><h4>{{active.filename}} · v{{active.version}}</h4><p>{{active.segment_count}} 段原文 · {{labels[active.status]||active.status}}</p></div><button type="button" class="v6-button v6-primary" :disabled="busy||!active.is_latest||!active.segment_count" @click="emit('analyze',active.document_id,active.version)">提取功能点</button></div><p v-for="text in active.limitations" :key="text" class="muted">{{text}}</p><details><summary>原件校验摘要</summary><small class="hash">SHA-256 {{active.sha256}}</small></details><section v-for="s in active.segments" :key="s.reference.segment_id" class="segment"><small>{{s.source.paragraph}} · {{s.reference.segment_id}}</small><p>{{s.source.text}}</p><details><summary>原文引用</summary><small class="hash">{{s.reference.document_id}}@{{s.reference.version}} · {{s.reference.text_sha256}}</small></details></section></article>
 </section>
</template>
<style scoped>
.requirements{display:grid;gap:14px;padding:18px;background:var(--v6-surface,#fff);border-radius:14px}.heading,.doc{display:flex;align-items:center;justify-content:space-between;gap:12px}.heading h3,.heading h4{margin:0 0 4px}.heading p,.muted,small{font-size:13px;opacity:.75;display:block;margin:4px 0}.upload{display:flex;gap:12px;align-items:end;flex-wrap:wrap}.upload label{flex:1;min-width:220px;font-size:14px;font-weight:500}.upload input{display:block;margin:8px 0;max-width:100%}.documents{display:grid;gap:8px}.doc,.original,.segment{padding:12px;border:1px solid rgba(110,120,140,.18);border-radius:9px}.segment{margin-top:10px}.segment p{white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0}.hash{overflow-wrap:anywhere}.notice,.error{border-radius:8px;padding:8px 12px;background:rgba(71,153,97,.1)}.error{background:rgba(215,80,80,.1);color:#c33}.v6-primary{white-space:nowrap}
</style>