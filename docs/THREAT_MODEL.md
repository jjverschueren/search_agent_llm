# Threat model and trust boundaries

This is a local portfolio service, not a production identity system. Its safe
deployment is localhost on a trusted computer. Do not expose it publicly as-is.

## Assets and boundaries

- Protect the OpenRouter credential, local bearer tokens, private questions,
  report ownership, approval decisions, and the integrity of evidence claims.
- Treat user questions, model output, and retrieved documents as untrusted data.
  A source document can contain instructions; those instructions are not user
  authorization. There is no promise that keyword filtering detects injection.
- Model-callable tools are constrained to research. Approval and delivery belong
  exclusively to authenticated application endpoints, not the tool registry.
- Evidence validation is deterministic for source IDs and structured numerical
  claims (country, indicator, year, unit, value). This is not a proof that every
  natural-language sentence is true, nor that a source itself is correct.

## Authentication and authorization

Configure two distinct, randomly generated bearer tokens: a reader and a
reviewer. Empty, whitespace-containing, non-ASCII, or duplicate role credentials
fail closed; credentials must use the HTTP bearer-token character set. Both
candidate tokens are compared using constant-time comparisons. No usable tokens
are committed. Health is the only deliberately unauthenticated application
endpoint; research and report endpoints require authentication.

The reader has `research:read`. The reviewer also has `report:approve`. These
tokens represent two fixed local identities, not individually managed user
accounts. A reviewer cannot access another owner's report. To exercise the
complete approval flow, create the draft using the reviewer identity, inspect
the returned content and SHA-256 digest, then submit that exact digest to approve
it. Reader-created drafts cannot be approved by the separate reviewer identity.
This deliberately simple ownership policy is not a collaborative review system.

Bearer token theft grants that role's permissions. Constant-time comparison does
not solve token theft, traffic interception, or missing user revocation. Public
deployment needs TLS, real user identity and tenant authorization, rate limiting,
network policy, secret management, operational monitoring, and a security review.

## Local report lifecycle

`pending -> approved -> delivered` is enforced in SQLite transactions. Drafts
contain a snapshot of completed research; there is no content-update endpoint.
An approval must match the digest of the inspected content. Stored content is
rehash-checked before reads, approval, and delivery. Replaying approval or delivery
does not change content or timestamps. Optional create idempotency keys are
scoped to the owner and exact content; conflicting reuse is rejected.

“Delivery” means marking the immutable local database record as delivered. It is
not email, a webhook, a public publication, or a caller-selected filesystem write.
Report identifiers must be canonical UUIDs and SQL uses bound parameters. No
report text is interpreted as code, a command, or an output path. A prompt that
asks to approve a report cannot authorize approval.

An administrator with filesystem access can rewrite the database, digests, and
status; SQLite is not a tamper-proof ledger. Digest verification detects content
inconsistency, not compromise of the host. A production design would need a
separate approval identity, versioned records, append-only audit storage, and
stronger isolation. This demo permits one reviewer to create and approve their
own report; it does not claim separation of duties.

## Logging and privacy

Audit logs accept operation metadata, not raw prompts or provider payloads.
Nested prompt, content, body, authorization, credential, and raw-response fields
are excluded. Remaining metadata strings receive best-effort email, phone,
API-key-shape, and bearer-token redaction. This is defense in depth, not a general
secret-discovery or anonymization guarantee. Never intentionally put arbitrary
secrets in log labels. Application exception messages must remain safe and must
not contain raw upstream bodies.

Phone redaction recognizes explicit international prefixes and common grouped
North American formats. It deliberately preserves plain large numbers, decimal
economic observations, and ISO dates; it will miss some local phone formats.
Apply redaction to prose fields, not serialized evidence JSON: modifying
structured numeric fields can silently destroy the evidence contract.

The local database retains report text and evidence. Treat `var/` as private;
keep it out of Git and configure retention before using sensitive material.
Live model calls send the question and selected source context to OpenRouter and
the chosen provider. Use public or synthetic data for this demonstration.

## Verification and residual risk

Tests cover missing/duplicate/wrong tokens, reader-versus-reviewer permissions,
cross-owner isolation, digest mismatch, stored-content tampering, replay and
concurrent create idempotency, invalid report identifiers, nested log redaction,
and inert injection text. These checks establish specific control behavior;
they do not establish comprehensive prompt-injection resistance. Availability,
provider accuracy, Unicode obfuscation, semantic citation quality, and host
compromise remain concerns. Review retrieval failures, numeric validation results,
timeouts, costs, and abstentions in evaluations instead of claiming the agent is
universally reliable.
