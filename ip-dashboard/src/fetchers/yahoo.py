"""
Yahoo Finance fetcher via yfinance — market prices with no API key required.
Used for: ^SOX (semiconductor index), HG=F (copper futures), GC=F (gold futures),
^BDI (Baltic Dry Index proxy), and other freely-quoted market series.
"""

from __future__ import annotations
import logging
from datetime import datetime, date, timezone

from src.fetchers.base import BaseFetcher, FetchError
from src.schema import RawRecord, Provenance

logger = logging.getLogger(__name__)

# Minimum months of history to accept as a valid fetch
_MIN_OBSERVATIONS = 12


class YahooFinanceFetcher(BaseFetcher):
    """
    Fetches price history from Yahoo Finance via yfinance.
    Returns monthly OHLCV data; callers choose which field (default: Close).
    No API key required. Rate-limited to ~2000 req/hour by Yahoo.
    """

    def __init__(self):
        try:
            import yfinance  # noqa: F401
        except ImportError:
            raise FetchError(
                "yfinance is not installed. Run: pip install yfinance"
            )

    @property
    def provider_name(self) -> str:
        return "yahoo"

    def fetch(
        self,
        series_id: str,
        source_config: dict,
        observation_start: str = "2000-01-01",
        field: str = "Close",
        **kwargs,
    ) -> list[RawRecord]:
        import yfinance as yf

        ticker_sym = source_config.get("ticker")
        if not ticker_sym:
            raise FetchError(f"No ticker in source_config for series '{series_id}'")
        if ticker_sym.startswith("TODO_VERIFY"):
            raise FetchError(
                f"Yahoo Finance ticker for '{series_id}' is TODO_VERIFY — "
                "verify and update series_registry.yaml before fetching."
            )

        retrieval_time = self.now_utc()

        try:
            ticker = yf.Ticker(ticker_sym)
            # Fetch daily then resample; monthly interval from Yahoo can have gaps
            hist = ticker.history(start=observation_start, interval="1d", auto_adjust=True)
        except Exception as exc:
            raise FetchError(
                f"yfinance fetch failed for ticker '{ticker_sym}': {exc}"
            )

        if hist is None or hist.empty:
            raise FetchError(
                f"yfinance returned empty history for ticker '{ticker_sym}' (series '{series_id}')"
            )

        # Resample to monthly mean (matching toolkit frequency-alignment rule)
        monthly = hist[field].resample("ME").mean().dropna()

        if len(monthly) < _MIN_OBSERVATIONS:
            raise FetchError(
                f"yfinance ticker '{ticker_sym}' returned only {len(monthly)} monthly obs "
                f"(need ≥{_MIN_OBSERVATIONS}) — check ticker validity"
            )

        # Build observations list as [(YYYY-MM, value), ...]
        observations = [
            (ts.strftime("%Y-%m"), float(val))
            for ts, val in monthly.items()
        ]

        units = source_config.get("units", "unknown")
        latest_period = observations[-1][0] if observations else "unknown"

        provenance = Provenance(
            source=self.provider_name,
            source_id=ticker_sym,
            retrieval_timestamp_utc=retrieval_time,
            release_date=None,
            reference_period=latest_period,
            units=units,
            transform_applied=["monthly_mean_of_daily_close"],
            raw_value=observations[-5:],  # store last 5 for compactness; full in raw_payload
        )

        record = RawRecord(
            series_id=series_id,
            provenance=provenance,
            raw_payload={
                "ticker": ticker_sym,
                "field": field,
                "observations": observations,
                "source": "Yahoo Finance / yfinance",
            },
            fetch_params={
                "ticker": ticker_sym,
                "start": observation_start,
                "interval": "1d",
                "field": field,
            },
        )
        return [record]

    def parse_observations(
        self, record: RawRecord
    ) -> list[tuple[str, float | None]]:
        """Extract (period, value) pairs from a Yahoo RawRecord."""
        return [
            (period, float(val) if val is not None else None)
            for period, val in record.raw_payload.get("observations", [])
        ]
