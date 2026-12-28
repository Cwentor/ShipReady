<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import App from './App.vue'
import V2Workspace from './V2Workspace.vue'
import V6Login from './V6Login.vue'
import V6Review from './V6Review.vue'
import Icon from './Icon.vue'
import { api, AUTH_LOST_EVENT, configureApiSession } from './api'
import { acceptSession, authWrite, session as getSession } from './v6Auth'
import type { AuthSession } from './v6Auth'
import type { ReviewScope as Scope } from './v6Types'
type View='classic'|'v2'|'v6'
const auth=ref<AuthSession>(),loading=ref(true),sessionError=ref(''),expired=ref(false),view=ref<View>('classic')
const preferenceScope=ref(''),preferenceLoading=ref(false)
let preferenceGeneration=0
const theme=ref<'system'|'light'|'dark'>('system'),generation=ref(0),authBusy=ref(false),authError=ref(''),authNotice=ref('')
const v6Review=ref<InstanceType<typeof V6Review>>(),advancedScope=ref<Scope>({})
const changeDialog=ref<HTMLDialogElement>(),changeForm=ref<HTMLFormElement>(),changeError=ref(''),changeBusy=ref(false)
let seq=0
const authorized=computed(()=>!!auth.value&&(auth.value.mode==='legacy'||auth.value.authenticated))
const legacy=computed(()=>auth.value?.mode==='legacy')
const showToolbar=computed(()=>authorized.value&&(!legacy.value||view.value==='v6'))
function urlView():View {
 if(auth.value?.mode==='demo')return 'v6'
 const choice=new URLSearchParams(window.location.search).get('workspace')
 if(choice==='v6'||choice==='v2'||choice==='classic')return choice
 return auth.value?.mode==='legacy'?'classic':'v6'
}
function canLeave(){return view.value!=='v6'||v6Review.value?.confirmLeave()!==false}
async function applyPreference(s:AuthSession){
 const ticket=++preferenceGeneration
 preferenceScope.value='';theme.value='system';preferenceLoading.value=false
 if(s.mode!=='personal'||!s.authenticated||!s.username||!globalThis.crypto?.subtle)return
 preferenceLoading.value=true
 try{
  // Only an opaque per-account key and cosmetic preferences are persisted.
  // Neither username/password nor auth/evidence material goes into storage.
  const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode('shipready-layout-v1:'+s.username))
  if(ticket!==preferenceGeneration)return
  preferenceScope.value='personal:'+Array.from(new Uint8Array(digest),byte=>byte.toString(16).padStart(2,'0')).join('')
  const saved=localStorage.getItem('shipready:v6:theme:'+preferenceScope.value)
  if(saved==='light'||saved==='dark'||saved==='system')theme.value=saved
 }catch{/* preferences are optional; session and login do not depend on them */}
 finally{if(ticket===preferenceGeneration)preferenceLoading.value=false}
}
watch(theme,value=>{if(!preferenceLoading.value&&preferenceScope.value&&auth.value?.mode==='personal'&&auth.value.authenticated)try{localStorage.setItem('shipready:v6:theme:'+preferenceScope.value,value)}catch{/* no storage needed */}},{flush:'sync'})
function clearPreference(){++preferenceGeneration;preferenceScope.value='';preferenceLoading.value=false;theme.value='system'}
function apply(s:AuthSession, reset=true){
 auth.value=acceptSession(s);sessionError.value='';loading.value=false
 if(reset){void applyPreference(s);++generation.value;advancedScope.value={};view.value=urlView();window.scrollTo({top:0})}
}
async function checkSession(focus=false){
 const token=++seq
 if(!focus){loading.value=true;sessionError.value=''}
 try{
  let s=await getSession()
  if(token!==seq)return
  // Demo is an isolated, fixed synthetic store. Complete the normal
  // exact-origin pre-auth CSRF handshake without asking for a password.
  // Two initially anonymous requests may establish different pre-cookies.
  // Recover once from a rejected guest handshake by obtaining a fresh
  // server session and configuring its matching CSRF. Never accept a stale
  // token or retry personal credentials. At most two guest POST attempts.
  for(let attempt=0;attempt<2&&s.mode==='demo'&&!s.authenticated;attempt++){
   if(token!==seq)return
   acceptSession(s)
   try{
    const guest=await authWrite('demo-enter',{})
    if(guest.mode!=='demo'||!guest.authenticated)throw new Error('演示会话未建立。')
    s=guest
   }catch{
    if(token!==seq)return
    // If a prior POST succeeded or another tab signed in, the fresh response
    // is authenticated and the loop terminates. If the fresh GET fails, stop
    // instead of retrying with an old token.
    try{s=await getSession()}catch{break}
   }
  }
  if(token!==seq)return
  const old=auth.value
  const unchanged=old&&old.mode===s.mode&&old.authenticated===s.authenticated&&old.setup_required===s.setup_required&&old.username===s.username&&old.csrf_token===s.csrf_token
  if(!unchanged){if(old?.authenticated&&!s.authenticated)expired.value=true;apply(s,true)}
  else loading.value=false
 }catch(e){
  if(token!==seq)return
  if(!focus){auth.value=undefined;configureApiSession(undefined,false);sessionError.value=e instanceof Error?e.message:'无法核对本地工作台会话。';loading.value=false}
 }
}
function signedIn(s:AuthSession){++seq;expired.value=false;authError.value='';authNotice.value='';apply(s,true)}
function loseSession(){
 clearPreference();++seq;expired.value=true;auth.value=undefined;advancedScope.value={};++generation.value
 configureApiSession(undefined,false);authError.value='';authNotice.value='';void checkSession()
}
function writeView(next:View, replace=false){
 const url=new URL(window.location.href)
 if(next==='classic'&&legacy.value)url.searchParams.delete('workspace')
 else url.searchParams.set('workspace',next)
 window.history[replace?'replaceState':'pushState'](null,'',url)
}
function switchView(next:View,scope?:Scope){
 if(auth.value?.mode==='demo'&&next!=='v6')return
 if(next===view.value&&!scope)return
 if(!canLeave())return
 advancedScope.value=scope||{};view.value=next;writeView(next);window.scrollTo({top:0})
}
function pop(){
 const next=urlView()
 if(next===view.value)return
 if(!canLeave()){writeView(view.value,true);return}
 advancedScope.value={};view.value=next
}
async function logout(){
 if(authBusy.value||legacy.value||!canLeave())return
 authBusy.value=true;authError.value='';authNotice.value=''
 try{const s=await authWrite('logout',{});if(s.authenticated)throw new Error('退出尚未得到服务确认。');++seq;expired.value=false;clearPreference();auth.value=undefined;configureApiSession(undefined,false);++generation.value;advancedScope.value={};await checkSession()}
 catch(e){authError.value=e instanceof Error?e.message:'退出未获确认，请重试。'}
 finally{authBusy.value=false}
}
async function resetDemo(){
 if(authBusy.value||auth.value?.mode!=='demo'||!canLeave()||!window.confirm('重置此独立演示的人工判断和演示状态？正式项目库不会受影响。'))return
 authBusy.value=true;authError.value='';authNotice.value=''
 try{
  const r=await api<{ok:boolean}>('/api/v6/demo/reset',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})
  if(r.ok!==true)throw new Error('重置未获确认。')
  ++generation.value;advancedScope.value={};theme.value='system';view.value='v6';writeView('v6',true);authNotice.value='独立演示已重置。';window.scrollTo({top:0})
 }catch(e){authError.value=e instanceof Error?e.message:'重置未完成。'}
 finally{authBusy.value=false}
}
function openChange(){if(!canLeave())return;changeError.value='';changeForm.value?.reset();changeDialog.value?.showModal();void nextTick(()=>changeForm.value?.querySelector('input')?.focus())}
async function changePassword(){
 if(changeBusy.value||!changeForm.value)return
 const values=new FormData(changeForm.value),current=values.get('current_password'),next=values.get('new_password')
 if(typeof current!=='string'||typeof next!=='string'||next.length<12||next.length>128){changeError.value='新密码须为 12–128 个字符。';return}
 changeBusy.value=true;changeError.value=''
 try{
  const s=await authWrite('change-password',{current_password:current,new_password:next})
  if(s.authenticated)throw new Error('改密后的会话尚未失效。')
  changeForm.value.reset();changeDialog.value?.close();++seq;expired.value=false;clearPreference();auth.value=undefined;configureApiSession(undefined,false);++generation.value;advancedScope.value={};await checkSession()
 }catch(e){changeError.value=e instanceof Error?e.message:'密码修改未完成。';changeForm.value?.reset()}
 finally{changeBusy.value=false}
}
const focus=()=>{if(authorized.value&&!legacy.value&&!authBusy.value&&!changeBusy.value)void checkSession(true)}
onMounted(()=>{window.addEventListener('popstate',pop);window.addEventListener(AUTH_LOST_EVENT,loseSession);window.addEventListener('focus',focus);void checkSession()})
onUnmounted(()=>{++seq;++preferenceGeneration;window.removeEventListener('popstate',pop);window.removeEventListener(AUTH_LOST_EVENT,loseSession);window.removeEventListener('focus',focus);configureApiSession(undefined,false)})
</script>
<template>
 <div v-if="loading||!auth" class="v6-root" :data-theme="theme">
  <main class="v6-login-page"><section class="v6-gate"><div class="v6-brand"><span class="v6-brand-mark"><Icon name="logo" :size="25"/></span><strong>ShipReady</strong></div><h1 style="margin-top:22px">{{loading?'核对本机会话…':'无法连接工作台'}}</h1><p v-if="loading" class="v6-muted" role="status">正在检查当前入口和服务端会话。</p><p v-else class="v6-inline-error" role="alert">{{sessionError}}</p><button v-if="!loading" type="button" class="v6-button v6-primary" @click="checkSession()">重新连接</button></section></main>
 </div>
 <div v-else-if="!authorized" class="v6-root" :data-theme="theme">
  <V6Login :key="generation" :session="auth" :expired="expired" @authenticated="signedIn" @refresh="checkSession()"/>
 </div>
 <template v-else>
  <div v-if="showToolbar" class="v6-root" :data-theme="theme" style="min-height:0">
   <header class="v6-toolbar" aria-label="ShipReady 工作台导航">
    <div class="v6-brand"><span class="v6-brand-mark"><Icon name="logo" :size="24"/></span><strong>ShipReady<span class="v6-brand-sub">{{auth.mode==='demo'?'合成数据演示':'个人验收工作台'}}</span></strong><span class="v6-pill" :data-tone="auth.mode==='demo'?'warn':undefined">{{auth.mode==='demo'?'离线演示':auth.mode==='legacy'?'兼容模式':'个人本地'}}</span></div>
    <nav aria-label="切换工作台"><button class="v6-button" :aria-current="view==='v6'?'page':undefined" @click="switchView('v6')">验收工作台</button><button v-if="auth.mode!=='demo'" class="v6-button" :aria-current="view==='v2'?'page':undefined" @click="switchView('v2')">专业工作台</button><button v-if="auth.mode!=='demo'" class="v6-button" :aria-current="view==='classic'?'page':undefined" @click="switchView('classic')">经典工作台</button></nav>
    <div class="v6-toolbar-actions"><label><span class="v6-small">外观</span> <select v-model="theme" aria-label="外观"><option value="system">跟随系统</option><option value="light">浅色</option><option value="dark">深色</option></select></label><span v-if="auth.username" class="v6-account v6-muted">{{auth.username}}</span><button v-if="auth.mode==='demo'" class="v6-button" :disabled="authBusy" @click="resetDemo">重置演示</button><button v-if="auth.mode==='personal'" class="v6-link" @click="openChange">修改密码</button><button v-if="auth.mode==='personal'" class="v6-button" :disabled="authBusy" @click="logout">退出 / 切换账号</button></div>
   </header>
   <p v-if="authError" class="v6-inline-error" role="alert" style="margin:8px 12px">{{authError}}</p>
   <p v-if="authNotice" class="v6-inline-notice" role="status" style="margin:8px 12px">{{authNotice}}</p>
   <dialog v-if="auth.mode==='personal'" ref="changeDialog" class="v6-panel" aria-labelledby="v6-change-title" style="max-width:min(440px,92vw);color:var(--v6-ink);background:var(--v6-surface)" @cancel="changeBusy&&$event.preventDefault()">
    <form ref="changeForm" class="v6-judgment" @submit.prevent="changePassword"><h2 id="v6-change-title">修改本机密码</h2><p class="v6-muted">改密会使现有会话全部失效，之后请重新登录，并按浏览器提示更新保存项。</p><label>当前密码<input name="current_password" type="password" autocomplete="current-password" required maxlength="128"/></label><label>新密码<input name="new_password" type="password" autocomplete="new-password" required minlength="12" maxlength="128"/></label><p v-if="changeError" class="v6-inline-error" role="alert">{{changeError}}</p><div class="v6-row"><button type="submit" class="v6-button v6-primary" :disabled="changeBusy">确认修改</button><button type="button" class="v6-button" :disabled="changeBusy" @click="changeForm?.reset();changeDialog?.close()">取消</button></div></form>
   </dialog>
  </div>
  <div v-if="view==='v6'" class="v6-root" :data-theme="theme"><V6Review v-if="!preferenceLoading" ref="v6Review" :key="generation" :mode="auth.mode" :preference-scope="preferenceScope" @advanced="scope=>switchView('v2',scope)"/><p v-else class="v6-muted" role="status">读取本机布局偏好…</p></div>
  <V2Workspace v-else-if="view==='v2'" :key="'v2-'+generation" :initial-project-id="advancedScope.projectId" :initial-revision="advancedScope.revision" :initial-run-id="advancedScope.runId" :initial-section="advancedScope.section" :initial-import="advancedScope.openImport" :initial-case-id="advancedScope.caseId" @legacy="switchView('classic')"/>
  <App v-else :key="'classic-'+generation" @upgrade="switchView('v2')"/>
 </template>
</template>
