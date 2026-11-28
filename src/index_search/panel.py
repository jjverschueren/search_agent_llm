"""Deterministic formatter: tidy observations -> one wide panel at the target frequency.

Frequency rules (the part that silently corrupts panels when done wrong):
* Higher -> lower (monthly -> quarterly/annual): aggregate with the variable's
  rule: sum for flows (trade, production volumes), mean for rates and indices,
  last for stocks.
* Lower -> higher (annual -> quarterly/monthly): the annual value is repeated in
  every period of its year. An annual flow is NOT split across quarters; that
  needs disaggregation information the panel does not have. Columns filled this
  way are labelled in the dictionary.
* Partial periods are not aggregated: a quarter needs all 3 months and a year
  all 12 months (or 4 quarters), otherwise the cell is left empty.
"""

import csv
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from index_search.schemas import FREQUENCY_RANK, Observation

PERIODS_PER_YEAR = FREQUENCY_RANK


def frequency_of(period: str) -> str:
    if re.fullmatch(r"\d{4}", period):
        return "annual"
    if re.fullmatch(r"\d{4}-Q[1-4]", period):
        return "quarterly"
    if re.fullmatch(r"\d{4}-\d{2}", period):
        return "monthly"
    raise ValueError(f"Unrecognized period {period!r}")


def periods(start_year: int, end_year: int, frequency: str) -> list[str]:
    output = []
    for year in range(start_year, end_year + 1):
        if frequency == "annual":
            output.append(str(year))
        elif frequency == "quarterly":
            output.extend(f"{year}-Q{q}" for q in range(1, 5))
        else:
            output.extend(f"{year}-{m:02d}" for m in range(1, 13))
    return output


def parent_period(period: str, target: str) -> str:
    """The target-frequency period containing a finer period."""
    year = period[:4]
    if target == "annual":
        return year
    if target == "quarterly":
        if "-Q" in period:
            return period
        return f"{year}-Q{(int(period[5:7]) - 1) // 3 + 1}"
    return period


def resample(series: dict[str, float], target: str, rule: str) -> tuple[dict[str, float], str]:
    """Return values keyed by target period plus a note on what was done."""
    if not series:
        return {}, "no data"
    native = frequency_of(next(iter(series)))
    if native == target:
        return dict(series), "native frequency"
    if PERIODS_PER_YEAR[native] > PERIODS_PER_YEAR[target]:
        needed = PERIODS_PER_YEAR[native] // PERIODS_PER_YEAR[target]
        groups: dict[str, list[tuple[str, float]]] = defaultdict(list)
        for period, value in series.items():
            groups[parent_period(period, target)].append((period, value))
        output = {}
        for parent, items in groups.items():
            if len(items) < needed:
                continue  # incomplete period: leave empty rather than bias it
            items.sort()
            values = [value for _, value in items]
            if rule == "sum":
                output[parent] = sum(values)
            elif rule == "last":
                output[parent] = values[-1]
            else:
                output[parent] = sum(values) / len(values)
        return output, f"{native} to {target} by {rule}"
    # Lower to higher frequency: repeat each annual (or quarterly) value.
    output = {}
    for period, value in series.items():
        for child in periods(int(period[:4]), int(period[:4]), target):
            if native == "quarterly" and parent_period(child, "quarterly") != period:
                continue
            output[child] = value
    return output, f"{native} value repeated across {target} periods (not disaggregated)"


def column_name(slug: str, geo: str) -> str:
    return f"{slug}__{geo.lower()}"


def build_panel(
    variables: list[dict[str, Any]],
    data: dict[str, list[Observation]],
    start_year: int,
    end_year: int,
    frequency: str,
) -> tuple[list[str], list[list[Any]], list[dict[str, Any]]]:
    """Return (header, rows, dictionary). `variables` carry slug/label/aggregation/source/code."""
    index = periods(start_year, end_year, frequency)
    columns: dict[str, dict[str, float]] = {}
    dictionary: list[dict[str, Any]] = []
    for variable in variables:
        observations = data.get(variable["slug"], [])
        geos = sorted({o.geo for o in observations})
        for geo in geos:
            series = {o.period: o.value for o in observations if o.geo == geo}
            values, note = resample(series, frequency, variable["aggregation"])
            name = column_name(variable["slug"], geo)
            columns[name] = values
            filled = sum(period in values for period in index)
            unit = next((o.unit for o in observations if o.geo == geo), "")
            dictionary.append(
                {
                    "column": name,
                    "label": variable["label"],
                    "geo": geo,
                    "unit": unit,
                    "source": variable["source"],
                    "code": variable["code"],
                    "aggregation": variable["aggregation"],
                    "transformation": note,
                    "coverage_pct": round(100 * filled / len(index), 1) if index else 0.0,
                    "first": next((p for p in index if p in values), ""),
                    "last": next((p for p in reversed(index) if p in values), ""),
                    "qa": variable.get("qa", ""),
                }
            )
    header = ["period", *columns]
    rows = [[period, *(columns[name].get(period) for name in columns)] for period in index]
    return header, rows, dictionary


def write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for row in rows:
            writer.writerow(["" if value is None else value for value in row])


def write_xlsx(path: Path, sheets: list[tuple[str, list[str], list[list[Any]]]]) -> None:
    workbook = Workbook()
    first = True
    for title, header, rows in sheets:
        sheet = workbook.active if first else workbook.create_sheet()
        first = False
        assert sheet is not None
        sheet.title = title[:31]
        sheet.append(header)
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2557D6")
        for row in rows:
            sheet.append(row)
        sheet.freeze_panes = "B2"
        for position, name in enumerate(header, start=1):
            width = max(len(str(name)), *(len(str(r[position - 1] or "")) for r in rows[:200]), 8)
            sheet.column_dimensions[get_column_letter(position)].width = min(width + 2, 60)
    workbook.save(path)
