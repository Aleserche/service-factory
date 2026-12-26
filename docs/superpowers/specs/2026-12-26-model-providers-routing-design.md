# Model providers and routing design

Date: 2026-12-26
Status: adopted (2026-12-26, E05)

## Intent and why

Service Factory currently has one live model path: every pipeline stage uses a
single `OpenAICompatibleAdapter` configured from `FACTORY_LLM_MODEL`,
`FACTORY_LLM_BASE_URL` and `FACTORY_LLM_API_KEY`. That is enough for one
endpoint and one model, but not for two real needs:

1. Use an OpenCode Go subscription as a model backend. Go exposes an
   OpenAI-compatible endpoint, but requires a personal/workspace API key, a
   client-identifying `User-Agent`, and a stable `x-opencode-session` header.
2. Route different pipeline stages to different models and fall back to the
   next model/provider when one is unavailable. Planning and semantic review
   rarely need the same model as the builder/repair loop, and a second route
   protects a run from a single provider outage or rate limit.

The change keeps scripted mode and the existing single-model live-mode env
contract intact, while making provider choice and per-stage routing explicit
configuration.

## Goals

- Support two live provider kinds:
  - `openai_compatible`: arbitrary OpenAI Chat Completions endpoint.
  - `opencode`: OpenCode Go OpenAI-compatible endpoint by default, with the
    OpenCode-specific headers and model-id handling.
- Allow models to be routed per stage (`spec_gate`, `planner`, `builder`,
  `verifier_repair`) with a `default` route and ordered fallback chains.
- Put the resolved route chain into the model request identity so durable
  cache/resume never silently mixes responses across different route tables.
- Keep secrets out of TOML, git, logs, traces, run state and reports; all keys
  are resolved from environment variables and redacted.
- Keep scripted mode, existing live-mode environment variables, published
  evidence and approval digests unchanged.

## Non-goals

- No local OpenCode CLI/OAuth transport. The Go OAuth login stored by OpenCode
  is not used by the factory; the documented Go inference API with an API key
  is used instead.
- No free-tier model access through an API key. OpenCode serves free chat
  models only inside OpenCode; third-party clients receive HTTP 403.
- No content-aware, cost-aware or load-balancing router. Routing is a static
  per-stage chain with availability fallback.
- No streaming, Responses API, Anthropic Messages or Gemini native protocols;
  all providers use the existing OpenAI Chat Completions request shape.
- No arbitrary provider headers/body overrides or a generic proxy layer.
- No change to scripted mode, fault-injection fixtures, published runs or
  approval binding.

## Constraints

- OpenCode Terms of Use limit Go/Console use to the user's own internal use
  and forbid sharing/reselling the key or credentials. The repository ships no
  key and the factory must not become a shared gateway for third-party keys.
- OpenCode Go requires a client `User-Agent` (for example
  `service-factory/0.1.0`) and a stable `x-opencode-session` per conversation.
  The factory derives the session from `run_id` so retries and resume are
  stable.
- Go has rolling/weekly/monthly allowances and per-workspace/member budgets;
  HTTP 401/403/429 and provider outages are availability errors and can trigger
  route fallback.
- The harness package must not import `service_factory` (import-linter
  contract). Adapters and the router live in `factory_harness`; provider/route
  config parsing lives in `service_factory`.
- Existing tests expect `FactoryConfig` repr and run outputs not to expose
  `api_key`; adding multiple provider keys must preserve that boundary.

## Approaches considered

1. **Document the Go endpoint only, reuse `OpenAICompatibleAdapter`.** Add no
   code beyond README examples. Rejected: misses the required Go headers and
   session id, and provides no routing or fallback.
2. **Two provider adapters (`openai_compatible`, `opencode`) plus an explicit
   routing layer in the harness and config.** Chosen: direct OpenAI-compatible
   HTTP calls preserve the existing structured/tool-loop contract, OpenCode
   specifics stay isolated in one adapter, and routing can be tested with local
   HTTP stubs.
3. **Call the local OpenCode CLI/server and reuse its signed-in session.**
   Rejected: the local OpenCode API does not expose raw Chat Completions with
   tools and JSON schema in a way that fits our tool loop, adds a runtime
   dependency on the local service, and couples the factory to stored OAuth
   credentials.

## Design

### Configuration model

Add parsed provider and route definitions to `config/factory.toml` under
`[model]`. The shipped default config contains comments/examples only and no
model IDs, base URLs with credentials, or keys.

```toml
[model]
mode = "live"
scenario = "default"

[model.providers.go]
kind = "opencode"
# base_url defaults to https://opencode.ai/inference/go/openai/v1
api_key_env = "OPENCODE_API_KEY"   # default for opencode

[model.providers.local]
kind = "openai_compatible"
base_url = "http://localhost:8000/v1"
api_key_env = "LOCAL_LLM_API_KEY"  # optional for local servers

[model.routes]
default = ["go/deepseek-v4.1-flash"]
spec_gate = ["local/qwen-planner", "go/deepseek-v4.1-flash"]
planner = ["local/qwen-planner", "go/deepseek-v4.1-flash"]
builder = ["go/deepseek-v4.1-flash", "local/qwen-coder"]
verifier_repair = ["go/deepseek-v4.1-flash", "local/qwen-coder"]
```

Rules:

- Provider names match `[a-z0-9][a-z0-9_-]*`; `kind` is
  `openai_compatible` or `opencode`.
- `opencode` default base URL is `https://opencode.ai/inference/go/openai/v1`
  (Go). A user can override `base_url` for pay-as-you-go
  (`https://opencode.ai/inference/openai/v1`) or another compatible gateway.
- `openai_compatible` requires `base_url`. Its default `api_key_env` is
  `FACTORY_LLM_API_KEY`; an empty key remains allowed for local servers. If
  `api_key_env` is explicitly set and that environment variable is missing or
  blank, config loading fails closed naming the variable.
- `opencode` default `api_key_env` is `OPENCODE_API_KEY`. An active `opencode`
  provider (one referenced by an effective live route) requires a non-empty key
  and fails closed at config load with the env-var name (never its value).
  Unused provider definitions are allowed and do not require their keys.
- Route keys allowed: `default`, `spec_gate`, `planner`, `builder`,
  `verifier_repair`. Unknown keys fail closed to catch typos.
- Each route is a non-empty ordered list of `provider/model` targets, split at
  the first `/`; model ids may contain further `/` characters but no
  whitespace, comma or `>`. Duplicate targets in a chain are rejected.
- Every model-calling stage resolves to its explicit route or `default`. No
  implicit single route is invented when routing is configured; missing
  mappings fail closed in `load_config` before any run directory, database,
  metrics or trace is created.
- A provider referenced by a route must be defined; unused provider definitions
  are allowed (useful when switching routes via env).
- Routing is considered configured when `[model.providers]` or
  `[model.routes]` is non-empty in TOML, or any non-blank
  `FACTORY_MODEL_ROUTE_*` override is set. In that case route references,
  duplicate targets, coverage of every model-calling stage and active-provider
  keys are validated in `load_config` (live mode only).
- Scripted mode ignores live provider/route configuration and route env
  overrides and never resolves keys; structural TOML type errors still fail.

Environment overrides:

- Existing single-provider live mode remains:
  `FACTORY_MODEL_MODE=live`, `FACTORY_LLM_MODEL`, `FACTORY_LLM_BASE_URL`,
  `FACTORY_LLM_API_KEY`.
- Add `FACTORY_LLM_PROVIDER=openai_compatible|opencode` (default
  `openai_compatible`). For `opencode`, `FACTORY_LLM_BASE_URL` is optional
  (defaults to Go), the key is read from `OPENCODE_API_KEY` then
  `FACTORY_LLM_API_KEY`, and `FACTORY_LLM_MODEL` is required.
- Add route overrides: `FACTORY_MODEL_ROUTE_DEFAULT`,
  `FACTORY_MODEL_ROUTE_SPEC_GATE`, `FACTORY_MODEL_ROUTE_PLANNER`,
  `FACTORY_MODEL_ROUTE_BUILDER`, `FACTORY_MODEL_ROUTE_VERIFIER_REPAIR` as
  comma-separated `provider/model` chains. They replace the corresponding TOML
  route (or define it when providers exist in TOML). Blank values fail closed.
- Precedence: TOML providers/routes, then route env overrides. Only when no
  providers/routes are configured at all (including non-blank route env
  overrides) does live mode fall back to the legacy single-provider
  `FACTORY_LLM_*` contract. Explicit routing suppresses legacy
  `FACTORY_LLM_MODEL`/`BASE_URL`/`PROVIDER` values; a non-blank route env
  override without TOML providers fails closed as an undefined provider.

### Harness adapters

- `OpenAICompatibleAdapter` keeps its constructor/behavior; add optional
  keyword-only `headers` and `user_agent` support internally so the OpenCode
  adapter can reuse request/response parsing and error mapping without
  duplicating it.
- New `OpenCodeAdapter` in
  `packages/harness/src/factory_harness/model/opencode.py`:
  - Defaults base URL to the Go endpoint constant and sends
    `Authorization: Bearer <key>`, `Content-Type: application/json`,
    `User-Agent: service-factory/0.1.0`, and `x-opencode-session`.
  - The session id is `ses_` plus a deterministic digest of
    `request.metadata["run_id"]` when present, so every call in one factory run
    (including retries/resume) shares a session; without a run id the adapter
    uses one stable per-instance session id. An explicit `session_id` override
    is accepted for tests/embedding.
  - Normalizes a leading `opencode-go/` model prefix to the upstream model id
    before sending the payload (accepts model ids copied from OpenCode's model
    list). Other model ids pass through unchanged.
  - Reuses the existing OpenAI response parsing and maps transport/HTTP/body
    failures to `ModelUnavailableError` with no key/prompt leakage.
- New `RoutingAdapter` in
  `packages/harness/src/factory_harness/model/routing.py`:
  - Holds resolved per-stage ordered chains and a map of provider adapters.
  - `complete(request)` selects the chain by `request.metadata["stage"]`
    (falling back to `default`), tries each target in order by sending a copy
    of the request with `model` set to the target's upstream model id, returns
    the first success, and advances only on `ModelUnavailableError`.
  - Non-availability exceptions propagate immediately; schema validation stays
    in `call_model_structured`/the tool loop and never triggers fallback.
  - If every target fails, raises `ModelUnavailableError` naming the stage and
    route targets (provider/model only, no secrets), preserving the last
    underlying error detail.
- `ADAPTERS` in the metrics catalog gains bounded labels `opencode` and
  `router`. Single-provider legacy adapters keep their current labels
  (`openai_compatible`, `opencode`); configured routing records adapter label
  `router` so label cardinality stays bounded. Existing scripted/evidence labels
  are unchanged.

### Route identity and cache/resume correctness

- `FactoryConfig` exposes a stage-aware resolver returning the canonical
  `model_alias` passed into existing stage request builders:
  - scripted: `scripted`;
  - legacy single provider: the configured model alias (unchanged);
  - configured routing: the canonical chain string, e.g.
    `go/deepseek-v4.1-flash>go/glm-5.3-flash` for the stage's chain.
- `stages.py` and `resume.py` use that resolver for `spec_gate`, `planner`,
  `builder` and `verifier_repair` instead of a single `config.model_alias`.
  Existing stage-function signatures and `model_alias` parameters stay
  unchanged, so lower-level tests remain valid.
- Because `ModelRequest.model` is part of the request digest, changing the route
  chain (order, provider or model) changes the digest and prevents replaying a
  cached response produced under a different route table. For configured
  routing, `request.model` is the canonical chain; the router overwrites only
  the copy sent to the provider with that target's upstream model id.
- `_safe_run_config` persists a non-secret routing snapshot (provider kinds and
  stage chains) alongside existing mode/scenario/limits/version fields. Base
  URLs and API keys are never persisted there.

### Factory adapter construction and redaction

- `FactoryConfig` parses TOML providers/routes + env overrides, validates
  references/coverage in live mode and resolves API keys only for providers
  referenced by the effective routes. Provider configs keep keys with
  `repr=False`; `secret_values()` includes every resolved active provider key
  so the existing single redaction boundary covers CLI output, traces, reports
  and published evidence.
- `make_model_adapter(config)`:
  - scripted: unchanged scripted/fault-injecting behavior;
  - legacy live: builds one `OpenAICompatibleAdapter` or `OpenCodeAdapter`,
    returning adapter name `openai_compatible` or `opencode`;
  - routed live: builds provider adapters for referenced providers and returns
    a `RoutingAdapter` with adapter name `router`.
- Provider adapter instances are created once per run and shared across stages
  (the OpenCode adapter derives session from `run_id`, so sharing is safe and
  stable).
- Config errors mention missing env variable names or invalid provider/model
  references, never secret values; existing `ValueError` handling in CLI
  `run`/`validate`/resume paths continues to redact and exit non-zero.

## Compatibility

- Scripted runs, fixtures, fault injection, published `docs/runs/` evidence and
  approval digests do not change.
- Existing live-mode commands using `FACTORY_LLM_MODEL`,
  `FACTORY_LLM_BASE_URL`, `FACTORY_LLM_API_KEY` continue to work with default
  provider `openai_compatible`.
- `OpenAICompatibleAdapter` existing constructor calls and tests remain
  compatible; new parameters are optional.
- Metrics label sets only grow with bounded values; existing families and
  zero-valued samples remain.

## Testing plan

- Harness:
  - `OpenCodeAdapter` against a local HTTP stub: Go default base URL path,
    bearer/auth/user-agent/session headers, deterministic run-based session
    stable across calls and different across runs, `opencode-go/` model prefix
    normalization, payload/response parity (tools, JSON schema, usage), and
    transport/HTTP/invalid-body errors without secret leakage.
  - `RoutingAdapter`: stage selection and default fallback, ordered failover on
    `ModelUnavailableError`, copied request model per target, non-availability
    errors propagate immediately, all-failed error names stage/targets without
    secrets, duplicate/missing route validation.
  - Metrics tests for new bounded adapter labels and zero-valued families.
- Factory:
  - Config tests: TOML providers/routes parsing, unknown provider/stage and
    blank/duplicate target rejection, missing opencode key fail-closed only for
    active providers (unused provider without key loads), incomplete stage
    coverage rejected in `load_config`, route env override without TOML
    providers fails closed, explicit routing suppresses legacy env fallback,
    scripted mode ignores missing keys and route env, legacy env provider
    opencode defaults and key precedence, explicit `api_key_env` missing for
    `openai_compatible` fails closed, invalid env values, canonical stage alias
    resolution, `secret_values()` covering active provider keys only and repr
    redaction.
  - End-to-end live pipeline/resume against local OpenAI-compatible stubs:
    different stage routes hit different stub models, primary outage fails over
    to the next target, headers include session/user-agent, route alias appears
    in the request digest so route change invalidates cache, and provider keys
    never appear in run report/trace/state/output.
  - CLI negative paths: invalid routing config exits non-zero with redacted
    stderr and writes no DB/metrics/trace.
- Verification: `make check` (including existing 456 non-Docker tests), targeted
  live/routing tests, and `make eval` when Docker is available.

## Documentation

- Update `README.md` live-mode section with provider selection (`opencode` Go
  default), routing example, and env variables.
- Add `docs/model-routing.md` with the full config reference, fallback
  semantics, session/user-agent behavior, and the Go terms/usage constraints
  (user-provided key only, no free models via API key, no shared gateway).
- Extend `.env.example` with `FACTORY_LLM_PROVIDER`, `OPENCODE_API_KEY`, and the
  `FACTORY_MODEL_ROUTE_*` names (names only).
- Extend the explanatory comment in `config/factory.toml` without shipping any
  model ids or secrets.

## Left to the builder

- Exact module split/helper names inside `config.py` (e.g. small provider/route
  parsing helpers) and precise user-facing error wording.
- Exact run-config snapshot field name for the non-secret routing summary.
- Test helper reuse for local stub servers.
- Whether `RoutingAdapter` exposes a small introspection helper for tests;
  behavior above is the contract.
