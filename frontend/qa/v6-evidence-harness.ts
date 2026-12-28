// QA-only actual component harness. All selected proof comes from real local
// APIs of a disposable synthetic run; no fabricated screenshot or verdict.
import {createApp,h,ref} from 'vue'
import V6EvidenceViewer from '../src/V6EvidenceViewer.vue'
import {read,v2Run,query} from '../src/v2Api'
import type {Run,ProblemCards,ProblemCard} from '../src/v2Api'
async function main(){
const params=new URLSearchParams(location.search)
const source=params.get('run')||'',target=params.get('compare')||''
const r=await read<Run>(v2Run(source)),t=await read<Run>(v2Run(target))
const proof=await read<ProblemCards>(v2Run(source)+'/problem-cards'+query({retest_run_id:target}))
if(proof.project_id!==r.project_id||proof.run_id!==r.run_id||proof.revision!==r.revision)throw new Error('Fixture scope mismatch')
const card=ref<ProblemCard|null>(proof.cards.find(c=>c.assertion_id&&c.actual==='3')||proof.cards[0]||null)
createApp({setup(){return()=>h('div',{style:'width: min(550px,100%);margin:auto;background:white;padding:14px;border-radius:9px'},
 [h('p',{style:'font-size:12px;color:#68717f'},'组件实测 · 独立合成项目 · 不是实际 AutoTest'),
  h('button',{onClick:()=>card.value=null},'清除选择（QA）'),
  h(V6EvidenceViewer,{card:card.value,run:r,comparisonTarget:t,demo:true})])}}).mount('#mount')

}
void main().catch(e=>{const el=document.querySelector('#mount');if(el)el.textContent='QA harness unavailable';console.error(e)})
