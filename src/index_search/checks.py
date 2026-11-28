"""Deterministic QA (no AI): anomaly screening on downloaded series.

These are screening heuristics, not statistical tests: they surface values for a
human to look at. Economic data is fat-tailed (2008, 2020), so a few flags per
long series are normal.
"""

import math
import statistics
from collections import defaultdict

from index_search.schemas import Observation

Z_WARN = 3.5  # Iglewicz & Hoaglin's cut-off for the modified z-score
Z_HIGH = 6.0
FLAT_SHARE = 0.80
FLAT_MIN_POINTS = 10
MIN_POINTS_FOR_Z = 8
# A change must also be material: at least 5% of the series' typical level.
MATERIALITY = 0.05


def sig_round(value: float, digits: int = 3) -> float:
    """Scale-invariant rounding: 0.000135 stays distinct from 0.000136's neighbours."""
    if value == 0 or not math.isfinite(value):
        return value
    return round(value, digits - 1 - int(math.floor(math.log10(abs(value)))))


def by_geo(observations: list[Observation]) -> dict[str, list[Observation]]:
    groups: dict[str, list[Observation]] = defaultdict(list)
    for item in observations:
        groups[item.geo].append(item)
    for items in groups.values():
        items.sort(key=lambda o: o.period)
    return dict(groups)


def change_outliers(series: list[Observation]) -> list[str]:
    """Flag period-on-period changes far outside the series' own distribution.

    Uses a robust (modified) z-score: median and median absolute deviation. A plain
    z-score lets one spike inflate the standard deviation and hide itself (masking).
    Smooth series (population) have a tiny MAD, so a flag also needs a material move.
    """
    if len(series) < MIN_POINTS_FOR_Z:
        return []
    changes = [
        (current.period, current.value - previous.value)
        for previous, current in zip(series, series[1:], strict=False)
    ]
    values = [change for _, change in changes]
    center = statistics.median(values)
    deviations = [abs(v - center) for v in values]
    scale = 1.4826 * statistics.median(deviations)
    if scale == 0:  # most changes identical: fall back to the mean absolute deviation
        scale = 1.2533 * statistics.fmean(deviations)
    if scale == 0:
        return []
    typical = statistics.median(abs(o.value) for o in series)
    flags = []
    for period, change in changes:
        z = (change - center) / scale
        material = abs(change - center) >= MATERIALITY * typical
        if abs(z) >= Z_WARN and material:
            level = "high" if abs(z) >= Z_HIGH else "warn"
            flags.append(f"{level}: unusual change at {period} (robust z={z:+.1f})")
    return flags


def flat_line(series: list[Observation]) -> str | None:
    if len(series) < FLAT_MIN_POINTS:
        return None
    buckets: dict[float, int] = defaultdict(int)
    for item in series:
        buckets[sig_round(item.value)] += 1
    share = max(buckets.values()) / len(series)
    if share >= FLAT_SHARE:
        return f"warn: {share:.0%} of values are identical (possible stale or filled series)"
    return None


MIN_COVERAGE = 0.6


def short_coverage(series: list[Observation], start_year: int, end_year: int) -> str | None:
    """A series that covers only part of the requested window (e.g. a 2022 methodology break)."""
    wanted = end_year - start_year + 1
    years = {int(o.period[:4]) for o in series if start_year <= int(o.period[:4]) <= end_year}
    if not years or wanted <= 0 or len(years) / wanted >= MIN_COVERAGE:
        return None
    return f"warn: data only for {min(years)}-{max(years)} ({len(years) / wanted:.0%} of the requested years)"


def screen(
    observations: list[Observation],
    expected_geos: list[str],
    start_year: int | None = None,
    end_year: int | None = None,
) -> list[str]:
    """All anomaly flags for one variable, prefixed by geography."""
    flags: list[str] = []
    groups = by_geo(observations)
    if start_year is not None and end_year is not None:
        for geo, series in groups.items():
            partial = short_coverage(series, start_year, end_year)
            if partial:
                flags.append(f"{geo}: {partial}")
    for geo in expected_geos:
        if geo not in groups:
            flags.append(f"{geo}: warn: no data returned for this geography")
    for geo, series in groups.items():
        for flag in change_outliers(series):
            flags.append(f"{geo}: {flag}")
        flat = flat_line(series)
        if flat:
            flags.append(f"{geo}: {flat}")
        periods = [o.period for o in series]
        if len(periods) != len(set(periods)):
            flags.append(f"{geo}: high: duplicate periods")
    return flags
