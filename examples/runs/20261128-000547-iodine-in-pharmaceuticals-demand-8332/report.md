# Iodine in Pharmaceuticals Demand Model (2010-2024)

**All 7 requested variables for the 2010-2024 iodine pharmaceutical demand model were collected and accepted.**

The data collection run successfully retrieved all 18 requested series across Eurostat, FRED, World Bank, UN Comtrade, and IMF for 2010-2024. Sixteen of 18 columns have 100.0% coverage, while Japan and USA current health expenditure (% of GDP) have 93.3% coverage. All series passed identity checks, and 5 of 7 variables passed refetch verification (World Bank series were not re-fetched).

## Request

> I'm building a demand model for iodine used in pharmaceuticals (X-ray contrast media, amiodarone, levothyroxine, antiseptics). Build an annual panel for 2010-2024 with: the pharmaceutical manufacturing production index for the EU27 and Germany; US pharmaceutical industrial production; population aged 65 and over for the world, Japan, the USA and the EU; current health expenditure as % of GDP for Japan, the USA and the EU; iodine exports in kg (HS 280120) for Chile and Japan; pharmaceutical exports in USD (HS 30) for Switzerland, Germany and the USA; and real GDP growth for the world, China and the USA including IMF forecasts.

Window 2010-2024, annual panel.

## Variables

| Variable | Source | Series | Status | Identity | Re-download | Flags |
| --- | --- | --- | --- | --- | --- | --- |
| EU27 and Germany Pharmaceutical Production Index | eurostat | `sts_inpr_a` Production in industry - annual data | accepted | match | pass | 2 |
| US Pharmaceutical Industrial Production | fred | `IPG3254S` Industrial Production: Manufacturing: Nondurable Goods: Pharmaceutical and Medicine (NAICS = 3254) | accepted | match | pass | 1 |
| Population Aged 65 and Over | worldbank | `SP.POP.65UP.TO` Population ages 65 and above, total | accepted | match | not_run | 0 |
| Current Health Expenditure (% of GDP) | worldbank | `SH.XPD.CHEX.GD.ZS` Current health expenditure (% of GDP) | accepted | match | not_run | 7 |
| Iodine Exports (HS 280120) | comtrade | `280120` 280120 - Iodine | accepted | match | pass | 0 |
| Pharmaceutical Exports (HS 30) | comtrade | `30` 30 - Pharmaceutical products | accepted | match | pass | 1 |
| Real GDP Growth (with IMF Forecasts) | imf | `NGDP_RPCH` Real GDP growth | accepted | match | pass | 10 |

## Findings

- Pharmaceutical production: Eurostat NACE C21 index (2021=100) for DEU and EU27 and FRED NAICS 3254 index (2022=100, monthly SA) for USA all achieved 100.0% coverage and passed refetch.
- Demographics and health spending: World Bank population aged 65+ (EU27, JPN, USA, WLD) has 100.0% coverage; current health expenditure (% of GDP) has 100.0% coverage for EU27 and 93.3% for JPN and USA.
- Trade flows: UN Comtrade annual exports for iodine (HS 280120, kg) for CHL and JPN and pharmaceutical products (HS 30, USD) for CHE, DEU, and USA all achieved 100.0% coverage and passed refetch.
- Macroeconomic growth: IMF World Economic Outlook real GDP growth (including forecasts) for CHN, USA, and WLD achieved 100.0% coverage and passed refetch.

## Caveats

- Missingness: Current health expenditure (% of GDP) for JPN and USA has 93.3% coverage (1 year missing in the 2010-2024 window).
- Base year and frequency differences: FRED US pharmaceutical industrial production (IPG3254S) uses a 2022=100 base year (monthly seasonally adjusted) whereas Eurostat sts_inpr_a uses 2021=100 (annual).
- Statistical anomalies flagged: Unusual year-over-year changes were detected in DEU pharma production (2018, 2019), USA pharma IP (2020-04), EU27 health expenditure (2020, 2022, 2024), JPN health expenditure (2011, 2023), USA pharma exports (2021), CHN real GDP growth (2020-2023), and USA real GDP growth (2020).
- Refetch verification was not run for the two World Bank variables (wb_pop_65_plus, wb_health_exp_pct_gdp).

## Next steps

- Inspect the missing year in World Bank current health expenditure (% of GDP) for JPN and USA and decide whether to impute or carry forward.
- Aggregate or align monthly FRED IPG3254S to annual frequency and rebase index series if a common base year is required for modeling.
- Review the flagged statistical anomalies (such as 2020-2022 COVID-19 shocks and DEU 2018-2019 pharma production shifts) before finalizing model specifications.

## Method

A request parser agent turned the request into plan.json. One scout agent per variable searched its source's catalog and selected a series; selections were rejected unless every code and filter came from a real catalog result. Values were downloaded by deterministic code, never by the model. QA: (A) an AI identity check of each series against the request, (B) independent re-download of sample points, (C) a statistical anomaly screen. Series failing A or B were excluded. The panel was resampled with explicit aggregation rules (see the dictionary sheet).

Model usage: 28 calls, $0.1128 (estimated)
