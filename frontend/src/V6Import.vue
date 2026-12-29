<script setup lang="ts">
import { computed,nextTick,onUnmounted,ref } from 'vue'
import { errorText,read,short,v2Project } from './v2Api'
import { api } from './api'
import type { ProjectRevision } from './v2Api'
type Kind='directory'|'zip'|'program'
type Row={path:string;file:File}
const emit=defineEmits<{created:[revision:ProjectRevision];existing:[revision:ProjectRevision];recheck:[]}>()
const dialog=ref<HTMLDialogElement>(),picker=ref<HTMLInputElement>(),directory=ref<HTMLInputElement>(),decisionHeading=ref<HTMLElement>(),firstChoice=ref<HTMLButtonElement>()
const kind=ref<Kind>('directory'),name=ref(''),mode=ref<'source'|'static'>('source')
const latest=ref<ProjectRevision>(),append=ref(false),rows=ref<Row[]>([]),archive=ref<File>()
const consent=ref(false),busy=ref(false),opened=ref(false),error=ref(''),notice=ref(''),indeterminate=ref(false)
type DuplicateMatch={project_id:string;revision:string;name:string;same_configuration:boolean}
type Screening={schema:string;selection:'archive'|'nested_source_zip'|'directory_or_file';nested_archive_path:string|null;stripped_root_prefix:string|null;outer_entries:number;outer_declared_bytes:number;outer_files_not_selected:number;selected_entries:number;selected_declared_bytes:number;retained_files:number;retained_bytes:number;ignored_files:number;ignored_reasons:Record<string,number>;ignored_paths_truncated:boolean;secret_content_scanned:boolean;target_commands_executed:boolean}
type Preflight={screening:Screening;schema:string;status:'DUPLICATE_SNAPSHOT'|'READY_TO_IMPORT';content_digest:string;duplicate_matches:DuplicateMatch[];mode:string;target_project_id:string|null;parent_revision:string|null;requires_explicit_import:boolean;invalid_existing_count:number;history_search_truncated:boolean}
const pendingReview=ref<Preflight>()
let prepared:{body:Blob;parent?:ProjectRevision;name:string;mode:'source'|'static';proof:Preflight}|undefined
const locked=computed(()=>busy.value||indeterminate.value||!!pendingReview.value)

const MIB=1024*1024
const excludedDirs=new Set('.git .hg .svn node_modules .venv venv __pycache__ .cache .pytest_cache .mypy_cache .ruff_cache .tox .idea .vscode .ssh .aws .pytest .next .nuxt .credentials __macosx'.split(' '))
const excludedNames=new Set('.npmrc .netrc .pypirc id_rsa id_dsa id_ecdsa id_ed25519 credentials.json secrets.json secrets.yaml secrets.yml service-account.json service_account.json desktop.ini thumbs.db'.split(' '))
const extraCache=new Set('pip-cache npm-cache _cacache .npm .pnpm-store .yarn-cache bower_components .gradle .m2 .cargo-cache coverage .nyc_output test-results playwright-report'.split(' '))
const generated=new Set('dist build out target obj bin'.split(' '))
function ignored(path:string,selectedMode:'source'|'static'=mode.value,container=false){
 const parts=path.toLowerCase().split('/'),leaf=parts[parts.length-1],dirs=parts.slice(0,-1)
 if(parts.some(s=>excludedDirs.has(s)||excludedNames.has(s)||s.startsWith('.env')||s.startsWith('.secrets')||/\.(pem|key|p12|pfx|keystore|jks|kdbx|pyc|pyo)$/.test(s)||s==='.ds_store'||s.startsWith('._')))return true
 if(dirs.some(s=>extraCache.has(s)||(selectedMode==='source'&&generated.has(s))||s==='log'||s==='logs'))return true
 return /\.(?:sqlite(?:3)?|db)(?:-(?:wal|shm|journal))?$|\.log(?:\.\d+)?$|\.(?:dump|bak|lnk|url)$/i.test(leaf)||leaf==='.coverage'||!container&&/\.(?:zip|7z|rar|tar|gz|tgz|xz|bz2|whl)$/i.test(leaf)
}
const programExt=/\.(exe|dll|msi|apk|jar|appimage|elf|so|dylib|html?|css|mjs|cjs|js|tsx?|jsx|vue|svelte|py|java|kt|cs|cpp|c|h|hpp|go|rs|rb|php|swift|lua|sql|sh|ps1|bat|cmd|json|xml|ya?ml|toml)$/i
const htmlExt=/\.html?$/i
const kept=computed(()=>rows.value.filter(row=>!ignored(row.path)))
const bytes=computed(()=>archive.value?.size??kept.value.reduce((n,r)=>n+r.file.size,0))
const selected=computed(()=>!!archive.value||kept.value.length>0)
const canStatic=computed(()=>kind.value!=='program'||!!kept.value[0]&&htmlExt.test(kept.value[0].path))
const limitIssue=computed(()=>archive.value?archive.value.size>512*MIB?'ZIP 超过 512 MiB。请选择其中的源码包。':'':!rows.value.length?'':kept.value.length===0?'没有保留文件，请调整导入用途或选择范围。':kept.value.length>2000||kept.value.some(row=>row.file.size>8*MIB)||bytes.value>64*MIB?'过滤后保留源码超限：最多 2,000 文件，单个 8 MiB，合计 64 MiB。':'')
const ready=computed(()=>selected.value&&!error.value&&!limitIssue.value&&!locked.value&&consent.value&&name.value.trim().length>0&&name.value.trim().length<=100&&(!append.value||!!latest.value))
const size=(bytes:number)=>bytes>=MIB?(bytes/MIB).toFixed(2)+' MiB':bytes>=1024?(bytes/1024).toFixed(1)+' KiB':bytes+' B'
let mounted=true
onUnmounted(()=>{mounted=false})
function clearSelection(){
 rows.value=[];archive.value=undefined;pendingReview.value=undefined;prepared=undefined;consent.value=false;error.value='';notice.value=''
 if(picker.value)picker.value.value=''
 if(directory.value)directory.value.value=''
 if(!append.value)name.value=''
}
function setKind(next:Kind){
 if(locked.value)return
 if(kind.value!==next){kind.value=next;clearSelection();mode.value='source'}
}
async function pick(next:Kind){setKind(next);await nextTick();if(next==='directory')directory.value?.click();else picker.value?.click()}
function selectAppend(event:Event){
 append.value=(event.target as HTMLInputElement).checked
 if(append.value){name.value=latest.value?.name||'';mode.value=latest.value?.mode==='static'&&canStatic.value?'static':'source'}
 else {name.value=archive.value?.name.replace(/\.zip$/i,'')||kept.value[0]?.file.webkitRelativePath.split('/')[0]||kept.value[0]?.path||'';name.value=name.value.slice(0,100)}
 consent.value=false
}
function portable(raw:string){
 const path=raw.normalize('NFC'),parts=path.split('/')
 if(!path||path.length>600||parts.length>40||parts.some(part=>!part||part==='.'||part==='..'||part.startsWith(' ')||/[. ]$/.test(part)||new TextEncoder().encode(part).length>255||/[<>:"|?*\\\p{Cc}\p{Cf}\p{Cs}]/u.test(part)||/^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])$/i.test((part.split('.')[0]||'').trimEnd())))throw new Error('文件路径不安全或不可移植；请重新选择。')
 return path
}
function validatePaths(paths:string[]){
 const nodes=new Map<string,{path:string;type:'file'|'dir'}>()
 for(const path of paths){
  const parts=path.split('/')
  for(let i=1;i<=parts.length;i++){
   const p=parts.slice(0,i).join('/'),key=p.toLocaleLowerCase('en-US'),type=i===parts.length?'file':'dir',prior=nodes.get(key)
   if(prior&&(type==='file'||prior.type!==type||prior.path!==p))throw new Error('发现重复文件路径、大小写冲突或文件与目录同名；请重新选择。')
   nodes.set(key,{path:p,type})
  }
 }
}
function inspect(files:File[],type:Kind){
 clearSelection();kind.value=type;mode.value=append.value&&latest.value?.mode==='static'?'static':'source'
 try{
  if(!files.length)throw new Error('未选中文件；空目录不能导入。')
  if(files.length>100000)throw new Error('目录选择超过 100,000 项本机扫描上限；请缩小选择范围。')
  if(type==='directory'){
   const first=files[0].webkitRelativePath.split('/')[0]
   if(!first||files.some(f=>!f.webkitRelativePath.includes('/')||f.webkitRelativePath.split('/')[0]!==first))throw new Error('未获得完整的相对目录路径；请通过“选择项目目录”重新选择。')
   // Path metadata is filtered before the retained-file transport cap.
   const result=files.map(file=>({file,path:file.webkitRelativePath.split('/').slice(1).join('/').normalize('NFC')}))
   const accepted=result.filter(r=>!ignored(r.path))
   validatePaths(accepted.map(r=>portable(r.path)))
   rows.value=result;if(!append.value)name.value=first.slice(0,100)
   notice.value='仅发送保留文件；依赖、缓存、敏感路径和业务数据库/日志先过滤，不读取其内容。浏览器不能认证宿主软链接来源，请勿选择含链接的目录。'
  }else{
   if(files.length!==1)throw new Error('ZIP 或单个程序模式仅允许一个文件；多个文件请选择项目目录。')
   const file=files[0],path=portable(file.name)
   if(ignored(path,mode.value,type==='zip'))throw new Error('此路径属于已知敏感文件或缓存，不导入。')
   if(type==='zip'){
    if(!/\.zip$/i.test(path)||file.size===0)throw new Error('请选择非空的 .zip 文件；RAR/7z 需先自行解压或重新打包。')
    if(file.size>512*MIB)throw new Error('ZIP 超过 512 MiB。请单独选择其中的源码 ZIP，或选择已清理数据的项目目录。')
    archive.value=file;if(!append.value)name.value=path.replace(/\.zip$/i,'').slice(0,100)
    notice.value='ZIP 以原始文件流上传至本机临时检查目录。唯一内嵌源码 ZIP 可自动识别，其余包装文件排除；预检前内部数量未知。请先删除凭据与真实数据，路径过滤不能替代内容审查。'
   }else{
    if(!programExt.test(path)||file.size===0)throw new Error('不支持此单文件类型或空文件；请选择程序、HTML、常见源码，或将完整项目打包为 ZIP。')
    if(file.size>8*MIB)throw new Error('单个程序或源码不能超过 8 MiB。请改为源码目录，或在高级工作台登记隔离服务。')
    rows.value=[{path,file}];if(!append.value)name.value=path.slice(0,100)
    if(!htmlExt.test(path))mode.value='source'
    notice.value='只保存单文件快照，不能由 EXE/安装包反推出源码或直接运行。若要定位源码，请同时提供真实工程目录。'
   }
  }
 }catch(e){rows.value=[];archive.value=undefined;error.value=errorText(e)}
}
function inputChanged(event:Event,type:Kind){if(locked.value)return;inspect(Array.from((event.target as HTMLInputElement).files||[]),type)}
function drop(event:DragEvent){
 event.preventDefault()
 if(locked.value)return
 const transfer=event.dataTransfer
 if(!transfer)return
 // Do not traverse directory entries or follow paths, URLs or links from the drop.
 const anyDirectory=Array.from(transfer.items).some(item=>item.kind==='file'&&item.webkitGetAsEntry?.()?.isDirectory)
 if(anyDirectory){clearSelection();error.value='目录拖入不自动遍历。请用“选择项目目录”保留完整相对路径。';return}
 const files=Array.from(transfer.files)
 if(files.length!==1){clearSelection();error.value='请拖入一个 ZIP 或单个程序文件；多文件/目录使用“选择项目目录”。';return}
 inspect(files,/\.zip$/i.test(files[0].name)?'zip':'program')
}
async function open(snapshot?:ProjectRevision){
 if(opened.value)return
 latest.value=snapshot&&['source','static'].includes(snapshot.mode)?snapshot:undefined
 append.value=false;kind.value='directory';mode.value='source';indeterminate.value=false
 clearSelection();opened.value=true
 await nextTick();dialog.value?.showModal()
}
function closed(){opened.value=false;if(indeterminate.value)emit('recheck');clearSelection();latest.value=undefined;append.value=false}
function confirmLeave(){return !opened.value}
function frameSize(n:number){const out=new ArrayBuffer(4);new DataView(out).setUint32(0,n,false);return out}
function binaryUpload():Blob{
 if(archive.value)return new Blob([archive.value],{type:'application/zip'})
 const accepted=kept.value,paths=accepted.map(row=>portable(row.path))
 validatePaths(paths)
 const encoder=new TextEncoder(),parts:BlobPart[]=[]
 for(let i=0;i<accepted.length;i++){
  const data=encoder.encode(JSON.stringify({path:paths[i],size:accepted[i].file.size}))
  if(data.byteLength>4096)throw new Error('文件路径元数据过长；请重新选择。')
  parts.push(frameSize(data.byteLength),data,accepted[i].file)
 }
 parts.push(frameSize(0))
 const body=new Blob(parts,{type:'application/x-shipready-files'})
 if(body.size>128*MIB)throw new Error('过滤后的目录传输大小超过 128 MiB。')
 return body
}
function endpoint(parent:ProjectRevision|undefined,preflight:boolean,projectName:string,projectMode:string,digest?:string,allowDuplicate=false){
 const route=(parent?'/api/v6/projects/'+encodeURIComponent(parent.project_id)+'/revisions/':'/api/v6/projects/')+(preflight?'smart-import-preflight':'smart-import')
 const q=new URLSearchParams({name:projectName,mode:projectMode})
 if(parent)q.set('parent_revision',parent.revision)
 if(!preflight){q.set('content_digest',digest||'');q.set('allow_duplicate',String(allowDuplicate))}
 return route+'?'+q.toString()
}
const streamUpload=<T>(url:string,body:Blob)=>api<T>(url,{method:'POST',headers:{'Content-Type':body.type},body,signal:AbortSignal.timeout(300000)})
async function savePrepared(allowDuplicate=false){
 const item=prepared;if(!item)return
 let dispatched=false
 try{
  if(item.parent){
   const current=await read<ProjectRevision>(v2Project(item.parent.project_id))
   if(current.project_id!==item.parent.project_id||current.revision!==item.parent.revision)throw new Error('最新版本已更新，请关闭窗口并刷新记录后重新导入。')
  }
  if(!mounted)return
  dispatched=true
  const result=await streamUpload<ProjectRevision>(endpoint(item.parent,false,item.name,item.mode,item.proof.content_digest,allowDuplicate),item.body)
  if(!mounted)return
  if(!result.project_id||!result.revision||result.name!==item.name||result.mode!==item.mode||result.content_digest!==item.proof.content_digest||result.parent_revision!==(item.parent?.revision??null)||item.parent&&result.project_id!==item.parent.project_id||!Array.isArray(result.files)||!result.files.length)throw new Error('导入响应与所选项目、范围或预检摘要不一致。')
  prepared=undefined;pendingReview.value=undefined
  dialog.value?.close();emit('created',result)
 }catch(e){
  if(!mounted)return
  error.value=errorText(e)
  if(dispatched){indeterminate.value=true;notice.value='服务端可能已保存，也可能拒绝此文件。为防重复提交，请关闭并刷新项目记录后再决定是否重新导入。'}
  prepared=undefined;pendingReview.value=undefined
 }
}
async function submit(){
 if(!ready.value)return
 busy.value=true;error.value=''
 const parent=append.value?latest.value:undefined
 const selectedName=name.value.trim(),selectedMode=mode.value
 try{
  const body=binaryUpload()
  if(!mounted)return
  const proof=await streamUpload<Preflight>(endpoint(parent,true,selectedName,selectedMode),body)
  if(!mounted)return
  if(proof.schema!=='shipready.import-preflight.v1'||!['READY_TO_IMPORT','DUPLICATE_SNAPSHOT'].includes(proof.status)||!(/^[a-f0-9]{64}$/).test(proof.content_digest)||proof.mode!==selectedMode||proof.target_project_id!==(parent?.project_id??null)||proof.parent_revision!==(parent?.revision??null)||proof.requires_explicit_import!==true||!Number.isInteger(proof.invalid_existing_count)||proof.invalid_existing_count<0||typeof proof.history_search_truncated!=='boolean'||!Array.isArray(proof.duplicate_matches)||proof.duplicate_matches.some(m=>!m||typeof m.name!=='string'||!m.project_id||!m.revision||typeof m.same_configuration!=='boolean')||proof.status==='DUPLICATE_SNAPSHOT'&&!proof.duplicate_matches.length)throw new Error('导入预检回执范围或摘要不匹配。')
  const scan=proof.screening
  if(!scan||scan.schema!=='shipready.smart-import.v1'||!['archive','nested_source_zip','directory_or_file'].includes(scan.selection)||!['outer_entries','outer_declared_bytes','outer_files_not_selected','selected_entries','retained_files','retained_bytes','ignored_files'].every(k=>Number.isSafeInteger(scan[k as keyof Screening])&&Number(scan[k as keyof Screening])>=0)||scan.secret_content_scanned!==false||scan.target_commands_executed!==false||scan.retained_files<1||!(scan.stripped_root_prefix===null||typeof scan.stripped_root_prefix==='string')||typeof scan.ignored_reasons!=='object'||scan.ignored_reasons===null||scan.selection==='nested_source_zip'&&typeof scan.nested_archive_path!=='string')throw new Error('智能筛选回执不完整，请重新预检。')
  prepared={body,parent,name:selectedName,mode:selectedMode,proof}
  if(proof.duplicate_matches.length||proof.history_search_truncated||proof.invalid_existing_count>0||scan.selection==='nested_source_zip'||!!scan.stripped_root_prefix||scan.ignored_files>0){pendingReview.value=proof;await nextTick();if(mounted&&pendingReview.value?.content_digest===proof.content_digest){dialog.value?.scrollTo({top:0});decisionHeading.value?.focus({preventScroll:true})}return}
  // The explicit import confirmation already authorized this one snapshot;
  // a duplicate or incomplete history would have stopped for a second choice.
  await savePrepared()
 }catch(e){if(mounted){prepared=undefined;pendingReview.value=undefined;error.value=errorText(e)}}
 finally{busy.value=false}
}
async function reselect(){clearSelection();await nextTick();if(mounted){dialog.value?.scrollTo({top:0});firstChoice.value?.focus({preventScroll:true})}}
async function importAgain(){
 if(busy.value||indeterminate.value||!prepared||!pendingReview.value)return
 busy.value=true;error.value=''
 try{await savePrepared(!!pendingReview.value.duplicate_matches.length||pendingReview.value.history_search_truncated||pendingReview.value.invalid_existing_count>0)}finally{busy.value=false}
}
async function openExisting(match:DuplicateMatch){
 if(busy.value||!prepared||!pendingReview.value||!pendingReview.value.duplicate_matches.some(m=>m.project_id===match.project_id&&m.revision===match.revision))return
 busy.value=true;error.value=''
 try{
  const result=await read<ProjectRevision>(v2Project(match.project_id)+'/revisions/'+encodeURIComponent(match.revision))
  if(!mounted)return
  if(result.project_id!==match.project_id||result.revision!==match.revision||result.content_digest!==prepared.proof.content_digest)throw new Error('已有快照范围或摘要已改变，请刷新。')
  prepared=undefined;pendingReview.value=undefined;dialog.value?.close();emit('existing',result)
 }catch(e){if(mounted)error.value=errorText(e)}
 finally{busy.value=false}
}
defineExpose({open,confirmLeave})
</script>
<template>
 <dialog ref="dialog" class="v6-panel v6-import-dialog" aria-labelledby="v6-import-title" @close="closed" @cancel="busy&&$event.preventDefault()">
  <form @submit.prevent="submit" class="v6-import-form">
   <div class="v6-row v6-import-between"><div><h2 id="v6-import-title">导入项目 / 新版本</h2><p class="v6-muted">先选择或拖入，确认后才上传至本机工作台。不自动运行、安装或联网。</p></div><button class="v6-button" type="button" :disabled="busy" @click="dialog?.close()">关闭</button></div>
   <template v-if="!pendingReview">
   <div v-if="latest" class="v6-subpanel"><label class="v6-check"><input type="checkbox" :checked="append" :disabled="locked" @change="selectAppend"/>作为已有项目的新版本（{{latest.name}} · 最新 {{short(latest.revision)}}）</label><p class="v6-muted">默认新建。勾选后只追加不可变快照，保留旧版本及历史数据；不会覆盖原文件。</p></div>
   <div class="v6-import-drop" @dragover.prevent @drop="drop" aria-label="文件拖入预览区域">
    <h3>选择或拖入</h3><p class="v6-muted">可拖入一个 ZIP 或一个程序/源码文件。目录拖入不遍历，请用目录选择器。</p>
    <div class="v6-row" role="group" aria-label="导入类型选择">
     <button ref="firstChoice" type="button" class="v6-button" :aria-pressed="kind==='directory'" :disabled="locked" @click="pick('directory')">选择项目目录</button>
     <button type="button" class="v6-button" :aria-pressed="kind==='zip'" :disabled="locked" @click="pick('zip')">选择 ZIP</button>
     <button type="button" class="v6-button" :aria-pressed="kind==='program'" :disabled="locked" @click="pick('program')">选择程序 / 源码文件</button>
    </div>
    <input ref="directory" type="file" webkitdirectory multiple hidden aria-label="项目目录文件" data-testid="v6-import-directory" :disabled="locked" @change="inputChanged($event,'directory')"/>
    <input ref="picker" type="file" hidden :accept="kind==='zip'?'.zip,application/zip':undefined" aria-label="ZIP 或程序文件" data-testid="v6-import-file" :disabled="locked" @change="inputChanged($event,kind)"/>
   </div>
   <div v-if="selected" class="v6-subpanel" aria-label="文件选择预览">
    <strong>{{archive?'ZIP 文件 1 个（内部文件数量未知）':'已选 '+rows.length+' 个路径 · 保留 '+kept.length+' 个文件 · 本机忽略 '+(rows.length-kept.length)+' 个路径'}} · {{size(bytes)}}</strong>
    <ul class="v6-import-paths"><li v-if="archive">{{archive.name}} · ZIP · {{size(archive.size)}}</li><li v-for="row in rows.slice(0,100)" :key="row.path">{{row.path}} · {{ignored(row.path)?'忽略内容':(row.file.name.includes('.')?row.file.name.split('.').pop()?.toUpperCase():'文件')+' · '+size(row.file.size)}}</li><li v-if="rows.length>100">其余 {{rows.length-100}} 项未逐一显示。</li></ul>
    <button type="button" class="v6-link" :disabled="locked" @click="clearSelection">清空选择</button>
   </div>
   <label>项目名称<input v-model="name" :readonly="append" required maxlength="100" :disabled="locked" @input="consent=false"/></label>
   <label>导入用途<select v-model="mode" :disabled="locked" @change="consent=false"><option value="source">仅静态源码 / 程序审阅（不运行）</option><option value="static" :disabled="!canStatic">静态网页 / 已构建前端（以后需明确启动测试）</option></select></label>
   <p class="v6-muted">复杂服务、登录或本机应用执行需走高级隔离登记流程。当前不授予执行权限。</p>
   </template>
   <section v-if="pendingReview" class="v6-subpanel" aria-label="重复导入核对"><h3 ref="decisionHeading" tabindex="-1">{{pendingReview.duplicate_matches.length?'发现相同源码快照':pendingReview.history_search_truncated||pendingReview.invalid_existing_count>0?'历史记录未能完整核对':'已完成智能筛选'}}</h3><p>尚未创建项目或版本。请核对保留范围，再选择已有快照或确认保存。</p><p v-if="pendingReview.screening.selection==='nested_source_zip'" class="v6-inline-notice">已自动识别唯一内嵌源码包：{{pendingReview.screening.nested_archive_path}}；外层其余 {{pendingReview.screening.outer_files_not_selected}} 个文件不纳入快照。</p><p v-if="pendingReview.screening.stripped_root_prefix" class="v6-inline-notice">识别到工程根标记，已去除一层外部包装目录 {{pendingReview.screening.stripped_root_prefix}}/；源码内部相对路径保持不变。</p><p class="v6-muted">服务端已核查 {{pendingReview.screening.selected_entries}} 个成员，保留 {{pendingReview.screening.retained_files}} 文件（{{size(pendingReview.screening.retained_bytes)}}），排除 {{pendingReview.screening.ignored_files}} 文件。未验证内容中是否存在业务秘密，未运行项目。</p><p class="v6-muted">所选：{{name}} · {{archive?'一个 ZIP':kept.length+' 个文件'}} · {{size(bytes)}} · {{append?'追加版本':'新建项目'}}</p><div v-for="m in pendingReview.duplicate_matches" :key="m.project_id+':'+m.revision" class="v6-import-match"><strong>{{m.name}} · {{short(m.revision)}}</strong><small class="v6-muted">{{m.same_configuration?'相同源码与配置':'相同源码、运行配置不同'}}</small><button class="v6-button" :class="{'v6-primary':pendingReview.duplicate_matches.length===1&&m.same_configuration}" :disabled="busy" type="button" @click="openExisting(m)">打开已有版本</button></div><p v-if="pendingReview.history_search_truncated||pendingReview.invalid_existing_count>0" class="v6-muted">部分历史无法搜索或核验，无法证明不存在其他重复。</p><div class="v6-row"><button class="v6-button" :disabled="busy" type="button" @click="reselect">返回重新选择</button><button class="v6-button" :disabled="busy" type="button" @click="importAgain">{{pendingReview.duplicate_matches.length||pendingReview.history_search_truncated||pendingReview.invalid_existing_count>0?'确认仍要再次导入':'确认保存只读快照'}}</button></div></section>
   <p v-if="notice" class="v6-inline-notice" role="status">{{notice}}</p><p v-if="error||limitIssue" class="v6-inline-error" role="alert">{{error||limitIssue}}</p>
   <label v-if="!pendingReview" class="v6-check"><input v-model="consent" type="checkbox" :disabled="locked||!selected"/>确认有权处理这些文件，已清除凭据、真实业务数据和链接；仅导入只读快照。路径过滤不保证内容没有秘密。</label>
   <div class="v6-row v6-import-between"><button type="button" class="v6-button" :disabled="busy" @click="dialog?.close()">取消</button><button v-if="!pendingReview" type="submit" class="v6-button v6-primary" :disabled="!ready">{{busy?'正在上传 / 安全检查…':append?'确认追加新版本':'确认导入项目'}}</button></div>
  </form>
 </dialog>
</template>
