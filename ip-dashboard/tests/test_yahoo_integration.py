"""
Yahoo Finance integration tests — require network access and yfinance installed.
All tests use real Yahoo Finance; no mocking.
"""

import pytest
from src.fetchers.yahoo import YahooFinanceFetcher
from src.fetchers.base import FetchError
from src.schema import SeriesStatus
from src.validation.validator import SeriesValidator, ValidationConfig
from tests.conftest import requires_yahoo

try:
    import yfinance  # noqa: F401
    _YFINANCE_AVAILABLE = True
except ImportError:
    _YFINANCE_AVAILABLE = False

pytestmark = [
    pytest.mark.skipif(
        not _YFINANCE_AVAILABLE,
        reason="yfinance not installed",
    ),
    requires_yahoo,
]


@pytest.fixture(scope="module")
def yahoo():
    return YahooFinanceFetcher()


class TestYahooFetcherLive:
    def test_sox_fetches(self, yahoo):
        """^SOX Philadelphia Semiconductor Index."""
        records = yahoo.fetch("sox_index", {"ticker": "^SOX", "units": "index_level"})
        assert records, "Should return at least one record"
        rec = records[0]
        assert rec.series_id == "sox_index"
        assert rec.provenance.source == "yahoo"
        assert rec.provenance.source_id == "^SOX"
        assert rec.provenance.retrieval_timestamp_utc is not None

    def test_sox_obs_in_expected_range(self, yahoo):
        records = yahoo.fetch("sox_index", {"ticker": "^SOX", "units": "index_level"})
        obs = yahoo.parse_observations(records[0])
        assert len(obs) >= 12, "Should have at least 1 year of monthly data"
        for period, val in obs[-24:]:  # check last 2 years
            if val is not None:
                assert 400 <= val <= 12000, f"SOX {val} at {period} out of plausible range"

    def test_copper_futures_fetches(self, yahoo):
        """HG=F copper front-month futures."""
        records = yahoo.fetch("copper_price", {"ticker": "HG=F", "units": "usd_per_lb"})
        obs = yahoo.parse_observations(records[0])
        assert len(obs) >= 12
        for period, val in obs[-12:]:
            if val is not None:
                # Copper has traded between ~$1.5 and ~$5.5/lb in recent history
                assert 1.0 <= val <= 7.0, f"Copper {val} at {period} implausible"

    def test_gold_futures_fetches(self, yahoo):
        """GC=F gold front-month futures."""
        records = yahoo.fetch("gold_price", {"ticker": "GC=F", "units": "usd_per_oz"})
        obs = yahoo.parse_observations(records[0])
        assert len(obs) >= 12
        for period, val in obs[-12:]:
            if val is not None:
                assert 500 <= val <= 5000, f"Gold {val} at {period} implausible"

    def test_provenance_complete(self, yahoo):
        records = yahoo.fetch("sox_index", {"ticker": "^SOX", "units": "index_level"})
        prov = records[0].provenance
        assert prov.source == "yahoo"
        assert prov.source_id == "^SOX"
        assert prov.units == "index_level"
        assert prov.retrieval_timestamp_utc is not None
        assert "monthly_mean" in prov.transform_applied[0]

    def test_todo_verify_ticker_raises(self, yahoo):
        with pytest.raises(FetchError, match="TODO_VERIFY"):
            yahoo.fetch("test_series", {"ticker": "TODO_VERIFY"})

    def test_invalid_ticker_raises(self, yahoo):
        with pytest.raises(FetchError):
            yahoo.fetch("test_series", {"ticker": "ZZZZNOTREAL99999X"})

    def test_observations_are_monthly(self, yahoo):
        """All periods should be YYYY-MM format."""
        records = yahoo.fetch("sox_index", {"ticker": "^SOX", "units": "index_level"})
        obs = yahoo.parse_observations(records[0])
        for period, _ in obs:
            assert len(period) == 7, f"Period '{period}' is not YYYY-MM"
            assert period[4] == "-"

    def test_no_fabrication_none_not_zero(self, yahoo):
        """Missing values must be None, not 0."""
        records = yahoo.fetch("sox_index", {"ticker": "^SOX", "units": "index_level"})
        obs = yahoo.parse_observations(records[0])
        non_none = [v for _, v in obs if v is not None]
        for v in non_none:
            assert v != 0.0 or False, "Zero value suspicious — check for missing→0 fabrication"
        assert non_none, "Should have valid observations"


class TestYahooFullPipeline:
    def test_sox_through_validation(self, yahoo):
        """^SOX: full fetch → parse → validate pipeline."""
        records = yahoo.fetch("sox_index", {"ticker": "^SOX", "units": "index_level"},
                              observation_start="2010-01-01")
        obs = yahoo.parse_observations(records[0])

        config = ValidationConfig(
            expected_range=(400, 12000),
            expected_units="index_level",
            cadence="monthly",
        )
        validator = SeriesValidator("sox_index", config)
        result = validator.validate_observations(obs, records[0].provenance, records[0])

        assert result.status != SeriesStatus.UNAVAILABLE
        assert len(result.points) >= 60, "Should have at least 5 years of validated points"
        for pt in result.points[-12:]:
            assert pt.provenance.source == "yahoo"
            assert pt.provenance.source_id == "^SOX"

    def test_copper_gold_ratio_computable(self, yahoo):
        """Copper and gold fetch independently; ratio can be computed from both."""
        from src.transforms.transforms import compute_ratio, monthly_mean

        rec_cu = yahoo.fetch("copper_price", {"ticker": "HG=F", "units": "usd_per_lb"},
                             observation_start="2015-01-01")
        rec_au = yahoo.fetch("gold_price", {"ticker": "GC=F", "units": "usd_per_oz"},
                             observation_start="2015-01-01")

        obs_cu = yahoo.parse_observations(rec_cu[0])
        obs_au = yahoo.parse_observations(rec_au[0])

        clean_cu = [(p, v) for p, v in obs_cu if v is not None]
        clean_au = [(p, v) for p, v in obs_au if v is not None]

        ratio = compute_ratio(clean_cu, clean_au)
        assert ratio, "Copper/gold ratio should not be empty"
        for period, val in ratio[-12:]:
            # Copper ~$4/lb, gold ~$2000/oz → ratio ≈ 0.002; but FRED copper is $/lb
            # HG=F quotes in USD/pound, GC=F in USD/troy oz
            # ratio = copper($/lb) / gold($/oz) ≈ 4/2000 = 0.002
            assert 0.0001 <= val <= 0.01, f"Cu/Au ratio {val} at {period} implausible"
