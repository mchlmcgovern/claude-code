"""
OECD API integration tests — require network access; no API key needed.
"""

import pytest
from src.fetchers.oecd import OECDFetcher
from src.fetchers.base import FetchError
from src.schema import SeriesStatus
from src.validation.validator import SeriesValidator, ValidationConfig
from tests.conftest import requires_oecd

pytestmark = requires_oecd


@pytest.fixture(scope="module")
def oecd():
    return OECDFetcher()


class TestOECDFetcherLive:
    def test_germany_bci_fetches(self, oecd):
        """Germany Business Confidence Indicator — free, no auth."""
        records = oecd.fetch(
            "ifo_expectations",
            {"dataflow": "DF_BCI", "country": "DEU", "measure": "BCCI", "units": "index"},
            observation_start="2000-01",
        )
        assert records, "Should return at least one record"
        rec = records[0]
        assert rec.series_id == "ifo_expectations"
        assert rec.provenance.source == "oecd"
        assert "DF_BCI" in rec.provenance.source_id
        assert rec.provenance.retrieval_timestamp_utc is not None

    def test_bci_observations_in_range(self, oecd):
        records = oecd.fetch(
            "ifo_expectations",
            {"dataflow": "DF_BCI", "country": "DEU", "measure": "BCCI", "units": "index"},
            observation_start="2010-01",
        )
        obs = oecd.parse_observations(records[0])
        assert len(obs) >= 24, "Should have at least 2 years of data"
        non_none = [(p, v) for p, v in obs if v is not None]
        assert non_none, "Should have non-null observations"
        for period, val in non_none[-12:]:
            # OECD BCI is typically around 100 ± 5
            assert 85 <= val <= 115, f"BCI {val} at {period} out of expected range"

    def test_usa_bci_fetches(self, oecd):
        records = oecd.fetch(
            "us_bci",
            {"dataflow": "DF_BCI", "country": "USA", "measure": "BCCI", "units": "index"},
            observation_start="2010-01",
        )
        obs = oecd.parse_observations(records[0])
        assert len(obs) >= 12

    def test_cli_fetches(self, oecd):
        """Composite Leading Indicator for OECD total."""
        records = oecd.fetch(
            "oecd_cli",
            {"dataflow": "DF_CLI", "country": "OECD", "measure": "CLI", "units": "index"},
            observation_start="2010-01",
        )
        obs = oecd.parse_observations(records[0])
        assert len(obs) >= 12

    def test_unknown_dataflow_raises(self, oecd):
        with pytest.raises(FetchError, match="Unknown OECD dataflow"):
            oecd.fetch("test", {"dataflow": "DF_NOTEXIST", "country": "DEU"})

    def test_provenance_complete(self, oecd):
        records = oecd.fetch(
            "ifo_expectations",
            {"dataflow": "DF_BCI", "country": "DEU", "measure": "BCCI", "units": "index"},
            observation_start="2015-01",
        )
        prov = records[0].provenance
        assert prov.source == "oecd"
        assert "DEU" in prov.source_id
        assert prov.units == "index"
        assert prov.retrieval_timestamp_utc is not None

    def test_period_format_is_yyyy_mm(self, oecd):
        records = oecd.fetch(
            "ifo_expectations",
            {"dataflow": "DF_BCI", "country": "DEU", "measure": "BCCI", "units": "index"},
            observation_start="2020-01",
        )
        obs = oecd.parse_observations(records[0])
        for period, _ in obs:
            assert len(period) == 7 or len(period) == 4, (
                f"Unexpected period format: '{period}'"
            )

    def test_bci_through_full_pipeline(self, oecd):
        from src.transforms.transforms import zscore_10y, momentum_3m
        records = oecd.fetch(
            "ifo_expectations",
            {"dataflow": "DF_BCI", "country": "DEU", "measure": "BCCI", "units": "index"},
            observation_start="2000-01",
        )
        obs = oecd.parse_observations(records[0])
        clean = [(p, v) for p, v in obs if v is not None]

        z = zscore_10y(clean)
        assert z, "z-score pipeline should return data"
        mom = momentum_3m(z)
        assert mom, "momentum pipeline should return data"

        # Validate
        config = ValidationConfig(
            expected_range=(85, 115),
            expected_units="index",
            cadence="monthly",
        )
        validator = SeriesValidator("ifo_expectations", config)
        result = validator.validate_observations(obs, records[0].provenance, records[0])
        assert result.status != SeriesStatus.UNAVAILABLE
