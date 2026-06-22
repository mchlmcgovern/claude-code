"""
Transform pipeline — z-score, momentum, frequency alignment, computed series.
All transforms read from validated observations and write to a new list.
No fabrication: if insufficient data, returns empty list and logs.
"""

from __future__ import annotations
import logging
import statistics
from typing import Optional

logger = logging.getLogger(__name__)

# Minimum observations needed for a meaningful z-score
_MIN_ZSCORE_OBS = 12


def zscore_10y(
    observations: list[tuple[str, float]], window_months: int = 120
) -> list[tuple[str, float]]:
    """
    Convert values to z-scores over a trailing window (default 10y = 120m).
    Uses rolling mean/stdev computed from available history up to window_months.
    Returns fewer points than input when history is insufficient for the first window_months obs.
    """
    if len(observations) < _MIN_ZSCORE_OBS:
        logger.warning(
            "zscore_10y: insufficient observations (%d < %d); returning empty",
            len(observations),
            _MIN_ZSCORE_OBS,
        )
        return []

    result = []
    for i, (period, value) in enumerate(observations):
        start = max(0, i - window_months + 1)
        window_vals = [v for _, v in observations[start : i + 1]]
        if len(window_vals) < _MIN_ZSCORE_OBS:
            continue  # skip until we have enough history
        mean = statistics.mean(window_vals)
        stdev = statistics.pstdev(window_vals) or 1e-9
        result.append((period, (value - mean) / stdev))

    return result


def momentum_3m(observations: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """
    3-month change (second derivative of z-score in the toolkit's language).
    Drops the first 3 observations for which there is no prior.
    """
    if len(observations) < 4:
        logger.warning("momentum_3m: insufficient observations (%d); returning empty", len(observations))
        return []

    result = []
    for i in range(3, len(observations)):
        period = observations[i][0]
        delta = observations[i][1] - observations[i - 3][1]
        result.append((period, delta))
    return result


def monthly_mean(
    observations: list[tuple[str, float]]
) -> list[tuple[str, float]]:
    """
    Aggregate daily/weekly series to monthly means.
    Expects period format YYYY-MM-DD; groups to YYYY-MM.
    """
    from collections import defaultdict
    buckets: dict[str, list[float]] = defaultdict(list)
    for period, value in observations:
        month_key = period[:7]  # YYYY-MM
        buckets[month_key].append(value)

    return [
        (month, statistics.mean(vals))
        for month, vals in sorted(buckets.items())
    ]


def yoy_pct(observations: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """
    Year-over-year % change. Requires at least 13 obs (12m lookback + 1).
    Drops first 12 observations. Returns empty if insufficient.
    """
    if len(observations) < 13:
        return []
    result = []
    # Build a lookup by period prefix for 12m prior
    period_map = {p: v for p, v in observations}
    for i in range(12, len(observations)):
        curr_period, curr_val = observations[i]
        prior_period = _shift_period_months(curr_period, -12)
        prior_val = period_map.get(prior_period)
        if prior_val is None or prior_val == 0:
            continue
        result.append((curr_period, (curr_val - prior_val) / abs(prior_val) * 100.0))
    return result


def mom_pct(observations: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Month-over-month % change."""
    if len(observations) < 2:
        return []
    result = []
    for i in range(1, len(observations)):
        curr_period, curr_val = observations[i]
        _, prior_val = observations[i - 1]
        if prior_val == 0:
            continue
        result.append((curr_period, (curr_val - prior_val) / abs(prior_val) * 100.0))
    return result


def invert(observations: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Negate values (for inverted indicators like ISM Customers' Inventories)."""
    return [(p, -v) for p, v in observations]


def compute_spread(
    series_a: list[tuple[str, float]],
    series_b: list[tuple[str, float]],
) -> list[tuple[str, float]]:
    """
    Compute A − B aligned on period. Only produces a value where both series have data.
    Never interpolates or fills missing periods.
    """
    map_b = {p: v for p, v in series_b}
    result = []
    for period, val_a in series_a:
        val_b = map_b.get(period)
        if val_b is None:
            continue
        result.append((period, val_a - val_b))
    return result


def compute_ratio(
    numerator: list[tuple[str, float]],
    denominator: list[tuple[str, float]],
) -> list[tuple[str, float]]:
    """
    Compute numerator / denominator aligned on period.
    Skips periods where denominator is zero or missing.
    """
    map_denom = {p: v for p, v in denominator}
    result = []
    for period, num in numerator:
        denom = map_denom.get(period)
        if denom is None or denom == 0.0:
            continue
        result.append((period, num / denom))
    return result


def apply_pipeline(
    observations: list[tuple[str, float]],
    pipeline: list[str],
) -> list[tuple[str, float]]:
    """
    Apply a named transform pipeline (from series_registry 'transform' field).
    Stops and returns [] if any step yields empty (with a warning).
    """
    current = observations
    for step in pipeline:
        fn = _TRANSFORM_MAP.get(step)
        if fn is None:
            logger.error("Unknown transform '%s' — skipping pipeline from here", step)
            return []
        current = fn(current)
        if not current:
            logger.warning("Transform '%s' produced empty result; stopping pipeline", step)
            return []
    return current


def _shift_period_months(period: str, delta_months: int) -> str:
    """Shift a YYYY-MM or YYYY-MM-DD period by delta_months."""
    if len(period) >= 7:
        year = int(period[:4])
        month = int(period[5:7])
    else:
        return period
    total = year * 12 + (month - 1) + delta_months
    new_year = total // 12
    new_month = total % 12 + 1
    if len(period) == 7:
        return f"{new_year:04d}-{new_month:02d}"
    return f"{new_year:04d}-{new_month:02d}{period[7:]}"


_TRANSFORM_MAP = {
    "zscore_10y": zscore_10y,
    "zscore_5y": lambda obs: zscore_10y(obs, window_months=60),
    "momentum_3m": momentum_3m,
    "monthly_mean": monthly_mean,
    "yoy_pct": yoy_pct,
    "mom_pct": mom_pct,
    "invert": invert,
}
