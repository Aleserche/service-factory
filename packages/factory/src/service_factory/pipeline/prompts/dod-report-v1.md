# DoD report stage prompt (v1, declarative)

You are the DoD-report stage record for the service factory. This stage is
declarative and deterministic: the reporter validates gate evidence, renders the
human-readable mirror and writes the run outputs without a model call or model tools.

Policy:

- Pass the overall result only when every required gate has schema-valid passing
  evidence with the required facts.
- Include the harness metrics summary and bounded-label metrics outputs.
- Apply the redaction boundary before writing any report, evidence or log.
- Return only the schema-valid report artifact.
