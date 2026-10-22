# A 90-second portfolio demonstration

Use the actual output on your machine. Describe this as a portfolio project and
explain any AI assistance honestly. Commit structure organizes real changes; it
is not evidence of an invented development timeline or production deployment.

## Prepare before recording

Install the project and follow the setup guide. Keep `APP_MODE=fixture` for this
demonstration; no OpenRouter key or credits are needed. From the repository root,
with the virtual environment activated:

```powershell
evidence-first init-auth
evidence-first doctor
uvicorn evidence_first.api:app --host 127.0.0.1 --port 8000
```

In a second terminal, prepare `evidence-first demo`. Open
[the local API explorer](http://127.0.0.1:8000/docs) and authorize with the
`REVIEWER_TOKEN` from your private `.env` **before recording**. Do not display,
paste into a recording, or commit either token. Use the reviewer identity for
both research and approval because reports are owner-bound.

The API requests below use the real localhost server, not a mocked transport.
Their research output is still explicitly fixture-mode output. Prepare the
endpoint forms so navigation does not consume the demonstration time.

## The script

**0–15 seconds — the problem.**

“This assistant helps inspect public macroeconomic evidence. The interesting
part is not a fluent answer: it is preserving sources and numerical identities,
and keeping approval outside the model's tool permissions.”

**15–35 seconds — show the evidence.** Run:

```powershell
evidence-first demo
```

“This is the offline path: recorded World Bank observations for Chile and Peru
inflation, with units, country, year, source links and data vintage. The trace
shows tool execution and validation. `fixture/no-model` and zero cost are explicit;
this is not a live-model quality or latency claim.”

**35–70 seconds — demonstrate a real rejected action, then approve.** In the API
explorer, execute these requests in order. Copy IDs and digests from actual
responses; the angle-bracket strings below are placeholders.

1. `POST /v1/research` with
   `{"question":"Compare Chile and Peru inflation in 2023"}`.
   Copy the returned `request_id`.
2. `POST /v1/reports` with
   `{"request_id":"<returned request_id>","idempotency_key":"<new unique demo label>"}`.
   Copy `id`; inspect `content` and `digest`. The status is `pending`.
3. `POST /v1/reports/{report_id}/publish` with that ID. It returns **409**:
   explicit approval is required. No report has been delivered.
4. `POST /v1/reports/{report_id}/approve` with
   `{"expected_digest":"<digest of the content you inspected>"}`.
   The status becomes `approved`.
5. Repeat `POST /v1/reports/{report_id}/publish`. The status becomes `delivered`.

“The rejected request is intentional. Approval is authenticated and binds to the
content I inspected. The model cannot approve it. Delivery here only marks the
local immutable report record; it sends nothing externally.”

Use a new idempotency label for a new research result. Reusing the same label with
different content correctly causes a conflict.

**70–90 seconds — state the result and limits.**

“The checks validate source IDs and structured numbers, not all natural-language
meaning. The evaluation has development and frozen regression splits, but its
labels are AI-authored and its corpus is small. My next step is a reviewed report
corpus and measured live-model evaluation, before adding more retrieval
components or public deployment.”

Stop there. If time permits, publish again and show the unchanged delivery
timestamp: a replay does not create a second action.

## Deliberate failures for a longer technical walkthrough

- Run `evidence-first demo --question "Chile inflation in 2024"`. The pinned
  snapshot ends earlier, so the fixture refuses rather than inventing a value.
- Run `evidence-first demo --question "quantum superconducting qubits"`. No
  supporting local passage is returned.
- Submit approval with a 64-character string of zeroes instead of the actual
  digest. It returns 409 and does not approve the report.
- Remove authorization from a research request: 403. A reader trying to approve
  a report also receives 403. A reader looking up a reviewer's report receives
  404, without revealing whether another owner's report exists.
- Run `pytest tests/test_agent.py -k hallucinated_numeric_value`. Explain that
  this uses a scripted model response to test rejection of a false number; it
  is not an experiment proving a real model never hallucinates.
- Run `evidence-first eval --split dev --mode bm25`, then compare with
  `--mode overlap`. Discuss actual category failures and the denominators in
  [EVALUATION.md](EVALUATION.md), not just an aggregate score. Keep the frozen
  split out of tuning decisions.

Do not secretly alter fixtures, remove failing cases, or present a scripted
response as live model output to make the demonstration look better.

## Questions the owner should be able to answer

- Why can a correct citation ID still support a misleading sentence?
- Why must country, indicator, year, units and vintage travel with a number?
- Why is the history mean not compounded growth, and what happens when live
  observations and pinned history have different vintages?
- What does the budget reserve before a retry, and why is it not a billing cap?
- Why are report approval and delivery absent from the model's tools?
- What does digest binding protect, and what can a filesystem administrator still
  change? Why is this not separation of duties?
- What do the mocked live tests establish, and what needs a real provider run?
- Why do 48 AI-authored questions over nine summaries not establish production
  quality? What would an independent, difficult holdout look like?
- What would need to change for multiple workers, real users and public hosting?

For an optional real OpenRouter demonstration, configure a supported fixed model
and conservative spending settings, then deliberately run `evidence-first ask
"Compare Chile and Peru inflation in 2023" --live`. This spends credits and sends
public research context to the provider. Show the actual model, sources, cost
kind, timing and any failure. Do not label a successful single run a benchmark.
