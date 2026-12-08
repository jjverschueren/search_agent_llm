# Index Search

**Describe the economic and industry data you need in plain English. A team of AI agents
finds it in the right public databases, checks it, and hands you a clean, analysis-ready
spreadsheet.**

I built this tool to speed up macroeconomic and sector panel assembly—for example,
modeling **global healthcare and pharmaceutical demand drivers** across demographics,
industrial production, international trade, and macro forecasts. The same pipeline works for
any industry using public data sources.

```text
"Annual 2010-2024 panel for global healthcare & pharma demand: EU pharma production index,
 population 65+ for Japan, the USA and the EU, vaccines & immunological exports (HS 3002),
 total pharmaceutical exports (HS 30), IMF real GDP growth..."
                                   │
                                   ▼
   plan.json  →  6 scout agents  →  download  →  3-layer QA  →  panel.xlsx + report
   (reviewed)     (in parallel)     (Python)     (AI + Python)    (15 rows x 19 columns)
```

What used to be days of an analyst's time (finding series, mapping codes across sources,
downloading, checking, reshaping) becomes under a minute and roughly **$0.12** of model usage
(the 7-variable example run: 53 s, 29 model calls), with every number traceable to its source
and checked twice.

---

## Try it

Python 3.11+.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" -c requirements.lock
.\.venv\Scripts\python.exe -m index_search.cli web --open
```

The page opens at <http://127.0.0.1:8000>. **A recorded example run is included**, so you
can browse a real result (stages, agent activity, QA, panel, chart, Excel download) without
any API key. To run your own requests, copy `.env.example` to `.env` and set
`GEMINI_API_KEY` (or an OpenRouter key). FRED turns on with an optional free `FRED_API_KEY`.

Command line:

```powershell
.\.venv\Scripts\python.exe -m index_search.cli plan "Semiconductor and electrical machinery exports for Germany and Korea, 2015-2024" --out plan.json
.\.venv\Scripts\python.exe -m index_search.cli run --plan plan.json
```

---

## How it works

```mermaid
flowchart LR
    R[Plain-English request] --> P[Request parser agent<br/>smart model]
    P --> PJ[plan.json<br/>human review gate]
    PJ --> S1[Scout: World Bank]
    PJ --> S2[Scout: Eurostat]
    PJ --> S3[Scout: UN Comtrade]
    PJ --> S4[Scout: IMF]
    PJ --> S5[Scout: FRED]
    S1 & S2 & S3 & S4 & S5 --> D[Deterministic downloaders]
    D --> QA1[QA A: identity check<br/>AI judge]
    QA1 --> QA2[QA B: spot re-download<br/>Python]
    QA2 --> QA3[QA C: robust anomaly screen<br/>Python]
    QA3 --> F[Panel formatter<br/>Python]
    F --> X[panel.xlsx / CSV / dictionary]
    F --> REP[Report agent<br/>smart model]
```

| Stage | Who | What it does |
| --- | --- | --- |
| **Request parser** | AI (smart model) | Turns free text into `plan.json`: one variable per concept, the best source for each, geographies as ISO codes, frequency, window, and an aggregation rule (sum for flows, mean for rates/indices, last for stocks). Concepts no source can provide are marked **unresolved**, never invented. |
| **Review gate** | Human | The plan is shown before anything is downloaded; variables, window and frequency can be edited. Same idea as a `--parse-only` flag. |
| **Scout agents** | AI (fast model), one per variable, in parallel | Each scout uses two tools on its source's catalog (`search_catalog`, `inspect_series`) and selects a series code plus filters (for example Eurostat dimensions, or Comtrade flow and measure). |
| **Grounding check** | Python | A selection is **rejected unless its code and every filter value appeared in a real tool result**. The model cannot hallucinate a series ID; it gets one correction attempt, then the variable is marked unresolved. |
| **Downloaders** | Python | Fetch the values. **The model never touches a number.** |
| **QA A: identity** | AI judge | Compares what was asked with what was downloaded (title, unit, filters, sample values): match, partial or mismatch. A mismatch excludes the series. |
| **QA B: re-download** | Python | Re-fetches sample points with an independent query and compares them exactly. A difference excludes the series. |
| **QA C: anomalies** | Python | Robust (median/MAD) z-score on period changes, flat-line detection, missing geographies. These flags are for review and don't exclude anything. |
| **Formatter** | Python | Builds the wide panel at the target frequency with explicit rules: flows summed, indices averaged, incomplete periods left empty, annual values repeated across quarters but never split. Writes Excel with sheets `panel`, `dictionary`, `qa`, `raw_long` and `plan`. |
| **Report agent** | AI (smart model) | Writes findings, caveats and next steps using only facts the pipeline computed. If it fails, a factual report is still written. |

### Data sources

| Source | Coverage | Frequencies | Key |
| --- | --- | --- | --- |
| World Bank (WDI) | ~29,000 indicators, all countries | annual | none |
| Eurostat | ~7,000 EU datasets (production by NACE sector, prices, trade, energy) | monthly, quarterly, annual | none |
| UN Comtrade | Trade by HS code (value in USD or net weight in kg), ~200 reporters | annual | none (public preview API) |
| IMF DataMapper (WEO) | ~130 macro indicators, including IMF forecasts | annual | none |
| FRED | ~800,000 US and international series | monthly, quarterly, annual | free key |

Each source maps the plan's ISO geography codes deterministically: Eurostat uses `EL` for
Greece and `EU27_2020`, Comtrade uses numeric M49 codes, the IMF has its own aggregates.

---

## Engineering decisions

- **The plan is the contract.** Every stage reads `plan.json`; a person can check it before
  money is spent. Plans from the model *and* plans edited by users pass the same
  `normalize_plan` (slug sanitizing, geography validation, disabled sources, window limits).
- **AI decides, code executes.** The LLM chooses *which* series and *whether* it fits. Values,
  resampling, statistics and file writing are deterministic Python and are unit-tested.
- **Grounded tool use.** Scout selections are validated against what the tools actually
  returned, which makes hallucinated codes impossible to accept.
- **Model tiering.** A smart model for the parser and the report; a fast model for the many
  scout and QA calls (`GEMINI_MODEL` / `GEMINI_FAST_MODEL`).
- **Hard cost limits.** Every model call reserves its worst-case cost in a per-run budget
  before it is sent (default $1). When the budget runs out, the affected variables are marked
  unresolved and the run still completes.
- **Orchestration enforced in code.** A fixed DAG in `pipeline.py`; each stage's status and every
  agent event is persisted to `run.json`, which the page polls to show progress live.
- **Fails loudly.** Unresolved, failed and rejected variables are listed with reasons in the
  report and the `qa` sheet. Nothing is silently dropped.
- **Safe local service.** It binds to loopback, rejects cross-origin requests and foreign
  `Host` headers (DNS rebinding), sets a strict Content-Security-Policy, renders all data as
  text, whitelists downloadable files, and redacts keys from errors.

## Quality

- `69` offline tests (`pytest`): source parsers against recorded response shapes, resampling
  rules, anomaly screen, plan normalization, the scout loop (including rejection of a
  hallucinated code and Gemini's thought-signature echo), the full pipeline with a scripted
  model, QA rejection paths, budget exhaustion, and HTTP security rules. The tests block
  real network access.
- `ruff`, `mypy --strict`, a tracked-file secret guard, and CI on Python 3.11 and 3.12.

## Limits, stated plainly

- Catalog search is keyword ranking, not semantic search; scouts compensate by refining
  their queries. Unusual concepts can come back unresolved.
- The keyless Comtrade preview API allows one year per call, so trade variables take about a
  minute. Comtrade is annual-only here.
- QA B proves the stored values match the source today. It doesn't catch a source that changes
  methodology without changing the series ID.
- The AI identity check can be wrong in both directions; its reasons are shown so a person can
  review them.
- This is a single-user local tool. A production version would add a job queue, object
  storage, per-user auth and a scheduled source-drift monitor.

More: [walkthrough and design FAQ](docs/DEMO.md) · [threat model](docs/THREAT_MODEL.md)

## Project layout

```text
src/index_search/
  agents.py      parser, scout loop, identity judge, report writer
  pipeline.py    the DAG, run store, QA acceptance rules, report rendering
  sources/       worldbank, eurostat, comtrade, imf, fred (+ shared HTTP/catalog code)
  panel.py       resampling and Excel/CSV writers
  checks.py      deterministic anomaly screen
  llm.py         provider adapter (Gemini / OpenRouter), budget, retries
  api.py, web/   local FastAPI service and the single-page UI
examples/        example requests and a recorded run
tests/           offline test suite
```

MIT licensed. Data belongs to its publishers (World Bank, Eurostat, UN Comtrade, IMF, FRED);
check each source's terms before redistributing.
