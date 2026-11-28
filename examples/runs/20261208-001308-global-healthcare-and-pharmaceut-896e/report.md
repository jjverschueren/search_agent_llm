# Global Healthcare and Pharmaceuticals Demand Panel

**All 7 requested healthcare and pharmaceutical demand variables collected for 2010-2024**

All 7 variables across 18 country-series columns were accepted with exact concept and geography matches and passed refetch verification. Coverage is 100.0% for 16 of 18 columns, with 93.3% coverage for Japan and USA current health expenditure (% of GDP).

## Request

> I'm building a demand model for global healthcare and pharmaceuticals. Build an annual panel for 2010-2024 with: the pharmaceutical manufacturing production index for the EU27 and Germany; US pharmaceutical industrial production; population aged 65 and over for the world, Japan, the USA and the EU; current health expenditure as % of GDP for Japan, the USA and the EU; immunological products and vaccines exports in USD (HS 3002) for Germany and the USA; total pharmaceutical exports in USD (HS 30) for Switzerland, Germany and the USA; and real GDP growth for the world, China and the USA including IMF forecasts.

Window 2010-2024, annual panel.

## Variables

| Variable | Source | Series | Status | Identity | Re-download | Flags |
| --- | --- | --- | --- | --- | --- | --- |
| Pharmaceutical manufacturing production index | eurostat | `sts_inpr_a` Production in industry - annual data | accepted | match | pass | 2 |
| US pharmaceutical industrial production | fred | `IPG3254S` Industrial Production: Manufacturing: Nondurable Goods: Pharmaceutical and Medicine (NAICS = 3254) | accepted | match | pass | 1 |
| Population aged 65 and over | worldbank | `SP.POP.65UP.TO` Population ages 65 and above, total | accepted | match | pass | 0 |
| Current health expenditure (% of GDP) | worldbank | `SH.XPD.CHEX.GD.ZS` Current health expenditure (% of GDP) | accepted | match | pass | 7 |
| Immunological products and vaccines exports | comtrade | `3002` 3002 - Human blood; animal blood for therapeutic, prophylactic or diagnostic uses; antisera, other blood fractions, immunological products, modified or obtained by biotechnological processes; vaccines, toxins, cultures of micro-organisms (excluding yeasts) etc | accepted | match | pass | 2 |
| Total pharmaceutical exports | comtrade | `30` 30 - Pharmaceutical products | accepted | match | pass | 1 |
| Real GDP growth | imf | `NGDP_RPCH` Real GDP growth | accepted | match | pass | 10 |

## Findings

- Pharmaceutical production indices were collected from Eurostat (sts_inpr_a, NACE C21, 2021=100) for DEU and EU27, and from FRED (IPG3254S, NAICS 3254, 2022=100, monthly seasonally adjusted) for USA, all at 100.0% coverage.
- Demographic and health spending series were collected from World Bank WDI: population aged 65+ (SP.POP.65UP.TO) for EU27, JPN, USA, and WLD (100.0% coverage), and current health expenditure as % of GDP (SH.XPD.CHEX.GD.ZS) for EU27 (100.0%) and JPN and USA (93.3% each).
- Pharmaceutical trade series were collected from UN Comtrade in USD: immunological products and vaccines exports (HS 3002) for DEU and USA, and total pharmaceutical exports (HS 30) for CHE, DEU, and USA, all at 100.0% coverage.
- Macroeconomic demand was collected from IMF WEO real GDP growth (NGDP_RPCH, including forecasts) for CHN, USA, and WLD at 100.0% coverage.

## Caveats

- Current health expenditure (% of GDP) has 93.3% coverage for JPN and USA (14 of 15 years in 2010-2024), indicating one missing observation per series.
- FRED US pharmaceutical production (IPG3254S) is a monthly seasonally adjusted series with base year 2022=100, whereas Eurostat (sts_inpr_a) is annual with base year 2021=100.
- Several series show large statistical anomaly flags around COVID-19 and post-pandemic years: 2020-2021 surges in vaccine/pharma exports (DEU, USA) and GDP growth swings (CHN, USA), plus health expenditure shifts in EU27 (2020, 2022, 2024) and JPN (2011, 2023), and DEU pharma production swings in 2018-2019.

## Next steps

- Check which year is missing in wb_health_exp_gdp for JPN and USA (likely 2024) and decide whether to impute or lag.
- Aggregate or align the monthly FRED IPG3254S series to annual frequency and rebase if comparing levels directly against Eurostat sts_inpr_a.
- Inspect the flagged 2018-2024 anomaly years (especially pandemic-era trade, health spending, and GDP shifts) to confirm they reflect real shocks rather than reporting revisions before model estimation.

## Method

A request parser agent turned the request into plan.json. One scout agent per variable searched its source's catalog and selected a series; selections were rejected unless every code and filter came from a real catalog result. Values were downloaded by deterministic code, never by the model. QA: (A) an AI identity check of each series against the request, (B) independent re-download of sample points, (C) a statistical anomaly screen. Series failing A or B were excluded. The panel was resampled with explicit aggregation rules (see the dictionary sheet).

Model usage: 29 calls, $0.1167 (estimated)
