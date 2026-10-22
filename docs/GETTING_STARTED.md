# Getting started and making the project yours

## 1. Open the right folder

This is a standalone Git repository named `evidence-first-agent`. It was created
inside the existing Shopify workspace, but has its own history. Open this folder
as its own project; do not stage it into the parent Shopify repository.

No remote repository was created and nothing was pushed. The local `.env` exists
and is ignored by Git. A fresh clone will need `Copy-Item .env.example .env`.

## 2. Run the offline version first

From this repository's root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" -c requirements.lock
.\.venv\Scripts\python.exe -m evidence_first.cli doctor
.\.venv\Scripts\python.exe -m evidence_first.cli demo
.\.venv\Scripts\python.exe -m pytest
```

The working copy prepared here already has `.venv` and dependencies installed.
If recreating it, use Python 3.11 or newer (3.12 was tested). On macOS/Linux replace
`.venv\Scripts\python.exe` with `.venv/bin/python`. The demo needs no API key,
GPU, Docker, paid vector database, or internet after installation.

`doctor` prints booleans, never credentials. It is normal for live-model and auth
checks to be false before setup. It does not validate billing or your model choice.

## 3. Put your OpenRouter key in .env

Create a dedicated application key in [OpenRouter settings](https://openrouter.ai/settings/keys).
Set a modest key spending limit in OpenRouter. Keep any automatic top-up disabled
unless you deliberately want it. Open your local `.env` and fill:

```dotenv
OPENROUTER_API_KEY=your_actual_openrouter_key
OPENROUTER_MODEL=your_selected_exact_model_id
APP_MODE=fixture
```

Choose an exact model ID from [OpenRouter models](https://openrouter.ai/models)
that supports tool calling and structured JSON outputs. Avoid auto/latest aliases;
the configuration rejects `latest` aliases and free variants for live runs.
No second Anthropic account or key is required. Do not send your key in chat,
paste it into source code, put it in screenshots, or add it to GitHub.

The `INPUT_USD_PER_MILLION` and `OUTPUT_USD_PER_MILLION` defaults are deliberately
conservative budget bounds, **not a price quote**. Check your chosen model's rates
and set bounds at or above them. The default request budget is $0.25; response
limits, prompt length, retry attempts and model pricing affect the actual spend.
An insufficient reservation stops before making the next call. Timeouts may still
be billed, so their reservations remain counted. OpenRouter-reported cost is used
when present; fallback estimates are visibly labeled.

This application cannot guarantee a provider billing cap. The OpenRouter-side key
limit is a separate control. Start with one question, inspect its trace and cost,
then increase limits only if necessary.

## 4. Make one live request

```powershell
.\.venv\Scripts\python.exe -m evidence_first.cli ask "Compare Chile and Peru inflation in 2023" --live
```

The command calls OpenRouter and the public World Bank API. The flag overrides
`APP_MODE` for this CLI invocation; the ordinary demo always forces fixture mode.
Generation uses your local corpus, not general web search. Four tools are exposed:
`search_indicators`, `get_indicator`, `query_history`, `search_documents`.
The history tool always uses the pinned 2019-2023 snapshot, even during live runs.

Try these next, inspecting correctness yourself:

- "Get Chile GDP growth for 2023 and compare it with its arithmetic mean from 2019 to 2023."
- "What does the World Bank consumer price inflation indicator measure?"
- "What will Chile's inflation be in 2035?" (the evidence cannot support this forecast).

An unsupported forecast sharing vocabulary with the corpus is an important live
test: lexical matching alone does not prove answerability. Record failures rather
than assuming the source-ID validator makes the whole answer true.

## 5. Run the HTTP service

```powershell
.\.venv\Scripts\python.exe -m evidence_first.cli init-auth
.\.venv\Scripts\python.exe -m uvicorn evidence_first.api:app --host 127.0.0.1 --port 8000 --no-access-log
```

`init-auth` fills blank `READER_TOKEN` and `REVIEWER_TOKEN` fields with random
secrets without printing or replacing existing values. These are your application's
tokens, not OpenRouter keys. Both must be present, distinct, ASCII and nonblank.

Visit [the interactive API docs](http://127.0.0.1:8000/docs). Click **Authorize** and
paste the local reviewer token (do not add the word `Bearer`). The reviewer can
research, inspect and approve its own reports. Reader and reviewer are separate
local identities: a reviewer cannot take ownership of a reader's result.

For live API requests, change `APP_MODE=live` in `.env` and restart the service.
For recording a reproducible no-cost demo, keep `APP_MODE=fixture`.

The API allows ten research requests per minute per identity and two concurrent
research calls. Run one worker. Result handles expire after fifteen minutes, are
bounded to 128 in memory, and disappear on restart; persisted reports survive.

Follow [DEMO.md](DEMO.md) for the actual research -> draft -> rejected delivery ->
approval -> idempotent local delivery sequence. This does not send anything outside
your computer.

## 6. Add inspected documents and real evaluation evidence

Download public, permitted reports yourself. Do not use employer documents or
confidential data. For one local text PDF:

```powershell
.\.venv\Scripts\python.exe -m evidence_first.cli ingest report.pdf --source-url "https://institution.example/report.pdf" --title "Report title" --published-at "2026-01-01" --output data/private/report.jsonl
```

Replace all illustrative metadata with the report's actual URL, title and date.
Set `CORPUS_PATH=data/private/report.jsonl` in `.env`. The path is ignored by Git.
Inspect extraction, page numbers, numeric tables and citation accuracy before use.
The parser does not perform OCR or establish document authenticity. It creates a
new output and refuses to overwrite an existing one. It accepts one PDF per call;
there is no automatic multi-file corpus merge in this release.

The checked-in evaluation refers to the bundled corpus IDs. It will correctly fail
if you replace that corpus without creating matching evaluation cases. Preserve
the old report, author new cases for your new corpus, have a person review labels,
and make a new dev/frozen split before optimizing. The original 48 cases are
AI-authored retrieval regressions, not human review or live quality evidence.

## 7. What to do before showing it to employers

1. Run one live request and inspect every number/source; save the model ID and cost.
2. Add at least one real report you have personally checked and useful in-domain
   unanswerable questions. Ask another person to review labels and a few outputs.
3. Reproduce a failure and a measured fix. Do not claim an improvement if the metrics
   are unchanged; the initial BM25/overlap comparison is explicitly a tie.
4. Follow the demo script. Explain the numeric check, the failure case, the approval
   boundary and one trade-off in your own words. Never show `.env` on a recording.
5. Run tests, lint, typing, secret checks, and the fresh-clone instructions. Open the
   repository's architecture and threat-model docs while preparing for interviews.
6. Create an empty GitHub repository when ready. Push the existing four commits;
   do not include `.env`, `.venv`, `var` or any private reports. Enable hosted secret
   scanning and confirm CI actually passes before claiming a green build.

No project can substitute for understanding its code. Describe this as a portfolio
system; reserve production-impact claims for work you actually operated and can defend.

## Optional Docker

Docker is not needed for the Python demo. On a machine with Docker installed:

```powershell
docker build -t evidence-first-agent .
docker run --rm --env-file .env -p 127.0.0.1:8000:8000 evidence-first-agent
```

The recipe excludes `.env` from the image, runs as a non-root user and includes a
health check. Without a mounted volume, reports disappear when the container is
removed. The Docker build was not run in the original environment because Docker
was unavailable. Validate it before advertising a tested container deployment.
Public deployment also needs TLS, real identity management, tenant storage,
distributed quotas, restricted egress and operational review; this is not a
one-command production deployment.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Python is not found | Install Python 3.12, or use its full executable path / the Windows `py` launcher. |
| Missing corpus | Run from the repository root; check `CORPUS_PATH`. |
| Live configuration error | Fill key and exact model ID; do not leave example placeholders or `latest` aliases. |
| Provider HTTP 400 | Model/provider must support tools and strict structured outputs; inspect the selected model documentation. |
| Provider HTTP 401/402 | Check OpenRouter key validity and credit balance privately. |
| Budget exhausted | Check token-price bounds and prompt/output size before raising your app budget. |
| API returns 403 | Run `init-auth`, restart, and authorize with a local app token, not your OpenRouter key. |
| Report returns 404 | Use the same identity that created the research; its in-memory result may have expired. |
| Delivery returns 409 | Inspect the draft and approve its exact digest before publishing locally. |
| World Bank data missing | Missing is not zero. Snapshot only covers three countries, two indicators and 2019-2023. |

The test suite currently emits two third-party deprecation warnings from the
FastAPI/Starlette test client. They do not represent failed tests. Upgrade that
integration deliberately rather than suppressing warnings without investigation.
