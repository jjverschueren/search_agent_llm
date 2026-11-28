import pytest
from openpyxl import load_workbook

from index_search import checks
from index_search.panel import build_panel, frequency_of, periods, resample, write_xlsx
from index_search.schemas import Observation


def monthly(year, values):
    return {f"{year}-{m:02d}": v for m, v in enumerate(values, start=1)}


def test_period_formats():
    assert frequency_of("2023") == "annual"
    assert frequency_of("2023-Q4") == "quarterly"
    assert frequency_of("2023-07") == "monthly"
    with pytest.raises(ValueError):
        frequency_of("23-7")
    assert periods(2020, 2020, "quarterly") == ["2020-Q1", "2020-Q2", "2020-Q3", "2020-Q4"]


def test_flows_sum_and_indices_average_to_quarters():
    series = monthly(2020, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
    summed, note = resample(series, "quarterly", "sum")
    assert summed == {"2020-Q1": 6, "2020-Q2": 15, "2020-Q3": 24, "2020-Q4": 33}
    assert "sum" in note
    averaged, _ = resample(series, "quarterly", "mean")
    assert averaged["2020-Q1"] == pytest.approx(2.0)
    last, _ = resample(series, "annual", "last")
    assert last == {"2020": 12}


def test_incomplete_periods_are_left_empty_not_biased():
    partial = monthly(2021, [5, 5])  # only Jan and Feb
    summed, _ = resample(partial, "quarterly", "sum")
    assert summed == {}
    annual, _ = resample({"2021-Q1": 1, "2021-Q2": 1, "2021-Q3": 1}, "annual", "sum")
    assert annual == {}


def test_annual_values_are_repeated_not_split_across_quarters():
    values, note = resample({"2020": 100.0}, "quarterly", "sum")
    assert values == {"2020-Q1": 100.0, "2020-Q2": 100.0, "2020-Q3": 100.0, "2020-Q4": 100.0}
    assert "not disaggregated" in note
    monthly_values, _ = resample({"2020-Q2": 7.0}, "monthly", "mean")
    assert monthly_values == {"2020-04": 7.0, "2020-05": 7.0, "2020-06": 7.0}


def test_build_panel_and_spreadsheet(tmp_path):
    data = {
        "trade": [
            Observation(period=str(y), geo=g, value=float(y), unit="kg")
            for g in ("CHL", "JPN")
            for y in (2019, 2020)
        ],
    }
    specs = [
        {
            "slug": "trade",
            "label": "Trade",
            "aggregation": "sum",
            "source": "comtrade",
            "code": "280120",
        }
    ]
    header, rows, dictionary = build_panel(specs, data, 2019, 2021, "annual")
    assert header == ["period", "trade__chl", "trade__jpn"]
    assert rows[0] == ["2019", 2019.0, 2019.0]
    assert rows[2] == ["2021", None, None]
    assert dictionary[0]["coverage_pct"] == pytest.approx(66.7)
    assert dictionary[0]["first"] == "2019" and dictionary[0]["last"] == "2020"
    path = tmp_path / "panel.xlsx"
    write_xlsx(
        path,
        [
            ("panel", header, rows),
            ("dictionary", list(dictionary[0]), [list(d.values()) for d in dictionary]),
        ],
    )
    book = load_workbook(path)
    assert book.sheetnames == ["panel", "dictionary"]
    assert book["panel"]["B2"].value == 2019


def series(values, geo="CHL"):
    return [
        Observation(period=str(2000 + i), geo=geo, value=v, unit="x") for i, v in enumerate(values)
    ]


def test_anomaly_screen_flags_jumps_flat_lines_and_missing_geos():
    calm = [100 + i for i in range(12)]
    jumpy = calm[:8] + [400] + calm[9:]
    assert checks.change_outliers(series(calm)) == []
    flags = checks.change_outliers(series(jumpy))
    assert flags and "2008" in flags[0]
    assert checks.flat_line(series([11.0] * 11 + [12.0])) is not None
    assert checks.flat_line(series(calm)) is None
    screened = checks.screen(series(calm), ["CHL", "PER"])
    assert any(flag.startswith("PER: warn: no data") for flag in screened)


def test_sig_round_is_scale_invariant():
    assert checks.sig_round(0.000135) == 0.000135
    assert checks.sig_round(123456) == 123000


def test_short_coverage_is_flagged():
    recent = [
        Observation(period=str(y), geo="DEU", value=1.0 + y, unit="x") for y in (2022, 2023, 2024)
    ]
    flags = checks.screen(recent, ["DEU"], 2015, 2024)
    assert flags == ["DEU: warn: data only for 2022-2024 (30% of the requested years)"]
    assert checks.screen(recent, ["DEU"], 2022, 2024) == []
