"""Explicit model modes; adapter selection never starts a model.

Inline analysis shares a dispatch contract, but authorization, queuing,
immutable evidence, caching and output acceptance remain the API's job. An
Agent work order is an operator handoff, not a provider that a server can call.
OFFLINE is deterministic acceptance, not an emulated model adapter.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path

from . import local_analysis as local, sol
from .model_gateway import GatewayError

TASKS = ("T1", "T2", "T3", "T4", "T5")


class ModelMode(StrEnum):
    LOCAL_QWEN = "LOCAL_QWEN"
    API = "API"
    CODEX_CLI = "CODEX_CLI"
    SOL_AGENT = "SOL_AGENT"
    OFFLINE = "OFFLINE"


@dataclass(frozen=True)
class InlineAdapter:
    mode: ModelMode

    def configured(self, *, public_only=False) -> local.LocalSettings | local.APISettings | sol.SolSettings:
        if self.mode == ModelMode.CODEX_CLI:
            return sol.SolSettings.configured()
        if self.mode == ModelMode.LOCAL_QWEN:
            return local.LocalSettings.configured(public_only=public_only)
        if self.mode == ModelMode.API:
            return local.APISettings.configured(public_only=public_only)
        raise GatewayError("没有可执行的进程内模型适配器。")

    def dispatch_digest(self,settings,task,data):
        if self.mode==ModelMode.CODEX_CLI and isinstance(settings,sol.SolSettings):
            return sol.dispatch_digest(task,data)
        if self.mode==ModelMode.API and isinstance(settings,local.APISettings):
            return local.digest(local.api_payload(settings,task,data)[2])
        if self.mode==ModelMode.LOCAL_QWEN and isinstance(settings,local.LocalSettings):
            compact,reverse=local.compact_payload(task,data)
            # Same local Chat Completions body; never include auth headers.
            return local.digest({"model":settings.gateway.model,
                "messages":[{"role":"system","content":local.prompt(task,data)},
                            {"role":"user","content":local.canonical(compact)}],
                "response_format":{"type":"json_schema","json_schema":{"name":"shipready_"+task.lower(),
                    "strict":True,"schema":local.response_schema(task,reverse,compact)}},
                "max_tokens":settings.max_tokens,"reasoning_effort":"none","temperature":0,"stream":False})
        raise GatewayError("分析适配器与现有模型设置不一致。")

    async def request(self, settings: local.LocalSettings | local.APISettings | sol.SolSettings, task: str,
                      data: dict, *, on_parsing=None,on_event=None) -> local.Response:
        if task not in TASKS:
            raise GatewayError("不支持此分析任务。")
        if self.mode == ModelMode.CODEX_CLI and isinstance(settings, sol.SolSettings):
            return await sol.request_sol(settings, task, data, on_parsing=on_parsing,**({"on_event":on_event} if on_event else {}))
        if self.mode == ModelMode.API and isinstance(settings, local.APISettings):
            return await local.request_api(settings,task,data,on_parsing=on_parsing)
        if self.mode == ModelMode.LOCAL_QWEN and isinstance(settings, local.LocalSettings):
            return await local.request_local(settings, task, data, on_parsing=on_parsing)
        raise GatewayError("分析适配器与现有模型设置不一致。")


_INLINE = {
    "local": InlineAdapter(ModelMode.LOCAL_QWEN),
    "api": InlineAdapter(ModelMode.API),
    "sol": InlineAdapter(ModelMode.CODEX_CLI),
}


def inline_adapter(provider: str) -> InlineAdapter:
    try:
        return _INLINE[provider]
    except KeyError:
        raise GatewayError("没有可执行的进程内模型适配器。") from None


def mode_configurations(*,include_api=False) -> list[dict]:
    """Redacted config observations, never including any credential or probe.

    CLI login and model/server readiness are deliberately not inferred from an
    opt-in flag, an executable path, cache entries, or declared worker results.
    For local Qwen, a present key variable name is replaced by a placeholder
    before validating public settings; its value isn't read by this function.
    """
    from .v2_agent_analysis import enabled as agent_enabled

    def record(mode: ModelMode, state: str, code: str, model: str | None,
               transport: str, *, external: bool = False, trusted_operator: bool = False) -> dict:
        return {"mode": mode.value, "state": state, "reason_code": code, "model": model,
                "dispatch": transport, "tasks": list(TASKS) if model else [], "reachable": None,
                "requires_cloud_consent": external, "requires_trusted_operator": trusted_operator,
                "automatic_cloud_call": False}

    def configured_state(provider,prefix):
        status=local.provider_enablement(provider)
        source=local.provider_configuration_source(provider)
        if status=="DISABLED":return ("DISABLED",prefix+"_DISABLED"),source
        if status=="UNCONFIGURED":
            return ("BLOCKED",prefix+"_DEDICATED_CONFIGURATION_MISSING_OR_INVALID"),source
        try:
            if provider=="local":local.LocalSettings.configured(public_only=True)
            else:local.APISettings.configured(public_only=True)
        except GatewayError:return ("BLOCKED",prefix+"_CONFIGURATION_MISSING_OR_INVALID"),source
        return ("CONFIGURED_UNVERIFIED",prefix+"_NOT_PROBED"),source

    qwen,qwen_source=configured_state("local","LOCAL_QWEN")
    if not sol.enabled():
        cli = ("DISABLED", "CODEX_CLI_DISABLED")
    else:
        # No path access here (it could refer to a removable/remote volume).
        # The existing CLI adapter checks the executable when explicitly used.
        exe = os.getenv("SHIPREADY_CODEX_EXE", "")
        if not exe or "\x00" in exe or not Path(exe).is_absolute():
            cli = ("BLOCKED", "CODEX_CLI_EXECUTABLE_NOT_CONFIGURED")
        else:
            cli = ("CONFIGURED_UNVERIFIED", "CODEX_CLI_EXECUTABLE_AND_LOGIN_NOT_PROBED")
    worker = (("OPERATOR_REQUIRED", "SOL_AGENT_NO_PLATFORM_DISPATCH") if agent_enabled()
              else ("DISABLED", "SOL_AGENT_DISABLED"))
    modes = [
        record(ModelMode.LOCAL_QWEN, *qwen, local.MODEL, "local_http"),
        record(ModelMode.CODEX_CLI, *cli, sol.MODEL, "codex_subprocess", external=True),
        record(ModelMode.SOL_AGENT, *worker, sol.MODEL, "operator_work_order", external=True, trusted_operator=True),
        record(ModelMode.OFFLINE, "AVAILABLE", "DETERMINISTIC_ACCEPTANCE_WITHOUT_MODEL", None, "none"),
    ]

    modes[0].update(configuration_source=qwen_source,
                    auth_mode="NONE_LOOPBACK" if qwen_source==local.QWEN_ENV else "LEGACY_CONFIGURED_KEY")
    if include_api:
        from .v6_model_profile import API_LABEL
        api_state,api_source=configured_state("api","API")
        row=record(ModelMode.API,*api_state,API_LABEL,"configured_http_api",external=True)
        row.update(configuration_source=api_source,auth_mode="CONFIGURED_KEY_PRESENCE_ONLY")
        modes.insert(1,row)
    return modes
