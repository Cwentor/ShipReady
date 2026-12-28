"""Pure boundary controls for public problem-card joins. Real browser smoke
and independent QA cover the persisted evidence route separately."""
from shipready.problem_cards import assemble_cards

SCOPE={"project_id":"p1","revision":"r1","run_id":"run1"}
CASE={"case_id":"c1","case_version":2,"rule_digest":"rule","title":"Create task"}
def make():
    run={**SCOPE,"status":"FAIL","planned_cases":[CASE],"cases":[CASE],
         "evidence":[{ "evidence_id":e,"case_id":"c1","assertion_id":a,"kind":"observation","available":True}
                     for e,a in [("e1","a1"),("e2","a2"),("et","trace")]]
                    +[{"evidence_id":"other","case_id":"c2","assertion_id":"a1","available":True}],
         "verdict_ledger":{"entries":[{**CASE,"assertion_id":"a1","assertion_status":"FAIL",
                                       "execution_status":"EXECUTED","evidence_status":"COMPLETE"}]}}
    f=lambda a,e:{**SCOPE,**CASE,"assertion_id":a,"status":"FAIL" if a=="a1" else "UNKNOWN",
                  "verification_status":"VERIFIED_FAILURE" if a=="a1" else "VERIFIED_OBSERVATION",
                  "expected":10,"actual":5,"evidence_ids":[e],"steps":[{"action":"click"}],"limitations":[]}
    facts={**SCOPE,"status":"AVAILABLE","problems":[f("a1","e1"),f("a2","e2")],"limitations":[]}
    def source(e,r):
        return {"project_id":"p1","revision":"r1","ref_id":r,"case_ids":["c1"],"evidence_ids":[e],
                "path":"src/main.ts","symbol":r,"start_line":1,"end_line":2,"reason":"static candidate","basis":"static"}
    src={**SCOPE,"source_binding":"verified","source_refs":[source("e1","r-a"),source("e2","r-b")]}
    def path(r,case):
        return {"id":r,"changed_object":{"ref_id":r,"name":r},"candidate_only":True,
                "regression_scope":"precise_static","regression_case_versions":{case:1},"relation":{"steps":[]}}
    imp={**SCOPE,"impact_paths":[path("r-a","related1"),path("r-b","related2")],"unverified_dimensions":[]}
    advice={**SCOPE,"problems":[{**CASE,"suggestions":[{"source_ref_id":"r-a","evidence_ids":["e1"],"change":"A"},
                                              {"source_ref_id":"r-b","evidence_ids":["e2"],"change":"B"}],
                               "inferences":[],"retest":{"status":"NOT_RUN"}}]}
    return run,facts,src,imp,advice

def test_two_assertions_never_join_by_case_only():
    run,facts,src,imp,adv=make()
    result=assemble_cards(run,facts,src,imp,adv,include_analysis=True)
    a,b=result["cards"]
    assert result["counts"]=={"CONFIRMED":1,"OBSERVED":1,"BLOCKED":0,"UNVERIFIED":0}
    assert a["source_candidates"][0]["ref_id"]=="r-a" and b["source_candidates"][0]["ref_id"]=="r-b"
    assert a["suggestions"][0]["change"]=="A" and b["suggestions"][0]["change"]=="B"
    assert a["regression"]["precise_case_versions"]=={"related1":1}
    assert b["regression"]["precise_case_versions"]=={"related2":1}
    assert result["model_calls"]==0 and result["auto_apply"] is False

def test_wrong_run_scope_refused_and_partial_proof_not_rescued():
    run,facts,src,imp,adv=make()
    src["run_id"]="other";adv["project_id"]="wrong"
    facts["problems"][0]["evidence_ids"].append("other")
    r=assemble_cards(run,facts,src,imp,adv,include_analysis=True)
    assert r["cards"][0]["status_group"]=="UNVERIFIED"
    assert r["cards"][0]["actual"] is None and r["cards"][0]["source_candidates"]==[]
    assert r["cards"][0]["suggestions"]==[]
    assert len(r["limitations"])>=2

def test_fake_current_failure_and_retired_history_do_not_create_verified_card():
    run,facts,src,imp,adv=make()
    run["verdict_ledger"]["entries"][0]["evidence_status"]="MISSING"
    run["evidence"][0]["available"]=False
    r=assemble_cards(run,facts,src,imp,adv)
    assert r["cards"][0]["status_group"]=="UNVERIFIED"
    assert r["cards"][0]["evidence"]==[]
    assert not r["cards"][0]["regression"]["precise_case_versions"]
    assert r["cards"][0]["runtime_root_cause_confirmed"] is False

def test_different_case_version_and_facts_scope_rejected():
    run,facts,src,imp,adv=make()
    facts["problems"][0]["case_version"]=1
    assert len(assemble_cards(run,facts,src,imp,adv)["cards"])==1
    facts["revision"]="r-old"
    assert assemble_cards(run,facts,src,imp,adv)["cards"]==[]

def test_current_run_known_scope_limited_to_three_candidates():
    run,facts,src,imp,adv=make()
    src["source_refs"]=[dict(src["source_refs"][0],ref_id=f"candidate{i}") for i in range(6)]
    r=assemble_cards(run,facts,src,imp,adv)
    assert len(r["cards"][0]["source_candidates"])==3
    assert r["cards"][1]["source_candidates"]==[]

def test_selected_behavior_comparison_does_not_promote_deployment_or_patch():
    run,facts,src,imp,adv=make()
    obs={**SCOPE,**CASE,"assertion_id":"a1","kind":"text","expected":10,"actual":5,"status":"FAIL"}
    after={**obs,"run_id":"run2","revision":"r2","actual":10,"status":"PASS"}
    row={"case_id":"c1","classification":"FIXED","reason":"SAME_RULE_WITH_VERIFIED_EVIDENCE",
         "baseline":CASE,"current":CASE,"baseline_observations":[obs],"current_observations":[after]}
    comparison={"project_id":"p1","baseline_run_id":"run1","current_run_id":"run2",
                "baseline_revision":"r1","current_revision":"r2","cases":[row]}
    result=assemble_cards(run,facts,src,imp,adv,comparison=comparison)
    actual=result["cards"][0]["observed_comparison"]
    assert actual["status"]=="VERIFIED_BEHAVIOR_COMPARISON" and actual["current_status"]=="PASS"
    assert not actual["patch_bound"] and not actual["deployment_binding_verified"] and not actual["business_certification"]
    assert result["cards"][1]["observed_comparison"] is None
    comparison["project_id"]="wrong"
    assert assemble_cards(run,facts,src,imp,adv,comparison=comparison)["cards"][0]["observed_comparison"] is None
    comparison["project_id"]="p1";row["current"]={**CASE,"case_version":3}
    assert assemble_cards(run,facts,src,imp,adv,comparison=comparison)["cards"][0]["observed_comparison"] is None

def test_shared_symbol_projects_only_exact_card_proof_after_validating_all_ref_cases():
    run,facts,src,imp,adv=make()
    other_case={"case_id":"c2","case_version":1,"title":"Other caller","rule_digest":"rule2"}
    run["cases"].append(other_case);run["planned_cases"].append(other_case)
    run["evidence"][-1].update(assertion_id="b1",kind="observation")
    run["evidence"].append({"evidence_id":"other2","case_id":"c2","assertion_id":"b1","kind":"screenshot","available":True})
    # The candidate originates from one exact function shared by two actual
    # cases. The current card must show only its own assertion proof.
    src["source_refs"][0].update(case_ids=["c1","c2"],evidence_ids=["e1","other","other2"])
    result=assemble_cards(run,facts,src,imp,adv,include_analysis=True)
    primary=result["cards"][0]
    assert primary["source_candidates"][0]["ref_id"]=="r-a"
    assert primary["source_candidates"][0]["evidence_ids"]==["e1"]
    assert primary["suggestions"][0]["change"]=="A"
    assert primary["regression"]["precise_case_versions"]=={"related1":1}
    assert all("other" not in r["evidence_ids"] for r in primary["source_candidates"])
    # An extra unverified/foreign evidence is not salvaged by trimming.
    src["source_refs"][0]["evidence_ids"].append("absent")
    assert assemble_cards(run,facts,src,imp,adv)["cards"][0]["source_candidates"]==[]
    src["source_refs"][0]["evidence_ids"].pop()
    run["evidence"][-1]["available"]=False
    assert assemble_cards(run,facts,src,imp,adv)["cards"][0]["source_candidates"]==[]
    run["evidence"][-1]["available"]=True
    src["source_refs"][0]["case_ids"]=["c1","not-in-run"]
    assert assemble_cards(run,facts,src,imp,adv)["cards"][0]["source_candidates"]==[]
