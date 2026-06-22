"""
Composite engine — produces Level, Momentum, Breadth from validated/transformed series.
Also computes rolling cross-correlations vs IP for empirical lead estimation.
Trade-policy overlay flag attaches to the composite when TPU z-score is elevated.
"""

from __future__ import annotations
import logging
import statistics
from dataclasses import dataclass
from typing import Optional

from src.schema import SeriesStatus

logger = logging.getLogger(__name__)

# TPU z-score at which we flag front-running risk
_TPU_ELEVATION_THRESHOLD = 1.5


@dataclass
class SeriesContribution:
    series_id: str
    tier: int
    weight: float
    latest_zscore: float | None
    momentum: float | None       # 3m change in z-score
    improving: bool | None       # True = improving (for breadth)
    status: SeriesStatus


@dataclass
class CompositeResult:
    """Three numbers + overlay, per the toolkit spec."""
    run_timestamp: str
    level: float | None          # weighted mean z-score of included series
    momentum: float | None       # weighted mean 3m-momentum of included series
    breadth: float | None        # % of included series with improving momentum
    trade_policy_flag: bool      # True = front-running risk elevated
    tpu_zscore: float | None
    n_series_total: int
    n_series_ok: int
    n_series_stale: int
    n_series_unavailable: int
    n_series_suspect: int
    contributions: list[SeriesContribution]
    data_health_line: str        # human-readable summary


def build_composite(
    series_data: dict[str, dict],
    registry: list[dict],
    tpu_zscore: float | None = None,
    run_timestamp: str = "",
) -> CompositeResult:
    """
    series_data: {series_id: {"observations": [(period, value)], "status": SeriesStatus, ...}}
    registry: list of dicts from series_registry.yaml
    """
    reg_map = {s["id"]: s for s in registry}

    contributions: list[SeriesContribution] = []
    n_ok = n_stale = n_unavail = n_suspect = 0

    for series_id, sdata in series_data.items():
        reg = reg_map.get(series_id, {})
        weight = reg.get("weight", 0.0)
        tier = reg.get("tier", 9)
        status = sdata.get("status", SeriesStatus.UNAVAILABLE)

        if status == SeriesStatus.OK:
            n_ok += 1
        elif status == SeriesStatus.STALE:
            n_stale += 1
        elif status == SeriesStatus.UNAVAILABLE:
            n_unavail += 1
        elif status in (SeriesStatus.SUSPECT, SeriesStatus.DISCREPANCY):
            n_suspect += 1

        # Only contribute to composite if weight > 0 and status is usable
        if weight == 0.0 or status == SeriesStatus.UNAVAILABLE:
            contributions.append(
                SeriesContribution(
                    series_id=series_id,
                    tier=tier,
                    weight=weight,
                    latest_zscore=None,
                    momentum=None,
                    improving=None,
                    status=status,
                )
            )
            continue

        obs = sdata.get("zscore_observations", [])
        mom = sdata.get("momentum_observations", [])

        latest_z = obs[-1][1] if obs else None
        latest_mom = mom[-1][1] if mom else None
        improving = (latest_mom > 0) if latest_mom is not None else None

        # Down-weight STALE/SUSPECT series (use 50% of declared weight)
        effective_weight = weight if status == SeriesStatus.OK else weight * 0.5

        # Trade-policy overlay: down-weight orders/inventory series when TPU elevated
        if tpu_zscore is not None and tpu_zscore > _TPU_ELEVATION_THRESHOLD:
            failure_mode = reg.get("failure_mode", "")
            if "pull-forward" in failure_mode or "front-running" in failure_mode:
                effective_weight *= 0.3
                logger.info(
                    "TPU elevated (z=%.2f): down-weighting '%s' to %.2fx",
                    tpu_zscore,
                    series_id,
                    effective_weight,
                )

        contributions.append(
            SeriesContribution(
                series_id=series_id,
                tier=tier,
                weight=effective_weight,
                latest_zscore=latest_z,
                momentum=latest_mom,
                improving=improving,
                status=status,
            )
        )

    # Compute weighted level, momentum, breadth from contributions with real data
    usable = [c for c in contributions if c.latest_zscore is not None and c.weight > 0]

    if not usable:
        level = momentum = breadth = None
    else:
        total_w = sum(c.weight for c in usable)
        level = sum(c.weight * c.latest_zscore for c in usable) / total_w if total_w else None

        usable_mom = [c for c in usable if c.momentum is not None]
        total_w_mom = sum(c.weight for c in usable_mom)
        momentum = (
            sum(c.weight * c.momentum for c in usable_mom) / total_w_mom
            if total_w_mom else None
        )

        improving_count = sum(1 for c in usable if c.improving is True)
        breadth = (improving_count / len(usable) * 100.0) if usable else None

    trade_flag = (
        tpu_zscore is not None and tpu_zscore > _TPU_ELEVATION_THRESHOLD
    )
    n_total = len(series_data)
    health = (
        f"{n_ok}/{n_total} series OK | {n_stale} STALE | {n_suspect} SUSPECT/DISCREPANCY | {n_unavail} UNAVAILABLE"
    )

    return CompositeResult(
        run_timestamp=run_timestamp,
        level=level,
        momentum=momentum,
        breadth=breadth,
        trade_policy_flag=trade_flag,
        tpu_zscore=tpu_zscore,
        n_series_total=n_total,
        n_series_ok=n_ok,
        n_series_stale=n_stale,
        n_series_unavailable=n_unavail,
        n_series_suspect=n_suspect,
        contributions=contributions,
        data_health_line=health,
    )


def compute_lead_correlation(
    indicator_obs: list[tuple[str, float]],
    ip_obs: list[tuple[str, float]],
    max_lead_months: int = 12,
) -> dict[int, float]:
    """
    Compute rolling cross-correlation of indicator vs IP at lag 0..max_lead_months.
    Returns {lag_months: correlation}. Empty dict if insufficient data.
    """
    ip_map = {p: v for p, v in ip_obs}
    corr_by_lag: dict[int, float] = {}

    for lag in range(0, max_lead_months + 1):
        pairs = []
        for period, ind_val in indicator_obs:
            shifted = _shift_period(period, lag)
            ip_val = ip_map.get(shifted)
            if ip_val is not None:
                pairs.append((ind_val, ip_val))
        if len(pairs) < 12:
            continue
        ind_vals = [p[0] for p in pairs]
        ip_vals = [p[1] for p in pairs]
        corr = _pearson(ind_vals, ip_vals)
        if corr is not None:
            corr_by_lag[lag] = corr

    return corr_by_lag


def _shift_period(period: str, months: int) -> str:
    if len(period) >= 7:
        year = int(period[:4])
        month = int(period[5:7])
        total = year * 12 + (month - 1) + months
        return f"{total // 12:04d}-{total % 12 + 1:02d}"
    return period


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den_x = sum((x - mx) ** 2 for x in xs) ** 0.5
    den_y = sum((y - my) ** 2 for y in ys) ** 0.5
    if den_x == 0 or den_y == 0:
        return None
    return num / (den_x * den_y)
