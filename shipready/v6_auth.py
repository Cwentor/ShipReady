"""Local workbench authentication. No target-site credential handling.

The formal launcher selects personal mode; old programmatic QA can use legacy
mode only in unregistered stores. Demo has a separate synthetic identity/store
and issues a guest session after an exact-origin pre-auth CSRF handshake.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse

MODES = {'personal', 'demo', 'legacy'}
SESSION_TTL = 8 * 60 * 60
PREAUTH_TTL = 15 * 60
_USERNAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{2,63}\Z')
_TOKEN = re.compile(r'[0-9a-f]{64}\Z')
_DEMO_NAME = 'demo.viewer'
_ITERATIONS = 600_000
_AUTH_PREFIX = '/api/v6/auth/'
_DEMO_WRITE = frozenset({'/api/v6/demo/reset','/api/v6/demo/qa-flow/run'})


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode('ascii')).hexdigest()


def _pw(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, _ITERATIONS)


def _password_text(value: Any) -> bool:
    if not isinstance(value,str) or len(value)>128 or '\x00' in value:return False
    try:return len(value.encode('utf-8'))<=512
    except UnicodeError:return False


def _password_ok(value: Any) -> bool:
    return _password_text(value) and len(value)>=12


def _name_ok(value: Any) -> bool:
    return isinstance(value, str) and _USERNAME.fullmatch(value) is not None


def _token(value: Any) -> bool:
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


def _response(detail: str, status: int) -> JSONResponse:
    return JSONResponse({'detail': detail}, status_code=status, headers={'Cache-Control':'no-store'})


def requested_mode(explicit: str | None = None) -> str:
    mode = explicit if explicit is not None else os.environ.get('SHIPREADY_V6_MODE', 'personal')
    if mode not in MODES:
        raise RuntimeError('Unsupported workbench authentication mode')
    return mode


class AuthRuntime:
    def __init__(self, directory: Path, mode: str):
        self.directory = directory
        self.path = directory / 'v6-auth.sqlite3'
        self.mode = mode
        self._pre: dict[str, float] = {}
        self._attempts: list[float] = []
        self._lock = asyncio.Lock()
        # Once a genuine account store exists, a legacy launcher cannot bypass it.
        if self.path.exists() or self.path.is_symlink():
            if self.path.is_symlink() or not self.path.is_file():
                raise RuntimeError('Invalid authentication store')
            with self._connection() as db:
                row = db.execute('SELECT mode FROM auth_meta WHERE id=1').fetchone()
            if row is None or row[0] not in ('personal', 'demo'):
                raise RuntimeError('Invalid authentication store identity')
            if mode == 'legacy':
                self.mode = row[0]
            elif row[0] != mode:
                raise RuntimeError('Formal and demo stores must be separate')
        if self.mode != 'legacy':
            directory.mkdir(parents=True, exist_ok=True)
            # Create with owner-only permissions on POSIX; inherited user-folder
            # ACLs on Windows are not promoted to independently qualified ACLs.
            if not self.path.exists():
                fd = os.open(self.path, os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600)
                os.close(fd)
            with self._connection() as db:
                db.executescript('''CREATE TABLE IF NOT EXISTS auth_meta(id INTEGER PRIMARY KEY CHECK(id=1),mode TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS account(id INTEGER PRIMARY KEY CHECK(id=1),username TEXT NOT NULL,salt BLOB NOT NULL,pw BLOB NOT NULL);
                    CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, expires REAL NOT NULL,username TEXT NOT NULL);''')
                db.execute('INSERT OR IGNORE INTO auth_meta(id,mode) VALUES(1,?)',(self.mode,))
                db.execute('DELETE FROM sessions WHERE expires<=?',(time.time(),))
                db.commit()
    def _connection(self):
        # Context manager closes, so connection lifetimes cannot accumulate.
        return closing(sqlite3.connect(self.path, timeout=5))
    @property
    def cookie(self): return 'shipready_v6_'+self.mode+'_session'
    @property
    def pre_cookie(self): return 'shipready_v6_'+self.mode+'_pre'
    def _csrf(self, token: str) -> str:
        return hmac.new(bytes.fromhex(token), b'ShipReady-v6-CSRF:'+self.mode.encode('ascii'), hashlib.sha256).hexdigest()
    def _existing(self):
        if self.mode == 'demo': return (_DEMO_NAME, None, None)
        with self._connection() as db:
            return db.execute('SELECT username,salt,pw FROM account WHERE id=1').fetchone()
    def _session(self, request: Request):
        token=request.cookies.get(self.cookie)
        if not _token(token):return None
        with self._connection() as db:
            row=db.execute('SELECT username FROM sessions WHERE token_hash=? AND expires>?',(_digest(token),time.time())).fetchone()
        return (token,row[0]) if row else None
    def _dto(self, request: Request) -> JSONResponse:
        if self.mode=='legacy':return JSONResponse({'mode':'legacy','authenticated':True,'setup_required':False,'remember_supported':'browser'},headers={'Cache-Control':'no-store'})
        active=self._session(request)
        dto={'mode':self.mode,'authenticated':bool(active),'setup_required':self.mode=='personal' and self._existing() is None,'remember_supported':'browser'}
        if active:
            dto.update(username=active[1],csrf_token=self._csrf(active[0]))
            return JSONResponse(dto,headers={'Cache-Control':'no-store'})
        now=time.monotonic()
        self._pre={k:v for k,v in self._pre.items() if v>now}
        old=request.cookies.get(self.pre_cookie)
        if not _token(old) or old not in self._pre:
            # Bound browser pre-session state; expiry/oldest entry eviction.
            if len(self._pre)>=128:self._pre.pop(next(iter(self._pre)))
            old=secrets.token_hex(32); self._pre[old]=now+PREAUTH_TTL
        dto['csrf_token']=self._csrf(old)
        response=JSONResponse(dto,headers={'Cache-Control':'no-store'})
        response.set_cookie(self.pre_cookie,old,max_age=PREAUTH_TTL,httponly=True,samesite='strict',secure=request.url.scheme=='https',path='/')
        return response
    @staticmethod
    def _same_origin(request: Request) -> bool:
        origin=request.headers.get('origin')
        if not origin:return False
        try:
            expected=urlsplit(str(request.base_url)); actual=urlsplit(origin)
            return (actual.scheme,actual.netloc)==(expected.scheme,expected.netloc) and not (actual.path or actual.query or actual.fragment or actual.username or actual.password)
        except ValueError:return False
    def _csrf_valid(self, request: Request, active=None) -> bool:
        given=request.headers.get('x-shipready-csrf','')
        if not self._same_origin(request) or not _token(given):return False
        if active:return hmac.compare_digest(self._csrf(active[0]),given)
        pre=request.cookies.get(self.pre_cookie)
        return bool(_token(pre) and self._pre.get(pre,0)>time.monotonic() and hmac.compare_digest(self._csrf(pre),given))
    async def _json(self, request: Request):
        if request.headers.get('content-type','').split(';')[0].strip().lower()!='application/json':return None
        try:
            data=bytearray()
            async with asyncio.timeout(3):
                async for chunk in request.stream():
                    data.extend(chunk)
                    if len(data)>4096:return None
            obj=json.loads(data)
            return obj if isinstance(obj,dict) else None
        except (ValueError,TimeoutError,UnicodeError):return None
    def _login_response(self,request:Request,username:str,remember:bool):
        token=secrets.token_hex(32); now=time.time()
        with self._connection() as db:
            # Personal identity changes still revoke every previous session.
            # Independent demo windows share only the fixed synthetic identity;
            # bound concurrent guest sessions without invalidating other tabs.
            if self.mode == 'demo':
                db.execute('DELETE FROM sessions WHERE expires<=?',(now,))
                db.execute('DELETE FROM sessions WHERE token_hash IN (SELECT token_hash FROM sessions ORDER BY expires DESC, token_hash DESC LIMIT -1 OFFSET 127)')
            else:
                db.execute('DELETE FROM sessions')
            db.execute('INSERT INTO sessions VALUES(?,?,?)',(_digest(token),now+SESSION_TTL,username))
            db.commit()
        pre=request.cookies.get(self.pre_cookie)
        if pre:self._pre.pop(pre,None)
        dto={'mode':self.mode,'authenticated':True,'setup_required':False,'username':username,'csrf_token':self._csrf(token),'remember_supported':'browser'}
        response=JSONResponse(dto,headers={'Cache-Control':'no-store'})
        response.set_cookie(self.cookie,token,max_age=SESSION_TTL if remember else None,httponly=True,samesite='strict',secure=request.url.scheme=='https',path='/')
        response.delete_cookie(self.pre_cookie,path='/'); return response
    def _end(self, request: Request, all_sessions=False):
        active=self._session(request)
        if active:
            with self._connection() as db:
                if all_sessions:db.execute('DELETE FROM sessions')
                else:db.execute('DELETE FROM sessions WHERE token_hash=?',(_digest(active[0]),))
                db.commit()
        response=JSONResponse({'mode':self.mode,'authenticated':False,'setup_required':False,'remember_supported':'browser'},headers={'Cache-Control':'no-store'})
        response.delete_cookie(self.cookie,path='/');response.delete_cookie(self.pre_cookie,path='/'); return response
    async def handle(self,request:Request):
        path=request.url.path
        if path==_AUTH_PREFIX+'session' and request.method=='GET':return self._dto(request)
        if self.mode=='legacy':return _response('此兼容实例不提供账号管理；请从正式启动器进入。',409)
        if request.method!='POST':return _response('请求方法不支持。',405)
        active=self._session(request)
        if not self._csrf_valid(request,active):return _response('请求来源或会话校验失败，请重新打开工作台。',403)
        body=await self._json(request)
        if body is None:return _response('请求字段不正确。',422)
        action=path.removeprefix(_AUTH_PREFIX)
        if action=='demo-enter':
            if self.mode!='demo':return _response('仅独立演示实例支持免密码进入。',403)
            if body:return _response('演示入口无需填写任何信息。',422)
            if active:return self._dto(request)
            return self._login_response(request,_DEMO_NAME,False)
        if self.mode=='demo' and action=='login':
            # Compatibility with older clients: accept any bounded dummy login
            # fields, including empty/non-ASCII strings; never bind input to an
            # identity or store it. The normal UI submits no credentials.
            if set(body)-{'username','password','remember'} or any(
                not _password_text(body.get(k,'')) for k in ('username','password')
            ) or type(body.get('remember',False)) is not bool:
                return _response('演示请求字段格式不正确。',422)
            if active:return self._dto(request)
            return self._login_response(request,_DEMO_NAME,False)
        if action=='logout':
            if body or not active:return _response('会话已失效，请重新登录。',401)
            return self._end(request)
        if action=='change-password':
            if self.mode!='personal' or not active:return _response('此操作需要个人账号会话。',403)
            if set(body)!={'current_password','new_password'} or not _password_ok(body['current_password']) or not _password_ok(body['new_password']):return _response('密码长度要求12–128字符。',422)
            async with self._lock:
                row=self._existing(); current=await asyncio.to_thread(_pw,body['current_password'],row[1])
                if not hmac.compare_digest(current,row[2]):return _response('当前密码不正确。',401)
                salt=secrets.token_bytes(16); pw=await asyncio.to_thread(_pw,body['new_password'],salt)
                with self._connection() as db:
                    db.execute('UPDATE account SET salt=?,pw=? WHERE id=1',(salt,pw));db.execute('DELETE FROM sessions');db.commit()
                return self._end(request,True)
        if action not in ('setup','login'):return _response('未知账户操作。',404)
        if active:return _response('请先退出当前账号。',409)
        if set(body)-{'username','password','remember'} or not _name_ok(body.get('username')) or not _password_text(body.get('password')) or type(body.get('remember',False)) is not bool:
            return _response('账号或密码格式不正确。',422)
        name,password=body['username'],body['password']
        async with self._lock:
            now=time.monotonic();self._attempts=[t for t in self._attempts if now-t<60]
            if len(self._attempts)>=5:return _response('尝试次数过多，请稍后手动重试。',429)
            row=self._existing()
            if action=='setup':
                if self.mode!='personal' or row:return _response('账号已建立，请登录。',409)
                if not _password_ok(password):return _response('密码长度要求12–128字符。',422)
                salt=secrets.token_bytes(16); pw=await asyncio.to_thread(_pw,password,salt)
                with self._connection() as db:
                    try:db.execute('INSERT INTO account VALUES(1,?,?,?)',(name,salt,pw));db.commit()
                    except sqlite3.IntegrityError:return _response('账号已建立，请登录。',409)
            else:
                # Equal expensive work for unknown personal account, no user enumeration.
                candidate=await asyncio.to_thread(_pw,password,row[1] if row else b'\0'*16)
                valid=bool(row and hmac.compare_digest(name,row[0]) and hmac.compare_digest(candidate,row[2]))
                if not valid:
                    self._attempts.append(now);return _response('账号或密码不正确。',401)
            self._attempts.clear()
            return self._login_response(request,name,body.get('remember',False) and self.mode=='personal')
    async def gate(self,request:Request):
        """Return rejection/auth response or None to dispatch existing API."""
        path=request.url.path
        # The auth handler can return before Starlette's inner TrustedHost
        # middleware. Enforce the effective local HTTP authority here too.
        if self.mode!='legacy':
            raw_hosts=request.headers.getlist('host')
            if len(raw_hosts)!=1 or not re.fullmatch(r'(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?',raw_hosts[0],re.I):
                return _response('只允许从本机正确的工作台入口访问。',403)
            canonical=os.environ.get('SHIPREADY_V6_ORIGIN')
            if canonical and canonical.rstrip('/')!=f'{request.url.scheme}://{raw_hosts[0]}':
                return _response('工作台来源不匹配，请使用正确入口。',403)
        if path.startswith(_AUTH_PREFIX):return await self.handle(request)
        if self.mode=='legacy':return None
        if path=='/api/health' and request.method=='GET':
            return JSONResponse({'status':'ok','auth_mode':self.mode},headers={'Cache-Control':'no-store'})
        if path=='/api' or path.startswith('/api/') or path in ('/docs','/redoc','/openapi.json'):
            active=self._session(request)
            if not active:return _response('请登录 ShipReady 工作台。',401)
            if request.method not in ('GET','HEAD','OPTIONS'):
                if not self._csrf_valid(request,active):return _response('请求来源或会话校验失败。',403)
                if self.mode=='demo':
                    # Only synthetic QA flow, judgment and reset; no arbitrary target
                    # imports, runs, model calls, or owner-lane activation.
                    allowed=(request.method=='POST' and path in _DEMO_WRITE) or (request.method=='PUT' and re.fullmatch(r'/api/v6/projects/[^/]+/revisions/[^/]+/judgments/[^/]+',path)) or (request.method=='POST' and re.fullmatch(r'/api/v6/projects/[^/]+/revisions/[^/]+/impact-preview',path))
                    if not allowed:return _response('演示仅可操作内置合成测试和记录判断，不允许导入或运行个人项目。',403)
            if self.mode=='demo' and (path.startswith('/api/v2/model') or path.startswith('/api/v2/analysis') or 'model-profile' in path):
                # Do not even disclose personal provider configuration.
                return _response('演示模式不使用模型。',403)
        return None
