# Walkthrough and design FAQ

## The 2-minute walkthrough

1. `python -m index_search.cli web --open`. Open the **example run** ("Global healthcare and
   pharmaceutical demand drivers") from the Runs list. *"This is a real run: 7 requested variables,
   5 public databases, 53 seconds and about $0.12 of model usage."*
2. **Stages**: point at the labels. *"Purple is an AI agent, grey is plain Python. The AI
   decides which series to use; Python downloads, checks and reshapes the numbers."*
3. **Variable cards**: all 7 were accepted here. When a source can't provide a concept (for
   example US pharma production without a FRED key), the card is marked *unresolved*. *"The
   system says it couldn't get the data. It doesn't invent a substitute."*
4. **Agent activity**: show a scout searching, inspecting, selecting. If a run shows
   *"selection rejected by grounding check"*, that's the anti-hallucination rule at work.
5. **QA badges**: identity match, re-download pass, anomaly flags (the 2020/2021 COVID swings
   get flagged for review, which is what the screen is for).
6. **Dataset**: `panel.head()`, the chart, then download the **Excel** file: sheets
   `panel`, `dictionary` (source, code, unit, coverage, transformation for every column),
   `qa`, `raw_long`, `plan`.
7. Live, if there's a key: type a new request (for example *"monthly HICP electricity
   inflation for Germany, France and Spain, 2019-2024"*), click **Draft plan**, edit it,
   and run it.

## One-liners

- **What:** *"Describe the data you need in plain English; AI agents find it in public
  databases, check it, and give you an analysis-ready spreadsheet."*
- **Why:** *"Building a demand-model panel means finding 20-30 series across sources that
  name things differently: pharma is NAICS 3254 in the US, NACE C21 in Europe, HS 30 in
  trade data. That mapping is judgment work. I encoded the judgment as agents and kept
  everything else deterministic."*
- **Motivation:** *"Analysts spend days stitching macro, industrial, and trade series across
  agencies with incompatible taxonomies. Encoding catalog judgment in bounded agents while
  keeping data handling deterministic cuts that work to under a minute."*

## Design FAQ

**Is it really "agents" or just prompts?**
Each scout is an LLM loop with tools (`search_catalog`, `inspect_series`) that decides its
own next call, bounded by a maximum number of turns. The pipeline around the scouts is a
fixed DAG in code, so it's a structured workflow with agentic steps, not open-ended
autonomy.

**How do you stop hallucinated series codes?**
Grounding: a selection is accepted only if its code and every filter value appeared in a
real tool result. Then QA A (an AI identity check) and QA B (an exact re-download) run on
the actual data. The model never produces a number.

**Why not let the LLM download the data too?**
Cost, variance and auditability. The rule is: if the answer is the same every time for the
same inputs, it's a Python function, and Python functions get tested.

**How do you control cost?**
Model tiering (smart model for planning and the report, fast model for the many scout and
QA calls) and a per-run budget. Every call reserves its worst-case cost before it's sent,
so a run can't overspend. The 7-variable example run cost $0.12 in 29 calls; cost grows
with the number of variables, and the public demo caps each run at $0.50.

**Flows vs stocks when changing frequency?**
Monthly exports to quarterly is a **sum**; an index is a **mean**; population is a
**last**. Going from annual to quarterly, the annual value is repeated and marked in the
dictionary. Splitting an annual flow across quarters would need information the panel
doesn't have. Incomplete periods are left empty rather than biased.

**Why a robust z-score?**
A plain z-score lets one spike inflate the standard deviation and hide itself (masking).
Median/MAD with the Iglewicz-Hoaglin cut-off of 3.5 doesn't. It's a screen for human review,
not a statistical test, because economic data is fat-tailed.

**Biggest weaknesses?**
Keyword catalog search (no embeddings), the slow keyless Comtrade API, no source-drift
monitor (QA B checks against the source today, not against last month), and single-user
local deployment.

**What would production look like?**
An API with a job queue (one worker per run), object storage for run folders, per-user
auth and budgets, cached catalogs shared across workers, a scheduled drift monitor that
re-downloads stored series, and an offline evaluation set of request → expected-series pairs
to measure scout accuracy.
