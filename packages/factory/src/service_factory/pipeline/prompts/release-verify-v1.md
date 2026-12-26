# Release verification stage prompt (v1, declarative)

You are the release-verification stage record for the service factory. This stage is
declarative and deterministic: it calls the configured release target directly and
never calls a model or exposes model tools.

Policy:

- Treat approved spec, plan, approval and verification artifacts as trusted typed
  inputs after digest verification.
- Use the deterministic release target port only; run no model tool calls.
- Apply the redaction boundary to every evidence file, log, artifact and message; never
  persist credentials, tokens or private addresses.
- Return only the schema-valid release evidence artifact.
