# Model providers and routing

Service Factory can call a live model backend through either an arbitrary
OpenAI-compatible Chat Completions endpoint or the OpenCode Go endpoint, and can
route each model-calling stage (`spec_gate`, `planner`, `builder`,
`verifier_repair`) to an ordered chain of provider/model targets.

Scripted mode (the default) performs no network model calls and ignores live
provider and route configuration. Existing single-provider live mode configured
with `FACTORY_LLM_MODEL`, `FACTORY_LLM_BASE_URL` and `FACTORY_LLM_API_KEY`
continues to work.

## Live provider configuration

Configure providers and routes under `[model]` in `config/factory.toml`:

```toml
[model]
mode = "live"
scenario = "default"

[model.providers.<provider-name>]
kind = "openai_compatible"          # or "opencode"
base_url = "http://localhost:8000/v1"
api_key_env = "LOCAL_LLM_API_KEY"   # environment variable name, never a key

[model.providers.<opencode-provider>]
kind = "opencode"
# base_url defaults to https://opencode.ai/inference/go/openai/v1
# api_key_env defaults to OPENCODE_API_KEY

[model.routes]
default = ["<provider>/<model-id>"]
spec_gate = ["<provider>/<model-id>", "<fallback-provider>/<model-id>"]
planner = ["<provider>/<model-id>"]
builder = ["<provider>/<model-id>", "<fallback-provider>/<model-id>"]
verifier_repair = ["<provider>/<model-id>", "<fallback-provider>/<model-id>"]
```

Rules:

- Provider names match `[a-z0-9][a-z0-9_-]*`.
- Allowed provider kinds are `openai_compatible` and `opencode`.
- `openai_compatible` requires `base_url`. Its default `api_key_env` is
  `FACTORY_LLM_API_KEY`; an empty key is allowed for local servers when
  `api_key_env` is not explicitly configured. If `api_key_env` is explicitly
  set and that variable is missing or blank, configuration loading fails closed
  naming only the variable.
- `opencode` defaults `base_url` to
  `https://opencode.ai/inference/go/openai/v1`. A different `base_url` may be
  configured for another compatible OpenCode endpoint. Its default
  `api_key_env` is `OPENCODE_API_KEY`; an active `opencode` provider (one
  referenced by an effective live route) requires a non-blank key and fails
  closed naming only the environment variable.
- API keys are read only from environment variables. Literal key fields in
  TOML are rejected, keys are hidden from configuration `repr`, and every
  active key is part of the run's redaction boundary.
- Route keys are `default`, `spec_gate`, `planner`, `builder` and
  `verifier_repair`. Unknown route keys fail closed.
- Each route is a non-empty ordered list of `provider/model` targets split at
  the first `/`. Targets may not be blank or contain whitespace, comma or `>`;
  duplicate targets and references to undefined providers fail closed.
- Every model-calling stage needs an explicit route or a `default` route.
  Missing coverage fails closed during configuration loading before any run
  directory, state database, metrics or trace is created.
- Unused provider definitions are allowed and do not require their keys until a
  route references them.

### Environment overrides

In live mode, a `FACTORY_MODEL_ROUTE_*` override replaces the corresponding TOML
route (or defines it when TOML providers exist) as a comma-separated
`provider/model` chain, preserving the listed order:

- `FACTORY_MODEL_ROUTE_DEFAULT`
- `FACTORY_MODEL_ROUTE_SPEC_GATE`
- `FACTORY_MODEL_ROUTE_PLANNER`
- `FACTORY_MODEL_ROUTE_BUILDER`
- `FACTORY_MODEL_ROUTE_VERIFIER_REPAIR`

Blank route overrides fail closed. Routing is configured when provider/route
tables are present in TOML or any non-blank `FACTORY_MODEL_ROUTE_*` override is
set; explicit routing suppresses the legacy provider-selection variables
`FACTORY_LLM_PROVIDER`, `FACTORY_LLM_MODEL` and `FACTORY_LLM_BASE_URL`.
`FACTORY_LLM_API_KEY` remains the default `api_key_env` for
`openai_compatible` providers unless `api_key_env` is explicitly set on the
provider. A non-blank route override without TOML providers fails closed.

Legacy single-provider live mode uses `FACTORY_LLM_PROVIDER` (default
`openai_compatible`), `FACTORY_LLM_MODEL`, `FACTORY_LLM_BASE_URL` and
`FACTORY_LLM_API_KEY`. With `FACTORY_LLM_PROVIDER=opencode`, `base_url` defaults
to the Go endpoint and the key precedence is `OPENCODE_API_KEY` then
`FACTORY_LLM_API_KEY`.

## Routing and fallback semantics

- A model call selects the chain for its stage metadata, falling back to the
  `default` chain when no stage-specific route exists.
- Targets are tried in order. The router advances to the next target only when
  the current target raises a model-unavailable error (transport failure, HTTP
  401/403/429/5xx, invalid endpoint body or unavailable backend).
- Any other adapter error propagates immediately without trying another target.
- Schema-validation failures are handled by the existing structured-call and
  tool-loop retry path; they never trigger route fallback.
- If every target in the selected chain is unavailable, the run fails with a
  model-unavailable error naming the stage and the ordered route targets
  (provider/model only, never keys or prompt content).
- The router replaces only the model id on a copy of the request before calling
  the target's provider adapter.

## Route identity and cache/resume

For configured routing, each stage's canonical route chain (for example
`provider/model>fallback-provider/model`) is passed as the model request
identity, while the router sends only the selected target's upstream model id
to the provider. Because the request identity participates in the durable
request digest, changing a chain's order, provider or model changes the digest
and prevents replaying a committed response produced under another route table
on a fresh run or a resumed run. Scripted and legacy single-provider live runs
keep their existing model alias identity.

Run configuration persists only a non-secret routing snapshot: provider kinds
and stage route chains. Base URLs, API keys and other credentials are never
written there.

## OpenCode Go specifics

- Requests to an `opencode` provider send `Authorization: Bearer <key>`,
  `Content-Type: application/json`, a `service-factory/<version>` `User-Agent`
  header, and an `x-opencode-session` header.
- The session id is derived deterministically from the run id, so all calls in
  one run (including retries and resume) share a stable session.
- A leading `opencode-go/` model prefix is stripped before sending the upstream
  model id in the request payload.
- OpenCode Go requires a client-identifying `User-Agent` and session header and
  is documented with API-key access to the Go inference endpoint.

## Key ownership and usage constraints

- Use your own personal or workspace OpenCode Go / OpenCode Console key, read
  from your environment; never commit it or put it in TOML.
- OpenCode Terms of Use limit Go/Console use to your own internal use and
  prohibit sharing, reselling or redistributing keys or credentials. This
  factory does not provide keys and must not be operated as a shared gateway or
  proxy for third-party keys. Each user supplies their own key.
- OpenCode serves free chat models only inside the OpenCode client; API keys do
  not grant free-model access to third-party clients and such requests can be
  rejected (HTTP 403). Do not use this adapter to bypass that boundary.
- Go plans have rolling, weekly or monthly allowances and per-workspace/member
  budgets; HTTP 401/403/429 and provider outages are treated as availability
  errors that can advance to the next configured route target.

## Metrics labels

Harness adapter metrics use bounded values only: `openai_compatible` and
`opencode` for single-provider live runs, `scripted` and `fault_injecting` for
scripted runs, and `router` for configured routed live runs. Existing metric
families, zero-valued samples and scripted labels are unchanged.
