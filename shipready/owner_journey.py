"""Ordinary UI journey collector, separate from double-key operation oracle.

No endpoint, credentials, automatic registration or live approval is provided.
A local, qualified controller must perform the approved action in the supplied
callback. This module captures actual browser-local facts; its output alone is
never proof of a qualified owner run, independent DB read or business verdict.
DRILL/fixture data is explicitly non-owner. No raw body, key, token, DOM text
or credential is returned; selectors come only from the installed controller.
"""
from __future__ import annotations

import asyncio
from hashlib import sha256
from hmac import digest as hmac_digest
import re
from secrets import token_bytes
from uuid import uuid4

from .observation_contract import SCOPE_FIELDS, validate_scope, digest_valid, identifier
from .runtime_trace import safe_policy_path

SCHEMA="shipready.ordinary-client-diagnostic/v1"
SCOPE=(*SCOPE_FIELDS,"rule_digest","plan_digest","target_build")
PHASES=frozenset({"login","ordinary_create","detail","refresh","logout","relogin",
    "relogin_detail","read_only_login","read_only_view","denied_write","new_intent",
    "repeat_intent","select_object","switch_object"})
GESTURES=frozenset({"CLICK","FOCUSED_BUTTON_ENTER","INPUT_ENTER","NATIVE_FORM",
    "RELOAD","NAVIGATE","OBSERVE_ONLY"})
_ROLE=re.compile(r"role_[0-9a-f]{32}\Z",re.ASCII)
_ID_VALUE=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z",re.ASCII)
_ORIGIN=re.compile(r"http://127[.]0[.]0[.]1:([1-9][0-9]{0,4})\Z",re.ASCII)


def _new(prefix):return prefix+"_"+uuid4().hex


class BrowserJourneyObserver:
    """Controller-owned observer with real page/context identity per journey.

    This does not replace OwnerTargetRuntime isolation/approval. It cannot
    register, accept, or authorize a run. Only the trusted runner may install
    it, and a separate verifier must resolve signed/hashed independent
    observations under the same scope before making any business comparison.
    Fixture-only DRILL is default; no output claims independent verification.
    """
    def __init__(self,scope:dict,approved_origin:str,*,digest_key:bytes|None=None,
                 fixture_only:bool=True):
        if (not validate_scope(scope) or not all(digest_valid(scope.get(k)) for k in
                ("rule_digest","plan_digest","target_build"))):
            raise ValueError("JOURNEY_SCOPE_INVALID")
        m=_ORIGIN.fullmatch(approved_origin) if isinstance(approved_origin,str) else None
        if not m or int(m[1])>65535:
            raise ValueError("JOURNEY_ORIGIN_INVALID")
        if digest_key is not None and (type(digest_key) is not bytes or len(digest_key)!=32):
            raise ValueError("JOURNEY_DIGEST_KEY_INVALID")
        self._scope={k:scope[k] for k in SCOPE}
        self._origin=approved_origin
        self._key=digest_key or token_bytes(32)
        self._fixture_only=fixture_only is not False
        self._clock_id=_new("clk")
        self._contexts={}
        self._pages={}
        self._attempts=set()
        self._seq=0
        self._running=False

    def _identity(self,page,role_ref):
        # Bind actual objects, not a caller-specified page string.
        context=page.context
        existing=self._contexts.get(context)
        if existing and existing[0]!=role_ref:
            raise ValueError("JOURNEY_ROLE_CONTEXT_REUSED")
        if not existing:
            if len(self._contexts)>=4:raise ValueError("JOURNEY_CONTEXT_LIMIT")
            self._contexts[context]=(role_ref,_new("ctx"))
        if page not in self._pages:
            if len(self._pages)>=8:raise ValueError("JOURNEY_PAGE_LIMIT")
            self._pages[page]=_new("pg")
        return self._contexts[context][1],self._pages[page]

    async def observe(self,page,*,phase,role_ref,gesture_kind,method,path,action,
                      causal_after=None,logical_id_locator=None,visible_locator=None,
                      timeout_ms=3500,settle_ms=400):
        """Execute exactly one caller-approved local action; do not retry.

        The callback receives no request data and may perform only the action
        already approved by the separate controller. Absence of a request is
        NO_MATCH, not proof of persistence or correct role authorization.
        """
        if (phase not in PHASES or phase in self._attempts or self._running or
                not isinstance(role_ref,str) or not _ROLE.fullmatch(role_ref) or gesture_kind not in GESTURES
                or method not in {"GET","POST","PATCH","DELETE","PUT","HEAD"}
                or not safe_policy_path(path) or not callable(action)
                or (causal_after is not None and not identifier(causal_after))
                or type(timeout_ms) is not int or not 100<=timeout_ms<=5000
                or type(settle_ms) is not int or not 0<=settle_ms<=1000):
            raise ValueError("JOURNEY_ACTION_INVALID")
        context_id,page_id=self._identity(page,role_ref)
        self._attempts.add(phase)
        self._running=True
        self._seq+=1
        seq=self._seq
        op_id=_new("op")
        obs_id=_new("obs")
        invalid=False
        complete={}
        pending={}
        matched=[]
        listeners=[]
        target=self._origin+path
        dispatched=False
        logical_digest=None
        visible=None

        def start(req):
            nonlocal invalid
            try:
                if req.url!=target or req.method!=method:return
                # Distinguish resource type from physical gesture; never
                # classify a native document navigation as XHR or fetch.
                if (req.frame!=page.main_frame or req.redirected_from is not None
                        or req.resource_type not in ("document","xhr","fetch") or
                        req in pending or len(matched)>=32):
                    invalid=True;return
                request_id=_new("rq")
                pending[req]=(request_id,req.resource_type)
                matched.append(request_id)
            except Exception:invalid=True

        def finished(req):
            if req in pending:
                ident,kind=pending.pop(req)
                complete[ident]=(req,kind)

        def failed(req):
            nonlocal invalid
            if req in pending:
                pending.pop(req)
                invalid=True

        rows=[]
        try:
            for event,fn in (("request",start),("requestfinished",finished),("requestfailed",failed)):
                page.on(event,fn)
                listeners.append((event,fn))
            # Actual Playwright action is supplied by a trusted local adapter,
            # never manufactured from a receipt or string sent by a target.
            await asyncio.wait_for(action(),timeout=timeout_ms/1000)
            dispatched=True
            if settle_ms:await page.wait_for_timeout(settle_ms)
            if logical_id_locator is not None:
                if await logical_id_locator.count()==1 and await logical_id_locator.is_visible():
                    value=(await logical_id_locator.inner_text(timeout=1000)).strip()
                    if _ID_VALUE.fullmatch(value):
                        logical_digest=hmac_digest(self._key,value.encode("ascii"),sha256).hex()
                    else:invalid=True
                else:invalid=True
            if visible_locator is not None:
                count=await visible_locator.count()
                if count==0:visible=False
                elif count==1:visible=bool(await visible_locator.is_visible())
                else:invalid=True
        except Exception:
            invalid=True
        finally:
            for event,fn in listeners:
                try:page.remove_listener(event,fn)
                except Exception:invalid=True
            invalid|=bool(pending)
            for ident in matched:
                if ident not in complete:
                    invalid=True;continue
                req,resource_type=complete[ident]
                try:
                    reply=await asyncio.wait_for(req.response(),timeout=1)
                    if (reply is None or reply.from_service_worker or req.redirected_to is not None
                            or not 100<=reply.status<=599 or 300<=reply.status<400):
                        invalid=True;continue
                    rows.append({"request_id":ident,"method":method,
                                 "path_digest":hmac_digest(self._key,path.encode("ascii"),sha256).hex(),
                                 "resource_type":resource_type,"status":reply.status})
                except Exception:invalid=True
            pending.clear();complete.clear();listeners.clear()
            self._running=False
        # No per-key data, body, raw logical ID, response payload or credentials.
        return {"schema":SCHEMA,**self._scope,"observation_id":obs_id,"phase":phase,
                "role_ref":role_ref,"context_id":context_id,"page_id":page_id,
                "operation_id":op_id,"clock_id":self._clock_id,"seq":seq,
                "causal_after":causal_after,"gesture_kind":gesture_kind,
                "action_dispatched":dispatched,"observation_status":"UNVERIFIED" if invalid else
                    ("OBSERVED" if rows else "NO_MATCH"),
                "requests":rows if not invalid else [],
                "request_count":len(rows) if not invalid else None,
                "logical_id_digest":logical_digest if not invalid else None,
                "ui_target_visible":visible if not invalid else None,
                "completeness":"PARTIAL" if invalid else "COMPLETE",
                "source_kind":"client_observed","independently_verified":False,
                "fixture_only":self._fixture_only,"business_verdict":"UNKNOWN"}

    async def observe_ui(self,page,*,phase,role_ref,gesture_kind,method,path,
                         locator=None, navigation_path=None,causal_after=None,
                         logical_id_locator=None,visible_locator=None,timeout_ms=3500,settle_ms=400):
        """Finite Playwright actions for a separately authorized controller.

        Does not fill secrets or issue API requests. Native-form means a real
        click on a submit control associated with a form; whether submit
        actually navigated is still determined by observed request resources.
        """
        async def action():
            if gesture_kind=="OBSERVE_ONLY":
                return
            if gesture_kind=="NAVIGATE":
                if not safe_policy_path(navigation_path):raise ValueError
                await page.goto(self._origin+navigation_path,wait_until="domcontentloaded",timeout=timeout_ms)
                return
            if gesture_kind=="RELOAD":
                from urllib.parse import urlsplit
                p=urlsplit(page.url)
                if p.scheme+"://"+p.netloc!=self._origin:raise ValueError
                await page.reload(wait_until="domcontentloaded",timeout=timeout_ms)
                return
            if locator is None or await locator.count()!=1 or not await locator.is_visible():
                raise ValueError("JOURNEY_LOCATOR_NOT_UNIQUE")
            if gesture_kind in ("FOCUSED_BUTTON_ENTER","INPUT_ENTER","NATIVE_FORM"):
                info=await locator.evaluate("""el => ({
                    tag:el.tagName.toLowerCase(),type:el.type||'',form:!!el.form
                })""")
                tag=info.get("tag")
                typ=info.get("type")
                is_button=(tag=="button" or (tag=="input" and typ in ("button","submit","reset")))
                if gesture_kind=="FOCUSED_BUTTON_ENTER":
                    if not is_button:raise ValueError
                elif gesture_kind=="INPUT_ENTER":
                    if tag!="input" or is_button:raise ValueError
                elif not is_button or typ!="submit" or info.get("form") is not True:
                    raise ValueError
            if gesture_kind in ("FOCUSED_BUTTON_ENTER","INPUT_ENTER"):
                await locator.focus(timeout=timeout_ms)
                await locator.press("Enter",timeout=timeout_ms)
            elif gesture_kind in ("CLICK","NATIVE_FORM"):
                await locator.click(timeout=timeout_ms)
            else:raise ValueError
        return await self.observe(page,phase=phase,role_ref=role_ref,gesture_kind=gesture_kind,
            method=method,path=path,action=action,causal_after=causal_after,
            logical_id_locator=logical_id_locator,visible_locator=visible_locator,
            timeout_ms=timeout_ms,settle_ms=settle_ms)
