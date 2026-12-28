# Problem advice navigation (V5 role01)

## Read-only API and UI

Register the router in `shipready.problem_advice` under `/api/v2`. The main
problem-card aggregator can call the same service directly:

`problem_advice_for_run(run_id, *, project_id=None, revision=None, case_id=None, retest_run_id=None)`

- GET `/api/v2/runs/{run_id}/problem-advice`, optional explicit query parameters
  above. Wrong project, run, revision or unpinned case fails closed. The
  response schema is `ProblemAdvice/v1`, including `model_calls:0`,
  `advisory_only:true`, `auto_apply:false`, `problems[]`, limitations.
- Each problem has pinned `case_id`, `case_version`, `rule_digest`, title,
  status, `business_failure_verified`, facts, max three verified snapshot
  candidates, inferences, unknowns, suggestions, related versioned case cards,
  and retest view. Program facts use verified per-assertion IDs and signed
  numeric differences; a measured failure without a complete independent
  oracle ledger is `OBSERVED_ONLY`, not a newly established business failure.
- Candidate snippet context is bounded, secret-filtered, hash-verified and
  attached to the same failed case and snapshot. A service deployment without
  a verified binding supplies static navigation only. No model-independent
  replacement code is invented. Numeric correspondences are hypotheses, not
  proofs; deterministic guidance identifies what to check and why, always
  with null before/after.
- Existing model suggestions are imported read-only only from completed,
  validation-receipt-backed same-run, same-project, same-revision, same-case
  records. Current strict validation rechecks source snippets, evidence IDs
  and retained related-case IDs. Historical model facts are not reused as new
  measured facts. Legacy or cached records without a validation receipt
  remain available in their original history, not silently certified.
- Owner operation facts consume role04's `build_problem_facts` only with a
  current independently verified failed owner ledger. Private owner receipts
  are distinct from ordinary file evidence and never used as HTTP evidence
  links or static source proof. The owner-only projection has no code patch
  and remains NOT_RUN without independently qualified retest evidence.
- No model opt-in is required for navigation. UI preserves the independent
  optional model controls and approval/preview/handoff. On ambiguous submit
  failure no POST is repeated. The page retains the unresolved preview digest
  and checks exact scope + new job ID in original history; matching duplicate
  submit is disabled while unresolved. This UI state is page-session-local;
  it is not an external model idempotency guarantee.

## Explicit isolated static comparison

Default retest: NOT_RUN, patch_bound false, no semantic repair claim. To
inspect a completed child snapshot run, explicitly provide retest_run_id.
No automatic search by title or function names. The service verifies:

1. Same project, direct child revision, later actual completed run, both
   historical static execution plans bound to their immutable snapshots.
2. Both full snapshot contents and the actual run observation artifacts.
3. Identical pinned case version and rule digest, before and after. Cases
   omitted from one run or with changed rules remain incomparable. Independently
   reverified oracle status is separate from an observed comparison. Original
   failure, related and other control cases are labeled separately; FAIL to
   PASS is not a claim of full semantic correctness.
4. An optional `patch_bound:true` only if the exact sole changed snapshot file
   differs by exactly one unique literal before-to-after replacement from an
   already accepted model suggestion for this problem. This is byte binding,
   never auto application, inferred causality, or certification of the fix.
   Valid isolated run comparison without patch binding remains useful and is
   labeled as such. Unverified service/owner deployments are not treated as a
   proven isolated static child copy.

The service does not perform a run, patch, credential operation, or new
model dispatch. Importing and executing the separate child run remain existing
explicit operator actions.

## Enterprise document model boundary

Generic project analysis authorization (including provider-specific cloud
consent) is not permission to process enterprise originals. Role03 documents
are project-local; the policy queries only project-scoped existence metadata
or JSON type of a document-linked requirement, including historical versions.
It does not select source paragraphs, document bytes, secret material or
segment text.

Until a new dedicated per-document/field sharing policy is implemented and
approved, this version conservatively holds **all model adapters for projects
containing imported documents or document references**, including potential
derivatives in T1/T2 inputs, T3/T4 source/hypotheses/expected/title and T5
impact. This is a temporary safety boundary, not a permanent ban on AI
assistance. Model-independent knowledge tools and problem navigation continue.
T3 records local deterministic facts; other tasks are blocked with an explicit
notice. All model wire payloads are empty, input bytes zero, no SOL capability
is created. Queued old inline tasks and agent claims recheck current metadata;
old previews do not authorize later document processing. Existing projects
without documents retain previous strict prompts, schema, receipts, provider
paths and user-authorized work orders. No actual Qwen or external SOL request
is part of the role01 verification.

## Tests

- `tests/test_problem_advice_v5.py`: actual sandboxed Chromium and API in
  temporary synthetic projects. Disabled model, failure/control, versioned
  candidates, no automatic source edit, mock provider used explicitly once to
  test accepted advice history, real separate child execution, same-scope
  comparison with/without exact patch binding, other run/old advice/changed
  evidence rejection. Guard T3/T4/T5 for all providers; the integrated V5
  candidate uses the actual role03 upload route, isolated role01 worktree uses
  exact synthetic metadata fixture.
- `tests/test_model_document_policy_v5.py`: scoped metadata fixture,
  dangling/invalid document references, empty T1/T2 wire, no external calls,
  pre-import queued Agent claim and queued inline T1 rechecked after import.
- `tests/test_problem_advice_owner_scope_v5.py`: mocked role04 contract
  boundary; wrong scope, wrong evidence kind/ID or unverifiable ledger rejected.
  Not a real independent owner-target acceptance.

Independent QA and root integration must separately verify real-project
acceptance, actual deployment proof, Windows, and the final UI/build.
