"""
Validation layer tests — written FIRST per the build brief.
Tests use synthetic data; no network calls.
"""

import pytest
from datetime import datetime, date, timezone, timedelta

from src.schema import (
    RawRecord,
    Provenance,
    SeriesStatus,
    ValidatedPoint,
)
from src.validation.validator import (
    SeriesValidator,
    ValidationConfig,
    validate_schema,
    STALENESS_TOLERANCE_FACTOR,
    CADENCE_DAYS,
)


# ── Fixtures ─────────────────────────────────────────────────────────────────

def make_provenance(source="fred", source_id="INDPRO", units="index") -> Provenance:
    return Provenance(
        source=source,
        source_id=source_id,
        retrieval_timestamp_utc=datetime(2024, 6, 1, tzinfo=timezone.utc),
        release_date=date(2024, 6, 14),
        reference_period="2024-05",
        units=units,
        transform_applied=[],
        raw_value=100.0,
    )


_SENTINEL = object()


def make_record(series_id="test_series", payload=_SENTINEL) -> RawRecord:
    return RawRecord(
        series_id=series_id,
        provenance=make_provenance(),
        raw_payload={"observations": []} if payload is _SENTINEL else payload,
        fetch_params={"series_id": "INDPRO"},
    )


def make_validator(
    lo=80.0,
    hi=120.0,
    units="index",
    cadence="monthly",
    cross_tol=2.0,
    spike_sigma=4.0,
) -> SeriesValidator:
    config = ValidationConfig(
        expected_range=(lo, hi),
        expected_units=units,
        cadence=cadence,
        cross_source_tolerance_pct=cross_tol,
        spike_sigma_threshold=spike_sigma,
    )
    return SeriesValidator("test_series", config)


def make_observations(n=24, base=100.0, step=0.1) -> list[tuple[str, float]]:
    obs = []
    for i in range(n):
        month = (i % 12) + 1
        year = 2022 + i // 12
        obs.append((f"{year:04d}-{month:02d}", base + i * step))
    return obs


# ── Schema validation ─────────────────────────────────────────────────────────

class TestValidateSchema:
    def test_ok_when_all_fields_present(self):
        record = make_record(payload={"observations": [], "count": 0})
        ok, msg = validate_schema(record, ["observations"])
        assert ok
        assert msg == ""

    def test_fail_when_field_missing(self):
        record = make_record(payload={"count": 0})
        ok, msg = validate_schema(record, ["observations"])
        assert not ok
        assert "observations" in msg

    def test_fail_on_empty_payload(self):
        record = make_record(payload=None)
        ok, msg = validate_schema(record, ["observations"])
        assert not ok

    def test_multiple_missing_fields_listed(self):
        record = make_record(payload={})
        ok, msg = validate_schema(record, ["observations", "count", "units"])
        assert not ok
        for field in ["observations", "count", "units"]:
            assert field in msg


# ── Range validation ──────────────────────────────────────────────────────────

class TestRangeValidation:
    def test_in_range_is_ok(self):
        v = make_validator(lo=90.0, hi=110.0)
        record = make_record()
        result = v.validate_observations(
            [("2024-05", 100.0)], make_provenance(), record
        )
        assert result.status == SeriesStatus.OK
        assert result.points[0].status == SeriesStatus.OK

    def test_below_range_is_suspect(self):
        v = make_validator(lo=90.0, hi=110.0)
        record = make_record()
        result = v.validate_observations(
            [("2024-05", 50.0)], make_provenance(), record
        )
        assert result.status == SeriesStatus.SUSPECT
        assert result.points[0].status == SeriesStatus.SUSPECT

    def test_above_range_is_suspect(self):
        v = make_validator(lo=90.0, hi=110.0)
        record = make_record()
        result = v.validate_observations(
            [("2024-05", 200.0)], make_provenance(), record
        )
        assert result.status == SeriesStatus.SUSPECT

    def test_boundary_values_are_ok(self):
        v = make_validator(lo=90.0, hi=110.0)
        record = make_record()
        for val in [90.0, 110.0]:
            result = v.validate_observations(
                [(f"2024-0{i}", val) for i, val in enumerate([val], 1)],
                make_provenance(),
                record,
            )
            assert result.points[0].status == SeriesStatus.OK


# ── Missing value handling ────────────────────────────────────────────────────

class TestMissingValues:
    def test_none_observations_produce_unavailable(self):
        v = make_validator()
        record = make_record()
        result = v.validate_observations(
            [("2024-05", None)], make_provenance(), record
        )
        assert result.status == SeriesStatus.UNAVAILABLE

    def test_empty_observations_produce_unavailable(self):
        v = make_validator()
        record = make_record()
        result = v.validate_observations([], make_provenance(), record)
        assert result.status == SeriesStatus.UNAVAILABLE

    def test_mixed_none_and_valid_only_validates_non_none(self):
        v = make_validator(lo=90.0, hi=110.0)
        record = make_record()
        obs = [("2024-04", None), ("2024-05", 100.0)]
        result = v.validate_observations(obs, make_provenance(), record)
        assert result.status == SeriesStatus.OK
        assert len(result.points) == 1
        assert result.points[0].value == 100.0

    def test_no_fabrication_none_not_interpolated(self):
        """None values must remain absent — they must not appear as 0.0 or any estimate."""
        v = make_validator(lo=90.0, hi=110.0)
        record = make_record()
        obs = [("2024-04", None), ("2024-05", None), ("2024-06", None)]
        result = v.validate_observations(obs, make_provenance(), record)
        assert result.status == SeriesStatus.UNAVAILABLE
        assert len(result.points) == 0  # no fabricated points


# ── Spike detection ───────────────────────────────────────────────────────────

class TestSpikeDetection:
    def test_spike_flagged_as_suspect(self):
        v = make_validator(lo=80.0, hi=120.0, spike_sigma=3.0)
        record = make_record()
        # 23 normal observations around 100, then a massive spike
        obs = make_observations(n=23, base=100.0, step=0.0)  # all 100.0
        obs.append(("2025-12", 200.0))  # way off
        prov = make_provenance()
        result = v.validate_observations(obs, prov, record)
        spike_point = result.points[-1]
        assert spike_point.status == SeriesStatus.SUSPECT
        assert "SUSPECT" in (spike_point.status_reason or "")

    def test_normal_variation_not_flagged(self):
        v = make_validator(lo=80.0, hi=120.0, spike_sigma=4.0)
        record = make_record()
        # Small normal variation
        obs = [(f"2022-{i+1:02d}", 100.0 + i * 0.1) for i in range(24)]
        result = v.validate_observations(obs, make_provenance(), record)
        for point in result.points:
            assert point.status == SeriesStatus.OK

    def test_insufficient_history_skips_spike_check(self):
        v = make_validator(lo=80.0, hi=120.0, spike_sigma=1.0)  # very strict
        record = make_record()
        obs = [("2024-05", 101.0)]  # only 1 obs — no history for spike check
        result = v.validate_observations(obs, make_provenance(), record)
        # Should be OK (range check passes; spike check skipped due to insufficient data)
        assert result.points[0].status == SeriesStatus.OK


# ── Cross-source validation ───────────────────────────────────────────────────

class TestCrossSourceValidation:
    def test_matching_sources_ok(self):
        v = make_validator(lo=90.0, hi=110.0, cross_tol=2.0)
        record = make_record()
        primary_obs = [("2024-05", 100.0)]
        secondary_obs = [("2024-05", 100.5)]  # within 2%
        result = v.validate_observations(
            primary_obs,
            make_provenance("fred", "INDPRO"),
            record,
            secondary_obs,
            make_provenance("bloomberg", "IP Index"),
        )
        assert result.points[0].status == SeriesStatus.OK
        assert result.points[0].cross_source_value == 100.5

    def test_discrepant_sources_flagged(self):
        v = make_validator(lo=90.0, hi=110.0, cross_tol=2.0)
        record = make_record()
        primary_obs = [("2024-05", 100.0)]
        secondary_obs = [("2024-05", 95.0)]  # 5% diff — exceeds 2% tolerance
        result = v.validate_observations(
            primary_obs,
            make_provenance("fred", "INDPRO"),
            record,
            secondary_obs,
            make_provenance("bloomberg", "IP Index"),
        )
        assert result.points[0].status == SeriesStatus.DISCREPANCY
        assert result.points[0].cross_source_value == 95.0
        assert "DISCREPANCY" in (result.points[0].status_reason or "")

    def test_no_fabrication_when_secondary_missing_period(self):
        """If secondary has no data for the period, cross-check is skipped — value is not estimated."""
        v = make_validator(lo=90.0, hi=110.0, cross_tol=2.0)
        record = make_record()
        primary_obs = [("2024-05", 100.0)]
        secondary_obs = [("2024-04", 99.0)]  # different period
        result = v.validate_observations(
            primary_obs,
            make_provenance("fred", "INDPRO"),
            record,
            secondary_obs,
            make_provenance("bloomberg", "IP Index"),
        )
        # No cross-source comparison possible — should be OK, not DISCREPANCY
        assert result.points[0].status == SeriesStatus.OK
        assert result.points[0].cross_source_value is None


# ── Staleness checks ──────────────────────────────────────────────────────────

class TestStalenessChecks:
    def test_recent_obs_is_not_stale(self):
        v = make_validator(cadence="monthly")
        as_of = datetime(2024, 6, 15, tzinfo=timezone.utc)
        status, reason = v.check_staleness("2024-05", as_of=as_of)
        assert status == SeriesStatus.OK
        assert reason is None

    def test_stale_obs_detected(self):
        v = make_validator(cadence="monthly")
        # Monthly cadence → CADENCE_DAYS["monthly"] = 35; tolerance factor = 2.5 → max 87.5 days
        # 200 days ago is definitely stale
        as_of = datetime(2024, 6, 15, tzinfo=timezone.utc)
        status, reason = v.check_staleness("2023-12", as_of=as_of)
        assert status == SeriesStatus.STALE
        assert reason is not None
        assert "STALE" not in reason or "cadence" in reason  # reason is informative

    def test_daily_series_staleness(self):
        v = make_validator(cadence="daily")
        as_of = datetime(2024, 6, 15, tzinfo=timezone.utc)
        # 10 days ago exceeds daily tolerance (1 * 2.5 = 2.5 days)
        status, reason = v.check_staleness("2024-06-05", as_of=as_of)
        assert status == SeriesStatus.STALE

    def test_quarterly_series_not_stale_within_window(self):
        v = make_validator(cadence="quarterly")
        # Quarterly = 100 days × 2.5 = 250 days max
        as_of = datetime(2024, 9, 1, tzinfo=timezone.utc)
        status, reason = v.check_staleness("2024-04", as_of=as_of)
        assert status == SeriesStatus.OK

    def test_unparseable_period_gives_unavailable(self):
        v = make_validator(cadence="monthly")
        status, reason = v.check_staleness("not-a-date")
        assert status == SeriesStatus.UNAVAILABLE


# ── Status aggregation ────────────────────────────────────────────────────────

class TestStatusAggregation:
    def test_all_ok_points_give_ok_result(self):
        v = make_validator(lo=90.0, hi=110.0)
        obs = [(f"2024-{i+1:02d}", 100.0) for i in range(6)]
        result = v.validate_observations(obs, make_provenance(), make_record())
        assert result.status == SeriesStatus.OK

    def test_one_suspect_point_escalates_result(self):
        v = make_validator(lo=90.0, hi=110.0)
        obs = [(f"2024-{i+1:02d}", 100.0) for i in range(5)]
        obs.append(("2024-06", 200.0))  # out of range → SUSPECT
        result = v.validate_observations(obs, make_provenance(), make_record())
        assert result.status == SeriesStatus.SUSPECT

    def test_unavailable_beats_suspect(self):
        """UNAVAILABLE has highest priority in aggregation."""
        v = make_validator(lo=90.0, hi=110.0)
        result = v.validate_observations([], make_provenance(), make_record())
        assert result.status == SeriesStatus.UNAVAILABLE


# ── Provenance completeness ───────────────────────────────────────────────────

class TestProvenanceCompleteness:
    def test_validated_point_carries_full_provenance(self):
        v = make_validator(lo=90.0, hi=110.0)
        prov = make_provenance(source="fred", source_id="INDPRO", units="index_2017_100")
        result = v.validate_observations([("2024-05", 103.5)], prov, make_record())
        assert result.status == SeriesStatus.OK
        point = result.points[0]
        assert point.provenance.source == "fred"
        assert point.provenance.source_id == "INDPRO"
        assert point.provenance.units == "index_2017_100"
        assert point.provenance.retrieval_timestamp_utc is not None

    def test_raw_value_preserved_in_provenance(self):
        v = make_validator(lo=90.0, hi=110.0)
        prov = make_provenance()
        prov.raw_value = [{"date": "2024-05-01", "value": "103.5"}]
        result = v.validate_observations([("2024-05", 103.5)], prov, make_record())
        assert result.points[0].provenance.raw_value is not None
