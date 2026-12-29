# V6 model profile: explicit choice, no provider fallback

## Wire contract and registration

Register `shipready.v6_model_profile.router` without an additional prefix,
under the same authenticated, account/demo-specific data scope as existing
v2 routes. The router is loopback-only and rejects foreign origins/forwarded
headers.

- GET `/api/v6/projects/{project_id}/model-profile` reads preferences,
  configuration status and same-project existing advisory/dispatch statistics.
- PUT to the same URL, strict versioned body:
  `{"channel":"OFFLINE","network_policy":"LOCAL_ONLY","expected_version":0}`.
  Choices: OFFLINE, LOCAL_QWEN, API, SOL. Network policy: LOCAL_ONLY or
  EXTERNAL_EXPLICIT. OFFLINE and LOCAL_QWEN require LOCAL_ONLY; SOL requires
  EXTERNAL_EXPLICIT. API may be literal-loopback-only or explicit external.
  Wrong version fails 409. Unknown fields fail validation. Same selection is
  idempotent; actual change increments version monotonically.
- Storage has only project ID, channel, network policy, version, timestamp.
  No provider endpoints, credentials, usernames, keys, or account secrets are
  saved in the project preference. No model is contacted by GET or PUT.
- A missing row is an explicit compatibility case: V6 displays OFFLINE,
  `legacy_compatibility:true`, profile version 0. Previously existing V2
  manually authorized provider routes are preserved. New API analysis requires
  a V6 API selection. Saving OFFLINE explicitly enforces the off policy.

Returned `model_status` contains separate LOCAL_QWEN, API, CODEX_CLI,
SOL_AGENT, OFFLINE records. `channel` joins CLI and operator SOL under the
explicit SOL project choice. `state`, `reason_code`, `policy_permitted`,
`policy_reason_code` show configuration vs permission. `probe_status` is
NOT_PERFORMED and `reachable` is null: these read-only endpoints never perform
a connection test. A configured client is not automatically connected.
`activity_state` and existing receipt statistics report attempt, observed
response/validation, operator submission and no/unknown attempts separately.
External worker/provider identity and inference call counts remain
unverified; receipt validation is not a connectivity probe or a repair.

The returned `authorization` reports existing project approval and
document-local-only guard. Neither choosing a provider nor allowing an
external network policy grants per-task consent.

## Dispatch and constraints

- Exact manually requested existing v2 inline provider names: `local`,
  `api`, `sol`; independent operator work-order provider `sol_agent`.
  There is deliberately no automatic routing, fall-through, repair or worker
  dispatch. The project profile must permit the requested provider.
- New explicit profiles require project approval and an exact preview
  digest. API and SOL also require per-task `cloud_consent:true`.
  The profile version and existing destination configuration digest bind the
  V6 preview; switching A→B→A invalidates old authorization. Profile change
  revokes only this project's queued/running jobs and operator capabilities.
  Late replies do not become accepted results. A request already sent cannot
  be unsent; historical receipt events remain unchanged.
- API uses a separate strict advisory adapter, not the legacy mock fixture
  triage endpoint. The process can configure local Qwen and API independently
  and both can coexist; see the split environment contract below. Existing
  shared GatewaySettings remain compatible only when no split configuration
  marker is present. Selecting a different provider never rewrites settings,
  retargets an already authorized preview, or creates credentials.
- Local Qwen remains the exact literal loopback Ollama route/model.
  API LOCAL_ONLY only permits literal loopback configuration, not DNS
  hostnames or remote/private address assumptions. Generic API validates the
  existing HTTPS/explicit-loopback HTTP URL policy, sends one bounded
  request, disables redirects and environment proxies, uses strict aliased
  schemas and the same evidence/source validator. A malformed, timed-out,
  rejected or unsupported response is terminal. No fallback, retry, arbitrary
  tools or model call from the frontend configuration path.
- API preview uses validated non-secret settings and a credential presence
  placeholder; actual credentials are resolved only for an explicitly
  authorized submission, never persisted. Destination configuration changes
  invalidate preview, and queued credential changes prevent dispatch.
- Context and output limits are unchanged. Explicit V6 T3/T4 additionally
  require an actual verified, evidence-linked source snippet; source absent
  or unverified produces program facts only / blocked suggestions. Existing
  T3 observed facts remain program-derived. Corporate imported documents or
  document references retain the earlier conservative local-only processing
  rule; generic profile approval never authorizes enterprise original content.
- UI preview reports input bytes, known maximum output tokens/timeout, or
  operator queue/lease bounds. Monetary price is unknown unless separately
  verified; the system does not invent cost or external inference duration.
  Historical accepted outputs and actual measured functional statuses
  remain read-only.

## Independent provider environment (V6 follow-up)

Configure both lanes once in the trusted process environment if the user
needs to select them across projects without restarting. They do not share
a URL, key, model name, output limit, or timeout in split mode. These are
operator setup values, **not** fields in a project profile, web request, data
export, demonstration account, or model prompt.

| Dedicated setting | Meaning |
|---|---|
| `SHIPREADY_QWEN_ENABLED=1` | Explicit local Qwen opt-in |
| `SHIPREADY_QWEN_BASE_URL` | Required literal-loopback HTTP with explicit port and exact `/v1` route, e.g. `http://127.0.0.1:11434/v1` |
| `SHIPREADY_QWEN_MODEL` | Optional exact existing `qwen3.5:9b-q4_K_M` (default), never a different model |
| `SHIPREADY_QWEN_TIMEOUT_S` | 1–90 seconds, default 90 matching the existing launcher |
| `SHIPREADY_QWEN_MAX_TOKENS` | 64–2048, default 2048 matching the existing launcher; actual advisory output remains capped by the existing limit |
| `SHIPREADY_API_ENABLED=1` | Explicit generic API opt-in |
| `SHIPREADY_API_PROVIDER_BASE_URL` | Required operator-configured HTTPS API base, or explicitly allowed literal-loopback HTTP |
| `SHIPREADY_API_PROVIDER_KEY` | Required private credential supplied only through trusted process configuration; never place it in README, project JSON or demo processes |
| `SHIPREADY_API_MODEL` | Required explicitly configured generic model identifier |
| `SHIPREADY_API_TIMEOUT_S` | 1–90 seconds, default 20 |
| `SHIPREADY_API_MAX_TOKENS` | 64–2048, default 320; actual advisory output remains capped by the existing limit |
| `SHIPREADY_API_TOKEN_FIELD` | `max_tokens` (default) or `max_completion_tokens` |
| `SHIPREADY_API_ALLOW_LOOPBACK_HTTP` | `1` allows literal-loopback HTTP; default off, HTTPS otherwise |

Dedicated Qwen accepts no key field and sends **no Authorization header**.
It does not read the API credential as its own authentication. Generic API
uses only its dedicated credential. Actual credentials are not selected as
public configuration status values; key presence alone does not prove it
will authenticate.

The new dedicated API URL/key deliberately use **PROVIDER** names. The old
Qwen launcher overwrites shared `SHIPREADY_API_BASE_URL` and
`SHIPREADY_API_KEY` (local placeholder); split adapters ignore those shared
values, so they cannot retarget API or pass its credential to Qwen.

- If no dedicated marker is present, the original shared v2
  `SHIPREADY_LIVE_ENABLED`, `SHIPREADY_API_BASE_URL`, `SHIPREADY_API_KEY`,
  `SHIPREADY_MODEL`, and `SHIPREADY_MODEL_...` behavior and cache identity
  remain unchanged.
- An environment name beginning with `SHIPREADY_QWEN_` or a new
  `SHIPREADY_API_` name (other than the two old shared URL/key names)
  explicitly selects split mode. Missing, disabled, invalid or unknown
  dedicated fields cannot fall back to old or other-provider values.
  **Do not populate even empty dedicated placeholders** if legacy shared
  mode is still intended. Use commented examples, not real secrets.
- The dedicated field names are deliberately bounded: unknown prefixed
  fields are rejected rather than silently interpreted. An operator can
  explicitly disable a lane with its own enabled flag set to `0`.
- An existing V6 profile and per-task authorization still control the chosen
  route. A dedicated API HTTPS destination cannot be used under LOCAL_ONLY.
  Profile, config origin, destination, and model changes invalidate an
  explicit preview or queued task; key change is checked in memory before
  dispatch. No extra model request or fallback is attempted.
- Model status retains the original DTO and adds non-secret
  `configuration_source` (LEGACY_SHARED_ENV, DEDICATED_QWEN_ENV,
  DEDICATED_API_ENV) and `auth_mode`. CONFIGURED_UNVERIFIED is not successful
  authentication, trial connection, or availability; missing/invalid
  dedicated configuration is blocked and an explicitly disabled lane is
  disabled.

The dedicated process environment and secrets must be excluded from the
separate demonstration subprocess and its logs. No sample credentials or
real endpoints beyond safe illustrative loopback are included here. The
legacy launcher/deployment and global auth sanitization remain root-owned
integration items.

## Original advisory opinion

For newly accepted tasks under explicit profiles, local storage appends a
scope-bound, digested copy of the validated/restored original advisory
response *before* its program projection, e.g., before T3 model-proposed facts
are replaced by actual verified facts or T1/T2 drafts transformed. This is
not raw transport bytes, prompt, credentials, or accepted arbitrary model
text. Existing history fields remain unchanged. `original_model_opinion`
in existing task history is explicitly advisory-only and not an observed
fact. Only a successfully validated task can create this record; older jobs,
cache reuses, invalid or cancelled replies never manufacture a new original
opinion. A historical accepted opinion remains readable after setting OFFLINE.
No mutation of source files or human/functional verdicts is performed.

## Verification

`tests/test_v6_model_profile.py` exercises real local API routing and
isolated temporary data with mock provider transport only: metadata read/write,
legacy and off scope, exact authorization/destination binding, no fallback,
queued switch, revoked SOL operator capability, HTTP redirect/timeout/malformed
response, private document guard, original-opinion persistence and source
absence. No real model request or credential acquisition is part of this
verification. `tests/test_v6_split_model_provider.py` verifies simultaneous independent
configuration and direct project switching with separate mock transports,
public-only credential presence, no old shared credential borrowing, missing
or malformed configuration, literal-loopback constraints, queued split/legacy
or credential changes, no foreign redirect, and preservation of old cache
identity. Existing legacy tests use their own synthetic fixtures and
mocked transports. Windows and any real external model qualification remain
independent acceptance tasks, not inferred from these tests.
