/* Pure scope/byte guards, independent of DOM fixture. Browser test is separate. */
const assert=require('node:assert/strict'),fs=require('node:fs'),ts=require('typescript'),crypto=require('node:crypto')
const text=fs.readFileSync('src/v6Evidence.ts','utf8')
const out={}
new Function('require','exports',ts.transpileModule(text,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText)(n=>n==='./v2Api'?{evidenceUrl:(run,id)=>'/api/v2/runs/'+encodeURIComponent(run)+'/evidence/'+encodeURIComponent(id)}:require(n),out)
const {screenshotRefs,comparisonMatches,sensitiveCard,verifiedTimeline,verifiedReadbackCount,verifiedPng,safeEvidenceValue,verifiedObservationSummary}=out
const scope={project_id:'project_one',revision:'rev_before',run_id:'run_before'}
const alternate={...scope,revision:'rev_after',run_id:'run_after'}
const bytes=new Uint8Array([137,80,78,71,13,10,26,10,1,2,3,4])
const hash=crypto.createHash('sha256').update(bytes).digest('hex')
function actual(base,id,actual,status){
 return {...base,status,case_id:'case_1',case_version:1,assertion_id:'assert_1',expected:4,actual,kind:'money_cents',evidence_ids:[id]}
}
function makeRun(base,id,actualValue,status){
 return {...base,status,observations:[actual(base,id,actualValue,status)],cases:[{case_id:'case_1',case_version:1,rule_digest:'b'.repeat(64),requirement_refs:['r']}],
  evidence:[{evidence_id:id,available:true,kind:'screenshot',case_id:'case_1',assertion_id:'assert_1',sha256:hash,bytes:bytes.length},
  {evidence_id:'trace',kind:'runtime_trace',available:true,case_id:'case_1',sha256:'c'.repeat(64),bytes:50}]}
}
const run=makeRun(scope,'original',3,'FAIL'),current=makeRun(alternate,'retest',4,'PASS')
const card={...scope,problem_id:'issue',case_id:'case_1',case_version:1,assertion_id:'assert_1',title:'金额异常',evidence:[{evidence_id:'original',kind:'screenshot',downloadable:true}],
 observed_comparison:{status:'VERIFIED_BEHAVIOR_COMPARISON',baseline_run_id:scope.run_id,baseline_revision:scope.revision,current_run_id:alternate.run_id,current_revision:alternate.revision,case_version:1,assertion_id:'assert_1',baseline_status:'FAIL',current_status:'PASS',expected:4,baseline_actual:3,current_actual:4}}
let n=0;function test(label,fn){fn();n++;console.log('PASS',label)}
test('exact actual screenshot requires full scope, metadata and card link',()=>assert.equal(screenshotRefs(run,card).length,1))
test('foreign run and borrowed case version rejected',()=>{assert.equal(screenshotRefs({...run,run_id:'other'},card).length,0);assert.equal(screenshotRefs(run,{...card,case_version:2}).length,0)})
test('duplicate/missing/unavailable/invalid hash proof rejected',()=>{for(const evidence of [[...run.evidence,run.evidence[0]],[{...run.evidence[0],available:false}],[{...run.evidence[0],sha256:'not-hash'}]])assert.equal(screenshotRefs({...run,evidence},card).length,0)})
test('actual login card never returns image',()=>{assert.equal(sensitiveCard({...card,title:'登录失败'},run),true);assert.equal(screenshotRefs(run,{...card,steps:[{action:'fill',target:{test_id:'password'}}]}).length,0)})
test('no fake comparison solely on current run metadata',()=>{assert.equal(screenshotRefs(current,card).length,0);assert.equal(screenshotRefs(current,card,{baseline:run,target:alternate}).length,1)})
test('wrong comparison target, actual or rule never surfaces screenshot',()=>{assert.equal(comparisonMatches(card,run,{...alternate,run_id:'wrong'},current),false);assert.equal(comparisonMatches(card,run,alternate,{...current,cases:[{...current.cases[0],rule_digest:'c'.repeat(64)}]}),false);assert.equal(comparisonMatches(card,run,alternate,{...current,observations:[actual(alternate,'retest',5,'PASS')]}),false)})
const event={case_id:'case_1',case_version:1,event_id:'evt1',seq:1,kind:'request_start',basis:'client_observed',evidence_ids:['trace'],method:'GET',path:'/private?token=raw',credential:'abc'}
test('timeline exact scope, safe metadata only',()=>{const list=verifiedTimeline({...scope,events:[event]},run,card);assert.equal(list.length,1);assert.equal(list[0].method,'GET');assert.equal(list[0].path,undefined);assert.equal(list[0].credential,undefined)})
test('timeline borrowed evidence and duplicate event IDs fail closed',()=>{assert.equal(verifiedTimeline({...scope,events:[event,{...event,seq:2}]},run,card).length,0);assert.equal(verifiedTimeline({...scope,events:[{...event,evidence_ids:['other']}]},run,card).length,0)})
test('service self report not upgraded to independent readback',()=>{const c={...card,evidence:[{evidence_id:'private',kind:'independent_service_read',downloadable:false}]};const r={...run,owner_operation_observations:{observations:[{...scope,case_id:'case_1',case_version:1,evidence_id:'private',evidence_digest:hash,source_kind:'service_reported',independently_verified:true,completeness:'COMPLETE'}]}};assert.equal(verifiedReadbackCount(r,c),0)})
test('credential-like strings withheld',()=>assert.equal(safeEvidenceValue('token secret abc'),'详情已隐藏'))
const summaryCard={...card,status_group:'CONFIRMED',status:'FAIL',verification_status:'VERIFIED_FAILURE',expected:4,actual:3}
test('plain evidence summary only for exact independently classified recorded failure',()=>{
 assert.deepEqual(verifiedObservationSummary(run,summaryCard),{expected:'4',actual:'3',conclusion:'VERIFIED_FAILURE'})
 assert.equal(verifiedObservationSummary(run,{...summaryCard,status_group:'UNVERIFIED'}),undefined)
 assert.equal(verifiedObservationSummary(run,{...summaryCard,actual:999}),undefined)
})
test('plain summary refuses foreign/stale case, missing or mismatched observation proof',()=>{
 assert.equal(verifiedObservationSummary({...run,run_id:'foreign'},summaryCard),undefined)
 assert.equal(verifiedObservationSummary(run,{...summaryCard,case_version:2}),undefined)
 for(const r of [{...run,evidence:[]},{...run,evidence:[{...run.evidence[0],assertion_id:'unrelated'}]},{...run,observations:[...run.observations,run.observations[0]]},{...run,observations:[{...run.observations[0],evidence_ids:['original','missing']}] }])
  assert.equal(verifiedObservationSummary(r,summaryCard),undefined)
})
test('plain summary protects sensitive labels and values, does not turn qualitative observation into confirmed failure',()=>{
 assert.equal(verifiedObservationSummary(run,{...summaryCard,title:'账户登录'}),undefined)
 const r=makeRun(scope,'original','token secret abc','OBSERVED')
 assert.equal(verifiedObservationSummary(r,{...summaryCard,status_group:'OBSERVED',status:'OBSERVED',verification_status:'VERIFIED_OBSERVATION',actual:'token secret abc'}),undefined)
 const observed=makeRun(scope,'original',5,'OBSERVED')
 assert.deepEqual(verifiedObservationSummary(observed,{...summaryCard,status_group:'OBSERVED',status:'OBSERVED',verification_status:'VERIFIED_OBSERVATION',actual:5}),{expected:'4',actual:'5',conclusion:'VERIFIED_OBSERVATION'})
})
;(async()=>{
 globalThis.crypto=crypto.webcrypto
 const proof=screenshotRefs(run,card)[0]
 global.fetch=async(url,options)=>{assert.equal(url,'/api/v2/runs/run_before/evidence/original');assert.equal(options.redirect,'error');assert.equal(options.credentials,'same-origin');return new Response(bytes,{headers:{'Content-Type':'image/png'}})}
 const signal=new AbortController().signal,blob=await verifiedPng(proof,signal)
 assert.equal(blob.size,bytes.length);n++;console.log('PASS exact PNG byte SHA and same-origin request')
 await assert.rejects(verifiedPng({...proof,sha256:'0'.repeat(64)},signal));n++;console.log('PASS mismatching PNG SHA refused')
 global.fetch=async()=>new Response(new Uint8Array([...bytes,7]),{headers:{'Content-Type':'image/png'}})
 await assert.rejects(verifiedPng(proof,signal));n++;console.log('PASS oversized response refused')
 console.log(n+'/16 evidence guard checks passed')
})().catch(e=>{console.error(e);process.exitCode=1})
