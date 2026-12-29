import { api, configureApiSession } from './api'
export type AuthMode='personal'|'demo'|'legacy'
export interface AuthSession {
 mode:AuthMode;authenticated:boolean;setup_required:boolean;username?:string;csrf_token?:string;remember_supported:'browser'
}
export function verifySession(raw:unknown):AuthSession{
 if(!raw||typeof raw!=='object') throw new Error('服务未返回有效会话。')
 const s=raw as Partial<AuthSession>
 if(!['personal','demo','legacy'].includes(String(s.mode))||typeof s.authenticated!=='boolean'||typeof s.setup_required!=='boolean'||
    s.remember_supported!=='browser'||s.authenticated&&s.mode!=='legacy'&&(typeof s.csrf_token!=='string'||!s.csrf_token||typeof s.username!=='string'||!s.username))
   throw new Error('会话协议不匹配，请核对本地服务版本。')
 return s as AuthSession
}
export function acceptSession(raw:unknown):AuthSession{
 const s=verifySession(raw)
 configureApiSession(s.csrf_token,s.mode!=='legacy')
 return s
}
export const session=()=>api<unknown>('/api/v6/auth/session').then(verifySession)
export const authWrite=(endpoint:'setup'|'login'|'logout'|'change-password'|'demo-enter',body:unknown)=>api<unknown>('/api/v6/auth/'+endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(15000)}).then(verifySession)
