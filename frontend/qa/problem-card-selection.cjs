// Run from frontend with Node and installed frontend dependencies. No network.
const fs=require('node:fs'),assert=require('node:assert/strict')
const vue=require('vue'),sfc=require('@vue/compiler-sfc'),ts=require('typescript')
const {renderToString}=require('vue/server-renderer')
const filename=process.argv[2]||'src/V2ProblemCards.vue'
const {descriptor,errors}=sfc.parse(fs.readFileSync(filename,'utf8'),{filename})
assert.equal(errors.length,0)
const script=sfc.compileScript(descriptor,{id:'unit'})
const template=sfc.compileTemplate({filename,id:'unit',source:descriptor.template.content,
 ssr:true,ssrCssVars:[],compilerOptions:{bindingMetadata:script.bindings}})
assert.deepEqual(template.errors,[])
const run={run_id:'B',revision:'rB',project_id:'proj',status:'FAIL'}
const props=vue.reactive({run,runs:[run,...['C','D'].map(id=>({...run,run_id:id,revision:'r'+id}))]})
const pending=[]
const api={read:url=>new Promise((ok,fail)=>pending.push({ok,fail,url})),short:x=>x,showValue:String,active:()=>false,
 errorText:e=>e.message,query:p=>'?'+new URLSearchParams(p),v2Run:id=>id,tone:()=>''}
function compile(src){
 const code=ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
 const out={}
 new Function('require','exports',code)(id=>id==='./v2Api'?api:['./V6Judgment.vue','./V6FeatureTree.vue','./V6EvidenceViewer.vue','./V6CodeInspector.vue','./V6Diff.vue','./V6ImpactGraph.vue'].includes(id)?{default:vue.defineComponent({render:()=>null})}:require(id),out)
 return out
}
const component=compile(script.content).default
const renderer=compile(template.code).ssrRender
let state
const host=vue.createRenderer({createComment:()=>({}),insert(){},remove(){},parentNode(){},nextSibling(){}})
const app=host.createApp({setup(){
 state=component.setup(props,{expose(){},emit(){}})
 return ()=>null
}})
function response(id,rev='r'+id){
 const row={...run,problem_id:'one',case_id:'c',case_version:1,expected:1,actual:0,
 status_group:'OBSERVED',limitations:[],source_candidates:[],inferences:[],suggestions:[],evidence:[],
 regression:{precise_case_versions:{},expanded_case_versions:{}},impact_paths:[],unverified_dimensions:[],
 retest:id?{status:'VERIFIED_ISOLATED_COMPARISON',run_id:id,revision:rev,case_results:[
 {case_id:'visible-'+id,classification:'FAIL_TO_PASS'}]}:{status:'NOT_RUN'}}
 return {...run,analysis_loaded:true,cards:[row],counts:{},limitations:[]}
}
const html=()=>renderToString(vue.h({setup:()=>state,ssrRender:renderer,props:component.props},props))
async function main(){
 app.mount({})
 pending.shift().ok(response(''))
 await new Promise(resolve=>setImmediate(resolve))
 state.opened.value='one'
 const choose=id=>{state.baseline.value=id}
 async function load(id,rev){const promise=state.load(true);const p=pending.shift()
  assert(p.url.includes('retest_run_id='+id));p.ok(response(id,rev));await promise}
 choose('C');await load('C')
 assert.match(await html(),/visible-C/)
 choose('D')
 if(process.argv.includes('--original')){
  assert.match(await html(),/visible-C/);console.log('Reproduced: D selected while C results are visible');return
 }
 assert.doesNotMatch(await html(),/visible-C/)
 const slow=state.load(true),late=pending.shift()
 choose('C');choose('D')
 late.ok(response('D'));await slow
 assert.doesNotMatch(await html(),/visible-D/)
 await load('D','wrong');assert.doesNotMatch(await html(),/visible-D/)
 const wrong=state.load(true);pending.shift().ok(response('C'));await wrong
 assert.doesNotMatch(await html(),/visible-C/)
 await load('D');assert.match(await html(),/visible-D/)
 const retry=state.load(true);pending.shift().fail(Error('test failure'));await retry
 assert.doesNotMatch(await html(),/visible-D/)
 const unrelated=state.load(true);pending.shift().ok({...response('D'),run_id:'different'});await unrelated
 assert.doesNotMatch(await html(),/visible-D/)
 choose('');assert.doesNotMatch(await html(),/visible-[CD]/)
 console.log('9/9 selection assertions passed (Vue compiled SFC, simulated reads).')
}
main().catch(e=>{console.error(e.stack.slice(0,500));process.exitCode=1}).finally(()=>app.unmount())
