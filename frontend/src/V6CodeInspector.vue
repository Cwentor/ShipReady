<script setup lang="ts">
import {computed, nextTick, ref, watch} from 'vue'
import V6Diff from './V6Diff.vue'
type Line={line:number;text:string}
type Detail={ref_id:string;revision:string;path:string;symbol?:string;start_line:number;end_line:number;snippet_hash:string;source_file_sha256?:string;snippet?:string;lines:Line[]}
type Context={ref_id:string;path:string;revision:string;source_file_sha256:string;lines:Line[]}
type Suggestion={before:string;after:string;label?:string}
const props=withDefaults(defineProps<{detail?:Detail;context?:Context;scopeKey:string;highlightLines?:number[];candidate?:boolean;suggestion?:Suggestion;loading?:boolean;error?:string}>(),{candidate:true,highlightLines:()=>[],loading:false,error:''})
const emit=defineEmits<{
 'open-source':[refId:string];'line-selected':[line:number];'request-context':[data:{ref_id:string;path:string;start_line:number;end_line:number}];
 'analyze-impact':[data:{ref_id:string;path:string;start_line:number;end_line:number;snippet_hash:string;before:string;after:string}]
}>()
const tabs=ref<Detail[]>([]),active=ref(''),context=ref<Context>(),search=ref(''),matchIndex=ref(0),selectedStart=ref(0),selectedEnd=ref(0)
const editing=ref(false),after=ref(''),feedback=ref(''),submitting=ref(false),wide=ref(false),container=ref<HTMLElement>()
const hex=/^[a-f0-9]{64}$/
const coherent=(d:Detail|undefined):d is Detail=>!!d&&typeof d.path==='string'&&typeof d.ref_id==='string'&&typeof d.revision==='string'&&hex.test(d.snippet_hash)&&
 Number.isInteger(d.start_line)&&Number.isInteger(d.end_line)&&d.start_line>0&&d.end_line>=d.start_line&&Array.isArray(d.lines)&&d.lines.length===d.end_line-d.start_line+1&&d.lines.length<=2000&&
 d.lines.every((v,i)=>v.line===d.start_line+i&&typeof v.text==='string')&&(d.snippet===undefined||d.snippet===d.lines.map(v=>v.text).join('\n'))
const current=computed(()=>tabs.value.find(t=>t.ref_id===active.value))
const visible=computed(()=>context.value?.lines??current.value?.lines??[])
function resetEdit(){editing.value=false;after.value='';feedback.value='';submitting.value=false;search.value='';matchIndex.value=0;context.value=undefined}
function clear(){tabs.value=[];active.value='';selectedStart.value=0;selectedEnd.value=0;resetEdit()}
function accept(d:Detail|undefined){
 if(!coherent(d)){active.value='';resetEdit();return}
 const copy={...d,lines:d.lines.map(l=>({...l}))}
 tabs.value=[...tabs.value.filter(t=>t.ref_id!==d.ref_id),copy].slice(-8)
 active.value=d.ref_id;resetEdit()
 selectedStart.value=d.start_line;selectedEnd.value=d.start_line
 const h=props.highlightLines.find(n=>n>=d.start_line&&n<=d.end_line)
 if(h!==undefined)selectedStart.value=selectedEnd.value=h
 scrollTo(selectedStart.value)
}
// Never accept unchanged, old detail on a new scope. A fresh detail in the
// same update is still validated by the parent API scope.
watch(()=>[props.scopeKey,props.detail] as const,([key,d],old)=>{
 if(old&&key!==old[0]){clear();if(d===old[1])return}
 if(!old||old[1]!==d||key!==old[0])accept(d)
},{immediate:true,flush:'pre'})
watch(()=>props.context,c=>{
 context.value=undefined
 const d=current.value
 if(!c||!d||c.ref_id!==d.ref_id||c.path!==d.path||c.revision!==d.revision||!hex.test(c.source_file_sha256)||
   d.source_file_sha256&&d.source_file_sha256!==c.source_file_sha256||!Array.isArray(c.lines)||!c.lines.length||c.lines.length>2000) return
 if(!c.lines.every((l,i)=>Number.isInteger(l.line)&&l.line===c.lines[0].line+i&&typeof l.text==='string')||
   !d.lines.every(l=>c.lines.some(q=>q.line===l.line&&q.text===l.text)))return
 context.value={...c,lines:c.lines.map(l=>({...l}))}
})
const matches=computed(()=>search.value.trim()?visible.value.filter(l=>l.text.toLocaleLowerCase().includes(search.value.toLocaleLowerCase())).map(l=>l.line):[])
watch(search,()=>{matchIndex.value=0;if(matches.value[0])scrollTo(matches.value[0])})
async function scrollTo(n:number){await nextTick();container.value?.querySelector('[data-source-line="'+n+'"]')?.scrollIntoView({block:'nearest'})}
function nextMatch(delta:number){if(!matches.value.length)return;matchIndex.value=(matchIndex.value+delta+matches.value.length)%matches.value.length;scrollTo(matches.value[matchIndex.value])}
function select(n:number,event?:MouseEvent){
 const d=current.value;if(!d||n<d.start_line||n>d.end_line){feedback.value='此行为上下文，打开对应函数后才能分析修改。';return}
 if(event?.shiftKey){selectedEnd.value=n}else selectedStart.value=selectedEnd.value=n
 editing.value=false;feedback.value='';emit('line-selected',n)
}
const bounds=computed(()=>[Math.min(selectedStart.value,selectedEnd.value),Math.max(selectedStart.value,selectedEnd.value)] as const)
const before=computed(()=>current.value?.lines.filter(l=>l.line>=bounds.value[0]&&l.line<=bounds.value[1]).map(l=>l.text).join('\n')??'')
function selectTab(id:string){
 if(active.value===id)return
 const d=tabs.value.find(t=>t.ref_id===id);if(!d)return
 active.value=id;resetEdit();selectedStart.value=selectedEnd.value=d.start_line;emit('open-source',id);scrollTo(d.start_line)
}
function closeTab(id:string){tabs.value=tabs.value.filter(t=>t.ref_id!==id);if(active.value===id){active.value='';resetEdit();if(tabs.value.length)selectTab(tabs.value[tabs.value.length-1].ref_id)}}
function contextRequest(){
 const d=current.value;if(!d)return
 const lines=context.value?.lines
 const start=Math.max(1,(lines?.[0]?.line??d.start_line)-25),end=(lines?.at(-1)?.line??d.end_line)+25
 emit('request-context',{ref_id:d.ref_id,path:d.path,start_line:start,end_line:end})
}
const acceptedSuggestion=ref<Suggestion>()
watch(()=>[props.scopeKey,props.suggestion] as const,([key,s],old)=>{
 acceptedSuggestion.value=old&&key!==old[0]&&s===old[1]?undefined:s
},{immediate:true,flush:'pre'})
const validSuggestion=computed(()=>{
 const d=current.value,s=acceptedSuggestion.value
 if(!d||d.ref_id!==props.detail?.ref_id||!s||!s.before||s.before===s.after||s.before.length+s.after.length>64000)return null
 const parts=s.before.split('\n'),hits=d.lines.filter((_,i)=>d.lines.slice(i,i+parts.length).map(l=>l.text).join('\n')===s.before)
 if(hits.length!==1)return null
 return {...s,startLine:hits[0].line}
})
function beginEdit(){
 if(!before.value||bounds.value[1]-bounds.value[0]+1>300){feedback.value='先点击代码行号，选择需要修改的代码（最多300行）。';return}
 after.value=before.value;editing.value=true;feedback.value=''
}
async function copySuggestion(){
 const s=validSuggestion.value;if(!s)return
 try{await navigator.clipboard.writeText(s.after);feedback.value='建议已复制，项目未修改。'}catch{feedback.value='当前浏览器无法访问剪贴板，请在差异中选中并复制。'}
}
async function analyze(){
 const d=current.value,start=bounds.value[0],end=bounds.value[1],original=before.value,replacement=after.value,key=props.scopeKey
 if(!d||!original||original===replacement||replacement.length>32000||replacement.includes('\r')||!crypto.subtle){feedback.value='请输入有限且有实际变化的修改片段；当前环境需支持安全摘要。';return}
 submitting.value=true
 try{
  const data=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(original))
  if(props.scopeKey!==key||current.value?.ref_id!==d.ref_id||before.value!==original||after.value!==replacement)return
  const hash=Array.from(new Uint8Array(data),b=>b.toString(16).padStart(2,'0')).join('')
  emit('analyze-impact',{ref_id:d.ref_id,path:d.path,start_line:start,end_line:end,snippet_hash:hash,before:original,after:replacement})
  feedback.value='已提交只读影响分析，请查看影响标签页。'
 }catch{feedback.value='无法计算原代码摘要，请重新打开源码。'}finally{if(props.scopeKey===key)submitting.value=false}
}
type Token={text:string;kind:string}
function tokenize(text:string):Token[]{
 const regex=/(\/\/.*|#.*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`|\b(?:const|let|var|function|async|await|return|if|else|for|while|try|catch|throw|class|import|export|from|def|elif|except|with|lambda|new|switch|case|public|private|interface|type|true|false|null|undefined|None|True|False)\b|\b\d+(?:\.\d+)?\b)/g
 if(text.length>4000)return[{text,kind:''}]
 const out:Token[]=[];let last=0
 for(const m of text.matchAll(regex)){const i=m.index??0;if(i>last)out.push({text:text.slice(last,i),kind:''});const v=m[0]
  out.push({text:v,kind:v.startsWith('//')||v.startsWith('#')?'comment':/^[`"' ]/.test(v)?'string':/^\d/.test(v)?'number':'keyword'});last=i+v.length}
 if(last<text.length||!out.length)out.push({text:text.slice(last)||' ',kind:''})
 return out
}
const highlighted=computed(()=>new Set(props.highlightLines))
</script>
<template>
 <section :class="['sr6-inspector',{'sr6-inspector-wide':wide}]" aria-label="只读源码工作区" data-testid="v6-code-inspector">
  <div v-if="tabs.length" class="sr6-editor-tabs" role="tablist" aria-label="已打开源码">
   <div v-for="t in tabs" :key="t.ref_id" :class="['sr6-editor-tab',{'is-current':active===t.ref_id}]">
    <button type="button" role="tab" :aria-selected="active===t.ref_id" :title="t.path+' · '+(t.symbol||'')" @click="selectTab(t.ref_id)">{{t.path.split('/').at(-1)}} <small>{{t.symbol}}</small></button>
    <button type="button" :aria-label="'关闭 '+t.path" class="sr6-icon" @click="closeTab(t.ref_id)">×</button>
   </div>
  </div>
  <p v-if="loading" class="sr6-code-hint">正在读取已选源码…</p><p v-if="error" role="alert" class="sr6-code-hint">{{error}}</p>
  <template v-if="current&&!loading&&!error">
   <div class="sr6-readable-note"><strong>{{candidate?'先看这里：可能的问题代码':'这里是本次找到的源码位置'}}</strong><span>{{candidate?'黄色标记是排查线索，还不能确定是故障原因。':'源码已经核对，但不能据此认定它造成了运行异常。'}}</span></div>
   <div class="sr6-code-toolbar">
    <span class="sr6-breadcrumb" :title="current.path">{{current.path.split('/').join('  /  ')}} <span v-if="current.symbol"> / {{current.symbol}}</span></span>
    <button type="button" @click="contextRequest" aria-label="展开上下文">查看周围代码</button><button type="button" @click="wide=!wide" :aria-pressed="wide">{{wide?'退出放大':'放大源码'}}</button>
   </div>
   <div class="sr6-code-search"><input v-model="search" placeholder="搜索当前源码" aria-label="搜索当前源码" @keydown.enter.prevent="nextMatch(1)"><span>{{search?matches.length+' 处':''}}</span><button type="button" aria-label="上一个匹配" @click="nextMatch(-1)">↑</button><button type="button" aria-label="下一个匹配" @click="nextMatch(1)">↓</button></div>
   <div ref="container" class="sr6-editor-lines" role="region" aria-label="已核验原始源码，只读" tabindex="0">
    <div v-for="l in visible" :key="l.line" :data-source-line="l.line" :class="['sr6-source-line',{'sr6-source-candidate':highlighted.has(l.line),'sr6-source-selected':l.line>=bounds[0]&&l.line<=bounds[1],'sr6-source-match':matches.includes(l.line)}]">
     <button class="sr6-source-number" type="button" :aria-label="'选择第'+l.line+'行（Shift扩展）'" @click="select(l.line,$event)">{{l.line}}</button><code><span v-for="(token,i) in tokenize(l.text)" :key="i" :class="'sr6-token-'+token.kind">{{token.text}}</span></code>
    </div>
   </div>
   <div class="sr6-code-footer"><span>{{candidate?'可疑位置 · 尚非已确认故障行':'源码位置 · 不证明运行归因'}}<br>已选第 {{bounds[0]}}{{bounds[1]>bounds[0]?'–'+bounds[1]:''}} 行</span><button type="button" @click="beginEdit">分析修改影响</button></div>
   <details class="sr6-code-tech"><summary>高级：源码版本与校验信息</summary><div>版本：{{current.revision}} · 源片段 SHA256：{{current.snippet_hash}}</div><div v-if="current.source_file_sha256||context">文件 SHA256：{{current.source_file_sha256||context?.source_file_sha256}}</div></details>
   <template v-if="validSuggestion"><div class="sr6-readable-note"><strong>建议怎么改</strong><span>下面的原代码在当前文件中已准确匹配。建议仍需人工检查，复制不会修改项目。</span></div><V6Diff :before="validSuggestion.before" :after="validSuggestion.after" :label="validSuggestion.label||'建议修改'" :start-line="validSuggestion.startLine"/><button type="button" class="sr6-copy" @click="copySuggestion">复制建议</button></template>
   <div v-if="editing" class="sr6-edit"><label for="sr6-plan">输入你准备修改的代码（不会改变源文件）</label><p class="sr6-code-hint">点击行号选择代码，按住 Shift 可选择多行。先对照下方修改前后，再查看可能影响；如果无法定位到唯一源码位置，请缩小范围。</p><textarea id="sr6-plan" v-model="after" spellcheck="false" aria-label="计划修改代码"/><V6Diff v-if="before!==after" :before="before" :after="after" :start-line="bounds[0]"/><div><button type="button" @click="editing=false">取消</button><button type="button" :disabled="submitting||after===before" class="sr6-primary" @click="analyze">分析关联影响</button></div></div>
  </template>
  <p v-else-if="!loading&&!error" class="sr6-code-hint">当前没有打开可核验的源码。先选择问题的可疑位置，再决定是否修改。</p>
  <p v-if="feedback" role="status" class="sr6-code-hint">{{feedback}}</p>
 </section>
</template>
<style src="./v6SourceTools.css"></style>
