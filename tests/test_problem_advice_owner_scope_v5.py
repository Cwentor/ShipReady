"""Mocked role04 projection boundary, not a real owner execution claim."""
from copy import deepcopy
from unittest.mock import patch
from shipready import problem_advice as pa, runtime_events

def test_owner_private_receipts_are_not_ordinary_evidence_or_code_attribution():
    scope={"project_id":"p1","revision":"rev1","run_id":"run1"}
    case={"case_id":"c1","case_version":1,"rule_digest":"a"*64,"title":"Approved synthetic operation"}
    run={**scope,"owner_operation_ledger":{**scope,"status":"FAIL","evidence_status":"COMPLETE",
                                             "case_id":"c1","case_version":1}}
    proof={"kind":"private_owner_receipt","evidence_id":"receipt1","evidence_digest":"b"*64}
    problem={**scope,**case,"kind":"OWNER_OPERATION_INVARIANT","status":"FAIL",
             "verification_status":"VERIFIED_FAILURE","independent_readback":True,
             "expected":{"count":1},"actual":{"count":2},"evidence_ids":["receipt1"],"evidence_refs":[proof]}
    projection={**scope,"schema":"shipready.problem-facts/v1","problems":[problem]}
    with patch.object(runtime_events,"build_problem_facts",create=True,return_value=projection):
        result,=pa._owner_cards(run,{"c1":case})
        assert result["facts"][0]["evidence_ids"]==[] and result["facts"][0]["owner_receipt_refs"]==[proof]
        assert result["candidates"]==[] and result["inferences"]==[]
        assert result["retest"]["status"]=="NOT_RUN" and all(s["before"] is None and s["after"] is None for s in result["suggestions"])
    for bad in ({"run_id":"other"},{"project_id":"other"},{"case_version":2},{"independent_readback":False},
                {"verification_status":"VERIFIED_OBSERVATION"},{"evidence_ids":["wrong"]},
                {"evidence_refs":[{"kind":"screenshot","evidence_id":"receipt1","evidence_digest":"b"*64}]}):
        changed={**projection,"problems":[{**problem,**bad}]}
        with patch.object(runtime_events,"build_problem_facts",create=True,return_value=changed):
            assert pa._owner_cards(run,{"c1":case})==[]
    with patch.object(runtime_events,"build_problem_facts",create=True,return_value=projection):
        assert pa._owner_cards({**run,"owner_operation_ledger":{**run["owner_operation_ledger"],"evidence_status":"UNVERIFIED"}},{"c1":case})==[]
