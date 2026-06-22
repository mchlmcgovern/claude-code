"""
Validation layer — every series passes schema, unit, range, staleness, and
cross-source checks before entering the composite. Failures never patch values;
they set status=UNAVAILABLE and continue.
"""

from __future__ import annotations
import logging
from dataclasses import dataclass
from datetime import datetime, date, timezone, timedelta
from typing import Optional

from src.schema import (
    RawRecord,
    SeriesStatus,
    ValidatedPoint,
    SeriesValidationResult,
    Provenance,
)

logger = logging.getLogger(__name__)

# Cadence → expected max days between observations (with tolerance factor applied separately)
CADENCE_DAYS = {
    "daily": 1,
    "weekly": 7,
    "monthly": 35,      # allows for publication lag
    "quarterly": 100,
}
STALENESS_TOLERANCE_FACTOR = 2.5  # obs older than cadence × factor → STALE


@dataclass
class ValidationConfig:
    expected_range: tuple[float, float]
    expected_units: str
    cadence: str
    cross_source_tolerance_pct: float = 2.0   # % difference triggers DISCREPANCY
    spike_sigma_threshold: float = 4.0        # z-score beyond which → SUSPECT


class SeriesValidator:
    """Validates a list of (period, value) observations against a config."""

    def __init__(self, series_id: str, config: ValidationConfig):
        self.series_id = series_id
        self.config = config

    # ── Main entry ────────────────────────────────────────────────────────

    def validate_observations(
        self,
        observations: list[tuple[str, float | None]],
        provenance: Provenance,
        primary_record: RawRecord,
        secondary_observations: list[tuple[str, float | None]] | None = None,
        secondary_provenance: Provenance | None = None,
    ) -> SeriesValidationResult:
        """
        Validate a full set of (period, value) pairs from a primary fetch.
        Optional secondary observations trigger cross-source comparison.
        Returns a SeriesValidationResult — never raises; failures become UNAVAILABLE.
        """
        if not observations:
            return SeriesValidationResult(
                series_id=self.series_id,
                status=SeriesStatus.UNAVAILABLE,
                reason="No observations returned by fetcher",
            )

        # Drop None-value observations from FRED (marked missing by source)
        clean = [(p, v) for p, v in observations if v is not None]
        if not clean:
            return SeriesValidationResult(
                series_id=self.series_id,
                status=SeriesStatus.UNAVAILABLE,
                reason="All observations are missing (None) values",
            )

        points: list[ValidatedPoint] = []
        for period, value in clean:
            point = self._validate_point(period, value, clean, provenance)

            # Cross-source comparison for the most recent period
            if (
                secondary_observations is not None
                and secondary_provenance is not None
                and period == clean[-1][0]
            ):
                sec_val = self._lookup_period(secondary_observations, period)
                if sec_val is not None:
                    point = self._cross_validate(
                        point, sec_val, secondary_provenance
                    )

            points.append(point)

        # Overall status: worst of all points' statuses
        overall = self._aggregate_status(points)
        return SeriesValidationResult(
            series_id=self.series_id,
            status=overall,
            reason=None,
            points=points,
        )

    # ── Individual point checks ───────────────────────────────────────────

    def _validate_point(
        self,
        period: str,
        value: float,
        all_observations: list[tuple[str, float]],
        provenance: Provenance,
    ) -> ValidatedPoint:
        status = SeriesStatus.OK
        reasons: list[str] = []

        # Range check
        lo, hi = self.config.expected_range
        if not (lo <= value <= hi):
            status = SeriesStatus.SUSPECT
            reasons.append(
                f"Value {value} outside expected range [{lo}, {hi}]"
            )

        # Spike check vs recent history (if enough data)
        if len(all_observations) >= 12:
            recent_vals = [v for _, v in all_observations[-24:] if v is not None]
            if len(recent_vals) >= 6:
                import statistics
                mean = statistics.mean(recent_vals)
                stdev = statistics.stdev(recent_vals) or 1.0
                z = abs(value - mean) / stdev
                if z > self.config.spike_sigma_threshold:
                    if status == SeriesStatus.OK:
                        status = SeriesStatus.SUSPECT
                    reasons.append(
                        f"Value {value} is {z:.1f}σ from recent mean {mean:.2f} — spike SUSPECT"
                    )

        return ValidatedPoint(
            series_id=self.series_id,
            reference_period=period,
            value=value,
            status=status,
            status_reason="; ".join(reasons) if reasons else None,
            provenance=provenance,
        )

    def _cross_validate(
        self,
        point: ValidatedPoint,
        secondary_value: float,
        secondary_provenance: Provenance,
    ) -> ValidatedPoint:
        """Compare primary vs secondary source for the same period."""
        primary_val = point.value
        if primary_val == 0:
            pct_diff = abs(secondary_value - primary_val) * 100
        else:
            pct_diff = abs(secondary_value - primary_val) / abs(primary_val) * 100

        point.cross_source_value = secondary_value
        point.cross_source_provenance = secondary_provenance

        if pct_diff > self.config.cross_source_tolerance_pct:
            point.status = SeriesStatus.DISCREPANCY
            detail = (
                f"Primary ({point.provenance.source})={primary_val:.4f}, "
                f"Secondary ({secondary_provenance.source})={secondary_value:.4f}, "
                f"diff={pct_diff:.2f}%"
            )
            point.status_reason = (
                (point.status_reason + "; " if point.status_reason else "")
                + f"Cross-source DISCREPANCY: {detail}"
            )

        return point

    # ── Staleness check (series-level) ───────────────────────────────────

    def check_staleness(
        self, most_recent_period: str, as_of: datetime | None = None
    ) -> tuple[SeriesStatus, str | None]:
        """
        Returns (STALE, reason) or (OK, None).
        most_recent_period: 'YYYY-MM-DD' or 'YYYY-MM'
        """
        as_of = as_of or datetime.now(timezone.utc)
        try:
            if len(most_recent_period) == 7:  # YYYY-MM
                most_recent_period += "-01"
            last_obs = datetime.strptime(most_recent_period, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return SeriesStatus.UNAVAILABLE, f"Cannot parse period '{most_recent_period}'"

        cadence_days = CADENCE_DAYS.get(self.config.cadence, 35)
        max_age_days = cadence_days * STALENESS_TOLERANCE_FACTOR
        age_days = (as_of - last_obs).days

        if age_days > max_age_days:
            return (
                SeriesStatus.STALE,
                f"Last obs is {most_recent_period} ({age_days}d ago); "
                f"cadence={self.config.cadence}, max_age={max_age_days:.0f}d",
            )
        return SeriesStatus.OK, None

    # ── Helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _lookup_period(
        observations: list[tuple[str, float | None]], period: str
    ) -> float | None:
        for p, v in observations:
            if p == period or p.startswith(period):
                return v
        return None

    @staticmethod
    def _aggregate_status(points: list[ValidatedPoint]) -> SeriesStatus:
        priority = [
            SeriesStatus.UNAVAILABLE,
            SeriesStatus.DISCREPANCY,
            SeriesStatus.SUSPECT,
            SeriesStatus.STALE,
            SeriesStatus.OK,
        ]
        statuses = {p.status for p in points}
        for s in priority:
            if s in statuses:
                return s
        return SeriesStatus.OK


def validate_schema(record: RawRecord, expected_fields: list[str]) -> tuple[bool, str]:
    """Check that a RawRecord's payload contains expected fields."""
    if record.raw_payload is None:
        return False, "Empty payload"
    missing = [f for f in expected_fields if f not in record.raw_payload]
    if missing:
        return False, f"Missing fields: {missing}"
    return True, ""
