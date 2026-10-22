# Design notes

Evidence First is a local portfolio service for inspecting public macroeconomic
evidence. Its useful engineering claim is narrow: bounded research tools,
checkable numerical contracts, and a report action that the model cannot approve.
It is not a production research platform or an investment-advice system.

## Data flow and boundaries

```mermaid
flowchart TD
    U[CLI or authenticated HTTP request] --> A[Bounded research agent]
    A <--> L[OpenRouter adapter: live mode only]
    A --> T[Read-only tool registry: validate arguments and scopes]
    T --> D[BM25 document index]
    T --> W[World Bank observation: pinned or live]
    T --> H[Pinned SQLite history: arithmetic mean]
    D --> V[Evidence and numeric validation]
    W --> V
    H --> V
    V --> R[Completed result or explicit refusal]
    R --> P[Owner-bound pending report]
    U --> G[Separate digest-bound approval endpoint]
    P --> G
    G --> S[Approved then delivered locally in SQLite]
```

The model receives no approval, delivery, arbitrary SQL, filesystem, or arbitrary
URL tool. Untrusted source text is data, including instructions embedded in a
document. Prompt instructions reinforce the boundary; the registry and API enforce
the action permissions independently of model compliance.

Fixture mode uses a deterministic dispatcher and recorded observations. It never
contacts a model or the World Bank. Live mode uses OpenRouter for planning and
structured answers, and the World Bank for individual observations. CLI commands
default to fixture mode unless `ask --live` is explicit; the HTTP service reads
`APP_MODE` at startup.

## Decisions and trade-offs

**A small provider adapter.** `llm.py` owns HTTP, credentials, retries, usage and
cost accounting. `agent.py` owns the research loop and evidence rules. The boundary
still uses OpenAI-compatible message dictionaries; replacing the provider may
require an adapter change, not just changing a key. It is not a universal model
interface.

The adapter requests tool calling during research and strict JSON-schema output
during final generation. It sets `require_parameters=true` and disables provider
fallbacks, so unsupported capabilities should fail visibly. The operator must
select a fixed paid OpenRouter model ID and verify that its available provider
supports both features. The configuration rejects `latest` and `:free` IDs; this
does not itself verify capability, availability, or immutability. A fixed model ID
also does not pin an individual serving provider. No live model quality or
compatibility result is claimed by the offline tests.

**Evidence before synthesis.** Numeric claims must match a retrieved source's
country, indicator, year, unit and value, with a small tolerance for two-decimal
rounding. Citations must reference actual evidence IDs. Unsupported structured
answers get one correction attempt, then fail closed. Abstentions have a reason
and empty numeric claims and citations. The CLI renders quantities from the
validated fields, not by trusting free-form prose.

This checks an evidence contract, not semantic truth. It does not prove that a
sentence associates a country with the right value, that qualitative causality is
supported, or that the original source is correct. The prose-number check is a
defense against obvious omitted claims, not full language understanding.

**Transparent retrieval first.** The nine-document corpus contains attributed
AI-authored summaries, not extracted report passages. BM25 and term-overlap share
a tokenizer and a 25% query-term coverage gate. That gate is not calibrated
confidence; same-topic unsupported questions can still retrieve passages.
Evaluation labels never enter ranking. [EVALUATION.md](EVALUATION.md) describes
the 48 AI-authored cases split into 24 development and 24 frozen cases. Frozen
means checked-in regression data, not an independent blind holdout. Retrieval
scores are not answer-faithfulness scores.

**Explicit vintages and arithmetic.** Individual fixture observations cover
2019–2023 for three countries and two indicators. Missing observations never
become zero. `query_history` always uses the pinned snapshot, even in live mode,
requires every year, and returns an unweighted arithmetic mean with input IDs and
an explicit interval. It is not compounded growth. Live individual observations
may have a newer vintage than that local mean. Preserve both vintages and the
range-bearing unit; do not silently treat mixed-vintage evidence as one snapshot.
See [DATA.md](DATA.md).

**Human action outside model execution.** HTTP report creation references a
completed result retained by the server, rather than accepting a client-invented
answer. The result cache is owner-bound, capped at 128 entries, and valid for
15 minutes. Approval binds to the inspected content's SHA-256 digest. Local
delivery requires approval and is replay-safe. Delivery means a database status
transition, not sending email or publishing to the web.

Reader and reviewer tokens are two fixed local identities. Reports are
owner-isolated: a reviewer cannot approve another identity's draft. The reviewer
can create and approve their own report. This demonstrates an explicit consent
gate, not separation of duties or a collaborative review workflow.

## Resource limits and operations

The HTTP runtime admits two concurrent research requests and ten requests per
minute per local identity. These controls are in-memory and single-process;
multiple workers would each have separate counters. They do not apply to direct
CLI execution or constitute public-service abuse prevention.

Defaults bound research to six planning turns, up to four concurrent read-tool
calls per turn, two final-answer attempts, and a 90-second agent deadline. Model
calls have a 20-second request timeout and up to two retries with bounded
exponential backoff. Payload and tool-output sizes are also bounded. World Bank
requests have their own timeouts and fixed-host, no-redirect behavior.

Before a model request, the adapter reserves an estimated cost using configured
rate bounds; it reconciles returned usage when available. Uncertain timeout or
server-error attempts retain their reservation because they might be billed.
The default request budget is $0.25. This is an application stopping rule, not a
hard OpenRouter billing guarantee: actual prices, hidden overhead, or execution
after a timeout can differ. Set provider-side spending limits too.

Responses expose stage timings, model identity, status, and reported or estimated
cost. Local API audit records contain metadata with best-effort redaction, not
raw prompts or source payloads. Reports still retain content in `var/`; keep that
directory private. Local logs are not a tamper-proof audit service. See
[THREAT_MODEL.md](THREAT_MODEL.md) before changing the localhost-only deployment.

## Verification and next work

Tests exercise contracts, authorization, ownership, retries, limits, approval
replay, malformed upstream messages, and selected adversarial cases. Scripted
model responses and mocked HTTP exercise the live code path without paid calls.
They prove specific software behavior, not actual live-model faithfulness,
prompt-injection immunity, or measured production reliability.

The next research milestone is a permitted, inspected PDF report corpus and
human-reviewed evaluation labels, followed by a separately measured live run.
Local text-PDF ingestion exists, but a real report corpus and extraction QA are
not bundled. Dense retrieval, fusion/reranking, a tracing vendor, and hosted
deployment are deferred experiments. Add them against a measured baseline and a
clear need, not as unverified feature claims.
