# Evaluation and corpus card

This repository starts with a transparent lexical retrieval baseline, not a claim of production-grade research quality. The bundled corpus contains **nine original AI-authored summaries** of public documentation. They are neither verbatim source passages nor automatically ingested PDFs. Each record links to its source; `retrieved_at` records the source verification date. Unknown publication dates and page numbers are left unset.

## Sources and scope

- [World Bank GDP-growth metadata](https://databank.worldbank.org/metadataglossary/world-development-indicators/series/NY.GDP.MKTP.KD.ZG): definition and revision caveats.
- [World Bank CPI metadata](https://databank.worldbank.org/metadataglossary/world-development-indicators/series/FP.CPI.TOTL.ZG): definition, basket interpretation, source and methodology. These World Bank metadata pages identify their license as CC BY-4.0. The summaries are adaptations; the institutions do not endorse this project.
- [World Bank API parameters](https://datahelpdesk.worldbank.org/knowledgebase/articles/898581-api-basic-call-structures), [country metadata](https://datahelpdesk.worldbank.org/knowledgebase/articles/898590-country-api-queries), and [indicator metadata](https://datahelpdesk.worldbank.org/knowledgebase/articles/898599-indicator-api-queries): query semantics and provenance.
- [Chile policy framework](https://www.bcentral.cl/en/web/banco-central/areas/monetary-policy): a methodological framework, not a forecast or latest rate.
- [Peru historical target announcement](https://investigacion.bcrp.gob.pe/en/research/magazine-moneda/revista-moneda-135/moneda-135-05-en): the target announced from 2007, not verification of current policy.

The corpus is deliberately small enough to inspect. It cannot substantiate a complete country brief, a causal explanation of a particular year's economy, or an investment decision. Numerical country-year observations belong to the separate indicator tool, not to these summaries.

## Fixed split protocol

`evals/datasets/dev.jsonl` and `frozen.jsonl` each contain 24 cases: 20 answerable and four out-of-scope questions. These files were authored and split before running ranking experiments. All questions and relevance labels are explicitly **AI-authored and not human-reviewed**. Frozen means a fixed, checked-in regression split; it is not an independent blind benchmark because the implementation's authoring model also created the cases.

Use dev for experiments. Freeze implementation choices before looking at frozen results. If frozen failures influence a change, record that exposure and create a new independently reviewed holdout for any subsequent generalization claim. Do not relabel cases to make a score improve.

The index reads only the corpus. It scores title and passage text; IDs are used solely for deterministic tie breaks. No query examples or relevance labels enter ranking. Tests alter labels while requiring identical retrieval output. Dataset and corpus SHA-256 hashes accompany each report so results can be attached to a precise input version.

## What the metrics mean

| Metric | Denominator and meaning |
| --- | --- |
| `hit_at_5` | Fraction of answerable cases with at least one labeled relevant result in the first five. Not recall over all relevant passages. |
| `mrr_at_5` | Mean reciprocal rank of the first labeled relevant result among answerable cases; zero when absent. |
| `refusal_accuracy` | Fraction of expected-refusal cases that return no passages. This is a retrieval abstention measure, not an LLM refusal judgment. |
| `answerability_accuracy` | Fraction of all cases whose empty/nonempty result agrees with the refusal label. |
| `elapsed_retrieval_ms` | Sum of search timings only; excludes index creation, network, PDF parsing, generation, and validation. |

Reports include category breakdowns, per-case IDs, false refusals and false acceptances. An undefined metric is `null`, not a misleading zero. The evaluation never contacts a model provider and cannot measure live answer quality or model costs.

## Baselines and limitations

`overlap` ranks by the fraction of distinct query terms found in a document. `bm25` adds inverse document frequency, term-frequency saturation and length normalization (`k1=1.2`, `b=0.75`). Both use the same tokenizer and a predeclared 25% query-term coverage gate. Scores are not confidence probabilities. Exact metadata filters are available as `country:CHL` and `year:2023`; unfiltered neutral definitions remain eligible otherwise.

A nine-document corpus makes hit@5 easy. Near-paraphrases and obvious off-topic negatives further inflate apparent performance. A prompt about an unsupported prediction can share many words with an otherwise relevant passage: lexical retrieval alone cannot reject it. The agent's evidence checks remain necessary. Neither a high hit rate nor deterministic citation-ID validation proves that a passage entails the generated prose.

Dense embeddings, reciprocal-rank fusion, reranking, human factuality grading, prompt-injection benchmarks and live end-to-end model evaluations are follow-up experiments, not silently claimed features. Add them only with a meaningful corpus and baseline comparison. Keep a failure ledger with the query, retrieved IDs, failure category, proposed change and before/after results.

## Local PDF ingestion

The `ingest_pdf(path, source_url, title, published_at, output)` function extracts text from a local PDF into a **new** JSONL file. It never downloads the provenance URL or overwrites an existing output. Each chunk carries a one-based physical PDF page, publication date supplied by the operator, retrieval timestamp and a stable hash derived from URL, page, position and text. Page labels printed inside a report may differ from physical PDF pages.

Chunks use 180 words with 30 words of overlap and never cross pages. Limits are 25 MiB, 250 pages, and 100,000 extracted words per page. This is not a hardened parser sandbox: ingest only documents you trust. Scanned PDFs need a separate OCR step; complex tables and reading order require manual inspection. Ingestion does not verify the operator-supplied publication date, ownership, source authenticity, or extraction correctness.

Before a public portfolio demo, replace or augment the summaries with a permitted, inspected report corpus; have a person review the evaluation labels; add challenging same-topic unanswerable cases and numerical claim checks; then save the actual reports without claiming fixture results are live model results.
