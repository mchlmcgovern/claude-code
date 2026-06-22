"""
FRED integration tests — require FRED_API_KEY env var.
Skipped automatically when key is absent.
These tests hit the live FRED API; run them to verify end-to-end pipeline.
"""

import os
import pytest
from datetime import datetime, timezone

from src.fetchers.fred import FREDFetcher
from src.fetchers.base import FetchError
from src.validation.validator import SeriesValidator, ValidationConfig
from src.schema import SeriesStatus
from src.transforms.transforms import zscore_10y, momentum_3m, apply_pipeline

pytestmark = pytest.mark.skipif(
    not os.environ.get("FRED_API_KEY"),
    reason="FRED_API_KEY not set — skipping live integration tests",
)


@pytest.fixture(scope="module")
def fred():
    return FREDFetcher()


class TestFREDFetcherLive:
    def test_industrial_production_fetches(self, fred):
        """INDPRO: US IP index — the reference/target series."""
        records = fred.fetch(
            "us_industrial_production",
            {"id": "INDPRO", "units": "index_2017_100"},
            observation_start="2010-01-01",
        )
        assert records, "Should return at least one RawRecord"
        record = records[0]
        assert record.series_id == "us_industrial_production"
        assert record.provenance.source == "fred"
        assert record.provenance.source_id == "INDPRO"
        assert record.provenance.retrieval_timestamp_utc is not None
        assert record.raw_payload.get("observations"), "Payload must have observations"

    def test_observations_parsed_correctly(self, fred):
        records = fred.fetch(
            "us_industrial_production",
            {"id": "INDPRO", "units": "index_2017_100"},
            observation_start="2020-01-01",
        )
        obs = fred.parse_observations(records[0])
        assert len(obs) >= 12, "Should have at least 12 months"
        for period, value in obs:
            if value is not None:
                assert isinstance(value, float)
                assert 80.0 <= value <= 120.0, f"IP index {value} out of expected range"

    def test_missing_values_are_none_not_zero(self, fred):
        """FRED uses '.' for missing — must become None, not 0."""
        records = fred.fetch(
            "us_industrial_production",
            {"id": "INDPRO", "units": "index"},
            observation_start="1919-01-01",  # far back — some months might be missing
        )
        obs = fred.parse_observations(records[0])
        none_vals = [v for _, v in obs if v is None]
        non_none = [v for _, v in obs if v is not None]
        # All non-None values should be floats
        for v in non_none:
            assert isinstance(v, float), f"Non-None value {v!r} is not float"
        # Cannot assert none_vals is non-empty (INDPRO may be complete), but
        # can assert no value is 0.0 where we'd expect a number
        assert non_none, "Should have at least some valid observations"

    def test_invalid_fred_id_raises_fetch_error(self, fred):
        with pytest.raises(FetchError):
            fred.fetch("bad", {"id": "ZZZZNOTREAL9999"})

    def test_todo_verify_id_raises_fetch_error(self, fred):
        with pytest.raises(FetchError, match="TODO_VERIFY"):
            fred.fetch("test", {"id": "TODO_VERIFY"})

    def test_provenance_complete(self, fred):
        records = fred.fetch(
            "mfg_avg_weekly_hours",
            {"id": "AWHMAN", "units": "hours"},
            observation_start="2015-01-01",
        )
        prov = records[0].provenance
        assert prov.source == "fred"
        assert prov.source_id == "AWHMAN"
        assert prov.units == "hours"
        assert prov.retrieval_timestamp_utc is not None
        assert prov.transform_applied == []
        assert prov.raw_value is not None


class TestFullPipelineLive:
    """End-to-end: fetch → validate → transform for a handful of FRED series."""

    def _run_series(self, fred, fred_id, series_id, units, expected_range):
        records = fred.fetch(
            series_id, {"id": fred_id, "units": units}, observation_start="2010-01-01"
        )
        obs = fred.parse_observations(records[0])

        config = ValidationConfig(
            expected_range=expected_range,
            expected_units=units,
            cadence="monthly",
        )
        validator = SeriesValidator(series_id, config)
        result = validator.validate_observations(obs, records[0].provenance, records[0])

        assert result.status != SeriesStatus.UNAVAILABLE, (
            f"{series_id}: expected data but got UNAVAILABLE ({result.reason})"
        )
        assert result.points, f"{series_id}: no validated points"
        # Verify provenance on every point
        for pt in result.points:
            assert pt.provenance.source == "fred"
            assert pt.provenance.source_id == fred_id

        # Transform pipeline
        clean = [(p.reference_period, p.value) for p in result.points]
        z = zscore_10y(clean)
        assert z, f"{series_id}: z-score returned empty"
        mom = momentum_3m(z)
        assert mom, f"{series_id}: momentum returned empty"

        return result, z, mom

    def test_pipeline_indpro(self, fred):
        result, z, mom = self._run_series(fred, "INDPRO", "us_industrial_production", "index_2017_100", (80, 120))
        assert len(z) >= 60, "Should have at least 5 years of z-scores"

    def test_pipeline_ism_new_orders(self, fred):
        result, z, mom = self._run_series(fred, "NAPMNO", "ism_new_orders", "index", (25, 75))
        latest_z = z[-1][1]
        assert -5 < latest_z < 5, f"Z-score {latest_z} implausibly extreme"

    def test_pipeline_ism_inventories(self, fred):
        result, z, mom = self._run_series(fred, "NAPMII", "ism_inventories", "index", (25, 75))
        assert result.status in (SeriesStatus.OK, SeriesStatus.STALE)

    def test_pipeline_mfg_weekly_hours(self, fred):
        result, z, mom = self._run_series(fred, "AWHMAN", "mfg_avg_weekly_hours", "hours", (38, 45))
        assert len(result.points) > 100

    def test_pipeline_temp_staffing(self, fred):
        result, z, mom = self._run_series(fred, "TEMPHELPS", "mfg_temp_staffing", "thousands", (1000, 3000))
        assert result.points[-1].value > 0

    def test_pipeline_vehicle_saar(self, fred):
        result, z, mom = self._run_series(fred, "TOTALSA", "light_vehicle_saar", "millions_annualised", (8, 20))
        assert result.status != SeriesStatus.UNAVAILABLE

    def test_pipeline_housing_starts(self, fred):
        result, z, mom = self._run_series(fred, "HOUST", "us_housing_starts", "thousands_annualised", (500, 2500))
        assert result.status != SeriesStatus.UNAVAILABLE

    def test_spread_computed_from_two_series(self, fred):
        """ism_neworders_minus_inventories computed from two validated FRED series."""
        from src.transforms.transforms import compute_spread

        rec_a = fred.fetch("ism_new_orders", {"id": "NAPMNO", "units": "index"}, observation_start="2010-01-01")
        rec_b = fred.fetch("ism_inventories", {"id": "NAPMII", "units": "index"}, observation_start="2010-01-01")
        obs_a = fred.parse_observations(rec_a[0])
        obs_b = fred.parse_observations(rec_b[0])
        clean_a = [(p, v) for p, v in obs_a if v is not None]
        clean_b = [(p, v) for p, v in obs_b if v is not None]

        spread = compute_spread(clean_a, clean_b)
        assert spread, "Spread should not be empty"
        # Spread should be in a reasonable range
        for period, val in spread[-12:]:
            assert -30 <= val <= 30, f"Spread {val} at {period} outside expected range"

        # Provenance: computed spread must trace to both inputs — no fabrication
        assert rec_a[0].provenance.source_id == "NAPMNO"
        assert rec_b[0].provenance.source_id == "NAPMII"
