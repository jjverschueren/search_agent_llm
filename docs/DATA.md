# Data provenance and numerical validation

The checked-in `data/indicators.json` contains **real, not synthetic**, public
World Bank World Development Indicators observations: Chile (CHL), Peru (PER),
and Colombia (COL), annual GDP growth and consumer-price inflation, 2019–2023.
The thirty numeric values were fetched directly from the public API on
2026-09-03. The response metadata identified the WDI dataset update as
2026-07-13. Values retain the API's supplied precision; displayed values may be
rounded. A snapshot retrieval date is not the original publication date of
each observation. `Evidence.published_at` currently records this **dataset
vintage**, not a claim about the original release date.

## Sources and reproduction

- [GDP growth API snapshot query](https://api.worldbank.org/v2/country/CHL;PER;COL/indicator/NY.GDP.MKTP.KD.ZG?date=2019:2023&format=json&per_page=100)
- [Consumer-price inflation API snapshot query](https://api.worldbank.org/v2/country/CHL;PER;COL/indicator/FP.CPI.TOTL.ZG?date=2019:2023&format=json&per_page=100)
- [World Bank API query documentation](https://datahelpdesk.worldbank.org/knowledgebase/articles/898581-api-basic-call-structures)
- [World Bank data terms of use](https://www.worldbank.org/en/about/legal/terms-of-use-for-datasets)

Repeat the two GET requests and inspect each response's `lastupdated` field
before comparing observations. The API can revise historical data. A future
response need not match this deliberately pinned fixture. Review and version
any snapshot updates together with their provenance and evaluation changes.
No paid key or model request was used to obtain these observations.

Both indicators are measured in **annual percent**, not USD or total GDP.
The World Bank response's `unit` field was empty; the unit is supplied by the
allowlisted indicator definition (whose title explicitly says annual %).

## Tool boundaries

`get_indicator` reads the fixture in fixture mode and the fixed World Bank
HTTPS endpoint in live mode. Country and indicator values are allowlisted;
years are bounded to 2000–2025. Null, missing, non-finite, mismatched, redirected,
or failed responses never become zero or fabricated facts. Live calls have
explicit ten-second read and five-second connect timeouts and do not follow
redirects. Failed calls return safe errors; the bounded agent may retry.

`query_history` **always reads the pinned local snapshot**, even in live mode.
It uses parameterized SQLite queries against an in-memory, query-only database.
It accepts at most ten consecutive years and withholds the result if any year
is missing. The returned mean is computed in Python with `math.fsum`, includes
its input evidence IDs, and is an unweighted arithmetic average of annual
rates—not cumulative growth, CAGR, or a forecast. Aggregate evidence encodes
the full interval in its ID, title, text, and unit. Its `year` is the interval's
end year, so consumers must preserve the range-bearing unit and title.

The tool registry checks `research:read` both when exposing schemas and when
executing a call. Extra properties, type coercion, model-provided URLs, SQL,
filesystem paths, and write actions are not accepted.

## What validation proves—and what it does not

`validate_answer` checks that citation IDs exist and that each structured
numeric claim matches its cited evidence's country, indicator, year, unit,
and value. The fixed tolerance is half a hundredth of a percentage point,
allowing rounding to two decimals. A non-abstaining answer requires citations;
an abstention requires an explanation and must contain neither citations nor
numeric claims.

Digit-bearing numbers in prose must match structured claims or cited evidence
years, including the explicit interval in an arithmetic-mean evidence unit.
This blocks a model from bypassing the numeric validator simply by
putting `99%` only in prose. It is **not** full semantic verification: it cannot
prove that a sentence links the right country to a value, catch every number
written as words, or establish causality. Prefer the structured facts display
for numerical conclusions; assess qualitative synthesis through separate
evaluation and human review. No LLM judge score should be called proof of truth.
