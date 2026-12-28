<script setup lang="ts">
import {computed} from 'vue'
const props=withDefaults(defineProps<{before:string;after:string;label?:string;startLine?:number}>(),{label:'计划修改',startLine:1})
type DiffRow={kind:'context'|'remove'|'add';old?:number;next?:number;text:string}
const rows=computed<DiffRow[]|null>(()=>{
 const a=props.before.split('\n'),b=props.after?props.after.split('\n'):[]
 if(a.length>300||b.length>300||props.before.length+props.after.length>64000)return null
 // Bounded LCS, no HTML generated from the source. Keep original literal rows.
 const dp=Array.from({length:a.length+1},()=>new Uint16Array(b.length+1))
 for(let i=a.length-1;i>=0;i--)for(let j=b.length-1;j>=0;j--)dp[i][j]=a[i]===b[j]?1+dp[i+1][j+1]:Math.max(dp[i+1][j],dp[i][j+1])
 let i=0,j=0;const out:DiffRow[]=[]
 while(i<a.length||j<b.length){
  if(i<a.length&&j<b.length&&a[i]===b[j]){out.push({kind:'context',old:props.startLine+i,next:props.startLine+j,text:a[i]});i++;j++}
  else if(i<a.length&&(j>=b.length||dp[i+1][j]>=dp[i][j+1])){out.push({kind:'remove',old:props.startLine+i,text:a[i++]})}
  else out.push({kind:'add',next:props.startLine+j,text:b[j++]})
 }
 return out
})
const counts=computed(()=>({plus:rows.value?.filter(r=>r.kind==='add').length||0,minus:rows.value?.filter(r=>r.kind==='remove').length||0}))
</script>
<template>
 <section class="sr6-diff" aria-label="修改前后代码差异" data-testid="v6-inline-diff">
  <header><strong>{{label}}</strong><span class="sr6-diff-count">新增 {{counts.plus}} 行 · 删除 {{counts.minus}} 行</span></header>
  <div v-if="rows" class="sr6-diff-key"><span>− 原代码</span><span>+ 计划修改后的代码</span></div>
  <div v-if="rows" class="sr6-diff-scroll" tabindex="0" :aria-label="'只读差异：新增'+counts.plus+'行，删除'+counts.minus+'行'">
   <div v-for="(row,i) in rows" :key="i" :class="['sr6-diff-row','sr6-diff-'+row.kind]" :data-kind="row.kind">
    <span class="sr6-diff-num">{{row.old??''}}</span><span class="sr6-diff-num">{{row.next??''}}</span><span aria-hidden="true" class="sr6-diff-sign">{{row.kind==='add'?'+':row.kind==='remove'?'−':' '}}</span><code>{{row.text||' '}}</code>
   </div>
  </div>
  <p v-else class="sr6-code-hint">片段过长，请缩小修改范围。</p>
  <footer>这是代码对比，不是修改后的实测结果。请人工修改独立副本，再运行相关测试。</footer>
 </section>
</template>
<style src="./v6SourceTools.css"></style>
