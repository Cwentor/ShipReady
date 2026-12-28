"""Split provider configuration; every actual adapter request uses MockTransport."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import os
from threading import Event
from unittest.mock import patch

import httpx
import pytest

from shipready import local_analysis as la, sol, v2_analysis as analysis
from shipready.model_gateway import GatewayError
from shipready.model_dispatch import mode_configurations
from test_v6_model_profile import client, create, authorize, save, preview, submit, wait, task, req, modes, url, ANSWER, LOCAL

# Dedicated local credentials intentionally absent. The old launcher-style
# shared environment may still exist, but must never retarget split lanes.
QWEN={"SHIPREADY_QWEN_ENABLED":"1","SHIPREADY_QWEN_BASE_URL":"http://127.0.0.1:25001/v1",
       "SHIPREADY_QWEN_MODEL":la.MODEL,"SHIPREADY_QWEN_TIMEOUT_S":"2","SHIPREADY_QWEN_MAX_TOKENS":"512"}
DEDICATED_API={"SHIPREADY_API_ENABLED":"1","SHIPREADY_API_PROVIDER_BASE_URL":"https://split-api.example.invalid/v1",
       "SHIPREADY_API_PROVIDER_KEY":"dedicated-synthetic-provider-secret","SHIPREADY_API_MODEL":"configured-dedicated-api",
       "SHIPREADY_API_TIMEOUT_S":"3","SHIPREADY_API_MAX_TOKENS":"384","SHIPREADY_API_TOKEN_FIELD":"max_completion_tokens"}
LEGACY={**LOCAL,"SHIPREADY_API_KEY":"legacy-synthetic-placeholder"}
SPLIT={**LEGACY,**QWEN,**DEDICATED_API}
DATA={"passages":[{"id":"P1","text":"Public synthetic input"}]}


class NoSecretRead(dict):
    def __getitem__(self,key):
        if key in {"SHIPREADY_API_KEY","SHIPREADY_API_PROVIDER_KEY"}:
            raise AssertionError("status or local configuration read an external credential value")
        return super().__getitem__(key)
    def get(self,key,default=None):
        if key in {"SHIPREADY_API_KEY","SHIPREADY_API_PROVIDER_KEY"}:
            raise AssertionError("status or local configuration read an external credential value")
        return super().get(key,default)


def test_independent_environment_and_public_presence_not_credential_reads():
    both=NoSecretRead(SPLIT)
    local=la.LocalSettings.configured(both)
    public_api=la.APISettings.configured(both,public_only=True)
    status_local=la.LocalSettings.configured(both,public_only=True)
    actual_api=la.APISettings.configured(SPLIT)
    assert local.configuration_source==la.QWEN_ENV and local.gateway.api_key==""
    assert local.gateway.endpoint==QWEN["SHIPREADY_QWEN_BASE_URL"]+"/chat/completions"
    assert status_local.preview_only and status_local.gateway.api_key==""
    assert public_api.preview_only and public_api.gateway.api_key=="presence-not-verified"
    assert actual_api.configuration_source==la.API_ENV and actual_api.gateway.api_key==DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"]
    assert actual_api.gateway.endpoint==DEDICATED_API["SHIPREADY_API_PROVIDER_BASE_URL"]+"/chat/completions"
    assert local.gateway.model==la.MODEL and actual_api.gateway.model==DEDICATED_API["SHIPREADY_API_MODEL"]
    assert local.max_tokens==512 and actual_api.max_tokens==384
    assert local.gateway.timeout_s==2 and actual_api.gateway.timeout_s==3
    assert actual_api.gateway.token_field=="max_completion_tokens"
    # Existing env, when no dedicated markers, remains byte/identity compatible.
    old=la.LocalSettings.configured(LEGACY)
    assert old.configuration_source==la.LEGACY_ENV and old.gateway.api_key==LEGACY["SHIPREADY_API_KEY"]
    assert old.cache_fields()=={"endpoint":"http://127.0.0.1:11434/v1/chat/completions","model":la.MODEL,
        "max_tokens":512,"timeout_s":2,"temperature":0,"context_limit":la.MAX_CONTEXT,"schema_version":4}
    assert "configuration_source" not in la.APISettings.configured(LEGACY).cache_fields()
    with patch.object(la.os,"environ",both):
        status={m["mode"]:m for m in mode_configurations(include_api=True)}
        assert status["LOCAL_QWEN"]["state"]=="CONFIGURED_UNVERIFIED"
        assert status["API"]["state"]=="CONFIGURED_UNVERIFIED"
        assert status["API"]["reachable"] is None
    with patch.dict(os.environ,SPLIT):
        assert DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"] not in la.redacted(
            "Synthetic accidental string "+DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"])


def test_missing_invalid_or_typo_dedicated_lane_never_borrows_old_settings():
    # Existing legacy base and credential are valid but cannot rescue the
    # missing/malformed dedicated provider after opting into split mode.
    for environment,adapter in (
        ({**LEGACY,**QWEN},la.APISettings),
        ({**LEGACY,**DEDICATED_API},la.LocalSettings),
        ({**LEGACY,"SHIPREADY_QWEN_TYPO":"1"},la.LocalSettings),
        ({**LEGACY,"SHIPREADY_API_PROVDER_KEY":"typo"},la.APISettings),
        ({**SPLIT,"SHIPREADY_QWEN_MODELL":"typo"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_API_MODELL":"typo"},la.APISettings),
        ({**SPLIT,"SHIPREADY_QWEN_ENABLED":"0"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_API_ENABLED":"0"},la.APISettings),
        ({**SPLIT,"SHIPREADY_API_PROVIDER_KEY":""},la.APISettings),
        ({**SPLIT,"SHIPREADY_API_PROVIDER_BASE_URL":""},la.APISettings),
        ({**SPLIT,"SHIPREADY_API_MODEL":""},la.APISettings),
        ({**SPLIT,"SHIPREADY_QWEN_BASE_URL":"https://remote.invalid/v1"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_QWEN_BASE_URL":"http://localhost:25001/v1"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_QWEN_BASE_URL":"http://127.0.0.1/v1"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_QWEN_BASE_URL":"http://127.0.0.1:25001/other"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_QWEN_MODEL":"alternate-model"},la.LocalSettings),
        ({**SPLIT,"SHIPREADY_API_PROVIDER_BASE_URL":"http://remote.invalid/v1"},la.APISettings),
    ):
        with pytest.raises(GatewayError):adapter.configured(environment)


def test_simultaneous_provider_config_switch_project_without_restart(client):
    p=create(client);other=create(client,"Second split project")
    authorize(client,p);authorize(client,other)
    seen=[]
    local_func,api_func=la.request_local,la.request_api
    def reply(request,provider):
        wire=json.loads(request.content)
        seen.append((provider,str(request.url),wire["model"],request.headers.get("Authorization")))
        # No credential or host in model data, only the configured transport.
        assert DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"] not in json.dumps(wire)
        assert LEGACY["SHIPREADY_API_KEY"] not in json.dumps(wire)
        assert wire["response_format"]["json_schema"]["strict"] is True
        return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(ANSWER,ensure_ascii=False)},
                                                   "finish_reason":"stop"}]})
    async def local_adapter(settings,task,data,**kw):
        return await local_func(settings,task,data,transport=httpx.MockTransport(lambda r:reply(r,"local")),**kw)
    async def api_adapter(settings,task,data,**kw):
        return await api_func(settings,task,data,transport=httpx.MockTransport(lambda r:reply(r,"api")),**kw)
    with patch.dict(os.environ,SPLIT),patch.object(la,"request_local",side_effect=local_adapter) as local,          patch.object(la,"request_api",side_effect=api_adapter) as api,patch.object(sol,"request_sol") as cli:
        selection=save(client,p,"LOCAL_QWEN")
        states=modes(selection)
        assert states["LOCAL_QWEN"]["state"]=="CONFIGURED_UNVERIFIED" and states["LOCAL_QWEN"]["configuration_source"]==la.QWEN_ENV
        assert states["LOCAL_QWEN"]["auth_mode"]=="NONE_LOOPBACK"
        assert states["API"]["state"]=="CONFIGURED_UNVERIFIED" and states["API"]["configuration_source"]==la.API_ENV
        assert states["API"]["auth_mode"]=="CONFIGURED_KEY_PRESENCE_ONLY"
        assert all(states[m]["reachable"] is None for m in ("LOCAL_QWEN","API"))
        text=json.dumps(selection)
        for forbidden in (DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"],LEGACY["SHIPREADY_API_KEY"],
                          DEDICATED_API["SHIPREADY_API_PROVIDER_BASE_URL"],QWEN["SHIPREADY_QWEN_BASE_URL"]):
            assert forbidden not in text
        assert not seen
        # API is configured concurrently but not selected/authorized by local-only policy.
        unauthorized={**task(p,"api"),"cloud_consent":True}
        denied=preview(client,unauthorized)
        assert denied["status"]=="blocked" and denied["model_input"]=={}
        submit(client,unauthorized,denied,status=403)
        local_body=task(p);local_preview=preview(client,local_body)
        assert local_preview["status"]=="ready" and local_preview["local_only"]
        first=wait(client,submit(client,local_body,local_preview))
        assert first["status"]=="complete" and first["dispatch_receipt"]["provider"]=="LOCAL_QWEN"
        # Same project explicitly switches lanes, no process restart/env changes.
        selected=save(client,p,"API","EXTERNAL_EXPLICIT",version=1)
        assert selected["profile_version"]==2
        body=task(p,"api");pv=preview(client,body)
        assert pv["status"]=="ready" and not pv["local_only"]
        submit(client,body,pv,status=403)
        second=wait(client,submit(client,{**body,"cloud_consent":True},pv))
        assert second["status"]=="complete" and second["dispatch_receipt"]["provider"]=="API"
        assert req(client,"GET","/api/v2/analysis/"+first["job_id"])["status"]=="complete"
        # Other project can keep its independently selected local channel.
        save(client,other,"LOCAL_QWEN")
        other_body=task(other);other_done=wait(client,submit(client,other_body,preview(client,other_body)))
        assert other_done["status"]=="complete"
        assert local.await_count==2 and api.await_count==1
        assert seen==[
            ("local",QWEN["SHIPREADY_QWEN_BASE_URL"]+"/chat/completions",la.MODEL,None),
            ("api",DEDICATED_API["SHIPREADY_API_PROVIDER_BASE_URL"]+"/chat/completions",DEDICATED_API["SHIPREADY_API_MODEL"],
             "Bearer "+DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"]),
            ("local",QWEN["SHIPREADY_QWEN_BASE_URL"]+"/chat/completions",la.MODEL,None)]
        cli.assert_not_called()


def test_local_only_and_missing_dedicated_configuration_zero_dispatch(client):
    p=create(client);authorize(client,p)
    with patch.dict(os.environ,SPLIT),patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        # API configured remote but locally restricted: no fallback to Qwen.
        state=save(client,p,"API")
        assert not modes(state)["API"]["policy_permitted"]
        body={**task(p,"api"),"cloud_consent":True}
        submit(client,body,preview(client,body),status=403)
        # Remove dedicated key while shared legacy key remains present.
        save(client,p,"API","EXTERNAL_EXPLICIT",version=1)
        os.environ.pop("SHIPREADY_API_PROVIDER_KEY")
        status=req(client,"GET",url(p))
        assert modes(status)["API"]["state"]=="BLOCKED"
        assert modes(status)["LOCAL_QWEN"]["state"]=="CONFIGURED_UNVERIFIED"
        pv=preview(client,body)
        assert pv["status"]=="blocked"
        done=submit(client,body,pv)
        assert done["status"]=="blocked" and done["calls"]==0
        # With only API enabled, Qwen doesn't reuse the legacy loopback.
        save(client,p,"LOCAL_QWEN",version=2)
        os.environ.pop("SHIPREADY_QWEN_ENABLED")
        assert modes(req(client,"GET",url(p)))["LOCAL_QWEN"]["state"]=="BLOCKED"
        local_body=task(p);pv=preview(client,local_body)
        assert pv["status"]=="blocked"
        assert submit(client,local_body,pv)["calls"]==0
        local.assert_not_called();api.assert_not_called();cli.assert_not_called()


@pytest.mark.parametrize("kind",["local","api"])
def test_queued_split_setting_change_prevents_dispatch(client,kind):
    p=create(client);authorize(client,p)
    start,release=Event(),Event()
    @asynccontextmanager
    async def delayed():
        start.set();await asyncio.to_thread(release.wait,5);yield
    with patch.dict(os.environ,SPLIT),patch.object(analysis,"model_call_lock",side_effect=delayed),          patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        try:
            save(client,p,"LOCAL_QWEN" if kind=="local" else "API","LOCAL_ONLY" if kind=="local" else "EXTERNAL_EXPLICIT")
            body={**task(p,kind),**({"cloud_consent":True} if kind=="api" else {})}
            pv=preview(client,body);assert pv["status"]=="ready"
            created=submit(client,body,pv)
            assert start.wait(3)
            if kind=="local":
                # Split→legacy cannot reuse the queued routing identity, even
                # with a working legacy local adapter.
                for key in list(QWEN)+list(DEDICATED_API):os.environ.pop(key)
            else:
                # Same destination/model, different actual credential: do not
                # use stale consent or key. Only in-memory equality tested.
                os.environ["SHIPREADY_API_PROVIDER_KEY"]="different-synthetic-credential"
            release.set()
            ended=wait(client,created)
            assert ended["status"]=="blocked" and ended["calls"]==0
            assert "dispatch_requested" not in ended["dispatch_receipt"]["events"]
            assert "different-synthetic-credential" not in json.dumps(ended)
            local.assert_not_called();api.assert_not_called();cli.assert_not_called()
        finally:release.set()


@pytest.mark.asyncio
async def test_split_adapters_redirect_rejected_without_credentials_crossing():
    with patch.dict(os.environ,SPLIT):
        local_settings=la.LocalSettings.configured()
        api_settings=la.APISettings.configured()
        for provider,settings,request_model in (("local",local_settings,la.request_local),("api",api_settings,la.request_api)):
            seen=[]
            def handler(request):
                seen.append(request)
                return httpx.Response(302,headers={"Location":"https://other-unapproved.example.invalid/v1/chat/completions"})
            with pytest.raises(GatewayError):
                await request_model(settings,"T1",DATA,transport=httpx.MockTransport(handler))
            assert len(seen)==1
            if provider=="local":
                assert str(seen[0].url)==QWEN["SHIPREADY_QWEN_BASE_URL"]+"/chat/completions"
                assert "Authorization" not in seen[0].headers
            else:
                assert str(seen[0].url)==DEDICATED_API["SHIPREADY_API_PROVIDER_BASE_URL"]+"/chat/completions"
                assert seen[0].headers["Authorization"]=="Bearer "+DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"]
        # Direct-constructed mistaken local settings must not send any remote key.
        bad=replace(local_settings,gateway=replace(local_settings.gateway,api_key=DEDICATED_API["SHIPREADY_API_PROVIDER_KEY"]))
        with pytest.raises(GatewayError):
            await la.request_local(bad,"T1",DATA,transport=httpx.MockTransport(lambda _:pytest.fail("cross-provider key sent")))
        for settings,adapter in ((la.LocalSettings.configured(public_only=True),la.request_local),
                                 (la.APISettings.configured(public_only=True),la.request_api)):
            with pytest.raises(GatewayError):
                await adapter(settings,"T1",DATA,transport=httpx.MockTransport(lambda _:pytest.fail("public preview called model")))
