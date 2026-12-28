// Compiled real Vue SFC, controlled local read promises only.
// No model calls, network, target action or source execution.
const fs=require('node:fs'),assert=require('node:assert/strict')
const vue=require('vue'),sfc=require('@vue/compiler-sfc'),ts=require('typescript')
const {renderToString}=require('vue/server-renderer')
const filename=process.argv[2]||'src/V2ProblemCards.vue'
const {descriptor,errors}=sfc.parse(fs.readFileSync(filename,'utf8'),{filename})
assert.deepEqual(errors,[])
const script=sfc.compileScript(descriptor,{id:'scope-proof'})
const template=sfc.compileTemplate({filename,id:'scope-proof',source:descriptor.template.content,
  ssr:true,ssrCssVars:[],compilerOptions:{bindingMetadata:script.bindings}})
assert.deepEqual(template.errors,[])
const B={run_id:'B',revision:'rB',project_id:'proj',status:'FAIL'}
const C={...B,run_id:'C',revision:'rC',status:'PASS'}
const D={...B,run_id:'D',revision:'rD',status:'FAIL'}
const props=vue.reactive({run:B,runs:[B,C,D,{...D,run_id:'foreign',project_id:'other'},{...D,run_id:'active',status:'RUNNING'}]})
const pending=[],checks=[]
const api={read:url=>new Promise((ok,fail)=>pending.push({ok,fail,url})),short:x=>x,showValue:v=>typeof v==='string'?v:JSON.stringify(v),
  active:s=>['QUEUED','RUNNING'].includes(s),errorText:e=>e.message,query:p=>'?'+new URLSearchParams(p),v2Run:id=>id,tone:()=>'',evidenceUrl:()=>''}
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
const app=host.createApp({setup(){state=component.setup(props,{expose(){},emit(){}});return()=>null}})
const ref={ref_id:'ref-1',path:'public.py',symbol:'compute',start_line:4,end_line:5,snippet_hash:'a'.repeat(64),candidate_only:true,source_binding:'verified',reason:'Independent source candidate',basis:'static'}
const advice={kind:'VALIDATED_MODEL_ADVICE',job_id:'public-job',source_ref_id:ref.ref_id,change:'SAVED-MODEL-ADVICE',before:'public-before',after:'public-after',side_effects:['RISK-ONE','RISK-TWO'],evidence_ids:['public-evidence']}
const noRetest={status:'NOT_RUN',run_id:null,revision:null,patch_bound:false,case_results:[]}
function behavior(target,orig=B){return {status:'VERIFIED_BEHAVIOR_COMPARISON',baseline_run_id:orig.run_id,baseline_revision:orig.revision,
 current_run_id:target.run_id,current_revision:target.revision,case_version:1,assertion_id:'a',
 baseline_status:'FAIL',current_status:'PASS',expected:1,baseline_actual:0,current_actual:1,limitation:'Independent observed comparison only'}}
function retest(id,revision='r'+id){return {status:'VERIFIED_ISOLATED_COMPARISON',run_id:id,revision,patch_bound:false,case_results:[
 {case_id:'visible-'+id,purpose:'original_failure',classification:'FAIL_TO_PASS',independent_rule_reverified:true}]}}
function response({orig=B,comparison=noRetest,observed=null,cardOverrides={},outerOverrides={}}={}){
 const row={...orig,problem_id:'one',case_id:'c',case_version:1,assertion_id:'a',title:'PUBLIC-ORIGINAL',expected:1,actual:0,
 status_group:'OBSERVED',limitations:[],source_candidates:[ref],inferences:[],suggestions:[advice],evidence:[],
 regression:{precise_case_versions:{},expanded_case_versions:{},auto_execute:false},impact_paths:[],unverified_dimensions:[],
 retest:comparison,observed_comparison:observed,...cardOverrides}
 return {...orig,analysis_loaded:true,cards:[row],counts:{},limitations:[],...outerOverrides}
}
const html=()=>renderToString(vue.h({setup:()=>state,ssrRender:renderer,props:component.props},props))
async function check(label,fn){
 try{await fn();checks.push({label,passed:true})}
 catch(e){checks.push({label,passed:false,message:e.message.slice(0,180)})}
}
const tick=()=>new Promise(resolve=>setImmediate(resolve))
const choose=id=>{state.baseline.value=id}
function dispatch(){
 const promise=state.load(true),req=pending.shift();assert(req,'missing synthetic read')
 return {promise,req}
}
async function send(target,options={}){
 choose(target.run_id)
 const {promise,req}=dispatch();assert(req.url.includes('retest_run_id='+target.run_id),req.url)
 req.ok(response(options));await promise;await tick()
}
async function main(){
 app.mount({});pending.shift().ok(response());await tick();state.opened.value='one';await tick()
 await check('valid C retest and saved validated model advice',async()=>{
  await send(C,{comparison:retest('C')})
  const h=await html();assert.match(h,/visible-C/);assert.match(h,/SAVED-MODEL-ADVICE/);assert.match(h,/RISK-ONE · RISK-TWO/)
 })
 await check('C→D selection hides old C but preserves original-run saved model advice',async()=>{
  choose('D');const h=await html();assert.doesNotMatch(h,/visible-C/);assert.match(h,/SAVED-MODEL-ADVICE/)
 })
 await check('C→D→C delayed prior request is invalidated, new C verifies',async()=>{
  choose('C');const {promise,req}=dispatch();choose('D');choose('C')
  req.ok(response({comparison:retest('C')}));await promise;assert.doesNotMatch(await html(),/visible-C/)
  await send(C,{comparison:retest('C')});assert.match(await html(),/visible-C/)
 })
 await check('request failure hides previously verified rows, keeps same-run advice',async()=>{
  const {promise,req}=dispatch();req.fail(Error('SIMULATED-FAILED-C'));await promise
  const h=await html();assert.doesNotMatch(h,/visible-C/);assert.match(h,/SIMULATED-FAILED-C/);assert.match(h,/SAVED-MODEL-ADVICE/)
 })
 await check('cancel selection while D pending drops response',async()=>{
  choose('D');const {promise,req}=dispatch();choose('');req.ok(response({comparison:retest('D')}));await promise
  assert.doesNotMatch(await html(),/visible-[CD]/)
 })
 await check('wrong selected run id or revision cannot display passing rows',async()=>{
  await send(D,{comparison:retest('C')});assert.doesNotMatch(await html(),/visible-C/)
  await send(D,{comparison:retest('D','foreign-revision')});assert.doesNotMatch(await html(),/visible-D/)
 })
 await check('NOT_RUN without selected scope cannot display stale case rows or proof details',async()=>{
  await send(D,{comparison:{...noRetest,case_results:retest('C').case_results}})
  const h=await html();assert.doesNotMatch(h,/visible-C|失败 → 通过/);assert.match(h,/尚未执行复测|没有匹配/)
 })
 await check('UNVERIFIED bound result cannot display passing rows or proof details',async()=>{
  await send(D,{comparison:{...retest('D'),status:'UNVERIFIED'}})
  const h=await html();assert.doesNotMatch(h,/visible-D|失败 → 通过/);assert.match(h,/未核验|未能核验|没有匹配|UNVERIFIED/)
 })
 await check('unknown status cannot display passing rows',async()=>{
  await send(D,{comparison:{...retest('D'),status:'UNKNOWN-STATUS'}})
  assert.doesNotMatch(await html(),/visible-D|失败 → 通过/)
 })
 await check('verified envelope with unverified case row does not show passing classification',async()=>{
  await send(D,{comparison:{...retest('D'),case_results:[{case_id:'visible-D',classification:'FAIL_TO_PASS',independent_rule_reverified:false}]}})
  const h=await html();assert.match(h,/规则或证据未完整复核/);assert.doesNotMatch(h,/失败 → 通过|FAIL_TO_PASS/)
 })
 await check('patch binding is only displayed for the original card validated suggestion',async()=>{
  await send(C,{comparison:{...retest('C'),patch_bound:true,patch_reference:{job_id:'public-job',source_ref_id:ref.ref_id}}})
  assert.match(await html(),/副本字节与本问题已保存建议一致/)
  await send(C,{comparison:{...retest('C'),patch_bound:true,patch_reference:{job_id:'other-job',source_ref_id:ref.ref_id}}})
  const h=await html();assert.doesNotMatch(h,/副本字节与本问题已保存建议一致/);assert.match(h,/SAVED-MODEL-ADVICE/)
 })
 await check('valid observed comparison displays distinct verified behavior only',async()=>{
  await send(D,{observed:behavior(D)})
  const h=await html();assert.match(h,/已核验的实际行为对照/);assert.doesNotMatch(h,/visible-[CD]/)
 })
 await check('legitimate dual comparison shows observed fixed assertion without a formal pass',async()=>{
  const weak={...retest('C'),case_results:[{case_id:'visible-C',purpose:'original_failure',classification:'FAIL_TO_PASS',independent_rule_reverified:false}]}
  await send(C,{comparison:weak,observed:behavior(C)})
  const h=await html()
  assert.match(h,/隔离副本版本对照已核验/)
  assert.match(h,/规则或证据未完整复核/)
  assert.match(h,/已核验的实际行为对照/)
  assert.match(h,/固定断言.*预期.*1/)
  assert.match(h,/断言失配.*0.*断言匹配.*1/)
  assert.match(h,/不代表正式业务通过/)
  assert.doesNotMatch(h,/失败 → 通过|FAIL_TO_PASS/)
  choose('D')
  assert.doesNotMatch(await html(),/已核验的实际行为对照|visible-C/)
  choose('C')
  const {promise,req}=dispatch();choose('D');choose('C')
  req.ok(response({comparison:weak,observed:behavior(C)}));await promise
  assert.doesNotMatch(await html(),/已核验的实际行为对照|visible-C/)
  await send(C,{comparison:weak,observed:behavior(C)})
  assert.match(await html(),/已核验的实际行为对照/)
 })
 await check('observed comparison with wrong baseline, revision, case or assertion is rejected',async()=>{
  for(const bad of [{baseline_run_id:'other'},{baseline_revision:'wrong'},{case_version:2},{assertion_id:'alien'}]){
    await send(D,{observed:{...behavior(D),...bad}})
    assert.doesNotMatch(await html(),/已核验的实际行为对照/)
  }
 })
 await check('cross outer response scope denied without losing original advice',async()=>{
  await send(D,{comparison:retest('D'),outerOverrides:{project_id:'foreign'}})
  const h=await html();assert.doesNotMatch(h,/visible-D/);assert.match(h,/SAVED-MODEL-ADVICE/)
 })
 await check('cross nested card project/run/revision denied',async()=>{
  for(const bad of [{project_id:'foreign'},{run_id:'foreign'},{revision:'foreign'}]){
    await send(D,{comparison:retest('D'),cardOverrides:{...bad,title:'FOREIGN-CARD'}})
    assert.doesNotMatch(await html(),/FOREIGN-CARD|visible-D/)
  }
 })
 await check('source detail only current project, candidate and hash; valid suggestion source retained',async()=>{
  await send(C,{comparison:retest('C')});await tick()
  const card=state.data.value.cards[0]
  const p=state.readSource(card,ref.ref_id),req=pending.shift();assert(req.url.endsWith('/source/ref-1'))
  req.ok({...ref,project_id:'foreign',revision:B.revision,snippet:'FOREIGN-SOURCE',lines:[{line:4,text:'FOREIGN-SOURCE'}]});await p
  assert.doesNotMatch(await html(),/FOREIGN-SOURCE/)
  const p2=state.readSource(card,ref.ref_id);pending.shift().ok({...ref,project_id:B.project_id,revision:B.revision,
     snippet_hash:'b'.repeat(64),snippet:'WRONG-HASH',lines:[{line:4,text:'WRONG-HASH'}]});await p2
  assert.doesNotMatch(await html(),/WRONG-HASH/)
  const p3=state.readSource(card,ref.ref_id);pending.shift().ok({...ref,project_id:B.project_id,revision:B.revision,
     snippet:'PUBLIC-SOURCE',lines:[{line:4,text:'PUBLIC-SOURCE'}]});await p3
  assert.match(await html(),/PUBLIC-SOURCE/);assert.match(await html(),/SAVED-MODEL-ADVICE/)
 })
 await check('pending old retest cannot update new original scope; old error cleared for active run',async()=>{
  choose('C');const failed=dispatch();failed.req.fail(Error('OLD-SCOPE-ERROR'));await failed.promise
  // The next selected original is active; no fresh problem-card data should render.
  props.run={...B,run_id:'new-B',project_id:'other',revision:'new-r',status:'RUNNING'};await tick()
  const h=await html();assert.doesNotMatch(h,/OLD-SCOPE-ERROR|SAVED-MODEL-ADVICE|visible-[CD]/)
  props.run=B;await tick();assert(pending.length===1);pending.shift().ok(response());await tick();state.opened.value='one';await tick()
  choose('C');const old=dispatch()
  props.run={...B,run_id:'new-B2',project_id:'other',revision:'new-r2',status:'RUNNING'};await tick()
  old.req.ok(response({comparison:retest('C')}));await old.promise
  assert.doesNotMatch(await html(),/SAVED-MODEL-ADVICE|visible-C/)
 })
 console.log(JSON.stringify({checks,passed:checks.filter(x=>x.passed).length,total:checks.length},null,2))
 if(checks.some(x=>!x.passed))process.exitCode=1
}
main().catch(e=>{console.error(e.stack);process.exitCode=1}).finally(()=>app.unmount())
