# Initial verification record

Verified locally on Windows with Python 3.12.13. No paid model requests were made.

| Check | Result |
| --- | --- |
| `python -m pytest` | 170 passed; two third-party deprecation warnings |
| Ruff lint and format | Passed |
| Strict mypy | Passed, 14 application modules |
| Clean Git clone | 170 tests, demo and tracked-file secret checks passed; no .env present |
| Deterministic demo | Completed, two validated public World Bank observations, zero model cost |
| World Bank spot check | Chile and Peru CPI inflation for 2023 matched the recorded values |
| Actual Uvicorn server, localhost | Health 200; research completed; report creation 201 |
| Local report state transitions | Unapproved delivery 409; digest approval succeeds; delivery succeeds; replay identical |
| Retrieval baseline | Saved in `evals/reports/retrieval-baseline.json`; no measured rank-quality improvement |
| Live OpenRouter | Not run: operator key and supported model ID required |
| Docker image | Not built: Docker unavailable in this environment |
| Hosted GitHub CI | Not run: repository has not been pushed |

The tests block real HTTP transports and exercise the live orchestration with
scripted model responses. They verify software contracts, not actual model
faithfulness or broad prompt-injection resistance. Authenticated local delivery
changes a SQLite record only; no external message or publication occurred.

The clean-clone check imported the clone's source and used its checked-in data,
while reusing the already installed local dependency environment. It was not a
separate fresh dependency installation or a Docker build.

The warnings are from the Starlette HTTPX test-client compatibility layer and an
AnyIO deprecated alias. They are documented rather than hidden. Dependency
constraints record the tested versions; future upgrades should rerun this suite.
