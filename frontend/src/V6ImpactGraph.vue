<script setup lang="ts">
import {computed,ref,watch} from 'vue'
import type {ProblemImpactPath} from './v2Api'
type Location={ref_id?:string;path?:string;line?:number;symbol?:string}
type Path=ProblemImpactPath & {runtime_execution_confirmed?:boolean;candidate_only?:boolean;evidence_kind?:string;verified_impact?:boolean}
const props=withDefaults(defineProps<{paths:Path[];scopeKey:string;uncertain?:boolean}>(),{uncertain:true})
const emit=defineEmits<{'open-source':[location:Location]}>()
const mode=ref<'list'|'graph'>('list'),zoom=ref(100),expanded=ref(new Set<string>()),selected=ref(''),accepted=ref<Path[]>([]),showAllPaths=ref(false)
watch(()=>[props.scopeKey,props.paths] as const,([key,paths],old)=>{
 if(!old||old[0]!==key){accepted.value=[];expanded.value=new Set();selected.value='';zoom.value=100;mode.value='list';showAllPaths.value=false}
 if(old&&key!==old[0]&&paths===old[1])return
 accepted.value=Array.isArray(paths)?paths.filter(p=>p&&typeof p.id==='string').slice(0,80):[]
},{immediate:true,flush:'pre'})
const rows=computed(()=>accepted.value)
const hiddenCount=computed(()=>Math.max(0,props.paths.length-rows.value.length))
const visibleRows=computed(()=>mode.value==='graph'||showAllPaths.value?rows.value:rows.value.slice(0,4))
const caseCount=computed(()=>new Set(rows.value.flatMap(p=>Object.entries(p.regression_case_versions||{}).filter(([id,v])=>!!id&&Number.isInteger(v)&&v>0).map(([id,v])=>id+':'+v))).size)
const labels:Record<string,string>={verified:'已有实测影响证据',direct:'源码显示直接相关',indirect:'源码显示间接相关',hypothesis:'可能有关 · 待验证的推测',unknown:'暂时无法判断'}
function level(p:Path){
 if(!props.uncertain&&p.runtime_execution_confirmed===true&&p.verified_impact===true&&p.candidate_only===false&&p.evidence_kind==='VERIFIED_RUNTIME_IMPACT')return 'verified'
 if(p.relation?.kind==='unknown'||p.relation?.relationship==='unknown'||p.behavior?.kind==='unknown')return 'unknown'
 if(p.confidence==='direct_static_candidate')return 'direct'
 if(p.confidence==='indirect_static_candidate')return 'indirect'
 if(p.confidence?.includes('ambiguous')||p.confidence?.includes('hypothesis')||p.evidence_kind==='STATIC_HYPOTHESIS')return 'hypothesis'
 return 'unknown'
}
const counts=computed(()=>Object.fromEntries(Object.keys(labels).map(k=>[k,rows.value.filter(p=>level(p)===k).length])))
function behaviorName(p:Path){
 const name=p.behavior?.target_id||''
 if(!name)return '尚未定位具体功能'
 const action=/^action:(click|fill|select|change|submit|open|reload):(.+)$/.exec(name)
 if(action){const verbs:Record<string,string>={click:'点击',fill:'填写',select:'选择',change:'更改',submit:'提交',open:'打开',reload:'刷新'};return '页面'+verbs[action[1]]+'：'+action[2]}
 if(/^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[ :]/i.test(name)||name.startsWith('api:'))return '接口：'+name.replace(/^api:/,'')
 return name
}
const kinds:Record<string,string>={configuration_read_candidate:'配置读取',state_field_use_candidate:'共享字段使用',state_field_read_after_write_candidate:'共享状态读写',database_field_read_after_write_candidate:'数据库字段读写',http_contract_candidate:'接口契约',feature_binding_candidate:'功能绑定',template_state_read_candidate:'页面状态读取',static_identity_capture:'身份字段捕获',static_await_argument:'请求参数',static_shared_state_write:'共享状态赋值',unknown:'未知关系'}
type Node={id:string;label:string;sub:string;location?:Location}
const validLocation=(v:unknown):Location|undefined=>{
 if(!v||typeof v!=='object')return
 const q=v as Location
 if(typeof q.path!=='string'||!q.path||typeof q.line!=='number'||!Number.isInteger(q.line)||q.line<1)return
 return {path:q.path,line:q.line,symbol:q.symbol,ref_id:q.ref_id}
}
function nodes(p:Path):Node[]{
 const changed=p.changed_object||{},list:Node[]=[{id:p.id+':start',label:changed.name||changed.symbol||'计划修改',sub:changed.kind||'变更对象',location:validLocation(changed)}]
 for(const [i,s] of (p.relation?.steps||[]).slice(0,10).entries()){
  const loc=validLocation(s.usage)||validLocation(s.to)||validLocation(s.from)
  list.push({id:p.id+':'+i,label:loc?.symbol||kinds[s.kind||'']||s.kind||'静态关系',sub:loc?.path?loc.path+':'+loc.line:kinds[s.kind||'']||s.kind||'',location:loc})
 }
 list.push({id:p.id+':end',label:behaviorName(p),sub:'可能关联功能',location:validLocation(p.usage)})
 return list
}
function toggle(id:string){const s=new Set(expanded.value);s.has(id)?s.delete(id):s.add(id);expanded.value=s}
function open(n:Node){selected.value=n.id;if(n.location)emit('open-source',n.location)}
function openLocation(v:unknown){const loc=validLocation(v);if(loc)emit('open-source',loc)}
function setZoom(n:number){zoom.value=Math.max(70,Math.min(140,n))}
</script>
<template>
 <section class="sr6-impact" aria-label="修改影响分析" data-testid="v6-impact-graph">
  <div class="sr6-readable-note"><strong>这段代码可能影响什么</strong><span v-if="rows.length">找到 {{rows.length}} 条关联线索。{{caseCount?'建议在修改副本后先验证 '+caseCount+' 个已记录的关联用例。':'没有明确关联的已批准用例，请先检查下列功能并安排复测。'}}</span><span v-else>目前没有找到可核对的关联，不能认为其他功能一定不受影响。</span></div>
  <header class="sr6-impact-toolbar">
   <div role="group" aria-label="影响显示模式" class="sr6-segment"><button type="button" :aria-pressed="mode==='list'" @click="mode='list'">列表</button><button type="button" :aria-pressed="mode==='graph'" @click="mode='graph'">关系图</button></div>
   <div v-if="mode==='graph'" class="sr6-zoom"><button type="button" aria-label="缩小关系图" @click="setZoom(zoom-10)">−</button><button type="button" aria-label="重置缩放" @click="setZoom(100)">{{zoom}}%</button><button type="button" aria-label="放大关系图" @click="setZoom(zoom+10)">+</button></div>
  </header>
  <div class="sr6-impact-quick"><span v-if="counts.verified">实测影响 {{counts.verified}}</span><span>源码直接相关 {{counts.direct||0}}</span><span>可能或间接相关 {{(counts.indirect||0)+(counts.hypothesis||0)}}</span><span>未知 {{counts.unknown||0}}</span></div>
  <details class="sr6-impact-technical"><summary>高级：关联依据的分类</summary><div class="sr6-impact-legend"><span v-for="(label,key) in labels" :key="key" :class="'sr6-impact-'+key"><i aria-hidden="true"/>{{label}} <b>{{counts[key]||0}}</b></span></div></details>
  <p class="sr6-code-hint" v-if="!rows.length">尚无可核验的关联路径，不代表其他功能不受影响。</p>
  <div v-if="mode==='list'" class="sr6-impact-list">
   <article v-for="p in visibleRows" :key="p.id" class="sr6-impact-item">
    <button class="sr6-impact-summary" type="button" :aria-expanded="expanded.has(p.id)" @click="toggle(p.id)"><span :class="'sr6-impact-dot sr6-impact-'+level(p)" aria-hidden="true"/><span><b>{{p.changed_object?.name||p.changed_object?.symbol||'候选改动'}}</b> → {{behaviorName(p)}}<small>{{labels[level(p)]}} · {{Object.keys(p.regression_case_versions||{}).length?Object.keys(p.regression_case_versions||{}).length+' 个关联用例':'暂无关联用例'}}</small></span><span aria-hidden="true">{{expanded.has(p.id)?'⌄':'›'}}</span></button>
    <div v-if="expanded.has(p.id)" class="sr6-impact-detail"><p><strong>为什么可能有关：</strong>{{p.behavior?.description||'尚缺少实际运行证据。'}}</p><p><strong>怎么验证：</strong>在独立副本修改后，从这个功能的入口重新执行，核对修改前后的实际结果。</p><details class="sr6-impact-technical"><summary>查看源码使用点与用例记录</summary><div v-for="(s,i) in p.relation?.steps||[]" :key="s.edge_id||i" class="sr6-usage"><span>{{kinds[s.kind||'']||s.kind}}</span><button v-if="validLocation(s.usage)" type="button" @click="openLocation(s.usage)">{{s.usage?.path}}:{{s.usage?.line}} · {{s.usage?.symbol}}</button></div><button v-if="validLocation(p.usage)" type="button" @click="openLocation(p.usage)">跳转源码 {{p.usage?.path}}:{{p.usage?.line}}</button><p v-if="p.unknown_reason" class="sr6-muted">{{p.unknown_reason}}</p><p>关联测试：{{Object.entries(p.regression_case_versions||{}).map(([id,v])=>id+' v'+v).join('、')||'暂无已批准用例'}}</p></details></div>
   </article>
  </div>
  <button v-if="mode==='list'&&rows.length>4" type="button" class="sr6-impact-more" @click="showAllPaths=!showAllPaths">{{showAllPaths?'收起其他关联':'查看全部 '+rows.length+' 条关联'}}</button>
  <div v-if="mode==='graph'" class="sr6-graph-scroll" tabindex="0" aria-label="静态影响关系图，可横向滚动">
   <div class="sr6-graph" :style="{'--sr6-zoom':zoom/100}">
    <article v-for="p in rows" :key="p.id" :class="['sr6-graph-path','sr6-impact-'+level(p)]">
     <button type="button" class="sr6-graph-title" :aria-label="(level(p)==='direct'?'直接静态依赖：':labels[level(p)])+behaviorName(p)" :aria-expanded="expanded.has(p.id)" @click="toggle(p.id)">{{labels[level(p)]}} · {{behaviorName(p)}} {{expanded.has(p.id)?'⌄':'›'}}</button>
     <div class="sr6-graph-chain"><template v-for="(n,i) in (expanded.has(p.id)?nodes(p):[nodes(p)[0],nodes(p).at(-1)!])" :key="n.id"><span v-if="i" class="sr6-graph-edge" aria-hidden="true">→</span><button type="button" :class="['sr6-graph-node',{'is-selected':selected===n.id}]" :title="n.sub" @click="open(n)"><strong>{{n.label}}</strong><small>{{n.sub}}</small><small v-if="n.location">打开使用点 ↗</small></button></template></div>
     <p v-if="expanded.has(p.id)" class="sr6-graph-meta">{{p.behavior?.description}} {{p.unknown_reason}}</p>
    </article>
   </div>
  </div>
  <p v-if="hiddenCount" class="sr6-code-hint">另有 {{hiddenCount}} 条路径未展开。</p>
  <footer>源码关联只是提示，不代表这些功能已经出错。只有独立复测才能确认影响。</footer>
 </section>
</template>
<style src="./v6SourceTools.css"></style>
