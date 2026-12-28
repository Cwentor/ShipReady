"""Budget call compatibility; no provider transport is executed."""
from __future__ import annotations
import os
from unittest.mock import patch

import pytest
from shipready import local_analysis as la, sol
from test_v6_model_profile import client, create, save, authorize, preview, task, LOCAL, API


@pytest.mark.parametrize("provider,budget", [("local",512),("api",la.MAX_OUTPUT),("api",512)])
def test_preview_default_or_explicit_output_bound(client,provider,budget):
    p=create(client)
    env={**(LOCAL if provider=="local" else API),"SHIPREADY_MODEL_MAX_TOKENS":str(budget)}
    with patch.dict(os.environ,env),patch.object(la,"fits",wraps=la.fits) as fit, \
         patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        if provider=="api":save(client,p,"API","EXTERNAL_EXPLICIT")
        # Local remains legacy with old two-argument default guard even when
        # actual provider cap is smaller; the adapter rechecks its real cap.
        authorize(client,p)
        pv=preview(client,task(p,provider))
        assert pv["status"]=="ready" and pv["cost"]["max_output_tokens"]==budget,pv
        args=fit.call_args.args
        assert args[:1]==("T1",)
        assert len(args)==(3 if provider=="api" and budget!=la.MAX_OUTPUT else 2)
        if len(args)==3:assert args[2]==budget
        local.assert_not_called();api.assert_not_called();cli.assert_not_called()


def test_explicit_api_fit_rejects_byte_overflow_preserves_configured_bound(client):
    p=create(client)
    budget=512
    with patch.dict(os.environ,{**API,"SHIPREADY_MODEL_MAX_TOKENS":str(budget)}), \
         patch.object(la,"request_local") as local,patch.object(la,"request_api") as api,patch.object(sol,"request_sol") as cli:
        save(client,p,"API","EXTERNAL_EXPLICIT");authorize(client,p)
        # Only the calculated byte-count seam is mocked, not fits(). The
        # actual conservative arithmetic exercises the configured bound
        # at its exact accepted/rejected edge in the real preview route.
        maximum=la.MAX_CONTEXT-budget-128
        with patch.object(la,"input_size",return_value=maximum):
            assert not la.fits("T1",{})
            assert la.fits("T1",{},budget)
            assert preview(client,task(p,"api"))["status"]=="ready"
        with patch.object(la,"input_size",return_value=maximum+1):
            assert not la.fits("T1",{},budget)
            too_large=preview(client,task(p,"api"))
            assert too_large["status"]=="blocked" and any("超出" in t for t in too_large["limitations"]),too_large
        local.assert_not_called();api.assert_not_called();cli.assert_not_called()
