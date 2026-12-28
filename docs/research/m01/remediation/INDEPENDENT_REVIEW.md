# Independent Review Disposition

## Context and independence

- Reviewer: a fresh, context-isolated agent (`m01-reviewer`) started with only the
  repository, branch/base commit, task criteria and the original M01 evidence. It was
  instructed not to modify files and not to treat the remediation documentation or
  implementer conclusions as established truth.
- The reviewer was read-only and performed its own code inspection and deterministic
  checks. It did not receive a prepared list of implementer conclusions as evidence.
- Limitation: this is an agent review in a fresh context, not a human independent
  reviewer. The available provider exposed only the same DeepSeek Flash model family,
  so model-family independence and inter-rater variance are not established.
- No paid live model calls were made during review.

## First review pass

The reviewer confirmed that the two M01 High fixes (per-record Kafka delivery and
bounded HTTP metric labels) were correctly implemented and that deterministic checks
passed, but did not accept the remediation as fully complete. Confirmed issues:

1. **Readiness omitted consumed-role publish topics.** `OUTPUT_TOPICS` was built from
   produced-role events only; echo-chain publishes `echo.requested` on a consumed-role
   event. Fixed by deriving topics from every publishable event and iterating every
   topic in missing/error/leader tests, plus a factory assertion.
2. **Exactly-one event and producer lifecycle were not factory-enforced.** Fixed by
   adding exactly-one-record, poll-loop callback servicing, close/poller lifecycle,
   gated HTTP-level ordering, and HTTP publish-once tests/nodes, plus duplicate-produce,
   unstarted-poller and HTTP-202-before-publish mutations.
3. **Consumer-only specs failed required runtime tests.** Fixed by selecting the first
   publishable event when no produced event exists; a synthetic consumer-only render now
   runs its runtime tests. The subsequent review also identified that the generated
   contract test still required a produced result event; that test is now generated only
   when both a consumed request and produced result event exist, with a consumer-only
   source assertion.
4. **Exactly-once guidance was unworkable.** Fixed: generated docs now state that a
   retry can create an indistinguishable new logical event, that there is no stable
   idempotency key in this contract, and that clients must not blindly retry without an
   external idempotency mechanism.
5. **Findings traceability IDs did not resolve.** Corrected against the original S1/S2/S3
   finding order and highest severity; all referenced IDs now resolve.

Minor findings were also addressed:

- 405-header test now uses an undeclared `PUT` method instead of a potentially declared
  GET/POST pair.
- HTTP smoke DoD values load from the protected rendered fixture, removing the
  remaining embedded smoke copy.
- Topic metadata-error assertion iterates every output topic.
- Close/flush/poller-stop coverage and its required node were added.
- Resume freshness now has a regression that damages the runtime test file and verifies
  rejection without state mutation.
- `ROOT_CAUSE.md` typo, stale counts and the missing review artifact were corrected.

## Second review pass

The same independent reviewer re-inspected the fixes read-only and verified all nine
requested items as present, with no new blocking runtime defect or gate weakening in
those areas. It reported the pre-existing consumer-only contract-test residual and
stale remediation counts; both were addressed before final deterministic verification.
OpenAPI `info` normalization remains documented as a known limitation rather than
silently changing the source contract model.

A final focused verification pass confirmed the consumer-only contract-test guard,
the close/poller lifecycle test and generated static checks, all-topic readiness error
assertions, updated documentation counts and final deterministic run counts. It found
no blocking issues; the only remaining note (an old "eight mutations" wording in
`VERIFICATION.md`) was corrected immediately.

## Final disposition

**Approved for submission as a Draft PR.** No known blocking remediation finding
remains. The following limiting statements must accompany the branch:

- deterministic verification passed in this environment;
- live re-evaluation is pending and was not run;
- quality acceptance is not established;
- independent review was agent-based and same-model-family, not human;
- OpenAPI display `info` metadata is normalized; operation/path/response/request
  schemas are verified against the source contract;
- the HTTP ordering node assumes the smoke operation publishes, which holds for the
  current golden-path fixtures;
- original M01 verdicts remain Rejected and unchanged.
