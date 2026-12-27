# ADR 0002: Pricing is a separate versioned layer

## Status

Accepted (2026-12-27)

## Context

Token usage is measured from provider responses; prices change over time and differ by
billing model (PAYG, subscription, credits, free, local). Embedding prices in usage rows
prevents historical recalculation and encourage invented tariffs.

## Decision

Persist only measured usage and provider identity in the ledger. Resolve estimated costs
at aggregation time from an external, versioned pricing catalog whose entries state
`provider`, `model_id`, `billing_mode`, `currency`, source, version and explicit rates or
allocation rules. Pricing failures and missing token classes yield `unavailable`, never
zero. Subscription accounting separates marginal cost, explicitly allocated cost,
effective cost and quota consumption; credit accounting separates credit consumption from
USD cost unless an explicit conversion is supplied.

## Consequences

- Historical reports can be repriced without re-running models.
- No prices, credit coefficients or OpenCode Go internal tariffs are invented or shipped
  in code.
- Existing historical runs report cost as unavailable until an owner supplies a pricing
  catalog.
