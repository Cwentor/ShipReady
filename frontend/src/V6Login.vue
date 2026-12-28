<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import { authWrite } from './v6Auth'
import type { AuthSession } from './v6Auth'
const props=defineProps<{session:AuthSession;expired?:boolean}>()
const emit=defineEmits<{authenticated:[session:AuthSession];refresh:[]}>()
const form=ref<HTMLFormElement>(),username=ref<HTMLInputElement>(),password=ref<HTMLInputElement>(),remember=ref(false),busy=ref(false),error=ref(''),showHelp=ref(false)
const demo=computed(()=>props.session.mode==='demo')
const setup=computed(()=>props.session.mode==='personal'&&props.session.setup_required)
function clear(){
 if(password.value&&!demo.value)password.value.value=''
 if(username.value&&!demo.value)username.value.value=''
 error.value='';remember.value=false;showHelp.value=false
 void nextTick(()=>username.value?.focus())
}
async function submit(){
 if(busy.value||!form.value)return
 if(demo.value){
  busy.value=true;error.value=''
  try{
   const s=await authWrite('demo-enter',{})
   if(s.mode!=='demo'||!s.authenticated)throw new Error('演示会话未建立。')
   emit('authenticated',s)
  }catch(e){error.value=e instanceof Error?e.message:'演示暂未连接，请重新检查服务。'}
  finally{busy.value=false}
  return
 }
 // Read actual native DOM values, including a browser's native autofill. Do
 // not depend on synthetic input events and never put passwords in storage.
 const data=new FormData(form.value),u=data.get('username'),p=data.get('password')
 if(typeof u!=='string'||typeof p!=='string'||!u.trim()||!p){error.value='请输入当前工作台自己的账号和密码。';return}
 if(setup.value&&(!/^[A-Za-z0-9][A-Za-z0-9_.-]{2,63}$/.test(u)||p.length<12||p.length>128)){
  error.value='账号须为 3–64 位字母、数字、点、下划线或横线，首位须为字母或数字；密码须为 12–128 个字符。';return
 }
 busy.value=true;error.value=''
 try{
  const s=await authWrite(setup.value?'setup':'login',{username:u,password:p,remember:!demo.value&&remember.value})
  if(!s.authenticated||s.mode!==props.session.mode)throw new Error('登录未建立当前工作台的会话。')
  // Let the native successful-submit transition unmount the form. Browser
  // password managers may use that transition to offer saving; no JS storage.
  emit('authenticated',s)
 }catch(e){
  error.value=e instanceof Error?e.message:'登录未成功，请核对后手动重试。'
  if(password.value&&!demo.value){password.value.value='';password.value.focus()}
 }finally{busy.value=false}
}
watch(()=>props.session.mode,clear)
onMounted(()=>{if(!demo.value)username.value?.focus()})
</script>
<template>
 <main class="v6-login-page">
  <section class="v6-gate" aria-labelledby="v6-login-title">
   <header class="v6-gate-header"><div class="v6-brand"><span class="v6-brand-mark"><Icon name="logo" :size="27"/></span><strong>ShipReady<span class="v6-brand-sub">软件验收工作台</span></strong></div><span class="v6-pill">{{demo?'演示专用':'个人工作台'}}</span></header>
   <h1 id="v6-login-title">{{demo?'打开离线演示':setup?'建立本机个人账号':'打开验收工作台'}}</h1>
   <p class="v6-muted">{{demo?'无需账号密码。点击进入独立的合成数据演示。':setup?'第一次使用，请亲自设置一个仅用于本工作台的账号。':'只登录 ShipReady 自身，不会向被测应用输入工作台账号。'}}</p>
   <p v-if="expired" class="v6-inline-notice" role="status">{{demo?'演示会话已刷新，请直接进入。':'会话已失效，原工作台内容已清除。请重新登录。'}}</p>
   <form ref="form" :autocomplete="demo?'off':'on'" @submit.prevent="submit">
    <template v-if="!demo">
     <label for="v6-username">账号</label>
     <!-- Genuine uncontrolled fields retain native browser autofill. -->
     <input key="personal-username" id="v6-username" ref="username" name="username" type="text" autocomplete="username" spellcheck="false" autocapitalize="none" maxlength="64" required/>
     <label for="v6-password">{{setup?'设置密码':'密码'}}</label>
     <input key="personal-password" id="v6-password" ref="password" name="password" type="password" :autocomplete="setup?'new-password':'current-password'" maxlength="128" :minlength="setup?12:undefined" required/>
    </template>
    <p v-if="setup" class="v6-muted v6-small">密码须为 12–128 个字符。仅第一次建立个人账号，不设置通用默认密码。</p>
    <label v-if="!demo" class="v6-check"><input type="checkbox" v-model="remember"/>在这台电脑记住我</label>
    <p v-if="!demo" class="v6-muted v6-small">勾选后保留本机会话（最长 8 小时）。是否保存账号密码，由你在浏览器原生提示中选择；未勾选也不强制阻止浏览器保存或填充。ShipReady 不读取密码管理器内容。</p>
    <p v-if="error" class="v6-inline-error" role="alert">{{error}}</p>
    <button type="submit" class="v6-button v6-primary v6-login-submit" :disabled="busy">{{busy?'正在连接…':demo?'直接进入演示工作台':setup?'建立账号并登录':'登录'}}</button>
   </form>
   <div v-if="!demo" class="v6-gate-links"><button class="v6-link" type="button" :disabled="busy" @click="clear">切换账号 / 清空输入</button><button class="v6-link" type="button" :aria-expanded="showHelp" @click="showHelp=!showHelp">忘记本机已保存身份</button></div>
   <div v-if="!demo" class="v6-inline-notice" aria-label="面试无需登录入口">
    <strong>面试 / 临时展示，不需要个人账号</strong>
    <p>返回桌面，双击「面试一键演示」或「Start-ShipReady-Demo.cmd」。它使用独立合成数据，无需账号密码，不读取个人项目。</p>
    <a class="v6-button" href="http://localhost:7861/" target="_blank" rel="noopener noreferrer">已启动演示？直接打开</a>
   </div>
   <p v-if="showHelp" class="v6-inline-notice">在当前浏览器的设置 → 密码管理器，寻找此工作台的稳定本机地址，删除或更新对应保存项。此页面不能代你读取或删除浏览器保存的密码。若浏览器只提供手动选择，请选择对应站点的保存项或手动输入。</p>
   <button v-if="error" class="v6-link" :disabled="busy" type="button" @click="emit('refresh')">重新检查本机会话</button>
   <footer class="v6-muted">{{demo?'与正式账号和正式项目库隔离 · 无需联网 · 可重置':'本地会话 · 不自动提交 · 不向被测应用传递凭据'}}</footer>
  </section>
 </main>
</template>
